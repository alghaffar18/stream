"""Model ORM SQLAlchemy untuk Streambos."""
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from .config import DEFAULT_RTMP_URL
from .database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class Video(Base):
    __tablename__ = "videos"

    id = Column(Integer, primary_key=True)
    file_uid = Column(String(32), unique=True, nullable=False)
    filename = Column(String(512), nullable=False)        # nama file di disk
    display_name = Column(String(255), nullable=False)    # nama tampilan (bisa di-rename)
    original_name = Column(String(255), nullable=False)
    ext = Column(String(16), default=".mp4")
    size = Column(Integer, default=0)                     # bytes
    duration = Column(Float, default=0.0)                 # detik
    width = Column(Integer, default=0)
    height = Column(Integer, default=0)
    video_codec = Column(String(64), default="")
    audio_codec = Column(String(64), default="")
    media_type = Column(String(16), default="video")      # video | audio (mp3/musik)
    source = Column(String(32), default="upload")         # upload | gdrive
    status = Column(String(32), default="ready")          # uploading | downloading | processing | ready | error
    progress = Column(Integer, default=0)                 # 0-100 (untuk gdrive)
    renamed = Column(Boolean, default=False)              # wajib true sebelum dipakai stream
    error = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)

    streams = relationship("Stream", back_populates="video")


class Stream(Base):
    __tablename__ = "streams"

    id = Column(Integer, primary_key=True)
    title = Column(String(255), nullable=False)
    # Sumber siaran: 'video' (satu video, re-stream tanpa re-encode) atau
    # 'playlist' (beberapa video sebagai visual + beberapa MP3 sebagai musik,
    # di-encode ulang). video_id tetap diisi (NOT NULL) walau memakai playlist
    # — diisi salah satu video item agar relasi aman & migrasi non-destruktif.
    source_type = Column(String(16), default="video")     # video | playlist
    video_id = Column(Integer, ForeignKey("videos.id"), nullable=False)
    playlist_id = Column(Integer, ForeignKey("playlists.id"), nullable=True)
    stream_key = Column(String(255), nullable=False)
    rtmp_url = Column(String(255), default=DEFAULT_RTMP_URL)
    loop = Column(Boolean, default=True)                  # putar berulang (24/7)

    # Penjadwalan (seperti YouTube): waktu MULAI + DURASI opsional.
    # - schedule_type: none (mulai langsung) | scheduled (mulai pada start_at)
    #   | daily (mulai otomatis SETIAP HARI pada daily_time)
    # - daily_time: "HH:MM" UTC — jam mulai harian (frontend konversi lokal<->UTC)
    # - duration_minutes: opsional, berhenti otomatis N menit setelah MULAI (24/7 bila kosong)
    # - stop_at: internal — deadline auto-stop yang dihitung dari durasi (bukan input user)
    schedule_type = Column(String(16), default="none")
    start_at = Column(DateTime, nullable=True)            # UTC naive — waktu mulai terjadwal
    daily_time = Column(String(5), nullable=True)         # "HH:MM" UTC — jam mulai harian
    duration_minutes = Column(Integer, nullable=True)     # opsional
    stop_at = Column(DateTime, nullable=True)             # UTC naive — deadline auto-stop (internal)

    # Auto-extend durasi (butuh integrasi YouTube API): bila durasi hampir habis
    # dan MASIH ADA penonton live, durasi otomatis ditambah 1 jam.
    auto_extend = Column(Boolean, default=False)
    extend_count = Column(Integer, default=0)             # berapa kali diperpanjang
    # Siaran YouTube otomatis: broadcast + stream key dibuat via API saat start,
    # lalu ditransisikan ke LIVE otomatis saat ffmpeg mulai mendorong data.
    yt_auto = Column(Boolean, default=False)              # kelola siaran via YouTube API
    yt_privacy = Column(String(16), default="public")     # public|unlisted|private
    # Channel YouTube (baris youtube_settings) yang menyuplai stream ini.
    # NULL -> akun terhubung pertama (kompatibel dgn data lama single-account).
    youtube_account_id = Column(Integer, ForeignKey("youtube_settings.id"), nullable=True)
    # Pemetaan ke siaran YouTube (via API saat yt_auto, atau ditemukan otomatis
    # lewat stream key) untuk membaca jumlah penonton live.
    yt_video_id = Column(String(32), nullable=True)
    yt_broadcast_id = Column(String(64), nullable=True)
    # liveStream (saluran ingestion / "stream key") yang dipakai ulang tiap sesi
    # — diambil dari siaran 'setelan' yang dipilih user (yt_template_id), sama
    # seperti "Jadwalkan dengan setelan sebelumnya" di Studio.
    yt_stream_id = Column(String(64), nullable=True)
    # id liveBroadcast yang dijadikan 'setelan' — setelan (key, deskripsi,
    # thumbnail, monitor) disalin dari siaran ini tiap broadcast baru dibuat.
    yt_template_id = Column(String(64), nullable=True)
    last_viewers = Column(Integer, nullable=True)         # cache penonton live terakhir

    # Status runtime
    status = Column(String(16), default="idle")           # idle|scheduled|running|stopped|completed|error
    pid = Column(Integer, nullable=True)
    started_at = Column(DateTime, nullable=True)
    stopped_at = Column(DateTime, nullable=True)
    restart_count = Column(Integer, default=0)
    error = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)

    video = relationship("Video", back_populates="streams")
    playlist = relationship("Playlist", back_populates="streams")


