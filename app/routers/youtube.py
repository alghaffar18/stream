"""Router YouTube: login OAuth (client_id/secret dari UI/env), status koneksi,
putuskan akun, serta halaman legal otomatis (dipakai untuk verifikasi aplikasi
OAuth di Google Cloud Console).

Callback OAuth sengaja TANPA auth bearer — Google melakukan redirect browser ke
sini; perlindungan CSRF lewat parameter `state` acak sekali-pakai.
"""
import json
import os
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from .. import config, models, schemas, security, youtube_api, yt_upload
from ..database import get_db
from ..utils import iso_z

router = APIRouter(prefix="/api/youtube", tags=["youtube"])
legal_router = APIRouter(tags=["legal"])  # /privacy & /tos (publik)


def _require_enabled() -> None:
    """Instance "biasa" (Panel menyetel YOUTUBE_API_ENABLED=0) -> fitur mati."""
    if not config.YOUTUBE_API_ENABLED:
        raise HTTPException(404, "Fitur YouTube API dinonaktifkan untuk instance ini.")


def _account_dict(yt: models.YouTubeSettings) -> dict:
    try:
        defaults = json.loads(yt.upload_defaults or "{}") or {}
    except Exception:
        defaults = {}
    return {
        "id": yt.id,
        "channel_id": yt.channel_id or "",
        "channel_title": yt.channel_title or "",
        "channel_thumbnail": yt.channel_thumbnail or "",
        "connected_at": iso_z(yt.connected_at),
        "scopes": yt.scopes or "",
        "upload_defaults": defaults,
    }


def _status_dict(request: Request, yt: models.YouTubeSettings, db=None) -> dict:
    cid, _ = youtube_api._creds(yt)
    accounts = youtube_api.connected_accounts(db) if db is not None \
        else ([yt] if yt.connected else [])
    first = accounts[0] if accounts else None
    return {
        "enabled": True,
        "configured": youtube_api.configured(yt),
        "connected": bool(accounts),
        "accounts": [_account_dict(a) for a in accounts],
        "client_id": yt.client_id or "",           # client_id aman ditampilkan
        "has_client_secret": bool((yt.client_secret or "").strip() or config.YOUTUBE_CLIENT_SECRET),
        "env_credentials": bool(config.YOUTUBE_CLIENT_ID and config.YOUTUBE_CLIENT_SECRET),
        "redirect_uri": youtube_api.redirect_uri(request, yt),
        # Field channel_* dipertahankan untuk kompatibilitas (akun pertama).
        "channel_id": (first.channel_id if first else "") or "",
        "channel_title": (first.channel_title if first else "") or "",
        "channel_thumbnail": (first.channel_thumbnail if first else "") or "",
        "connected_at": iso_z(first.connected_at) if first else None,
        "scopes": yt.scopes or "",
        "public_url": yt.public_url or "",
        "app_name": yt.app_name or config.APP_NAME,
        "contact_email": yt.contact_email or "",
    }


@router.get("/status")
def status(request: Request, db: Session = Depends(get_db),
           user=Depends(security.get_current_user)):
    if not config.YOUTUBE_API_ENABLED:
        # Respons minimal: UI menyembunyikan total fitur YouTube.
        return {"enabled": False, "configured": False, "connected": False,
                "accounts": [], "client_id": "", "has_client_secret": False,
                "env_credentials": False, "redirect_uri": "",
                "channel_id": "", "channel_title": "", "channel_thumbnail": "",
                "connected_at": None, "scopes": "", "public_url": "",
                "app_name": config.APP_NAME, "contact_email": ""}
    return _status_dict(request, youtube_api.get_settings(db), db)


