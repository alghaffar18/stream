#!/usr/bin/env bash
# =============================================================================
# Streambos - UPDATE (di server yang sudah terhubung ke repo git)
# Menarik kode terbaru dari git, memasang dependensi baru bila ada, lalu
# me-restart semua proses PM2 (app utama + panel + semua instance).
#
# Pakai:
#   cd /root/streambos
#   ./update.sh
#
# Catatan: stream yang sedang live terputus sebentar saat restart, lalu naik
# lagi otomatis (anti-stop/resume). Data (data/, instances/, .env) tetap aman.
# =============================================================================
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "[1/3] Menarik kode terbaru (git pull)..."
git pull

echo "[2/3] Memasang/memperbarui paket Python..."
.venv/bin/pip install -r requirements.txt

echo "[3/3] Restart semua proses PM2 (app + panel + instance)..."
pm2 restart all
# Server lama mungkin belum punya proses panel — nyalakan bila belum ada.
pm2 describe streambos-panel >/dev/null 2>&1 \
  || pm2 start ecosystem.config.js --only streambos-panel
pm2 save >/dev/null 2>&1 || true

echo "Selesai. Cek status: pm2 list   |   log: pm2 logs streambos-panel"
