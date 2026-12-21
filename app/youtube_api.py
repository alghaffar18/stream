"""Integrasi YouTube Data API v3 + OAuth 2.0 (single-user).

Alur login:
1. User isi client_id/secret (DB atau env), lalu /api/youtube/auth-url membuat
   URL consent Google (state acak anti-CSRF, disimpan di memori — aplikasi
   single-proses).
2. Google redirect ke /api/youtube/oauth/callback?code&state -> tukar 'code'
   menjadi access+refresh token, simpan di YouTubeSettings (id=1).
3. ensure_access_token() me-refresh otomatis bila kedaluwarsa.

Siaran otomatis (yt_auto pada Stream):
- Saat stream mulai: prepare_broadcast() membuat liveStream (ingestion RTMP
  -> dapat stream key) + liveBroadcast, lalu bind. Alamat RTMP & key ditulis ke
  field stream sehingga ffmpeg mendorong ke broadcast tersebut.
- monitorStream.enableAutoStart/enableAutoStop -> YouTube menandai LIVE saat
  data mulai masuk & COMPLETE saat ffmpeg berhenti. Poller scheduler juga
  mentransisikan manual sebagai cadangan.
- Broadcast dibuat BARU tiap sesi agar setiap sesi punya video/URL sendiri.
"""
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests
from fastapi import Request
from sqlalchemy import text

from . import config, models
from .database import SessionLocal

API_BASE = "https://www.googleapis.com/youtube/v3"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"

# state OAuth -> expiry epoch (CSRF protection; in-memory karena single-proses)
_oauth_states: dict[str, float] = {}

# Lock per-stream untuk prepare_broadcast — dipanggil dari beberapa thread
# (request async, cron harian, poller self-heal) dan tanpa lock dua thread
# bisa membuat broadcast "Mendatang" ganda untuk stream yang sama.
_prepare_locks: dict[int, threading.Lock] = {}


def _prepare_lock(stream_id: int) -> threading.Lock:
    return _prepare_locks.setdefault(stream_id, threading.Lock())


# ------------------------------------------------------------------ kuota API
# Kuota harian Google reset 00:00 Pacific. Fallback ke offset tetap UTC-8 bila
# tzdata tak tersedia (mis. container slim) — hanya bergeser ±1 jam saat DST.
try:
    _PT = ZoneInfo("America/Los_Angeles")
except Exception:
    _PT = timezone(timedelta(hours=-8))
_quota_lock = threading.Lock()


def _pt_day(delta_days: int = 0) -> str:
    return (datetime.now(_PT) + timedelta(days=delta_days)).date().isoformat()


def _quota_cost(method: str, path: str) -> int:
    """Biaya kuota resmi per endpoint (tabel 'Quota Calculator' YouTube Data
    API v3): insert broadcast/stream = 400; bind/update/transition/delete = 50;
    thumbnails.set = 100; videos/channels write = 50; semua GET = 1."""
    segs = path.strip("/").split("/")
    resource = segs[0]
    if resource in ("liveBroadcasts", "liveStreams"):
        if method == "GET":
            return 1
        if method == "POST" and len(segs) == 1:
            return 400  # insert
        return 50       # bind / transition / update / delete
    if resource == "thumbnails":
        return 100      # thumbnails.set
    if resource in ("videos", "channels"):
        return 1 if method == "GET" else 50
    return 1


def _day_key(client: str = "") -> str:
    """Kunci baris kuota: tanggal PT saja, atau `tanggal@client_id` untuk
    memisah pemakaian per project OAuth (kuota Google bersifat per-project)."""
    d = _pt_day()
    return d if not client else f"{d}@{client}"


def record_quota(units: int = 1, calls: int = 1, client: str = "") -> None:
    """Catat pemakaian kuota hari ini (Pacific Time). `client` = client_id
    OAuth akun yang dipakai — project berbeda dihitung terpisah. Best-effort:
    pencatatan tidak pernah boleh mengganggu call API yang sedang berjalan."""
    try:
        with _quota_lock, SessionLocal() as db:
            db.execute(text(
                "INSERT INTO quota_usage (day, units, calls, updated_at) "
                "VALUES (:d, :u, :c, :t) ON CONFLICT(day) DO UPDATE SET "
                "units = units + :u, calls = calls + :c, updated_at = :t"
            ), {"d": _day_key(client), "u": units, "c": calls, "t": datetime.utcnow()})
            db.execute(text("DELETE FROM quota_usage WHERE day < :c"),
                       {"c": _pt_day(-14)})
            db.commit()
    except Exception:
        pass


