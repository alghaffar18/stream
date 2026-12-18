#!/usr/bin/env bash
# =============================================================================
# Streambos - DEPLOY (di server baru)
# Memasang dependensi sistem + Python + PM2, menjalankan PANEL (port 9000),
# dan opsional menyiapkan DOMAIN + SSL otomatis (Caddy / Let's Encrypt).
# Semua stream dibuat sebagai instance lewat UI panel — tanpa terminal lagi.
#
# Alur lengkap di server baru:
#   apt update
#   apt install unzip -y
#   unzip /root/streambos.zip -d /root
#   apt install -y npm
#   cd /root/streambos
#   sudo npm install -g pm2
#   sudo ./deploy.sh                        # ditanya domain (boleh dikosongkan)
#   sudo DOMAIN=live.example.com ./deploy.sh   # atau langsung, tanpa prompt
#   pm2 startup        # salin & jalankan perintah yang dicetak
#   pm2 save
#
# Panel multi-instance (subdomain kedua, ketiga, dst.):
#   - Otomatis jalan di port 9000 sebagai proses PM2 "streambos-panel".
#   - Buka http://IP:9000, buat akun admin, lalu tambah instance per subdomain —
#     proses PM2 + blok Caddy + SSL dibuat otomatis dari web.
#   - Opsional domain untuk panel: sudo PANEL_DOMAIN=panel.example.com ./deploy.sh
#     (bisa juga diisi nanti lewat UI panel).
#
# Catatan: SSL Let's Encrypt diterbitkan otomatis setelah DNS domain mengarah
# ke IP server ini dan port 80/443 terbuka di firewall.
# =============================================================================
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
PORT="${PORT:-8000}"

echo "=============================================="
echo " Streambos - Deploy"
echo " Lokasi: $DIR"
echo "=============================================="

# --- 1) Dependensi sistem (ffmpeg + python venv + curl) ----------------------
echo "[1/5] Memasang dependensi sistem (ffmpeg, python3-venv, curl)..."
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y --no-install-recommends ffmpeg python3 python3-venv python3-pip curl
else
  echo "  ! Bukan sistem apt. Pastikan ffmpeg, python3, python3-venv terpasang manual."
fi

# --- 2) Virtualenv + paket Python -------------------------------------------
echo "[2/5] Menyiapkan virtualenv & paket Python..."
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/pip install -r requirements.txt
mkdir -p data

# --- 3) Jalankan via PM2 -----------------------------------------------------
echo "[3/5] Menjalankan Streambos Panel via PM2 (port 9000)..."
if command -v pm2 >/dev/null 2>&1; then
  pm2 delete streambos >/dev/null 2>&1 || true
  pm2 delete streambos-panel >/dev/null 2>&1 || true
  pm2 start ecosystem.config.js --only streambos-panel
  pm2 save >/dev/null 2>&1 || true
else
  echo "  ! PM2 belum terpasang. Pasang dulu: sudo npm install -g pm2"
  echo "    Lalu jalankan: pm2 start ecosystem.config.js --only streambos-panel && pm2 save"
fi