class Playlist(Base):
    """Kumpulan media (beberapa video + beberapa MP3) yang bisa dipilih sebagai
    sumber siaran. Saat distreamingkan: video item menjadi visual (di-loop),
    MP3 item menjadi musik latar (di-loop) — di-encode ulang menjadi 1 keluaran."""

    __tablename__ = "playlists"

    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    items = relationship(
        "PlaylistItem",
        back_populates="playlist",
        cascade="all, delete-orphan",
        order_by="PlaylistItem.position",
    )
    streams = relationship("Stream", back_populates="playlist")


class PlaylistItem(Base):
    __tablename__ = "playlist_items"

    id = Column(Integer, primary_key=True)
    playlist_id = Column(Integer, ForeignKey("playlists.id"), nullable=False, index=True)
    video_id = Column(Integer, ForeignKey("videos.id"), nullable=False)
    position = Column(Integer, default=0)                 # urutan dalam playlist
    created_at = Column(DateTime, default=datetime.utcnow)

    playlist = relationship("Playlist", back_populates="items")
    video = relationship("Video")


class YtUpload(Base):
    """Upload video biasa (non-live) ke YouTube via resumable videos.insert.

    `resume_uri` disimpan agar upload file besar bisa DILANJUTKAN dari byte
    terakhir setelah app restart — session resumable Google valid berhari-hari.
    """

    __tablename__ = "yt_uploads"

    id = Column(Integer, primary_key=True)
    video_id = Column(Integer, ForeignKey("videos.id"), nullable=False)
    youtube_account_id = Column(Integer, ForeignKey("youtube_settings.id"), nullable=False)
    title = Column(String(255), default="")
    description = Column(Text, default="")
    tags = Column(Text, default="")                 # comma-separated
    privacy = Column(String(16), default="unlisted")
    yt_video_id = Column(String(32), default="")
    resume_uri = Column(Text, default="")
    status = Column(String(16), default="queued")   # queued|uploading|done|error|cancelled
    progress = Column(Integer, default=0)
    uploaded_bytes = Column(Integer, default=0)
    total_bytes = Column(Integer, default=0)
    error = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class QuotaUsage(Base):
    """Akumulasi pemakaian kuota YouTube Data API per hari.

    `day` memakai tanggal zona Pacific Time — sama dengan momen reset kuota
    harian Google. Kuota bersifat per-project OAuth; seluruh channel yang
    memakai client_id yang sama berbagi penghitung ini."""

    __tablename__ = "quota_usage"

    day = Column(String(10), primary_key=True)      # "YYYY-MM-DD" zona PT
    units = Column(Integer, default=0)              # total unit kuota terpakai
    calls = Column(Integer, default=0)              # jumlah request (statistik)
    updated_at = Column(DateTime, default=datetime.utcnow)


class YouTubeSettings(Base):
    """Konfigurasi & token OAuth YouTube (single-user -> satu baris, id=1).

    client_id/client_secret berasal dari Google Cloud Console (OAuth Web).
    access/refresh token diperoleh setelah login OAuth. Disimpan agar dapat
    membaca jumlah penonton live & mengelola siaran lewat YouTube Data API."""

    __tablename__ = "youtube_settings"

    id = Column(Integer, primary_key=True)
    client_id = Column(Text, default="")
    client_secret = Column(Text, default="")
    access_token = Column(Text, default="")
    refresh_token = Column(Text, default="")
    token_expiry = Column(DateTime, nullable=True)        # UTC naive
    scopes = Column(Text, default="")
    channel_id = Column(String(64), default="")
    channel_title = Column(String(255), default="")
    channel_thumbnail = Column(Text, default="")
    connected = Column(Boolean, default=False)
    connected_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)

    # Domain publik tempat aplikasi diakses (mis. https://stream.contoh.com).
    # Dipakai untuk menurunkan Redirect URI OAuth serta URL halaman legal
    # (Privacy Policy & Terms of Service) yang wajib diisi di Google Cloud Console.
    public_url = Column(Text, default="")
    # Identitas untuk halaman legal yang di-generate otomatis.
    app_name = Column(String(120), default="Streambos")
    contact_email = Column(String(255), default="")
    # Default form upload video per channel: JSON {description, tags, privacy}.
    upload_defaults = Column(Text, default="")