def quota_today(client: str | None = None) -> int:
    """Unit kuota terpakai hari ini (Pacific Time).
    client=None -> total semua project; client='cid' -> project itu saja."""
    try:
        with SessionLocal() as db:
            if client is None:
                rows = db.execute(
                    text("SELECT units FROM quota_usage WHERE day LIKE :p"),
                    {"p": _pt_day() + "%"},
                ).fetchall()
                return sum(int(r[0]) for r in rows)
            row = db.get(models.QuotaUsage, _day_key(client))
            return int(row.units) if row else 0
    except Exception:
        return 0


# Circuit breaker kuota PER PROJECT (client_id): begitu Google membalas
# quotaExceeded untuk satu client, call lewat client itu gagal-cepat (tanpa
# request HTTP) sampai reset harian jam 00:00 Pacific. Project lain tetap jalan
# — penting agar upload (project B) tak ikut mematikan streaming (project A).
_quota_blocked_until: dict[str, datetime] = {}


def quota_blocked(client: str = "") -> bool:
    """True bila kuota harian project `client` sedang habis."""
    until = _quota_blocked_until.get(client)
    return bool(until and datetime.now(_PT) < until)


def quota_blocked_for(yt: models.YouTubeSettings) -> bool:
    """Versi akun-aware untuk pill UI — cek breaker project milik akun ini."""
    return quota_blocked(_creds(yt)[0])


def _mark_quota_blocked(client: str = "") -> None:
    nxt = (datetime.now(_PT) + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0)
    _quota_blocked_until[client] = nxt


def _is_quota_exceeded(r: requests.Response) -> bool:
    if r.status_code != 403:
        return False
    t = r.text or ""
    return "quotaExceeded" in t or "dailyLimitExceeded" in t


# ------------------------------------------------------------------ settings
def get_settings(db) -> models.YouTubeSettings:
    """Baris konfigurasi aplikasi (id=1) — client_id/secret, domain publik &
    identitas legal. Juga berperan sebagai akun channel pertama."""
    yt = db.get(models.YouTubeSettings, 1)
    if not yt:
        yt = models.YouTubeSettings(id=1)
        db.add(yt)
        db.commit()
        db.refresh(yt)
    return yt


def connected_accounts(db) -> list[models.YouTubeSettings]:
    """Semua channel yang terhubung (tiap baris youtube_settings = 1 channel)."""
    if not config.YOUTUBE_API_ENABLED:
        return []   # instance "biasa" — seluruh alur API jadi no-op
    return (db.query(models.YouTubeSettings)
              .filter_by(connected=True)
              .order_by(models.YouTubeSettings.id).all())


def get_account(db, account_id) -> models.YouTubeSettings | None:
    try:
        return db.get(models.YouTubeSettings, int(account_id))
    except (TypeError, ValueError):
        return None


def stream_account(db, s: models.Stream) -> models.YouTubeSettings | None:
    """Akun channel penyuplai stream. Stream lama (NULL) -> akun terhubung
    pertama, lalu dikunci agar tak berpindah saat akun lain ditambah."""
    if not config.YOUTUBE_API_ENABLED:
        return None
    if getattr(s, "youtube_account_id", None):
        return get_account(db, s.youtube_account_id)
    first = next(iter(connected_accounts(db)), None)
    if first is not None:
        s.youtube_account_id = first.id
        db.commit()
    return first


def _creds(yt: models.YouTubeSettings) -> tuple[str, str]:
    """client_id/secret: nilai DB menang, fallback ke env."""
    return (
        (yt.client_id or config.YOUTUBE_CLIENT_ID or "").strip(),
        (yt.client_secret or config.YOUTUBE_CLIENT_SECRET or "").strip(),
    )


def configured(yt: models.YouTubeSettings) -> bool:
    cid, csec = _creds(yt)
    return bool(cid and csec)


def redirect_uri(request: Request | None, yt: models.YouTubeSettings) -> str:
    """URL callback yang harus didaftarkan di Google Cloud Console."""
    if config.YOUTUBE_REDIRECT_URI:
        return config.YOUTUBE_REDIRECT_URI
    base = (yt.public_url or config.PUBLIC_URL or "").strip().rstrip("/")
    if not base and request is not None:
        base = str(request.base_url).rstrip("/")
    return base + config.YOUTUBE_REDIRECT_PATH


# ------------------------------------------------------------------ OAuth
def new_state() -> str:
    now = time.time()
    for k, exp in list(_oauth_states.items()):
        if exp < now:
            _oauth_states.pop(k, None)
    st = secrets.token_urlsafe(24)
    _oauth_states[st] = now + 600  # berlaku 10 menit
    return st


def check_state(st: str) -> bool:
    exp = _oauth_states.pop(st, 0)
    return bool(exp and exp >= time.time())


