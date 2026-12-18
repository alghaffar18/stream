"""Router video: upload langsung, unduh Google Drive, daftar, rename (wajib), hapus."""
import errno
import os
import shutil
import tempfile
import threading
from uuid import uuid4

import gdown
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import config, gdrive, models, schemas, security
from ..database import SessionLocal, get_db
from ..ffmpeg_utils import ensure_faststart, make_thumbnail, probe_video
from ..utils import iso_z

router = APIRouter(prefix="/api/videos", tags=["videos"])


# --------------------------------------------------------------------- helpers
def _thumb_path(file_uid: str) -> str:
    return os.path.join(str(config.THUMB_DIR), f"{file_uid}.jpg")


def serialize_video(v: models.Video) -> dict:
    return {
        "id": v.id,
        "display_name": v.display_name,
        "original_name": v.original_name,
        "ext": v.ext,
        "size": v.size,
        "duration": round(v.duration or 0, 1),
        "width": v.width,
        "height": v.height,
        "video_codec": v.video_codec,
        "audio_codec": v.audio_codec,
        "media_type": v.media_type or "video",
        "source": v.source,
        "status": v.status,
        "progress": v.progress,
        "renamed": v.renamed,
        "error": v.error or "",
        "created_at": iso_z(v.created_at),
        "has_thumbnail": os.path.exists(_thumb_path(v.file_uid)),
        # Kompatibel YouTube tanpa re-encode butuh H.264 + AAC.
        "copy_compatible": (v.video_codec in ("h264", "hevc")) and (v.audio_codec == "aac"),
    }


def _media_type_for_ext(ext: str) -> str:
    return "audio" if (ext or "").lower() in config.AUDIO_EXT else "video"


def _name_conflict(db: Session, name: str):
    """Media yang sudah memakai nama tampilan ini (case-insensitive)."""
    if not name:
        return None
    low = name.lower()
    return (
        db.query(models.Video)
        .filter(func.lower(models.Video.display_name) == low)
        .first()
    )


def _unique_display_name(db: Session, name: str) -> str:
    """Bila nama sudah dipakai media lain, tambahkan " (2)", " (3)", dst
    sebelum ekstensi hingga unik."""
    stem, ext = os.path.splitext(name)
    cand, n = name, 2
    while _name_conflict(db, cand):
        cand = f"{stem} ({n}){ext}"
        n += 1
    return cand


