"""Router stream: buat (langsung jalan), daftar, kontrol start/stop, edit, hapus, log."""
import os
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import config, models, scheduler, schemas, security, youtube_api
from ..database import get_db
from ..stream_manager import manager
from ..utils import iso_z, mask_key, tail_file, to_naive_utc

router = APIRouter(prefix="/api/streams", tags=["streams"])


# --------------------------------------------------------------------- helpers
def serialize_stream(s: models.Stream) -> dict:
    rt = manager.runtime_info(s.id)
    # Uptime dihitung dari started_at PERSISTEN (DB), bukan dari proses ffmpeg
    # saat ini, agar TIDAK balik ke 0 saat aplikasi restart. Selaras dengan
    # durasi yang memang berbasis stop_at absolut (dilanjutkan, bukan diulang).
    uptime = rt["uptime"]
    if rt["live"] and s.started_at:
        uptime = max(0, int((datetime.utcnow() - s.started_at).total_seconds()))
    video = s.video
    playlist = s.playlist
    is_playlist = s.source_type == "playlist"
    source_ready = (
        bool(playlist and any(it.video for it in playlist.items)) if is_playlist
        else bool(video and video.renamed and video.status == "ready")
    )
    return {
        "id": s.id,
        "title": s.title,
        "source_type": s.source_type or "video",
        "video_id": s.video_id,
        "playlist_id": s.playlist_id,
        "playlist_name": playlist.name if playlist else None,
        "video_name": (playlist.name if (is_playlist and playlist) else (video.display_name if video else None)),
        "video_status": video.status if video else None,
        "video_ready": source_ready,
        "source_ready": source_ready,
        # Playlist selalu re-encode -> tidak relevan; tandai kompatibel agar tak ada peringatan.
        "video_copy_compatible": True if is_playlist else bool(
            video and video.video_codec in ("h264", "hevc") and video.audio_codec == "aac"
        ),
        "stream_key_masked": mask_key(s.stream_key),
        "rtmp_url": s.rtmp_url,
        "loop": s.loop,
        "schedule_type": s.schedule_type,
        "start_at": iso_z(s.start_at),
        "daily_time": s.daily_time,
        "duration_minutes": s.duration_minutes,
        "stop_at": iso_z(s.stop_at),
        "auto_extend": bool(s.auto_extend),
        "yt_auto": bool(s.yt_auto),
        "yt_privacy": s.yt_privacy or "unlisted",
        "youtube_account_id": s.youtube_account_id,
        "yt_stream_id": s.yt_stream_id or "",
        "yt_template_id": s.yt_template_id or "",
        "yt_broadcast_id": s.yt_broadcast_id or "",
        "extend_count": s.extend_count or 0,
        "last_viewers": s.last_viewers,
        "yt_video_id": s.yt_video_id,
        "watch_url": (f"https://www.youtube.com/watch?v={s.yt_video_id}" if s.yt_video_id else None),
        "status": s.status,
        "error": s.error or "",
        "restart_count": max(s.restart_count or 0, rt["restart_count"]),
        "started_at": iso_z(s.started_at),
        "stopped_at": iso_z(s.stopped_at),
        "created_at": iso_z(s.created_at),
        "live": rt["live"],
        "reconnecting": rt["reconnecting"],
        "uptime": uptime,
        "pid": rt["pid"],
    }


def _next_run_ts(s: models.Stream, now: datetime) -> float:
    """Kapan stream ini LIVE berikutnya (epoch). Jadwal harian dihitung dari
    daily_time (UTC) — hari ini bila masih di depan, besok bila sudah lewat.
    inf bila tidak ada jadwal."""
    if s.schedule_type == "daily" and s.daily_time:
        try:
            hh, mm = s.daily_time.split(":")
            nxt = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            return nxt.timestamp()
        except Exception:
            pass
    if s.start_at:
        return s.start_at.timestamp()
    return float("inf")


def _stream_sort_key(s: models.Stream, now: datetime):
    """Urutan daftar stream:
    1. sedang LIVE — yang paling lama live (started_at tertua) paling atas;
    2. terjadwal   — yang paling dekat mulai live-nya paling atas;
    3. sisanya     — yang terbaru dibuat paling atas."""
    if s.status == "running":
        # started_at NULL = baru distart sesaat -> dianggap live paling baru.
        return (0, s.started_at.timestamp() if s.started_at else float("inf"))
    if s.status == "scheduled":
        return (1, _next_run_ts(s, now))
    return (2, -(s.created_at.timestamp() if s.created_at else 0.0))


