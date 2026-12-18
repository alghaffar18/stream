"""Router render: gabungkan video-loop + musik menjadi satu video panjang.

Satu render = video diulang lewat concat demuxer (``-c:v copy`` -> TANPA
re-encode, sangat ringan) dengan track audio MP3 yang di-loop dan di-encode
AAC. Durasi output = ``durasi_musik x multiplier``. Audio bawaan video sumber
selalu dibuang dan digantikan musik. Hasil disimpan sebagai media 'video'
biasa (``source='render'``) sehingga bisa di-stream, diunduh, atau dihapus
lewat alur yang sudah ada.
"""
import math
import os
import shutil
import subprocess
import threading
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import config, models, schemas, security
from ..database import SessionLocal, get_db
from ..ffmpeg_utils import write_concat_list
from ..utils import tail_file
from .videos import _apply_probe, _name_conflict, serialize_video

router = APIRouter(prefix="/api/render", tags=["render"])

# Hanya satu render berjalan dalam satu waktu — sisanya mengantre di sini,
# supaya ffmpeg render tidak saling berebut CPU/I/O dengan stream yang live.
_render_lock = threading.Lock()

def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


# Perkiraan byte/detik untuk audio AAC hasil encode (untuk cek kapasitas disk).
def _audio_bps() -> int:
    try:
        kbps = int(str(config.PLAYLIST_AUDIO_BITRATE).rstrip("kK"))
    except ValueError:
        kbps = 128
    return kbps * 1024 // 8


def _render_worker(video_id: int, src_video: str, src_audio: str,
                   total_sec: float, copies: int):
    """Jalankan ffmpeg render di background; update progress ke row Video."""
    with _render_lock:
        _render_inner(video_id, src_video, src_audio, total_sec, copies)


def _render_inner(video_id: int, src_video: str, src_audio: str,
                  total_sec: float, copies: int):
    db = SessionLocal()
    proc = None
    list_path = ""
    try:
        v = db.get(models.Video, video_id)
        if not v:
            return
        dest = os.path.join(str(config.VIDEO_DIR), v.filename)
        log_path = os.path.join(str(config.LOG_DIR), f"render_{v.file_uid}.log")

        list_path = os.path.join(str(config.PLAYLIST_DIR), f"render_{v.file_uid}.txt")
        write_concat_list([src_video] * copies, list_path)

        # Render berjalan di prioritas terendah: nice 19 -> hanya makan CPU sisa,
        # ionice idle -> I/O disk tidak menghambat stream yang sedang live.
        prefix = []
        if shutil.which("nice"):
            prefix += ["nice", "-n", "19"]
        if shutil.which("ionice"):
            prefix += ["ionice", "-c", "3"]
        cmd = prefix + [
            config.FFMPEG_BIN, "-hide_banner", "-loglevel", "warning",
            "-nostdin", "-y",
            # Video di-loop via concat demuxer -> timestamp mulus & tetap -c:v copy.
            "-f", "concat", "-safe", "0", "-i", list_path,
            # Musik di-loop tak berbatas; -t memangkas tepat di durasi target.
            "-stream_loop", "-1", "-i", src_audio,
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", config.PLAYLIST_AUDIO_BITRATE, "-ar", "44100",
            "-threads", "1",   # encode audio dibatasi 1 core sebagai cap keras
            "-t", f"{total_sec:.3f}",
            "-movflags", "+faststart",     # moov di depan -> siap upload/stream
            "-progress", "pipe:1", "-nostats",
            dest,
        ]
        with open(log_path, "w", encoding="utf-8") as lf:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=lf, text=True,
            )
            last_pct = -1
            assert proc.stdout is not None
            for line in proc.stdout:
                if not line.startswith("out_time_ms="):
                    continue
                try:
                    done_sec = int(line.split("=", 1)[1].strip() or 0) / 1_000_000
                except ValueError:
                    continue
                pct = min(99, int(done_sec / total_sec * 100))
                if pct > last_pct:
                    last_pct = pct
                    try:
                        cur = db.get(models.Video, video_id)
                        if cur is None:
                            # Media dihapus saat render berjalan -> batalkan.
                            proc.kill()
                            break
                        cur.progress = pct
                        db.commit()
                    except Exception:
                        db.rollback()
            proc.wait()

        v = db.get(models.Video, video_id)
        if v is None:
            try:
                os.remove(dest)
            except OSError:
                pass
            return
        ok = (
            proc.returncode == 0
            and os.path.exists(dest)
            and os.path.getsize(dest) > 0
        )
        if not ok:
            err = tail_file(log_path, 8192).strip()
            v.status = "error"
            v.error = ("Render gagal: " + err.splitlines()[-1][:300]) if err else \
                "Render gagal — ffmpeg berhenti tanpa output."
            db.commit()
            try:
                os.remove(dest)
            except OSError:
                pass
            return

        v.size = os.path.getsize(dest)
        _apply_probe(db, v, dest)
        v.progress = 100
        v.status = "ready"
        db.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            v = db.get(models.Video, video_id)
            if v:
                v.status = "error"
                v.error = f"Render gagal: {exc}"[:400]
                db.commit()
        except Exception:
            pass
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        if list_path:
            try:
                os.remove(list_path)
            except OSError:
                pass
        db.close()


