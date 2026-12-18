# 📡 Streambos — Live Streaming YouTube 24/7

Aplikasi untuk **re-stream video MP4 ke YouTube Live 24/7 tanpa re-encode** (`ffmpeg -c copy`), sehingga hemat CPU dan menjaga kualitas asli. Dilengkapi sistem **anti-stop**, penjadwalan, upload langsung / Google Drive, dan UI modern.

---

## ✨ Fitur Utama

- **Re-stream tanpa re-encode** — `-c copy`, hemat CPU, kualitas asli, dukung loop 24/7.
- **Sistem anti-stop** — watchdog otomatis menyalakan ulang FFmpeg bila mati tak terduga (backoff cerdas). Stream hanya berhenti karena **jadwal** atau **stop manual**. Resume otomatis setelah aplikasi/server restart.
- **Live otomatis YouTube (API)** — hubungkan akun YouTube: broadcast + stream key dibuat & di-LIVE-kan otomatis, menyalin "setelan siaran sebelumnya" (judul, deskripsi, thumbnail, monitor, **monetisasi/iklan**). Multi-channel didukung.
- **Penonton live & auto-extend** — jumlah penonton tampil di kartu stream; opsi *perpanjang +1 jam* otomatis selama masih ada ≥3 penonton.
- **Playlist** — gabungkan beberapa video (visual) + MP3 (musik latar), di-loop terpisah; mode ringan otomatis bila memungkinkan.
- **Media video & musik** — unggah langsung atau ambil dari **Google Drive**, dengan **tombol download** untuk mengambil kembali file aslinya.
- **Registrasi tunggal** — hanya 1 akun, tanpa email (cukup username & password).
- **Ganti nama wajib** — setiap video wajib diganti namanya sebelum bisa dipakai stream.
- **Penjadwalan** — mulai langsung, terjadwal sekali, **harian** (tiap hari jam tertentu), plus durasi berhenti otomatis.
- **Pemantauan server & kuota** — bandwidth, CPU, RAM, storage, dan **kuota YouTube API harian** di navbar.
- **UI modern** — dark theme, glassmorphism, responsif (Tailwind + Lucide).

## 🧱 Teknologi

| Komponen | Fungsi |
|----------|--------|
| **FastAPI** | Web framework & REST API |
| **FFmpeg** | Re-stream video (tanpa re-encode) |
| **APScheduler** | Penjadwalan mulai/berhenti |
| **SQLAlchemy** | ORM database (SQLite, mode WAL) |
| **Docker** | Kontainerisasi |
| **PM2** | Manajemen proses (anti-stop) |

---

## 🚀 Menjalankan

### Opsi A — Cepat (uvicorn)
Prasyarat: `python3`, `ffmpeg`.

```bash
# dari folder proyek
bash run.sh
# atau manual:
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Buka **http://localhost:8000**

### Opsi B — PM2 (anti-stop level proses)
```bash
# pastikan .venv & dependency sudah terpasang (lihat Opsi A)
npm install -g pm2          # bila belum ada
pm2 start ecosystem.config.js
pm2 save
pm2 startup                 # agar otomatis jalan saat boot
pm2 logs streambos
```

### Opsi C — Docker
```bash
docker compose up -d --build
docker compose logs -f
```
Data (database, video, log) tersimpan di volume `./data`.

### Opsi D — Deploy produksi di server baru (PM2 + domain + SSL)

`deploy.sh` memasang semua dependensi (ffmpeg, python3-venv, paket Python),
menjalankan app via PM2, dan **menyiapkan domain + HTTPS otomatis** lewat
Caddy/Let's Encrypt:

```bash
sudo ./deploy.sh                          # interaktif: ditanya domain
sudo DOMAIN=live.example.com ./deploy.sh  # non-interaktif
```

- Domain boleh **dikosongkan** → app tetap jalan di `http://IP:8000`.
- Caddy dipasang otomatis bila belum ada; blok site ditambahkan ke
  `/etc/caddy/Caddyfile` **tanpa mengganggu site lain** di server yang sama.
- SSL diterbitkan otomatis begitu **DNS domain mengarah ke IP server** dan
  port 80/443 terbuka.
- Setelah domain aktif, isi *Domain publik* di menu YouTube agar Redirect URI
  OAuth cocok (mis. `https://live.example.com`).

---

## 🗂️ Streambos Panel — instance per subdomain (tanpa terminal)

`deploy.sh` juga menjalankan **streambos-panel** (port `9000`, proses PM2
tersendiri). Panel adalah control-panel web untuk membuat **instance Streambos
terduplikat per subdomain** — semua lewat UI, tanpa SSH lagi:

1. Buat **A-record** subdomain ke IP server (mis. `tv2.example.com`).
2. Buka **http://IP:9000** (atau domain panel bila diisi) → buat akun admin
   (sekali) → login.
3. **Instance Baru** → isi nama + subdomain → panel otomatis:
   - membuat `instances/<nama>/data/` (DB, video, pengaturan **terpisah**),
   - menyalakan proses PM2 `streambos-<nama>` di port unik,
   - menulis blok site di `/etc/caddy/streambos-instances/<nama>.caddy` →
     **SSL Let's Encrypt terbit otomatis** setelah DNS benar.
