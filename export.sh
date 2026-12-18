#!/usr/bin/env bash
# =============================================================================
# Streambos - EXPORT
# Membuat paket /root/streambos.zip yang siap dipindah & di-install di server
# baru. Isi: kode aplikasi + frontend + kredensial + skrip deploy.
# TIDAK menyertakan: .venv, node_modules, data runtime (db/video/log), .git.
#
# Pakai:
#   cd /root/Streambos        # (atau folder proyek Anda)
#   ./export.sh               # hasil -> /root/streambos.zip
#   ./export.sh /path/lain.zip
# =============================================================================
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${1:-/root/streambos.zip}"

python3 - "$DIR" "$OUT" <<'PY'
import os, sys, zipfile

src, out = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
TOP = "streambos"  # nama folder root di dalam zip -> hasil unzip: /root/streambos
EXCLUDE_DIRS = {".venv", "venv", "node_modules", ".git", ".pm2", "__pycache__",
                "data", "instances", "panel_data", ".pytest_cache", ".mypy_cache"}
EXCLUDE_FILES = {".env", os.path.basename(out)}

if os.path.exists(out):
    os.remove(out)

count = 0
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for f in files:
            if f in EXCLUDE_FILES or f.endswith((".pyc", ".pyo", ".log")):
                continue
            full = os.path.join(root, f)
            if os.path.abspath(full) == out:
                continue
            rel = os.path.relpath(full, src)
            z.write(full, os.path.join(TOP, rel))
            count += 1
    # folder data kosong agar siap dipakai
    z.writestr(TOP + "/data/.gitkeep", "")

size = os.path.getsize(out) / 1024 / 1024
print(f"  {count} berkas dikemas ({size:.1f} MB)")
PY

echo ""
echo "Export selesai -> $OUT"
echo "Pindahkan file tsb ke server baru, lalu ikuti langkah di README (Deploy)."
