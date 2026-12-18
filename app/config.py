"""Konfigurasi global aplikasi Streambos.

Semua nilai dapat di-override lewat environment variable sehingga mudah
dijalankan dengan Docker / PM2 tanpa mengubah kode.
"""
import os
import secrets
from pathlib import Path

# --- Lokasi direktori ---------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("STREAMBOS_DATA_DIR", str(BASE_DIR / "data")))
VIDEO_DIR = DATA_DIR / "videos"
THUMB_DIR = DATA_DIR / "thumbnails"
LOG_DIR = DATA_DIR / "logs"
PLAYLIST_DIR = DATA_DIR / "playlists"   # menyimpan file daftar concat ffmpeg

for _d in (DATA_DIR, VIDEO_DIR, THUMB_DIR, LOG_DIR, PLAYLIST_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# --- Database -----------------------------------------------------------------
DB_PATH = DATA_DIR / "streambos.db"
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DB_PATH}")


# --- Keamanan / JWT -----------------------------------------------------------
def _load_secret() -> str:
    """Ambil secret dari env, atau buat sekali lalu simpan agar token tetap valid
    setelah restart proses."""
    env = os.getenv("STREAMBOS_SECRET")
    if env:
        return env
    secret_file = DATA_DIR / ".secret_key"
    if secret_file.exists():
        return secret_file.read_text().strip()
    value = secrets.token_hex(32)
    secret_file.write_text(value)
    return value


SECRET_KEY = _load_secret()
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("TOKEN_EXPIRE_MINUTES", str(60 * 24 * 30)))  # 30 hari

# --- FFmpeg -------------------------------------------------------------------
FFMPEG_BIN = os.getenv("FFMPEG_BIN", "ffmpeg")
FFPROBE_BIN = os.getenv("FFPROBE_BIN", "ffprobe")

# --- Streaming ----------------------------------------------------------------
# Endpoint RTMP default YouTube (live2). Bisa diganti per-stream.
DEFAULT_RTMP_URL = os.getenv("RTMP_URL", "rtmp://a.rtmp.youtube.com/live2")
# Jeda dasar sebelum auto-restart (detik) ketika proses ffmpeg mati tak terduga.
RESTART_DELAY = float(os.getenv("RESTART_DELAY", "3"))
# Batas auto-restart. 0 = tak terbatas (sesuai kebutuhan anti-stop).
MAX_RESTARTS = int(os.getenv("MAX_RESTARTS", "0"))
# Ambang "fast fail": jika ffmpeg mati < detik ini, dianggap gagal cepat -> backoff.
FAST_FAIL_SECONDS = float(os.getenv("FAST_FAIL_SECONDS", "10"))
# Backoff maksimum (detik) saat terjadi gagal cepat beruntun.
MAX_BACKOFF = float(os.getenv("MAX_BACKOFF", "30"))

# --- Upload -------------------------------------------------------------------
# Tanpa batas ukuran upload (size tidak dibatasi aplikasi).
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".flv", ".ts", ".m4v"}
AUDIO_EXT = {".mp3", ".aac", ".m4a", ".wav", ".ogg", ".flac"}
ALLOWED_EXT = VIDEO_EXT | AUDIO_EXT     # kompatibel: video & audio (untuk playlist)

# --- Pembersihan terjadwal (housekeeping) -------------------------------------
# Membersihkan sampah dari kegiatan aplikasi TANPA mengganggu stream/jadwal yang
# masih ada atau sedang berjalan. Semua ambang berbasis waktu memberi "grace
# period" agar unggahan/unduhan yang sedang berlangsung tidak ikut terhapus.
CLEANUP_ENABLED = os.getenv("CLEANUP_ENABLED", "1") not in ("0", "false", "False", "")
# Interval eksekusi otomatis (menit).
CLEANUP_INTERVAL_MINUTES = int(os.getenv("CLEANUP_INTERVAL_MINUTES", "60"))
# Video berstatus 'error' (unggah/unduh gagal) yang lebih tua dari ini akan
# dihapus beserta file & thumbnail-nya. Beri jeda agar pengguna sempat melihat
# pesan errornya sebelum dibersihkan.
CLEANUP_ERROR_RETENTION_HOURS = int(os.getenv("CLEANUP_ERROR_RETENTION_HOURS", "24"))
# File yatim (tak tereferensi DB / stream yang sudah tidak ada) hanya dihapus
# bila mtime-nya lebih tua dari ini — melindungi upload/download yang berjalan.
CLEANUP_ORPHAN_GRACE_HOURS = int(os.getenv("CLEANUP_ORPHAN_GRACE_HOURS", "2"))