def _validate_schedule(schedule_type, start_at, daily_time, now):
    if schedule_type == "scheduled":
        if not start_at:
            raise HTTPException(400, "Jadwal memerlukan waktu mulai.")
        if start_at <= now:
            raise HTTPException(400, "Waktu mulai sudah lewat. Pilih waktu di masa depan.")
    if schedule_type == "daily" and not daily_time:
        raise HTTPException(400, "Jadwal harian memerlukan jam mulai (HH:MM).")


def _compute_stop_at(base_start: datetime, duration_minutes):
    """Deadline auto-stop = waktu mulai + durasi (None bila tanpa durasi)."""
    if duration_minutes and duration_minutes > 0:
        return base_start + timedelta(minutes=duration_minutes)
    return None


def _require_ready_video(db: Session, video_id: int) -> models.Video:
    video = db.get(models.Video, video_id)
    if not video:
        raise HTTPException(400, "Video tidak ditemukan.")
    if not video.renamed or video.status != "ready":
        raise HTTPException(
            400,
            "Video belum siap. Selesaikan proses & WAJIB ganti nama video sebelum dipakai stream.",
        )
    return video


def _require_streamable_video(db: Session, video_id: int) -> models.Video:
    """Versi ketat untuk PEMILIHAN sumber (create/update).

    Dipakai hanya di _resolve_source — stream lama yang sudah terlanjur memakai
    video tanpa audio tetap bisa di-start (tidak diputus retroaktif).
    """
    video = _require_ready_video(db, video_id)
    if (video.media_type or "video") == "audio":
        raise HTTPException(400, "File musik tidak bisa jadi sumber video — pakai playlist.")
    if not (video.audio_codec or "").strip():
        raise HTTPException(
            400,
            "Video tidak punya trek audio — tidak bisa jadi stream langsung. "
            "Masukkan ke playlist (digabung musik) sebagai gantinya.",
        )
    return video


def _require_ready_playlist(db: Session, playlist_id: int) -> models.Playlist:
    playlist = db.get(models.Playlist, playlist_id)
    if not playlist:
        raise HTTPException(400, "Playlist tidak ditemukan.")
    valid = [it for it in playlist.items if it.video and it.video.filename]
    if not valid:
        raise HTTPException(400, "Playlist kosong / media-nya tidak valid. Tambahkan media dahulu.")
    return playlist


def _resolve_source(db: Session, source_type: str, video_id, playlist_id) -> tuple[str, int, int | None]:
    """Validasi sumber & kembalikan (source_type, video_id_tersimpan, playlist_id).

    Untuk playlist, video_id tetap diisi (NOT NULL) dengan salah satu item video
    agar relasi & migrasi aman. Untuk video, playlist_id = None.
    """
    if source_type == "playlist":
        if not playlist_id:
            raise HTTPException(400, "Pilih playlist untuk sumber playlist.")
        playlist = _require_ready_playlist(db, playlist_id)
        # Utamakan item video sebagai placeholder video_id; jika tak ada, pakai item pertama.
        first_video = next((it for it in playlist.items if it.video and it.video.media_type == "video"), None)
        anchor = first_video or next((it for it in playlist.items if it.video), None)
        return "playlist", anchor.video_id, playlist.id
    # source video
    if not video_id:
        raise HTTPException(400, "Pilih video untuk sumber video.")
    _require_streamable_video(db, video_id)
    return "video", video_id, None