@router.post("")
def create_render(
    payload: schemas.RenderCreate,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    video = db.get(models.Video, payload.video_id)
    audio = db.get(models.Video, payload.audio_id)
    if not video or not audio:
        raise HTTPException(404, "Media sumber tidak ditemukan.")
    if video.id == audio.id:
        raise HTTPException(400, "Video dan musik harus media yang berbeda.")
    if (video.media_type or "video") == "audio":
        raise HTTPException(400, "Media pertama harus video — musik dipilih di kolom kedua.")
    if (audio.media_type or "") != "audio":
        raise HTTPException(400, "Media kedua harus musik (MP3/AAC/WAV).")
    if video.status != "ready" or audio.status != "ready":
        raise HTTPException(400, "Media sumber belum siap — tunggu prosesnya selesai.")
    if not video.filename or not audio.filename:
        raise HTTPException(400, "File media sumber tidak ditemukan.")
    if not video.duration or not audio.duration:
        raise HTTPException(400, "Durasi media sumber belum terbaca — coba media lain.")

    src_video = os.path.join(str(config.VIDEO_DIR), video.filename)
    src_audio = os.path.join(str(config.VIDEO_DIR), audio.filename)
    if not os.path.exists(src_video) or not os.path.exists(src_audio):
        raise HTTPException(400, "File fisik media sumber hilang dari disk.")

    total_sec = audio.duration * payload.multiplier
    copies = math.ceil(total_sec / video.duration)

    # Nama hasil: isi manual atau otomatis "<musik> xN.mp4"; tetap tolak duplikat.
    name = (payload.name or "").strip() or \
        f"{os.path.splitext(audio.display_name)[0]} x{payload.multiplier}.mp4"
    if not name.lower().endswith(".mp4"):
        name += ".mp4"
    if _name_conflict(db, name):
        raise HTTPException(
            409, f'Nama "{name}" sudah dipakai media lain. Gunakan nama berbeda.')

    # Cek disk: estimasi ukuran = bitrate video sumber x durasi + audio AAC.
    est = int((video.size / video.duration) * total_sec) + _audio_bps() * int(total_sec)
    free = shutil.disk_usage(str(config.VIDEO_DIR)).free
    if est > free * 0.9:
        raise HTTPException(
            507,
            f"Perkiraan hasil {_fmt_bytes(est)} melebihi ruang kosong "
            f"({_fmt_bytes(free)} tersedia). Turunkan pengali atau hapus media lama.",
        )

    uid = uuid4().hex[:12]
    row = models.Video(
        file_uid=uid,
        filename=f"{uid}.mp4",
        display_name=name,
        original_name=name,
        ext=".mp4",
        media_type="video",
        source="render",
        status="processing",
        progress=0,
        # Nama dipilih user/sistem secara sengaja — tak perlu prompt ganti nama.
        renamed=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    threading.Thread(
        target=_render_worker,
        args=(row.id, src_video, src_audio, total_sec, copies),
        daemon=True,
    ).start()

    out = serialize_video(row)
    out["render_target_seconds"] = round(total_sec, 1)
    return out