# --- Playlist (re-encode) -----------------------------------------------------
# Playlist menggabungkan beberapa video (visual) + beberapa MP3 (musik) sehingga
# WAJIB di-encode ulang (libx264 + aac). Parameter bisa di-override via env.
PLAYLIST_RESOLUTION = os.getenv("PLAYLIST_RESOLUTION", "1280x720")
PLAYLIST_FPS = int(os.getenv("PLAYLIST_FPS", "30"))
PLAYLIST_VIDEO_BITRATE = os.getenv("PLAYLIST_VIDEO_BITRATE", "3500k")
PLAYLIST_AUDIO_BITRATE = os.getenv("PLAYLIST_AUDIO_BITRATE", "128k")
PLAYLIST_PRESET = os.getenv("PLAYLIST_PRESET", "veryfast")
PLAYLIST_GOP = int(os.getenv("PLAYLIST_GOP", str(PLAYLIST_FPS * 2)))  # keyframe tiap 2 dtk

# --- YouTube Data API (OAuth) -------------------------------------------------
# Scope minimal untuk mengelola siaran live & membaca jumlah penonton.
YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.readonly",
]
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
# Override path callback bila aplikasi berada di belakang reverse-proxy/subpath.
YOUTUBE_REDIRECT_PATH = os.getenv("YOUTUBE_REDIRECT_PATH", "/api/youtube/oauth/callback")
# Override penuh URL redirect (mis. domain publik HTTPS). Jika kosong, redirect
# diturunkan otomatis dari request (base URL + YOUTUBE_REDIRECT_PATH).
YOUTUBE_REDIRECT_URI = os.getenv("YOUTUBE_REDIRECT_URI", "")
# Override client id/secret lewat env (opsional — bisa juga diisi dari UI/DB).
YOUTUBE_CLIENT_ID = os.getenv("YOUTUBE_CLIENT_ID", "")
YOUTUBE_CLIENT_SECRET = os.getenv("YOUTUBE_CLIENT_SECRET", "")
# Saklar fitur YouTube API — Panel menyetel "0" untuk instance "biasa"
# (hanya stream key manual): endpoint & UI YouTube dinonaktifkan total.
YOUTUBE_API_ENABLED = os.getenv("YOUTUBE_API_ENABLED", "1") not in ("0", "false", "False", "no")
# Batas kuota harian project (default YouTube Data API = 10.000 unit, reset
# tiap 00:00 Pacific). Override lewat env bila kuota sudah dinaikkan via audit.
YOUTUBE_QUOTA_DAILY = int(os.getenv("YT_QUOTA_DAILY", "10000"))
# Interval poller sinkronisasi YouTube (penonton, lifecycle, self-heal).
# Naikkan untuk banyak channel: 60 dtk = ~1 call/menit/channel, 120 = ~0.5,
# 300 = ~0.2 — cara paling hemat bila kuota mulai menipis.
YOUTUBE_POLL_SECONDS = int(os.getenv("YT_POLL_SECONDS", "60"))
# Interval sinkronisasi status broadcast via API (detik). liveBroadcasts.list
# ditarik tiap siklus HANYA selama ada broadcast stream-berjalan yang belum
# terkonfirmasi 'live' (untuk transisi auto-live); selebihnya cukup berkala —
# untuk cleanup broadcast idle & deteksi perubahan eksternal.
YT_BC_SYNC_SECONDS = int(os.getenv("YT_BC_SYNC_SECONDS", "900"))
# Interval polling jumlah penonton live (detik). Keputusan auto-extend membaca
# nilai SEGAR sendiri saat deadline — cache ini hanya untuk tampilan UI & fallback.
# Jeda retry transisi auto-live per stream (detik) — broadcast yang tertahan di
# ready/testing tidak di-call tiap siklus.
YT_LIVE_RETRY_SECONDS = int(os.getenv("YT_LIVE_RETRY_SECONDS", "120"))
# Penjaga broadcast saat feed ffmpeg bermasalah: setelah feed mati selama
# YT_AUTOSTOP_OFF_SECONDS, enableAutoStop broadcast dimatikan agar siaran
# YouTube TIDAK auto-complete (penonton melihat layar "terputus" & auto-resume
# saat feed kembali). Setelah stream stabil YT_AUTOSTOP_ON_STABLE_SECONDS,
# autoStop dinyalakan lagi sebagai safety-net.
YT_AUTOSTOP_GUARD = os.getenv("YT_AUTOSTOP_GUARD", "1") not in ("0", "false", "no")
YT_AUTOSTOP_OFF_SECONDS = int(os.getenv("YT_AUTOSTOP_OFF_SECONDS", "30"))
YT_AUTOSTOP_ON_STABLE_SECONDS = int(os.getenv("YT_AUTOSTOP_ON_STABLE_SECONDS", "120"))