4. Buka `https://<subdomain>` → setup YouTube API (client ID/secret, OAuth)
   lewat web UI instance seperti biasa. Di **Google Cloud Console**, daftarkan
   redirect URI per subdomain: `https://<subdomain>/api/youtube/oauth/callback`
   — satu OAuth client bisa dipakai banyak subdomain.

Fitur panel: start/stop/restart/hapus instance, ganti domain, lihat log,
cek DNS per subdomain, dan pengaturan domain untuk panel itu sendiri.
Opsional saat deploy: `sudo PANEL_DOMAIN=panel.example.com ./deploy.sh`.

---

## 🧭 Alur Pemakaian

1. **Registrasi** akun pertama (otomatis jadi satu-satunya akun), lalu **login**.
2. **Upload video** (langsung atau Google Drive).
3. Setelah selesai, **WAJIB ganti nama** video (form muncul otomatis).
4. Klik **Buat Stream Baru** → pilih video, isi **YouTube Stream Key**, pilih jadwal:
   - **Tanpa jadwal** (24/7)
   - **Tanggal** (mulai dan/atau selesai pada waktu tertentu)
   - **Durasi** (berhenti otomatis setelah N menit)
5. Stream langsung berjalan. Pantau **status, uptime, jumlah restart** dan kendalikan lewat tombol pada **kartu stream** (Mulai / Stop / Edit / Log / Hapus).

> Ambil stream key di **YouTube Studio → Siaran Langsung → Kelola → Kunci streaming**.

---

## ⚙️ Konfigurasi (Environment)

Lihat `.env.example`. Variabel penting:

| Variabel | Default | Keterangan |
|----------|---------|------------|
| `STREAMBOS_SECRET` | auto | Secret JWT (auto-generate bila kosong) |
| `RTMP_URL` | `rtmp://a.rtmp.youtube.com/live2` | Endpoint RTMP default |
| `RESTART_DELAY` | `3` | Jeda dasar auto-restart (detik) |
| `MAX_RESTARTS` | `0` | 0 = tak terbatas (anti-stop penuh) |
| `STREAMBOS_DATA_DIR` | `./data` | Lokasi penyimpanan data |

---

## 🔧 Cara Kerja Anti-Stop

- Setiap stream dijalankan dalam **thread watchdog**.
- Jika proses FFmpeg mati **tak terduga** → langsung **restart** (backoff naik bila gagal beruntun, maksimum `MAX_BACKOFF`).
- Stop **manual** atau **terjadwal** → tidak di-restart.
- Saat aplikasi mati, proses FFmpeg dihentikan rapi **tanpa** mengubah status DB, lalu **di-resume** otomatis ketika aplikasi nyala lagi → mencegah proses ganda/yatim.

## 🩺 Catatan Penting

- **Tanpa re-encode** mensyaratkan sumber **H.264 (video) + AAC (audio)** dalam wadah MP4/MOV/MKV agar kompatibel dengan YouTube. UI menandai video yang tidak kompatibel.
- Bila video bukan H.264/AAC, opsi paling tepat adalah menyiapkan ulang file di luar aplikasi (mis. `ffmpeg -i in.mkv -c:v libx264 -c:a aac out.mp4`).

## 📁 Struktur Proyek

```
app/
  main.py            # entry FastAPI
  config.py          # konfigurasi env
  database.py        # SQLAlchemy engine/session
  models.py          # tabel User, Video, Stream
  schemas.py         # validasi Pydantic
  security.py        # hashing & JWT
  ffmpeg_utils.py    # probe, thumbnail, perintah ffmpeg
  stream_manager.py  # watchdog & anti-stop
  scheduler.py       # APScheduler (jadwal & resume)
  routers/           # auth, videos, streams
static/              # UI (index.html, app.js, styles.css)
panel/               # control panel multi-instance (FastAPI + UI sendiri)
data/                # runtime: db, video, log, thumbnail
instances/           # data per-instance buatan panel (terpisah per subdomain)
panel_data/          # db panel + file ecosystem pm2 per-instance
Dockerfile, docker-compose.yml, ecosystem.config.js, run.sh
```

## 🔌 API Singkat

- `POST /api/auth/register` · `POST /api/auth/login` · `GET /api/auth/me`
- `GET/POST /api/videos` · `POST /api/videos/upload` · `POST /api/videos/gdrive` · `PATCH/DELETE /api/videos/{id}` · `GET /api/videos/{id}/download`
- `GET/POST /api/playlists` · `POST /api/playlists/{id}/items` · `POST /api/playlists/{id}/reorder` · `PATCH/DELETE /api/playlists/{id}`
- `GET/POST /api/streams` · `POST /api/streams/{id}/start|stop` · `PATCH/DELETE /api/streams/{id}` · `GET /api/streams/{id}/logs`
- `GET /api/youtube/status` · `GET /api/youtube/auth-url` · `GET /api/youtube/broadcasts` · `POST /api/youtube/disconnect`
- `GET /api/stats` (bandwidth, CPU, RAM, storage, kuota YouTube API)

Dokumentasi interaktif: **http://localhost:8000/docs**

---

Dibuat dengan ❤️ untuk streaming yang andal & ringan.