# --------------------------------------------------------------------- routes
@router.get("")
def list_streams(db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    items = db.query(models.Stream).all()
    now = datetime.utcnow()
    items.sort(key=lambda s: _stream_sort_key(s, now))
    return [serialize_stream(s) for s in items]


@router.get("/{stream_id}")
def get_stream(stream_id: int, db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    s = db.get(models.Stream, stream_id)
    if not s:
        raise HTTPException(404, "Stream tidak ditemukan.")
    return serialize_stream(s)


@router.post("")
def create_stream(
    payload: schemas.StreamCreate,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    source_type, video_id, playlist_id = _resolve_source(
        db, payload.source_type, payload.video_id, payload.playlist_id
    )
    yt_acct = None
    if payload.yt_auto:
        if payload.youtube_account_id:
            yt_acct = youtube_api.get_account(db, payload.youtube_account_id)
            if not yt_acct or not yt_acct.connected:
                raise HTTPException(400, "Channel YouTube yang dipilih tidak terhubung.")
        else:
            yt_acct = next(iter(youtube_api.connected_accounts(db)), None)
            if not yt_acct:
                raise HTTPException(400, "Hubungkan akun YouTube dulu (ikon YouTube di atas).")
    elif len((payload.stream_key or "").strip()) < 4:
        raise HTTPException(400, "Stream key wajib diisi (atau aktifkan Live Otomatis YouTube).")

    now = datetime.utcnow()
    start_at = to_naive_utc(payload.start_at)
    daily_time = payload.daily_time if payload.schedule_type == "daily" else None
    _validate_schedule(payload.schedule_type, start_at, daily_time, now)

    scheduled = bool(payload.schedule_type == "scheduled" and start_at and start_at > now)
    daily = payload.schedule_type == "daily"
    base_start = start_at if scheduled else now
    # Jadwal harian menghitung stop_at setiap kali terpicu -> belum ada deadline.
    stop_at = None if daily else _compute_stop_at(base_start, payload.duration_minutes)

    s = models.Stream(
        title=payload.title.strip(),
        source_type=source_type,
        video_id=video_id,
        playlist_id=playlist_id,
        stream_key=payload.stream_key.strip(),
        rtmp_url=(payload.rtmp_url or config.DEFAULT_RTMP_URL).strip(),
        loop=payload.loop,
        schedule_type="daily" if daily else ("scheduled" if scheduled else "none"),
        start_at=start_at if scheduled else None,
        daily_time=daily_time,
        duration_minutes=payload.duration_minutes,
        stop_at=stop_at,
        auto_extend=bool(payload.auto_extend),
        yt_auto=bool(payload.yt_auto),
        yt_privacy=payload.yt_privacy or "public",
        yt_template_id=(payload.yt_template_id or None) if payload.yt_auto else None,
        youtube_account_id=(yt_acct.id if (payload.yt_auto and yt_acct) else None),
        status="scheduled" if (scheduled or daily) else "running",
    )

    # commit dulu, baru panggil manager.start / scheduler agar tanpa race thread.
    db.add(s)
    db.commit()
    db.refresh(s)

    if daily:
        scheduler.arm_daily(s.id, s.daily_time)
        if s.yt_auto:
            # Buat broadcast "Mendatang" di YouTube Studio utk run berikutnya —
            # di latar belakang agar respons cepat.
            scheduler.prepare_pending_async(s.id, youtube_api.next_daily_run(s.daily_time, now))
    elif scheduled:
        scheduler.arm_start(s.id, start_at)
        if s.yt_auto:
            scheduler.prepare_pending_async(s.id, start_at)
    else:
        if s.yt_auto:
            scheduler.start_now(s.id)  # siapkan broadcast + jalankan di thread
        else:
            manager.start(s.id)
    if stop_at:
        scheduler.arm_stop(s.id, stop_at)  # absolut; berlaku utk langsung & terjadwal

    db.refresh(s)
    return serialize_stream(s)


@router.post("/{stream_id}/start")
def start_stream(stream_id: int, db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    s = db.get(models.Stream, stream_id)
    if not s:
        raise HTTPException(404, "Stream tidak ditemukan.")
    if manager.is_active(stream_id):
        raise HTTPException(400, "Stream sudah berjalan.")
    if s.source_type == "playlist":
        _require_ready_playlist(db, s.playlist_id)
    else:
        _require_ready_video(db, s.video_id)

    now = datetime.utcnow()
    scheduler.cancel_jobs(stream_id)
    s.error = ""
    s.restart_count = 0
    s.started_at = None
    s.stopped_at = None

    # Tombol "Mulai" manual menjalankan SEKARANG (abaikan jadwal mulai lama).
    # Durasi tetap berlaku: deadline dihitung ulang sejak sekarang.
    s.status = "running"
    s.stop_at = _compute_stop_at(now, s.duration_minutes)
    db.commit()
    if s.yt_auto:
        scheduler.start_now(stream_id)  # siapkan broadcast + jalankan di thread
    else:
        manager.start(stream_id)
    if s.schedule_type == "daily" and s.daily_time:
        scheduler.arm_daily(stream_id, s.daily_time)  # jadwal harian tetap berlaku
    if s.stop_at:
        scheduler.arm_stop(stream_id, s.stop_at)
    db.refresh(s)
    return serialize_stream(s)


@router.post("/{stream_id}/stop")
def stop_stream(stream_id: int, db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    s = db.get(models.Stream, stream_id)
    if not s:
        raise HTTPException(404, "Stream tidak ditemukan.")
    scheduler.cancel_jobs(stream_id)
    manager.stop(stream_id, reason="stopped")
    if s.schedule_type == "daily" and s.daily_time:
        # Stop manual hanya menghentikan sesi ini — jadwal harian tetap jalan
        # (nonaktifkan lewat Edit -> ubah waktu mulai). Status kembali 'scheduled'.
        # Siaran "Mendatang" TIDAK digenerate dini — dibuat saat trigger besok.
        scheduler.arm_daily(stream_id, s.daily_time)
        s.status = "scheduled"
        scheduler.mark_manual_stop(stream_id)
    else:
        s.status = "stopped"
    s.pid = None
    s.stopped_at = datetime.utcnow()
    db.commit()
    db.refresh(s)
    return serialize_stream(s)


@router.post("/{stream_id}/remove-duration")
def remove_duration(
    stream_id: int,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    """Hilangkan jadwal durasi -> stream menjadi 24/7 (tanpa berhenti otomatis).

    Berlaku untuk stream dalam kondisi apa pun (termasuk SEDANG BERJALAN): job
    auto-stop dibatalkan, deadline durasi & auto-extend dibersihkan. Jadwal MULAI
    (bila terjadwal) tetap dipertahankan, hanya sisi durasi/berhenti yang dilepas.
    """
    s = db.get(models.Stream, stream_id)
    if not s:
        raise HTTPException(404, "Stream tidak ditemukan.")
    if not s.duration_minutes and not s.stop_at:
        # Sudah 24/7 — tidak ada yang perlu diubah.
        return serialize_stream(s)

    scheduler.cancel_stop(stream_id)  # lepas hanya job auto-stop; start tetap
    s.duration_minutes = None
    s.stop_at = None
    s.auto_extend = False  # auto-extend hanya relevan bila ada durasi
    db.commit()
    db.refresh(s)
    return serialize_stream(s)


@router.post("/{stream_id}/toggle-extend")
def toggle_auto_extend(
    stream_id: int,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    """Nyalakan/matikan auto-extend (+1 jam bila masih ada penonton menjelang
    deadline durasi). Aman diubah kapan saja — termasuk saat stream BERJALAN —
    karena keputusan dibaca ulang dari DB saat job auto-stop terpicu."""
    s = db.get(models.Stream, stream_id)
    if not s:
        raise HTTPException(404, "Stream tidak ditemukan.")
    if not s.auto_extend and not s.duration_minutes:
        raise HTTPException(
            400,
            "Auto-extend hanya berguna bila durasi diatur — stream ini sudah 24/7.",
        )
    s.auto_extend = not s.auto_extend
    db.commit()
    db.refresh(s)
    return serialize_stream(s)


@router.patch("/{stream_id}")
def update_stream(
    stream_id: int,
    payload: schemas.StreamUpdate,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    s = db.get(models.Stream, stream_id)
    if not s:
        raise HTTPException(404, "Stream tidak ditemukan.")
    if manager.is_active(stream_id):
        raise HTTPException(400, "Hentikan stream terlebih dahulu sebelum mengedit.")

    data = payload.model_dump(exclude_unset=True)

    # Tentukan sumber baru bila ada perubahan source_type/video_id/playlist_id.
    if any(k in data for k in ("source_type", "video_id", "playlist_id")):
        new_source = data.get("source_type", s.source_type) or "video"
        new_video = data.get("video_id", s.video_id)
        new_playlist = data.get("playlist_id", s.playlist_id)
        source_type, video_id, playlist_id = _resolve_source(db, new_source, new_video, new_playlist)
        s.source_type = source_type
        s.video_id = video_id
        s.playlist_id = playlist_id
    if "title" in data and data["title"]:
        s.title = data["title"].strip()
    if "stream_key" in data and data["stream_key"]:
        s.stream_key = data["stream_key"].strip()
    if "rtmp_url" in data and data["rtmp_url"] is not None:
        s.rtmp_url = (data["rtmp_url"] or config.DEFAULT_RTMP_URL).strip()
    if "loop" in data and data["loop"] is not None:
        s.loop = data["loop"]
    if "auto_extend" in data and data["auto_extend"] is not None:
        s.auto_extend = bool(data["auto_extend"])
    if "yt_auto" in data and data["yt_auto"] is not None:
        if data["yt_auto"] and not youtube_api.connected_accounts(db):
            raise HTTPException(400, "Hubungkan akun YouTube dulu (ikon YouTube di atas).")
        s.yt_auto = bool(data["yt_auto"])
    if "youtube_account_id" in data:
        aid = data["youtube_account_id"]
        if aid != s.youtube_account_id:
            # Channel diganti: broadcast "Mendatang" & setelan milik channel
            # LAMA dibersihkan agar tak menjadi yatim di Studio lama.
            old_acct = (youtube_api.get_account(db, s.youtube_account_id)
                        if s.youtube_account_id else None)
            if s.yt_broadcast_id and old_acct and old_acct.connected:
                try:
                    if not youtube_api.delete_broadcast(db, old_acct, s.yt_broadcast_id):
                        youtube_api.transition(db, old_acct, s.yt_broadcast_id, "complete")
                except Exception:
                    pass
                s.yt_broadcast_id = None
            s.yt_template_id = None  # setelan milik channel lama tak berlaku
        if aid:
            acct = youtube_api.get_account(db, aid)
            if not acct or not acct.connected:
                raise HTTPException(400, "Channel YouTube yang dipilih tidak terhubung.")
        s.youtube_account_id = aid or None
    if "yt_privacy" in data and data["yt_privacy"]:
        s.yt_privacy = data["yt_privacy"]
    if "yt_template_id" in data:
        s.yt_template_id = data["yt_template_id"] or None
    if "schedule_type" in data and data["schedule_type"]:
        s.schedule_type = data["schedule_type"]
    if "start_at" in data:
        s.start_at = to_naive_utc(data["start_at"])
    if "daily_time" in data and data["daily_time"]:
        s.daily_time = data["daily_time"]
    if "duration_minutes" in data:
        s.duration_minutes = data["duration_minutes"]
    if s.schedule_type != "scheduled":
        s.start_at = None

    now = datetime.utcnow()
    _validate_schedule(s.schedule_type, s.start_at, s.daily_time, now)

    # Susun ulang penjadwalan setelah edit (stream dalam keadaan berhenti).
    scheduler.cancel_jobs(stream_id)
    if s.schedule_type == "daily" and s.daily_time:
        s.status = "scheduled"
        s.stop_at = None  # dihitung tiap kali pemicu harian jalan
        db.commit()
        scheduler.arm_daily(stream_id, s.daily_time)
    elif s.schedule_type == "scheduled" and s.start_at and s.start_at > now:
        s.status = "scheduled"
        s.stop_at = _compute_stop_at(s.start_at, s.duration_minutes)
        db.commit()
        scheduler.arm_start(stream_id, s.start_at)
        if s.stop_at:
            scheduler.arm_stop(stream_id, s.stop_at)
    else:
        # tidak auto-start saat edit; deadline durasi dihitung ulang saat di-Mulai.
        s.status = "idle"
        s.stop_at = None
        db.commit()

    # yt_auto + masih terjadwal: buat broadcast "Mendatang" utk run berikutnya
    # (langsung tampil di YouTube Studio; dipakai ulang saat jadwal tiba).
    if s.yt_auto and s.status == "scheduled":
        nxt = s.start_at if s.schedule_type == "scheduled" \
            else youtube_api.next_daily_run(s.daily_time, now)
        scheduler.prepare_pending_async(stream_id, nxt)  # latar belakang
    db.refresh(s)
    return serialize_stream(s)


@router.delete("/{stream_id}")
def delete_stream(stream_id: int, keep_broadcast: bool = False,
                  db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    s = db.get(models.Stream, stream_id)
    if not s:
        raise HTTPException(404, "Stream tidak ditemukan.")
    scheduler.cancel_jobs(stream_id)
    manager.stop(stream_id, reason="stopped")
    if s.yt_broadcast_id and not keep_broadcast:
        # Bersihkan broadcast YouTube: hapus bila masih pending, akhiri bila live.
        acct = (youtube_api.get_account(db, s.youtube_account_id)
                if s.youtube_account_id else
                next(iter(youtube_api.connected_accounts(db)), None))
        if acct and acct.connected:
            try:
                if not youtube_api.delete_broadcast(db, acct, s.yt_broadcast_id):
                    youtube_api.transition(db, acct, s.yt_broadcast_id, "complete")
            except Exception:
                pass
    db.delete(s)
    db.commit()
    return {"ok": True}


@router.get("/{stream_id}/logs")
def stream_logs(stream_id: int, db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    s = db.get(models.Stream, stream_id)
    if not s:
        raise HTTPException(404, "Stream tidak ditemukan.")
    path = os.path.join(str(config.LOG_DIR), f"stream_{stream_id}.log")
    return {"logs": tail_file(path)}