async def _save_upload(file: UploadFile, dest: str) -> int:
    """Tulis body upload ke `dest` per 1MB. Return ukuran (byte)."""
    size = 0
    try:
        with open(dest, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                out.write(chunk)
    except OSError as exc:
        # Hapus file parsial supaya tidak menyisakan sampah (memperparah disk penuh).
        try:
            if os.path.exists(dest):
                os.remove(dest)
        except OSError:
            pass
        if exc.errno == errno.ENOSPC:
            raise HTTPException(
                status_code=507,
                detail="Penyimpanan penuh. Hapus beberapa media lama, lalu unggah lagi.",
            )
        raise HTTPException(status_code=500, detail=f"Gagal menyimpan file: {exc}")
    finally:
        await file.close()
    return size


def _apply_probe(db: Session, video: models.Video, path: str):
    info = probe_video(path)
    video.duration = info["duration"]
    video.width = info["width"]
    video.height = info["height"]
    video.video_codec = info["video_codec"]
    video.audio_codec = info["audio_codec"]
    # Audio murni (mp3 dll.) -> tidak ada stream video.
    if not info["video_codec"] and video.media_type != "audio":
        video.media_type = _media_type_for_ext(video.ext)
    db.commit()
    if (video.media_type or "video") == "video":
        make_thumbnail(path, _thumb_path(video.file_uid))


def _post_process(video_id: int):
    """Probe metadata + buat thumbnail di background lalu set status ready."""
    db = SessionLocal()
    try:
        video = db.get(models.Video, video_id)
        if not video:
            return
        path = os.path.join(str(config.VIDEO_DIR), video.filename)
        if os.path.exists(path):
            ensure_faststart(path)  # moov di depan -> preview browser mulus
            _apply_probe(db, video, path)
        video.status = "ready"
        db.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            v = db.get(models.Video, video_id)
            if v:
                v.status = "error"
                v.error = str(exc)
                db.commit()
        except Exception:
            pass
    finally:
        db.close()


def recover_pending_videos():
    """Saat startup: tangani video yang prosesnya terputus akibat restart/crash.

    - status processing/uploading + file ada  -> proses ulang (probe+thumbnail).
    - status processing/uploading + file hilang -> tandai error.
    - status downloading (gdrive)               -> tandai error (unduhan terputus).
    """
    db = SessionLocal()
    reprocess: list[int] = []
    try:
        pending = db.query(models.Video).filter(
            models.Video.status.in_(["processing", "uploading"])
        ).all()
        for v in pending:
            path = os.path.join(str(config.VIDEO_DIR), v.filename) if v.filename else ""
            if path and os.path.exists(path):
                reprocess.append(v.id)
            else:
                v.status = "error"
                v.error = "Proses terputus. Silakan unggah ulang."
        for v in db.query(models.Video).filter(models.Video.status == "downloading").all():
            v.status = "error"
            v.error = "Unduhan Google Drive terputus. Silakan ulangi."
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()
    for vid in reprocess:
        threading.Thread(target=_post_process, args=(vid,), daemon=True).start()


def _gdrive_worker(video_id: int, url: str):
    """Unduh video dari Google Drive.

    Utama: Drive API memakai service account (andal untuk file besar / privat
    yang dibagikan ke email service account). Fallback: gdown (file publik).
    """
    db = SessionLocal()
    tmp_dir = None
    try:
        video = db.get(models.Video, video_id)
        if not video:
            return
        tmp_dir = tempfile.mkdtemp(dir=str(config.DATA_DIR))

        def _set_progress(pct: int):
            try:
                video.progress = max(0, min(100, int(pct)))
                db.commit()
            except Exception:
                db.rollback()

        if gdrive.available():
            meta = gdrive.get_metadata(gdrive.extract_file_id(url) or "")
            orig = meta.get("name") or "video.mp4"
            ext = (os.path.splitext(orig)[1] or ".mp4").lower()
            out = os.path.join(tmp_dir, f"gdrive_download{ext}")
            gdrive.download(url, out, progress_cb=_set_progress)
        else:
            out = gdown.download(url=url, output=tmp_dir + os.sep, quiet=True, fuzzy=True)
            if not out or not os.path.exists(out):
                raise RuntimeError(
                    "Gagal mengunduh. Pastikan akses file 'Anyone with the link' dan link valid, "
                    "atau pasang service account Google."
                )
            orig = os.path.basename(out)

        if not out or not os.path.exists(out) or os.path.getsize(out) == 0:
            raise RuntimeError("Unduhan gagal atau file kosong.")
        ext = (os.path.splitext(out)[1] or ".mp4").lower()
        if ext not in config.ALLOWED_EXT:
            raise RuntimeError(f"Tipe file {ext} tidak didukung.")
        stored = f"{video.file_uid}{ext}"
        dest = os.path.join(str(config.VIDEO_DIR), stored)
        shutil.move(out, dest)

        video.filename = stored
        video.original_name = orig
        if not video.display_name or video.display_name == "Google Drive Video":
            video.display_name = _unique_display_name(db, orig)
        video.ext = ext
        video.media_type = _media_type_for_ext(ext)
        video.size = os.path.getsize(dest)
        video.progress = 100
        video.status = "processing"
        db.commit()

        _apply_probe(db, video, dest)
        video.status = "ready"
        db.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            v = db.get(models.Video, video_id)
            if v:
                v.status = "error"
                v.error = str(exc)
                db.commit()
        except Exception:
            pass
    finally:
        if tmp_dir and os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)
        db.close()


