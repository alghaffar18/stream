"""Skema Pydantic untuk validasi request/response."""
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


# --- Auth ---------------------------------------------------------------------
class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=4, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    created_at: datetime


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class AuthStatus(BaseModel):
    registered: bool


# --- Video --------------------------------------------------------------------
class VideoRename(BaseModel):
    display_name: str = Field(min_length=1, max_length=255)


class GDriveRequest(BaseModel):
    url: str = Field(min_length=5)
    display_name: Optional[str] = None


# --- Playlist -----------------------------------------------------------------
class PlaylistCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class PlaylistRename(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class PlaylistItemAdd(BaseModel):
    video_id: int


class PlaylistReorder(BaseModel):
    item_ids: List[int] = Field(min_length=1)  # urutan baru berdasarkan id item


# --- Stream -------------------------------------------------------------------
# Penjadwalan seperti YouTube: waktu MULAI (none/scheduled/daily) + DURASI opsional.
# Sumber: 'video' (satu video) atau 'playlist' (beberapa video + MP3).
# yt_auto: siaran YouTube dibuat otomatis via API (stream key tak perlu diisi).
class StreamCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    source_type: str = Field(default="video", pattern="^(video|playlist)$")
    video_id: Optional[int] = None
    playlist_id: Optional[int] = None
    stream_key: str = Field(default="", max_length=255)   # wajib >=4 bila bukan yt_auto
    rtmp_url: Optional[str] = None
    loop: bool = True
    schedule_type: str = Field(default="none", pattern="^(none|scheduled|daily)$")
    start_at: Optional[datetime] = None
    daily_time: Optional[str] = Field(default=None, pattern="^([01][0-9]|2[0-3]):[0-5][0-9]$")  # "HH:MM" UTC
    duration_minutes: Optional[int] = Field(default=None, ge=1)  # opsional, 24/7 bila kosong
    auto_extend: bool = False  # perpanjang +1 jam bila masih ada penonton live
    yt_auto: bool = False
    yt_privacy: str = Field(default="public", pattern="^(public|unlisted|private)$")
    yt_template_id: Optional[str] = Field(default=None, max_length=64)  # siaran 'setelan' yg disalin
    youtube_account_id: Optional[int] = None  # channel YouTube penyuplai (youtube_settings.id)


class StreamUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=255)
    source_type: Optional[str] = Field(default=None, pattern="^(video|playlist)$")
    video_id: Optional[int] = None
    playlist_id: Optional[int] = None
    stream_key: Optional[str] = Field(default=None, max_length=255)
    rtmp_url: Optional[str] = None
    loop: Optional[bool] = None
    schedule_type: Optional[str] = Field(default=None, pattern="^(none|scheduled|daily)$")
    start_at: Optional[datetime] = None
    daily_time: Optional[str] = Field(default=None, pattern="^([01][0-9]|2[0-3]):[0-5][0-9]$")
    duration_minutes: Optional[int] = Field(default=None, ge=1)
    auto_extend: Optional[bool] = None
    yt_auto: Optional[bool] = None
    yt_privacy: Optional[str] = Field(default=None, pattern="^(public|unlisted|private)$")
    yt_template_id: Optional[str] = Field(default=None, max_length=64)
    youtube_account_id: Optional[int] = None


# --- Render -------------------------------------------------------------------
class RenderCreate(BaseModel):
    video_id: int
    audio_id: int
    # Durasi output = durasi_musik x multiplier (bebas, dibatasi kewajaran).
    multiplier: int = Field(default=1, ge=1, le=10000)
    name: str = Field(default="", max_length=255)  # kosong -> auto "<musik> xN.mp4"


# --- YouTube ------------------------------------------------------------------
class YouTubeConfig(BaseModel):
    client_id: str = Field(min_length=5, max_length=512)
    client_secret: str = Field(min_length=5, max_length=512)


class YouTubeDomain(BaseModel):
    """Domain publik + identitas untuk halaman legal & Redirect URI OAuth."""
    public_url: str = Field(default="", max_length=255)
    app_name: str = Field(default="Streambos", min_length=1, max_length=120)
    contact_email: str = Field(default="", max_length=255)


class YouTubeBroadcastCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    privacy: str = Field(default="unlisted", pattern="^(public|unlisted|private)$")
    description: str = Field(default="", max_length=5000)


class YouTubeUploadCreate(BaseModel):
    video_id: int
    account_id: Optional[int] = None               # channel tujuan; default akun pertama
    title: str = Field(min_length=1, max_length=100)   # batas judul YouTube = 100
    description: str = Field(default="", max_length=5000)
    privacy: str = Field(default="unlisted", pattern="^(public|unlisted|private)$")
    tags: str = Field(default="", max_length=500)      # comma-separated


class YouTubeUploadDefaults(BaseModel):
    """Default form upload yang disimpan per channel."""
    description: str = Field(default="", max_length=5000)
    privacy: str = Field(default="unlisted", pattern="^(public|unlisted|private)$")
    tags: str = Field(default="", max_length=500)
