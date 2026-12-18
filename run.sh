#!/usr/bin/env bash
# Skrip cepat menjalankan Streambos (membuat venv bila perlu).
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

# Cek ffmpeg
if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "[!] FFmpeg belum terpasang. Pasang dulu: sudo apt-get install -y ffmpeg"
fi

# Buat virtualenv bila belum ada
if [ ! -d ".venv" ]; then
  echo "[*] Membuat virtualenv..."
  python3 -m venv .venv
fi

echo "[*] Memasang dependency..."
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/pip install -r requirements.txt

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"

echo "[*] Menjalankan Streambos di http://${HOST}:${PORT}"
exec .venv/bin/uvicorn app.main:app --host "$HOST" --port "$PORT"