# --------------------------------------------------------------------- routes
@router.get("")
def list_videos(db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    items = db.query(models.Video).order_by(models.Video.created_at.desc()).all()
    # Pemakaian media: stream bersumber video langsung (bukan anchor playlist)
    # + keanggotaan playlist. Dipakai UI untuk badge "Dipakai" pada kartu media.
    stream_use: dict[int, list[str]] = {}
    for s in db.query(models.Stream).filter(models.Stream.source_type != "playlist").all():
        if s.video_id:
            stream_use.setdefault(s.video_id, []).append(s.title)
    pl_use: dict[int, list[str]] = {}
    for vid, name in (
        db.query(models.PlaylistItem.video_id, models.Playlist.name)
        .join(models.Playlist, models.Playlist.id == models.PlaylistItem.playlist_id)
        .all()
    ):
        if name not in pl_use.setdefault(vid, []):
            pl_use[vid].append(name)
    out = []
    for v in items:
        d = serialize_video(v)
        d["used_streams"] = stream_use.get(v.id, [])
        d["used_playlists"] = pl_use.get(v.id, [])
        out.append(d)
    return out


@router.post("/upload")
async def upload_video(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    ext = (os.path.splitext(file.filename or "")[1] or "").lower()
    if ext not in config.ALLOWED_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"Ekstensi '{ext or '?'}' tidak didukung. Gunakan: {', '.join(sorted(config.ALLOWED_EXT))}",
        )
    orig_name = os.path.basename(file.filename or "")

    # Nama yang sudah dipakai media lain -> TOLAK, paksa nama berbeda.
    # (Dulu upload nama-sama diam-diam menimpa isi media lama — bahkan media
    # yang sudah direname tetap terserap lewat original_name, sehingga
    # "upload jz1 malah jadi jz5". Mengganti isi kini hanya bisa lewat
    # tombol "Ganti Isi" eksplisit pada kartu media.)
    existing = _name_conflict(db, orig_name)
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f'Nama "{existing.display_name}" sudah dipakai media lain. '
            "Ganti nama file Anda lalu unggah ulang — atau bila memang ingin "
            'memperbarui isinya, gunakan tombol "Ganti Isi" pada kartu media itu.',
        )

    file_uid = uuid4().hex[:12]
    # Nama file di disk = uid saja (stabil selamanya): rename hanya mengubah
    # display_name sehingga path tak pernah basi untuk ffmpeg/concat list.
    stored = f"{file_uid}{ext}"
    dest = os.path.join(str(config.VIDEO_DIR), stored)

    # Tanpa batas ukuran upload (streaming langsung ke disk per 1MB).
    size = await _save_upload(file, dest)

    video = models.Video(
        file_uid=file_uid,
        filename=stored,
        display_name=file.filename,
        original_name=file.filename,
        ext=ext,
        size=size,
        media_type=_media_type_for_ext(ext),
        source="upload",
        status="processing",
        renamed=False,
    )
    db.add(video)
    db.commit()
    db.refresh(video)
    threading.Thread(target=_post_process, args=(video.id,), daemon=True).start()
    return serialize_video(video)