# --- 4) Domain + SSL (opsional, via Caddy) -----------------------------------
setup_domain() {
  local domain="$1"
  if ! command -v apt-get >/dev/null 2>&1; then
    echo "  ! Setup domain otomatis memerlukan apt (Debian/Ubuntu) — lewati."
    return 1
  fi
  if ! command -v caddy >/dev/null 2>&1; then
    echo "  Memasang Caddy..."
    apt-get install -y caddy || {
      echo "  Paket distro tak ada — memakai repo resmi Caddy..."
      apt-get install -y debian-keyring debian-archive-keyring apt-transport-https
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
        | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
        > /etc/apt/sources.list.d/caddy-stable.list
      apt-get update -y
      apt-get install -y caddy
    }
  fi

  # Tulis blok site di Caddyfile (append — situs lain tidak diganggu).
  local cf=/etc/caddy/Caddyfile
  mkdir -p /etc/caddy
  touch "$cf"
  if grep -vE '^\s*(#|$)' "$cf" | grep -qF "$domain"; then
    echo "  Domain $domain sudah terkonfigurasi di $cf."
  else
    cat >> "$cf" <<EOF

# Streambos Panel
$domain {
	reverse_proxy 127.0.0.1:${PANEL_PORT:-9000}
	encode zstd gzip
	header {
		X-Content-Type-Options nosniff
		X-Frame-Options DENY
		Referrer-Policy strict-origin-when-cross-origin
		-Server
	}
}
EOF
    echo "  Blok $domain ditambahkan ke $cf"
  fi

  if command -v systemctl >/dev/null 2>&1; then
    systemctl enable caddy >/dev/null 2>&1 || true
    systemctl reload caddy 2>/dev/null || systemctl restart caddy
  else
    caddy reload --config "$cf" >/dev/null 2>&1 \
      || caddy start --config "$cf" >/dev/null 2>&1 || true
    echo "  ! systemctl tidak ada — caddy dijalankan langsung (tanpa autostart)."
  fi

  # Peringatan dini: SSL hanya terbit bila DNS mengarah ke server ini.
  local dom_ip pub_ip
  dom_ip=$(getent hosts "$domain" | awk '{print $1; exit}')
  pub_ip=$(curl -fs --max-time 5 https://api.ipify.org 2>/dev/null || true)
  if [ -z "$dom_ip" ]; then
    echo "  ! DNS $domain belum resolve. Arahkan A-record ke IP server ini —"
    echo "    sertifikat SSL terbit otomatis setelah DNS benar & port 80/443 terbuka."
  elif [ -n "$pub_ip" ] && [ "$dom_ip" != "$pub_ip" ]; then
    echo "  ! $domain saat ini mengarah ke $dom_ip, bukan IP server ini ($pub_ip)."
    echo "    Perbaiki DNS agar sertifikat SSL diterbitkan."
  fi
  return 0
}

echo "[4/5] Menyiapkan domain + SSL (opsional)..."
DOMAIN="${DOMAIN:-}"
if [ -z "$DOMAIN" ] && [ -t 0 ]; then
  echo "  Isi domain untuk PANEL (mis. panel.example.com) agar diakses via HTTPS."
  read -rp "  Domain (kosongkan untuk lewati): " DOMAIN || true
fi

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
SITE_URL="http://${IP:-SERVER_IP}:$PORT"
if [ -n "$DOMAIN" ] && setup_domain "$DOMAIN"; then
  SITE_URL="https://$DOMAIN"
elif [ -z "$DOMAIN" ]; then
  echo "  Dilewati — app diakses via IP:$PORT."
  echo "  Untuk menyiapkan domain kapan pun: sudo DOMAIN=live.example.com $0"
fi

# --- 4b) Siapkan Streambos Panel (multi-instance per subdomain) ----------------
# Panel jalan di port 9000 (PM2 "streambos-panel"). Di sini kita hanya menyiapkan
# folder site Caddy + satu baris `import` di Caddyfile — instance instance baru
# ditambahkan nanti dari UI web panel.
PANEL_PORT="${PANEL_PORT:-9000}"
PANEL_URL="http://${IP:-SERVER_IP}:$PANEL_PORT"
if command -v caddy >/dev/null 2>&1; then
  mkdir -p /etc/caddy/streambos-instances
  IMPORT_LINE="import /etc/caddy/streambos-instances/*.caddy"
  if ! grep -vE '^\s*(#|$)' /etc/caddy/Caddyfile 2>/dev/null | grep -qF "streambos-instances"; then
    printf '\n# Streambos Panel — instance sites\n%s\n' "$IMPORT_LINE" >> /etc/caddy/Caddyfile
    echo "  Baris import panel ditambahkan ke /etc/caddy/Caddyfile"
    systemctl reload caddy 2>/dev/null || caddy reload --config /etc/caddy/Caddyfile >/dev/null 2>&1 || true
  fi
  # Opsional: domain khusus untuk panel itu sendiri.
  PANEL_DOMAIN="${PANEL_DOMAIN:-}"
  if [ -n "$PANEL_DOMAIN" ]; then
    cat > /etc/caddy/streambos-instances/panel.caddy <<EOF
$PANEL_DOMAIN {
	reverse_proxy 127.0.0.1:$PANEL_PORT
	encode zstd gzip
}
EOF
    systemctl reload caddy 2>/dev/null || caddy reload --config /etc/caddy/Caddyfile >/dev/null 2>&1 || true
    PANEL_URL="https://$PANEL_DOMAIN"
  fi
else
  echo "  Caddy belum terpasang — panel tetap jalan di port $PANEL_PORT, tapi"
  echo "  domain/SSL instance belum aktif sampai deploy.sh dijalankan dengan domain."
fi

# --- 5) Info akhir -----------------------------------------------------------
echo "[5/5] Selesai!"
echo "----------------------------------------------"
echo " Panel :  $PANEL_URL   <- semuanya dikelola dari sini"
if [ "$SITE_URL" = "https://$DOMAIN" ]; then
  echo "         $SITE_URL (domain utama -> panel)"
  echo " SSL   :  otomatis Let's Encrypt via Caddy (pastikan port 80/443 terbuka)."
fi
echo " Buat  :  'Instance Baru' -> Biasa (stream key) atau YouTube API"
echo "         (Client ID/Secret dari Google Cloud Console diisi di panel)."
echo " Log   :  pm2 logs streambos-panel   |   pm2 logs streambos-<nama>"
echo " Boot  :  jalankan 'pm2 startup' lalu 'pm2 save' agar auto-start saat reboot."
echo "----------------------------------------------"