@router.post("/config")
def save_config(payload: schemas.YouTubeConfig, request: Request,
                db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    _require_enabled()
    yt = youtube_api.get_settings(db)
    if yt.client_id != payload.client_id or yt.client_secret != payload.client_secret:
        # Kredensial berubah -> SEMUA token akun tak lagi valid.
        for acct in youtube_api.connected_accounts(db):
            acct.access_token = ""
            acct.refresh_token = ""
            acct.token_expiry = None
            acct.connected = False
            acct.connected_at = None
    yt.client_id = payload.client_id.strip()
    yt.client_secret = payload.client_secret.strip()
    yt.updated_at = datetime.utcnow()
    db.commit()
    return _status_dict(request, yt, db)


@router.post("/domain")
def save_domain(payload: schemas.YouTubeDomain, request: Request,
                db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    _require_enabled()
    yt = youtube_api.get_settings(db)
    yt.public_url = payload.public_url.strip().rstrip("/")
    yt.app_name = payload.app_name.strip() or "Streambos"
    yt.contact_email = payload.contact_email.strip()
    yt.updated_at = datetime.utcnow()
    db.commit()
    return _status_dict(request, yt, db)


@router.get("/auth-url")
def auth_url(request: Request, db: Session = Depends(get_db),
             user=Depends(security.get_current_user)):
    _require_enabled()
    yt = youtube_api.get_settings(db)
    if not youtube_api.configured(yt):
        raise HTTPException(400, "Isi client_id & client_secret dulu.")
    redir = youtube_api.redirect_uri(request, yt)
    if not redir.startswith(("http://", "https://")):
        raise HTTPException(400, "Redirect URI tidak valid — isi Domain Publik dulu.")
    return {"url": youtube_api.auth_url(yt, redir, youtube_api.new_state()),
            "redirect_uri": redir}


@router.get("/oauth/callback")
def oauth_callback(code: str = "", state: str = "", error: str = "",
                   request: Request = None, db: Session = Depends(get_db)):
    if not config.YOUTUBE_API_ENABLED:
        return RedirectResponse("/?yt=error&msg=disabled")
    if error:
        return RedirectResponse(f"/?yt=error&msg={error}")
    if not youtube_api.check_state(state or ""):
        return RedirectResponse("/?yt=error&msg=state")
    if not code:
        return RedirectResponse("/?yt=error&msg=no_code")
    yt = youtube_api.get_settings(db)
    try:
        youtube_api.exchange_code(db, code, youtube_api.redirect_uri(request, yt))
    except Exception as exc:
        return RedirectResponse(f"/?yt=error&msg={str(exc)[:120]}")
    return RedirectResponse("/?yt=connected")


@router.get("/broadcasts")
def list_broadcasts(account_id: int = 0, db: Session = Depends(get_db),
                    user=Depends(security.get_current_user)):
    """Daftar siaran sebelumnya di channel — kandidat 'setelan sebelumnya' yang
    disalin saat broadcast baru dibuat (seperti dialog di YouTube Studio).
    `account_id` memilih channel; default = akun terhubung pertama."""
    _require_enabled()
    acct = youtube_api.get_account(db, account_id) if account_id else \
        next(iter(youtube_api.connected_accounts(db)), None)
    if not acct or not acct.connected:
        raise HTTPException(400, "Channel YouTube tidak terhubung.")
    try:
        items = youtube_api.list_broadcasts(db, acct)
    except Exception as exc:
        raise HTTPException(400, str(exc))
    # Tandai siaran yang sudah dipakai sebagai setelan stream Streambos lain.
    usage = {s.yt_template_id: (s.id, s.title)
             for s in db.query(models.Stream).all() if s.yt_template_id}
    # Ingest (stream key) yang sudah diikat stream lain — dicek lewat
    # boundStreamId tiap siaran agar key duplikat bisa disaring di UI.
    key_usage = {s.yt_stream_id: (s.id, s.title)
                 for s in db.query(models.Stream).all() if s.yt_stream_id}
    for it in items:
        sid, title = usage.get(it["id"], (0, ""))
        it["in_use_by"] = title
        it["in_use_stream_id"] = sid
        ksid, ktitle = key_usage.get(it.get("stream_id") or "", (0, ""))
        it["key_in_use_by"] = ktitle
        it["key_in_use_stream_id"] = ksid
    return items


@router.post("/disconnect")
def disconnect(request: Request, account_id: int = 0,
               db: Session = Depends(get_db),
               user=Depends(security.get_current_user)):
    """Putuskan satu akun (`account_id`); tanpa account_id -> putuskan semua."""
    _require_enabled()
    if account_id:
        acct = youtube_api.get_account(db, account_id)
        if acct:
            youtube_api.disconnect(db, acct)
    else:
        for acct in youtube_api.connected_accounts(db):
            youtube_api.disconnect(db, acct)
    return _status_dict(request, youtube_api.get_settings(db), db)


# ------------------------------------------------------------------- uploads
def _upload_dict(db, u: models.YtUpload) -> dict:
    v = db.get(models.Video, u.video_id)
    a = db.get(models.YouTubeSettings, u.youtube_account_id)
    return {
        "id": u.id,
        "video_id": u.video_id,
        "video_name": (v.display_name if v else "?"),
        "account_id": u.youtube_account_id,
        "channel_title": (a.channel_title if a else "") or "",
        "title": u.title,
        "privacy": u.privacy,
        "status": u.status,
        "progress": u.progress,
        "uploaded_bytes": u.uploaded_bytes,
        "total_bytes": u.total_bytes,
        "error": u.error or "",
        "yt_video_id": u.yt_video_id or "",
        "watch_url": f"https://www.youtube.com/watch?v={u.yt_video_id}" if u.yt_video_id else "",
        "created_at": iso_z(u.created_at),
    }


@router.post("/uploads")
def create_upload(payload: schemas.YouTubeUploadCreate,
                  db: Session = Depends(get_db),
                  user=Depends(security.get_current_user)):
    """Antrekan upload video ke YouTube (videos.insert resumable, 1.600 unit)."""
    _require_enabled()
    video = db.get(models.Video, payload.video_id)
    if not video or video.status != "ready":
        raise HTTPException(400, "Media video belum siap — tunggu prosesnya selesai.")
    if (video.media_type or "video") == "audio":
        raise HTTPException(400, "Musik tidak bisa diupload sebagai video.")
    path = os.path.join(str(config.VIDEO_DIR), video.filename or "")
    if not video.filename or not os.path.exists(path):
        raise HTTPException(400, "File media tidak ada di disk.")

    acct = youtube_api.get_account(db, payload.account_id) if payload.account_id \
        else next(iter(youtube_api.connected_accounts(db)), None)
    if not acct or not acct.connected:
        raise HTTPException(400, "Channel YouTube tidak terhubung — hubungkan dulu.")
    dup = (db.query(models.YtUpload)
           .filter(models.YtUpload.video_id == video.id,
                   models.YtUpload.status.in_(("queued", "uploading")))
           .first())
    if dup:
        raise HTTPException(409, f"Video ini sudah dalam antrean upload (#{dup.id}) — tunggu selesai.")
    client = youtube_api._creds(acct)[0]
    if youtube_api.quota_blocked(client):
        raise HTTPException(429, "Kuota YouTube project ini habis — reset 00:00 Pacific.")

    row = models.YtUpload(
        video_id=video.id,
        youtube_account_id=acct.id,
        title=payload.title.strip()[:100],
        description=payload.description.strip(),
        tags=payload.tags.strip(),
        privacy=payload.privacy,
        status="queued",
        total_bytes=video.size or os.path.getsize(path),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    yt_upload.start(row.id)
    return _upload_dict(db, row)


@router.get("/uploads")
def list_uploads(db: Session = Depends(get_db),
                 user=Depends(security.get_current_user)):
    """Riwayat & progress upload + kuota per project (client_id) tiap akun."""
    _require_enabled()
    rows = (db.query(models.YtUpload)
            .order_by(models.YtUpload.id.desc()).limit(50).all())
    quota = {}
    for a in youtube_api.connected_accounts(db):
        cid = youtube_api._creds(a)[0]
        if not cid:
            continue
        used = youtube_api.quota_today(cid)
        quota[str(a.id)] = {
            "client_tail": "…" + cid[-6:],
            "used": used,
            "limit": config.YOUTUBE_QUOTA_DAILY,
            "blocked": youtube_api.quota_blocked(cid),
        }
    return {"items": [_upload_dict(db, u) for u in rows], "quota": quota}


@router.patch("/accounts/{account_id}/upload-defaults")
def save_upload_defaults(account_id: int, payload: schemas.YouTubeUploadDefaults,
                         db: Session = Depends(get_db),
                         user=Depends(security.get_current_user)):
    """Simpan default form upload (deskripsi/tags/privasi) per channel."""
    _require_enabled()
    acct = youtube_api.get_account(db, account_id)
    if not acct:
        raise HTTPException(404, "Akun tidak ditemukan.")
    acct.upload_defaults = json.dumps({
        "description": payload.description.strip(),
        "tags": payload.tags.strip(),
        "privacy": payload.privacy,
    })
    acct.updated_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "upload_defaults": json.loads(acct.upload_defaults)}


@router.delete("/uploads/{upload_id}")
def delete_upload(upload_id: int, db: Session = Depends(get_db),
                  user=Depends(security.get_current_user)):
    """Batalkan upload yang berjalan; hapus riwayat yang sudah selesai."""
    _require_enabled()
    row = db.get(models.YtUpload, upload_id)
    if not row:
        raise HTTPException(404, "Upload tidak ditemukan.")
    if row.status in ("queued", "uploading"):
        yt_upload.cancel(upload_id)
        row.status = "cancelled"
        db.commit()
        return {"ok": True, "cancelled": True}
    db.delete(row)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ legal pages
def _legal_page(title: str, body: str) -> str:
    return f"""<!doctype html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;line-height:1.7;color:#e2e8f0;background:#0f172a}}h1{{font-size:1.5rem}}a{{color:#7dd3fc}}</style>
</head><body><h1>{title}</h1>{body}</body></html>"""


def _app_identity(db) -> tuple[str, str, str]:
    yt = db.get(models.YouTubeSettings, 1)
    if not yt:
        return config.APP_NAME, config.PUBLIC_URL, config.CONTACT_EMAIL
    return (yt.app_name or config.APP_NAME,
            yt.public_url or config.PUBLIC_URL,
            yt.contact_email or config.CONTACT_EMAIL)


@legal_router.get("/privacy", response_class=HTMLResponse)
def privacy(db: Session = Depends(get_db)):
    app, url, email = _app_identity(db)
    home = f'<a href="{url}">{url}</a>' if url else "aplikasi ini"
    contact = f' melalui <a href="mailto:{email}">{email}</a>' if email else ""
    return _legal_page(f"Privacy Policy — {app}", f"""
<p><b>{app}</b> ({home}) adalah aplikasi live-streaming mandiri. Dengan menghubungkan
akun YouTube, aplikasi memperoleh izin (OAuth) untuk membuat &amp; mengelola siaran
langsung serta membaca statistik penonton atas nama channel Anda.</p>
<p>Token akses disimpan secara lokal di server tempat aplikasi berjalan dan hanya
digunakan untuk fitur aplikasi. Tidak ada data yang dikirim ke pihak ketiga selain
Google/YouTube API itu sendiri. Anda dapat mencabut akses kapan pun lewat menu
YouTube di aplikasi atau <a href="https://myaccount.google.com/permissions">myaccount.google.com/permissions</a>.</p>
<p>Pertanyaan{contact}.</p>""")


@legal_router.get("/tos", response_class=HTMLResponse)
def tos(db: Session = Depends(get_db)):
    app, url, email = _app_identity(db)
    home = f'<a href="{url}">{url}</a>' if url else "aplikasi ini"
    contact = f' melalui <a href="mailto:{email}">{email}</a>' if email else ""
    return _legal_page(f"Terms of Service — {app}", f"""
<p><b>{app}</b> ({home}) adalah alat untuk menjadwalkan &amp; menjalankan siaran
langsung YouTube dari media milik Anda sendiri.</p>
<ul><li>Anda bertanggung jawab atas konten yang disiarkan dan wajib mematuhi
<a href="https://www.youtube.com/t/terms">Ketentuan Layanan YouTube</a> serta
<a href="https://developers.google.com/youtube/terms/api-services-terms-of-service">YouTube API Terms</a>.</li>
<li>Layanan disediakan "sebagaimana adanya" tanpa jaminan; penggunaan sepenuhnya
risiko Anda sendiri.</li></ul>
<p>Pertanyaan{contact}.</p>""")