@router.post("/gdrive")
def gdrive_video(
    payload: schemas.GDriveRequest,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    file_uid = uuid4().hex[:12]
    video = models.Video(
        file_uid=file_uid,
        filename="",
        display_name=(payload.display_name or "Google Drive Video").strip(),
        original_name="",
        ext=".mp4",
        size=0,
        source="gdrive",
        status="downloading",
        renamed=False,
    )
    db.add(video)
    db.commit()
    db.refresh(video)
    threading.Thread(target=_gdrive_worker, args=(video.id, payload.url), daemon=True).start()
    return serialize_video(video)


@router.post("/{video_id}/replace")
async def replace_media_content(
    video_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    """Ganti ISI file sebuah media yang dipilih secara eksplisit.

    Nama tampilan, record, dan keanggotaan playlist/stream TIDAK berubah —
    berguna untuk memperbarui konten media yang sudah dipakai tanpa
    membongkarnya. Ditulis ke file sementara lalu os.replace() atomik; ffmpeg
    yang sedang berjalan tetap memutar konten lama sampai di-restart.
    """
    video = db.get(models.Video, video_id)
    if not video:
        raise HTTPException(404, "Media tidak ditemukan.")
    if video.status != "ready" or not video.filename:
        raise HTTPException(
            status_code=409,
            detail=f'"{video.display_name}" masih diproses. Tunggu selesai.',
        )
    ext = (os.path.splitext(file.filename or "")[1] or "").lower()
    if ext not in config.ALLOWED_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"Ekstensi '{ext or '?'}' tidak didukung. Gunakan: {', '.join(sorted(config.ALLOWED_EXT))}",
        )
    if ext != video.ext:
        raise HTTPException(
            status_code=400,
            detail=f'File harus berekstensi "{video.ext}" — "{video.display_name}" bertipe {video.ext}.',
        )
    fd, tmp = tempfile.mkstemp(dir=str(config.VIDEO_DIR), prefix=".up_", suffix=ext)
    os.close(fd)
    size = await _save_upload(file, tmp)
    os.replace(tmp, os.path.join(str(config.VIDEO_DIR), video.filename))
    video.size = size
    video.original_name = os.path.basename(file.filename or video.original_name or "")
    video.status = "processing"
    video.progress = 100
    video.error = ""
    db.commit()
    db.refresh(video)
    threading.Thread(target=_post_process, args=(video.id,), daemon=True).start()
    out = serialize_video(video)
    out["replaced"] = True
    return out


@router.patch("/{video_id}")
def rename_video(
    video_id: int,
    payload: schemas.VideoRename,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    video = db.get(models.Video, video_id)
    if not video:
        raise HTTPException(404, "Media tidak ditemukan.")
    if video.status != "ready":
        raise HTTPException(400, "Media belum siap. Tunggu proses selesai sebelum ganti nama.")

    raw = payload.display_name.strip()
    display = raw if raw.lower().endswith(video.ext) else raw + video.ext

    # Cegah nama duplikat: video/musik tidak boleh punya nama sama (case-insensitive).
    dup = (
        db.query(models.Video)
        .filter(models.Video.id != video.id)
        .filter(func.lower(models.Video.display_name) == display.lower())
        .first()
    )
    if dup:
        kind = "musik" if (dup.media_type or "video") == "audio" else "video"
        raise HTTPException(409, f"Nama \"{display}\" sudah dipakai {kind} lain. Gunakan nama yang berbeda.")

    # Rename murni label tampilan — file di disk TIDAK dipindah (path stabil
    # {file_uid}{ext}), jadi stream yang sedang membaca file tak pernah
    # kehilangan path-nya.
    video.display_name = display
    video.renamed = True
    db.commit()
    db.refresh(video)
    return serialize_video(video)


@router.get("/{video_id}/thumbnail")
def video_thumbnail(video_id: int, db: Session = Depends(get_db)):
    """Thumbnail dibuka tanpa auth agar mudah dipakai di tag <img>."""
    video = db.get(models.Video, video_id)
    if not video:
        raise HTTPException(404, "Video tidak ditemukan.")
    path = _thumb_path(video.file_uid)
    if not os.path.exists(path):
        raise HTTPException(404, "Thumbnail belum tersedia.")
    return FileResponse(path, media_type="image/jpeg")


@router.get("/{video_id}/download")
def download_video(
    video_id: int,
    request: Request,
    token: str = "",
    db: Session = Depends(get_db),
):
    """Unduh file media asli (video/musik) sebagai attachment.

    Auth via Bearer header ATAU ?token= — unduhan langsung dari browser
    (<a href>/window.open) tidak bisa mengirim header Authorization.
    """
    auth = request.headers.get("authorization", "")
    tok = auth[7:].strip() if auth.lower().startswith("bearer ") else token
    user = security.user_from_token(tok, db) if tok else None
    if user is None:
        raise HTTPException(401, "Tidak terautentikasi")

    video = db.get(models.Video, video_id)
    if not video or not video.filename:
        raise HTTPException(404, "Media tidak ditemukan.")
    path = os.path.join(str(config.VIDEO_DIR), video.filename)
    if not os.path.exists(path):
        raise HTTPException(404, "File media tidak ada di disk.")

    # Nama file unduhan = display name (sudah mengandung ekstensi setelah rename).
    filename = video.display_name or video.original_name or video.filename
    return FileResponse(path, filename=filename)


@router.get("/{video_id}/stream")
def stream_video(
    video_id: int,
    request: Request,
    token: str = "",
    db: Session = Depends(get_db),
):
    """Putar file media INLINE di browser (untuk tombol Putar / preview).

    Sama seperti /download tapi tanpa Content-Disposition attachment, sehingga
    elemen <video>/<audio> memutar langsung alih-alih mengunduh."""
    auth = request.headers.get("authorization", "")
    tok = auth[7:].strip() if auth.lower().startswith("bearer ") else token
    user = security.user_from_token(tok, db) if tok else None
    if user is None:
        raise HTTPException(401, "Tidak terautentikasi")

    video = db.get(models.Video, video_id)
    if not video or not video.filename:
        raise HTTPException(404, "Media tidak ditemukan.")
    path = os.path.join(str(config.VIDEO_DIR), video.filename)
    if not os.path.exists(path):
        raise HTTPException(404, "File media tidak ada di disk.")
    return FileResponse(path)


@router.delete("/{video_id}")
def delete_video(
    video_id: int,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    video = db.get(models.Video, video_id)
    if not video:
        raise HTTPException(404, "Video tidak ditemukan.")
    used = db.query(models.Stream).filter(models.Stream.video_id == video_id).count()
    if used:
        raise HTTPException(400, "Media masih dipakai stream. Hapus stream terkait terlebih dahulu.")
    in_playlist = db.query(models.PlaylistItem).filter(models.PlaylistItem.video_id == video_id).count()
    if in_playlist:
        raise HTTPException(400, "Media masih dipakai playlist. Keluarkan dari playlist terlebih dahulu.")

    if video.filename:
        try:
            os.remove(os.path.join(str(config.VIDEO_DIR), video.filename))
        except OSError:
            pass
    try:
        os.remove(_thumb_path(video.file_uid))
    except OSError:
        pass
    db.delete(video)
    db.commit()
    return {"ok": True}