# Pembatas laju upload — ADAPTIF murni dari traffic NIC terukur, sehingga
# stream INSTANCE LAIN & proses server apa pun ikut diperhitungkan.
# Traffic lain <2 Mbps -> YT_UPLOAD_MBPS (0 = tanpa batas). Ada traffic lain
# -> target = peak*(1-YT_UPLOAD_MARGIN_PCT%) - traffic_lain, floor
# YT_UPLOAD_MIN_MBPS. peak = laju TX maksimal NIC yang pernah teramati
# (YT_UPLOAD_UPLINK_MBPS hanya tebakan awal, terkoreksi otomatis).
# YT_UPLOAD_LIVE_MBPS = fallback bila counter NIC tak terbaca (non-Linux)
# dan stream instance ini sedang live.
YT_UPLOAD_UPLINK_MBPS = float(os.getenv("YT_UPLOAD_UPLINK_MBPS", "100"))
YT_UPLOAD_MARGIN_PCT = float(os.getenv("YT_UPLOAD_MARGIN_PCT", "15"))
YT_UPLOAD_MIN_MBPS = float(os.getenv("YT_UPLOAD_MIN_MBPS", "5"))
YT_UPLOAD_LIVE_MBPS = float(os.getenv("YT_UPLOAD_LIVE_MBPS", "30"))
YT_UPLOAD_MBPS = float(os.getenv("YT_UPLOAD_MBPS", "0"))

# --- Identitas publik & halaman legal ----------------------------------------
# Domain/base URL publik tempat aplikasi diakses (mis. https://stream.contoh.com).
# Dipakai sebagai fallback untuk menurunkan Redirect URI OAuth & URL halaman
# Privacy Policy / Terms of Service. Bisa juga diisi dari UI (disimpan di DB).
PUBLIC_URL = os.getenv("PUBLIC_URL", "").strip().rstrip("/")
# Nama aplikasi & email kontak yang tampil di halaman legal (bisa di-override UI).
APP_NAME = os.getenv("APP_NAME", "Streambos")
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "")
# Ambang & besaran auto-extend.
AUTO_EXTEND_MINUTES = int(os.getenv("AUTO_EXTEND_MINUTES", "60"))   # tambah 1 jam
AUTO_EXTEND_MIN_VIEWERS = int(os.getenv("AUTO_EXTEND_MIN_VIEWERS", "3"))  # minimal penonton utk lanjut
AUTO_EXTEND_LEAD_SECONDS = int(os.getenv("AUTO_EXTEND_LEAD_SECONDS", "120"))  # cek 2 mnt sblm habis

# --- Google Drive (service account) ------------------------------------------
# File kredensial service account untuk mengunduh via Drive API (lebih andal
# daripada gdown, mendukung file besar & yang butuh konfirmasi).
GDRIVE_SA_FILE = os.getenv(
    "GDRIVE_SERVICE_ACCOUNT_FILE", str(BASE_DIR / "credentials" / "service_account.json")
)


def _gdrive_sa_email() -> str:
    try:
        if GDRIVE_SA_FILE and os.path.exists(GDRIVE_SA_FILE):
            import json

            with open(GDRIVE_SA_FILE, "r", encoding="utf-8") as fh:
                return json.load(fh).get("client_email", "") or ""
    except Exception:
        return ""
    return ""


GDRIVE_SA_EMAIL = _gdrive_sa_email()
GDRIVE_ENABLED = bool(GDRIVE_SA_FILE and os.path.exists(GDRIVE_SA_FILE))