def auth_url(yt: models.YouTubeSettings, redir: str, state: str) -> str:
    cid, _ = _creds(yt)
    return config.GOOGLE_AUTH_URL + "?" + urlencode({
        "client_id": cid,
        "redirect_uri": redir,
        "response_type": "code",
        "scope": " ".join(config.YOUTUBE_SCOPES),
        "access_type": "offline",   # minta refresh_token
        # select_account: paksa pemilih akun Google agar bisa menambah channel
        # lain; consent: pastikan refresh_token selalu diterbitkan.
        "prompt": "select_account consent",
        "include_granted_scopes": "true",
        "state": state,
    })


def _token_request(data: dict) -> dict:
    r = requests.post(config.GOOGLE_TOKEN_URL, data=data, timeout=30)
    js = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code >= 400 or "access_token" not in js:
        msg = (js.get("error_description") or js.get("error")
               or f"HTTP {r.status_code}")
        raise RuntimeError(f"Token request gagal: {msg}")
    return js


def fetch_channel(token: str, client: str = "") -> dict:
    """Info channel akun yang login (id, judul, thumbnail)."""
    r = requests.get(
        f"{API_BASE}/channels",
        params={"part": "snippet", "mine": "true"},
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    record_quota(1, client=client)  # channels.list = 1 unit
    items = (r.json() or {}).get("items") or []
    if not items:
        return {}
    it = items[0]
    snip = it.get("snippet") or {}
    return {
        "channel_id": it.get("id", ""),
        "channel_title": snip.get("title", ""),
        "channel_thumbnail": (snip.get("thumbnails") or {}).get("default", {}).get("url", ""),
    }


def exchange_code(db, code: str, redir: str) -> None:
    """Tukar authorization code -> token, lalu UPSERT akun berdasarkan
    channel_id — channel yang sama mengupdate barisnya, channel baru membuat
    baris akun baru (multi-channel)."""
    cfg = get_settings(db)
    cid, csec = _creds(cfg)
    js = _token_request({
        "code": code,
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": redir,
        "grant_type": "authorization_code",
    })
    access = js["access_token"]
    ch = fetch_channel(access, client=cid)
    chan_id = ch.get("channel_id", "")

    acct = None
    if chan_id:
        acct = (db.query(models.YouTubeSettings)
                  .filter_by(channel_id=chan_id).first())
    if acct is None:
        if not cfg.connected and not cfg.channel_id:
            acct = cfg           # koneksi pertama tetap di baris konfigurasi
        else:
            acct = models.YouTubeSettings()
            db.add(acct)
    acct.client_id = cfg.client_id
    acct.client_secret = cfg.client_secret
    acct.access_token = access
    if js.get("refresh_token"):
        acct.refresh_token = js["refresh_token"]
    acct.token_expiry = datetime.utcnow() + timedelta(seconds=int(js.get("expires_in", 3600)) - 60)
    acct.scopes = js.get("scope", "")
    acct.updated_at = datetime.utcnow()
    for k, v in ch.items():
        setattr(acct, k, v)
    acct.connected = True
    acct.connected_at = datetime.utcnow()
    db.commit()


def disconnect(db, acct: models.YouTubeSettings) -> None:
    """Cabut token akun di Google (best-effort) lalu bersihkan koneksi lokal.
    Baris & channel_id DISIMPAN — bila channel yang sama dikoneksikan lagi,
    exchange_code menghidupkan baris ini kembali sehingga stream yang
    merujuknya (youtube_account_id) tidak menjadi yatim."""
    if acct.access_token:
        try:
            requests.post(REVOKE_URL, params={"token": acct.access_token}, timeout=10)
        except Exception:
            pass
    acct.access_token = ""
    acct.refresh_token = ""
    acct.token_expiry = None
    acct.scopes = ""
    acct.channel_title = ""
    acct.channel_thumbnail = ""
    acct.connected = False
    acct.connected_at = None
    acct.updated_at = datetime.utcnow()
    db.commit()


def ensure_access_token(db, acct: models.YouTubeSettings) -> str | None:
    """Access token valid akun; refresh otomatis bila kedaluwarsa. None bila
    belum terhubung / refresh gagal."""
    if not acct or not acct.connected:
        return None
    now = datetime.utcnow()
    if acct.access_token and acct.token_expiry and acct.token_expiry > now + timedelta(seconds=60):
        return acct.access_token
    if not acct.refresh_token:
        return None
    cid, csec = _creds(acct)
    try:
        js = _token_request({
            "client_id": cid,
            "client_secret": csec,
            "refresh_token": acct.refresh_token,
            "grant_type": "refresh_token",
        })
    except Exception:
        return None
    acct.access_token = js["access_token"]
    acct.token_expiry = now + timedelta(seconds=int(js.get("expires_in", 3600)) - 60)
    acct.updated_at = datetime.utcnow()
    db.commit()
    return acct.access_token


# ------------------------------------------------------------------ API calls
def _err_message(r: requests.Response) -> str:
    try:
        err = (r.json() or {}).get("error") or {}
        first = (err.get("errors") or [{}])[0]
        return first.get("message") or err.get("message") or f"HTTP {r.status_code}"
    except Exception:
        return f"HTTP {r.status_code}"


def api_call(db, acct, method: str, path: str, params: dict | None = None,
             body: dict | None = None) -> dict:
    """Panggil YouTube Data API atas nama akun `acct`; auto-refresh token &
    retry sekali bila 401."""
    client = _creds(acct)[0]
    if quota_blocked(client):
        raise RuntimeError(
            "Kuota YouTube API project ini habis — pulih jam 00:00 Pacific Time.")
    token = ensure_access_token(db, acct)
    if not token:
        raise RuntimeError("YouTube belum terhubung. Hubungkan akun dulu.")
    cost = _quota_cost(method, path)
    for attempt in range(2):
        r = requests.request(
            method, API_BASE + path,
            params=params, json=body,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        if _is_quota_exceeded(r):
            _mark_quota_blocked(client)
            raise RuntimeError(
                "Kuota YouTube API project ini habis — reset jam 00:00 Pacific Time.")
        record_quota(cost, client=client)  # tiap request yang sampai ke Google terhitung kuota
        if r.status_code == 401 and attempt == 0:
            acct.token_expiry = None  # paksa refresh
            db.commit()
            token = ensure_access_token(db, acct)
            if not token:
                break
            continue
        break
    if r.status_code == 401:
        raise RuntimeError("Token YouTube ditolak. Hubungkan ulang akun.")
    if r.status_code >= 400:
        raise RuntimeError(_err_message(r))
    if r.status_code == 204 or not r.content:
        return {}
    return r.json() or {}


# ------------------------------------------------------------------ broadcasts
def create_ingest(db, acct, title: str) -> tuple[str, str, str]:
    """Buat liveStream baru (ingestion RTMP). Return (stream_id, rtmp, key)."""
    js = api_call(db, acct, "POST", "/liveStreams", params={"part": "snippet,cdn,contentDetails"}, body={
        "snippet": {"title": title[:128]},
        "cdn": {"ingestionType": "rtmp", "frameRate": "variable", "resolution": "variable"},
        "contentDetails": {"isReusable": True},
    })
    cdn = (js.get("cdn") or {}).get("ingestionInfo") or {}
    return js["id"], cdn.get("ingestionAddress", "rtmp://a.rtmp.youtube.com/live2"), cdn.get("streamName", "")


def list_ingests(db, acct) -> list[dict]:
    """Daftar liveStream (stream key) milik channel — untuk dipilih & dipakai
    ulang sebagai "setelan sebelumnya" di UI."""
    js = api_call(db, acct, "GET", "/liveStreams",
                  params={"part": "snippet,cdn,status", "mine": "true", "maxResults": 50})
    out = []
    for it in js.get("items") or []:
        info = ((it.get("cdn") or {}).get("ingestionInfo") or {})
        key = info.get("streamName", "")
        out.append({
            "id": it.get("id", ""),
            "title": (it.get("snippet") or {}).get("title", ""),
            "key_masked": "…" + key[-4:] if len(key) > 4 else key,
            "status": (it.get("status") or {}).get("streamStatus", ""),
        })
    return out


def ingest_info(db, acct, stream_id: str) -> tuple[str, str] | None:
    """(rtmp_url, stream_key) dari liveStream yang ada; None bila tak ditemukan."""
    js = api_call(db, acct, "GET", "/liveStreams", params={"part": "cdn", "id": stream_id})
    items = js.get("items") or []
    if not items:
        return None
    info = ((items[0].get("cdn") or {}).get("ingestionInfo") or {})
    if not info.get("streamName"):
        return None
    return info.get("ingestionAddress", "rtmp://a.rtmp.youtube.com/live2"), info["streamName"]


# ------------------------------------------------------------ "setelan sebelumnya"
def _broadcast_items(db, acct) -> list[dict]:
    """Raw item liveBroadcasts (semua status) milik channel, terbaru dulu."""
    js = api_call(db, acct, "GET", "/liveBroadcasts",
                  params={"part": "snippet,status,contentDetails,monetizationDetails",
                          "broadcastStatus": "all", "maxResults": 50})
    items = js.get("items") or []
    items.sort(key=lambda it: (it.get("snippet") or {}).get("actualStartTime")
               or (it.get("snippet") or {}).get("scheduledStartTime") or "",
               reverse=True)
    return items


def list_broadcasts(db, acct) -> list[dict]:
    """Daftar siaran sebelumnya di channel — kandidat 'setelan sebelumnya'
    yang disalin saat membuat broadcast baru (seperti dialog di Studio)."""
    try:
        stream_names = {i["id"]: i["title"] for i in list_ingests(db, acct)}
    except Exception:
        stream_names = {}
    out = []
    for it in _broadcast_items(db, acct):
        snip = it.get("snippet") or {}
        st = it.get("status") or {}
        cd = it.get("contentDetails") or {}
        thumbs = snip.get("thumbnails") or {}
        out.append({
            "id": it.get("id", ""),
            "title": snip.get("title", ""),
            "time": snip.get("actualStartTime") or snip.get("scheduledStartTime") or "",
            "thumbnail": (thumbs.get("medium") or thumbs.get("default") or {}).get("url", ""),
            "privacy": st.get("privacyStatus", ""),
            "lifecycle": st.get("lifeCycleStatus", ""),
            "stream_id": cd.get("boundStreamId", ""),
            "stream_name": stream_names.get(cd.get("boundStreamId", ""), ""),
        })
    return out


def broadcast_details(db, acct, broadcast_id: str) -> dict | None:
    """Item liveBroadcast penuh (snippet+status+contentDetails+monetizationDetails);
    None bila hilang."""
    js = api_call(db, acct, "GET", "/liveBroadcasts",
                  params={"part": "snippet,status,contentDetails,monetizationDetails",
                          "id": broadcast_id})
    items = js.get("items") or []
    return items[0] if items else None


def _resolve_template(db, acct, s: models.Stream) -> dict:
    """Siaran 'setelan' yang disalin: pilihan user (yt_template_id), atau siaran
    terakhir yang BENAR-BENAR pernah tayang sebagai fallback.

    Broadcast "Mendatang" buatan Streambos (lifecycle created/ready) dilewati —
    itu hanya salinan, bukan setelan asli; memakainya sebagai template akan
    membuat setelan melenceng tiap hari. Setelan yang ter-resolve disimpan di
    yt_template_id agar konsisten selamanya (tidak ikut pindah ke siaran lain).
    Raise bila channel belum punya siaran sama sekali."""
    if s.yt_template_id:
        tmpl = broadcast_details(db, acct, s.yt_template_id)
        if tmpl:
            return tmpl
    items = _broadcast_items(db, acct)
    for it in items:
        # Setelan = siaran TERAKHIR yang benar-benar tayang (broadcast
        # "Mendatang" buatan Streambos dilewati — itu cuma salinan).
        if (it.get("snippet") or {}).get("actualStartTime"):
            s.yt_template_id = it.get("id")
            db.commit()
            return it
    if items:
        s.yt_template_id = items[0].get("id")
        db.commit()
        return items[0]
    raise RuntimeError(
        "Belum ada siaran sebelumnya di channel — buat dulu 1 siaran di "
        "YouTube Studio sebagai setelan, lalu coba lagi.")


def copy_thumbnail(db, acct, thumbnails: dict, dst_video_id: str) -> None:
    """Salin thumbnail siaran 'setelan' ke broadcast baru (best-effort)."""
    url = ""
    for res in ("maxres", "standard", "high", "medium", "default"):
        u = (thumbnails.get(res) or {}).get("url")
        if u:
            url = u
            break
    if not url:
        return
    img = requests.get(url, timeout=20)
    if img.status_code != 200 or not img.content:
        return
    token = ensure_access_token(db, acct)
    if not token:
        return
    requests.post(
        "https://www.googleapis.com/upload/youtube/v3/thumbnails/set",
        params={"videoId": dst_video_id, "uploadType": "media"},
        data=img.content,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": img.headers.get("content-type", "image/jpeg")},
        timeout=30,
    )
    record_quota(50, client=_creds(acct)[0])  # thumbnails.set = 50 unit


def create_broadcast(db, acct, title: str, privacy: str, start: datetime,
                     description: str = "", content_details: dict | None = None,
                     made_for_kids: bool = False) -> str:
    """Buat liveBroadcast baru. `content_details` = contentDetails siaran
    'setelan' yang disalin — autoStart/autoStop, monitor stream, DVR, embed,
    record, latency, captions & proyeksi. Return broadcast id."""
    cd_src = content_details or {}
    mon = cd_src.get("monitorStream") or {}
    cd = {
        "monitorStream": {
            "enableMonitorStream": mon.get("enableMonitorStream", True),
            "broadcastStreamDelayMs": mon.get("broadcastStreamDelayMs", 0),
        },
        # Mulai & berhenti otomatis = field top-level contentDetails.
        "enableAutoStart": cd_src.get("enableAutoStart", True),
        "enableAutoStop": False,
        "recordFromStart": cd_src.get("recordFromStart", True),
        "enableDvr": cd_src.get("enableDvr", True),
        "enableEmbed": cd_src.get("enableEmbed", True),
    }
    # Setelan opsional lain — salin hanya bila ada di template.
    for k in ("enableLowLatency", "latencyPreference", "projection",
              "closedCaptionsType", "enableClosedCaptions",
              "enableContentEncryption"):
        if cd_src.get(k) is not None:
            cd[k] = cd_src[k]
    js = api_call(db, acct, "POST", "/liveBroadcasts", params={"part": "snippet,status,contentDetails"}, body={
        "snippet": {
            "title": title[:100],
            "description": description,
            "scheduledStartTime": start.replace(microsecond=0).isoformat() + "Z",
        },
        "status": {
            "privacyStatus": privacy if privacy in ("public", "unlisted", "private") else "unlisted",
            "selfDeclaredMadeForKids": bool(made_for_kids),
        },
        "contentDetails": cd,
    })
    return js["id"]


def copy_video_settings(db, acct, src_video_id: str, dst_video_id: str, title: str) -> None:
    """Salin setelan level VIDEO (kategori, tags, bahasa, deskripsi) dari siaran
    'setelan' ke broadcast baru — bagian yang tidak bisa diisi lewat
    liveBroadcasts.insert (kategori Musik, dll.). Best-effort di pemanggil."""
    js = api_call(db, acct, "GET", "/videos", params={"part": "snippet", "id": src_video_id})
    items = js.get("items") or []
    if not items:
        return
    src = items[0].get("snippet") or {}
    snip = {"title": title[:100]}
    for k in ("description", "categoryId", "tags", "defaultLanguage",
              "defaultAudioLanguage"):
        if src.get(k) is not None:
            snip[k] = src[k]
    if len(snip) == 1:
        # Tidak ada setelan selain judul untuk disalin -> videos.update tidak
        # akan mengubah apa pun; hemat 50 unit kuota per broadcast.
        return
    api_call(db, acct, "PUT", "/videos", params={"part": "snippet"},
             body={"id": dst_video_id, "snippet": snip})


def copy_monetization(db, acct, md_src: dict, dst_broadcast_id: str) -> None:
    """Salin setelan monetisasi (jadwal iklan mid-roll / cuepointSchedule) dari
    siaran 'setelan' ke broadcast baru — setara 'setelan sebelumnya' di Studio.
    Best-effort di pemanggil: channel belum monetisasi / tanpa izin diabaikan."""
    # API mewajibkan adsMonetizationStatus (on/off) saat update monetizationDetails.
    ads = (md_src or {}).get("adsMonetizationStatus")
    if ads not in ("on", "off"):
        return
    cs = (md_src or {}).get("cuepointSchedule") or {}
    cue = {}
    for k in ("enabled", "insertionStrategy", "ytOptimizedCuepointConfig"):
        if cs.get(k) is not None:
            cue[k] = cs[k]
    md = {"adsMonetizationStatus": ads}
    if cue:
        md["cuepointSchedule"] = cue
    api_call(db, acct, "PUT", "/liveBroadcasts",
             params={"part": "monetizationDetails"},
             body={"id": dst_broadcast_id, "monetizationDetails": md})


def bind_broadcast(db, acct, broadcast_id: str, stream_id: str) -> None:
    api_call(db, acct, "POST", "/liveBroadcasts/bind",
             params={"id": broadcast_id, "streamId": stream_id, "part": "id,status"})


def broadcast_state(db, acct, broadcast_id: str) -> tuple[str, str]:
    """(lifeCycleStatus, boundStreamId). ('','') bila broadcast tak ditemukan.
    lifeCycleStatus: created|ready|testing|live|complete|revoked."""
    js = api_call(db, acct, "GET", "/liveBroadcasts",
                  params={"part": "status,contentDetails", "id": broadcast_id})
    items = js.get("items") or []
    if not items:
        return "", ""
    it = items[0]
    return ((it.get("status") or {}).get("lifeCycleStatus", ""),
            (it.get("contentDetails") or {}).get("boundStreamId", ""))


def broadcast_lifecycle(db, acct, broadcast_id: str) -> str:
    return broadcast_state(db, acct, broadcast_id)[0]


def delete_broadcast(db, acct, broadcast_id: str) -> bool:
    """Hapus broadcast (hanya bisa untuk yang belum live). Best-effort."""
    try:
        api_call(db, acct, "DELETE", "/liveBroadcasts", params={"id": broadcast_id})
        return True
    except Exception:
        return False


def next_daily_run(daily_time: str, now: datetime | None = None) -> datetime:
    """Waktu (UTC naive) pemicu harian berikutnya untuk "HH:MM" UTC."""
    now = now or datetime.utcnow()
    try:
        hh, mm = (int(x) for x in (daily_time or "0:0").split(":"))
    except Exception:
        hh, mm = 0, 0
    nxt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    return nxt


def prepare_broadcast(db, s: models.Stream, start: datetime | None = None) -> None:
    """Pastikan ada broadcast YouTube siap-pakai untuk sesi stream `s`, dengan
    menyalin "setelan siaran sebelumnya" (yt_template_id, atau siaran terbaru di
    channel sebagai fallback) — sama seperti "Jadwalkan dengan setelan sebelumnya"
    di Studio: stream key terikat, deskripsi, thumbnail & setelan monitor ikut
    disalin.

    - Bila s.yt_broadcast_id masih 'created'/'ready' DAN terikat ke stream key
      yang sama dengan setelan -> dipakai ulang (siaran "Mendatang" di Studio).
    - Bila masih 'testing'/'live' -> di-complete dulu; yang tak terikat / beda
      setelan -> dihapus, lalu broadcast baru dibuat.
    - `start` = scheduledStartTime di Studio (jadwal run berikutnya; default now).

    Mengisi rtmp_url, stream_key, yt_stream_id, yt_broadcast_id & yt_video_id.
    Raise RuntimeError bila gagal."""
    with _prepare_lock(s.id):
        _prepare_locked(db, s, start)


def _prepare_locked(db, s: models.Stream, start: datetime | None = None) -> None:
    # Muat ulang state terbaru di dalam lock: pemanggil lain (endpoint create/edit,
    # self-heal poller, persiapan harian pasca-stop) bisa saja sudah membuat
    # broadcast "Mendatang" tepat sebelum giliran kita. Tanpa refresh, objek `s`
    # dari session pemanggil bisa basi (yt_broadcast_id masih None) sehingga kita
    # meng-insert broadcast kedua — siaran "Mendatang" ganda di Studio.
    try:
        db.refresh(s)
    except Exception:
        pass
    acct = stream_account(db, s)
    if not acct or not acct.connected:
        raise RuntimeError(
            "Channel YouTube untuk stream ini belum terhubung — hubungkan akun "
            "atau pilih channel lain di pengaturan stream.")
    if not configured(acct):
        raise RuntimeError("YouTube belum dikonfigurasi (client_id/secret kosong).")

    tmpl = _resolve_template(db, acct, s)
    snip = tmpl.get("snippet") or {}
    tstatus = tmpl.get("status") or {}
    tcd = tmpl.get("contentDetails") or {}
    ingest_id = tcd.get("boundStreamId", "")
    if not ingest_id:
        raise RuntimeError(
            "Setelan siaran terpilih tidak punya stream key — pilih siaran lain.")
    info = ingest_info(db, acct, ingest_id)
    if not info:
        raise RuntimeError(
            "Stream key pada setelan siaran sudah dihapus — pilih setelan lain.")
    rtmp, key = info

    if s.yt_broadcast_id:
        try:
            lc, bound = broadcast_state(db, acct, s.yt_broadcast_id)
        except Exception:
            lc, bound = "", ""
        if lc in ("created", "ready") and bound == ingest_id:
            s.yt_stream_id = ingest_id
            db.commit()
            try:
                set_autostop(db, acct, s.yt_broadcast_id, False)
            except Exception:
                pass
            return  # broadcast menunggu jadwal & pakai setelan yg sama — pakai lagi
        if lc in ("testing", "live"):
            transition(db, acct, s.yt_broadcast_id, "complete")
        elif lc in ("created", "ready"):
            delete_broadcast(db, acct, s.yt_broadcast_id)  # terlantar / setelan beda
        s.yt_broadcast_id = None

    # Siaran 'setelan' yang masih MENUNGGU (belum pernah tayang) -> dipakai
    # LANGSUNG sebagai broadcast sesi ini — bukan disalin, karena menyalin
    # menghasilkan entri duplikat di Studio ("beberapa setelan yang sama").
    # Kecuali bila sudah diadopsi stream Streambos LAIN — satu broadcast hanya
    # bisa menyuplai satu stream; yang kalah membuat salinan sendiri.
    claimed = tmpl.get("id") and db.query(models.Stream).filter(
        models.Stream.id != s.id,
        models.Stream.yt_broadcast_id == tmpl["id"]).first()
    if tstatus.get("lifeCycleStatus") in ("created", "ready") and tmpl.get("id") and not claimed:
        try:
            # Selaraskan jadwal & privasinya dengan pengaturan Streambos.
            api_call(db, acct, "PUT", "/liveBroadcasts", params={"part": "snippet,status"}, body={
                "id": tmpl["id"],
                "snippet": {
                    "title": snip.get("title") or s.title or f"Stream {s.id}",
                    "scheduledStartTime": (start or datetime.utcnow())
                    .replace(microsecond=0).isoformat() + "Z",
                },
                "status": {
                    "privacyStatus": s.yt_privacy or tstatus.get("privacyStatus") or "unlisted",
                    "selfDeclaredMadeForKids": bool(tstatus.get("selfDeclaredMadeForKids")),
                },
            })
        except Exception:
            pass
        s.rtmp_url = rtmp
        s.stream_key = key
        s.yt_stream_id = ingest_id
        s.yt_broadcast_id = tmpl["id"]
        s.yt_video_id = tmpl["id"]
        db.commit()
        try:
            set_autostop(db, acct, s.yt_broadcast_id, False)
        except Exception:
            pass
        return

    # Judul broadcast mengikuti judul siaran 'setelan' (persis perilaku
    # "Jadwalkan dengan setelan sebelumnya" di Studio); judul stream Streambos
    # tetap nama internal stream-nya.
    final_title = snip.get("title") or s.title or f"Stream {s.id}"
    bid = create_broadcast(
        db, acct, final_title,
        # Privasi mengikuti pengaturan di Streambos; saat setelan dipilih, UI
        # otomatis mengisi dropdown dengan privasi setelan tsb (bisa diubah).
        s.yt_privacy or tstatus.get("privacyStatus") or "public",
        start or datetime.utcnow(),
        description=snip.get("description", ""),
        content_details=tcd,
        made_for_kids=bool(tstatus.get("selfDeclaredMadeForKids")))
    # Catat broadcast SEGERA setelah insert berhasil — kalau bind/copy di bawah
    # gagal, siaran tetap tercatat (tidak yatim) dan bisa diperbaiki/dibersihkan
    # poller, bukan dibuat ulang jadi duplikat.
    s.rtmp_url = rtmp
    s.stream_key = key
    s.yt_stream_id = ingest_id
    s.yt_broadcast_id = bid
    s.yt_video_id = bid  # id broadcast == id video di YouTube
    db.commit()
    bind_broadcast(db, acct, bid, ingest_id)
    for fn in (lambda: copy_video_settings(db, acct, tmpl.get("id", ""), bid, final_title),
               lambda: copy_thumbnail(db, acct, snip.get("thumbnails") or {}, bid),
               lambda: copy_monetization(db, acct, tmpl.get("monetizationDetails") or {}, bid)):
        try:
            fn()
        except Exception:
            pass


def set_autostop(db, acct, broadcast_id: str, enabled: bool) -> bool:
    """Toggle contentDetails.enableAutoStop pada broadcast (hemat: GET+PUT = 2
    unit). GET contentDetails penuh dulu — update part menimpa field yang tak
    disertakan, jadi kirim balik objek yang sama dengan flag yang diubah."""
    js = api_call(db, acct, "GET", "/liveBroadcasts",
                  params={"part": "contentDetails", "id": broadcast_id})
    items = js.get("items") or []
    if not items:
        return False
    cd = items[0].get("contentDetails") or {}
    if bool(cd.get("enableAutoStop")) == enabled:
        return True
    cd["enableAutoStop"] = enabled
    api_call(db, acct, "PUT", "/liveBroadcasts", params={"part": "contentDetails"},
             body={"id": broadcast_id, "contentDetails": cd})
    return True


def transition(db, acct, broadcast_id: str, target: str) -> bool:
    """Pindahkan status broadcast (testing|live|complete). Best-effort: error
    transisi (mis. sudah live) -> False tanpa raise."""
    try:
        api_call(db, acct, "POST", "/liveBroadcasts/transition",
                 params={"broadcastStatus": target, "id": broadcast_id, "part": "id,status"})
        return True
    except Exception:
        return False


def stream_key_map(db, acct) -> dict[str, str]:
    """{streamName (key): liveStream_id} milik channel (maks 50 terbaru)."""
    js = api_call(db, acct, "GET", "/liveStreams",
                  params={"part": "cdn", "mine": "true", "maxResults": 50})
    out = {}
    for it in js.get("items") or []:
        name = ((it.get("cdn") or {}).get("ingestionInfo") or {}).get("streamName")
        if name:
            out[name] = it.get("id", "")
    return out


def active_broadcast_map(db, acct) -> dict[str, str]:
    """{boundStream_id: broadcast_id} untuk siaran berstatus active (live/testing)."""
    js = api_call(db, acct, "GET", "/liveBroadcasts",
                  params={"part": "status,contentDetails", "broadcastStatus": "active",
                          "maxResults": 50})
    out = {}
    for it in js.get("items") or []:
        sid = (it.get("contentDetails") or {}).get("boundStreamId")
        if sid:
            out[sid] = it.get("id", "")
    return out


def viewers_by_video(db, acct, video_ids: list[str]) -> dict[str, int]:
    """{video_id: concurrentViewers} — satu call untuk banyak video."""
    if not video_ids:
        return {}
    js = api_call(db, acct, "GET", "/videos",
                  params={"part": "liveStreamingDetails", "id": ",".join(video_ids[:50])})
    out = {}
    for it in js.get("items") or []:
        v = (it.get("liveStreamingDetails") or {}).get("concurrentViewers")
        if v is not None:
            try:
                out[it["id"]] = int(v)
            except (TypeError, ValueError):
                pass
    return out
