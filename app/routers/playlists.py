"""Router playlist: kumpulan video (visual) + MP3 (musik) sebagai sumber siaran."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import config, models, schemas, security
from ..database import get_db
from ..ffmpeg_utils import analyze_playlist_media
from ..utils import iso_z

router = APIRouter(prefix="/api/playlists", tags=["playlists"])


# --------------------------------------------------------------------- helpers
def _serialize_item(it: models.PlaylistItem) -> dict:
    v = it.video
    res = f"{v.width}x{v.height}" if (v and v.width and v.height) else ""
    return {
        "id": it.id,
        "position": it.position,
        "video_id": it.video_id,
        "media_type": v.media_type if v else "video",
        "display_name": v.display_name if v else "(media terhapus)",
        "duration": round((v.duration or 0), 1) if v else 0,
        "status": v.status if v else "error",
        "width": (v.width or 0) if v else 0,
        "height": (v.height or 0) if v else 0,
        "resolution": res,
        "video_codec": (v.video_codec or "") if v else "",
        "audio_codec": (v.audio_codec or "") if v else "",
        "has_thumbnail": bool(v and v.media_type == "video"),
        "missing": v is None,
    }


def serialize_playlist(p: models.Playlist) -> dict:
    items = sorted(p.items, key=lambda it: (it.position, it.id))
    serial = [_serialize_item(it) for it in items]
    video_count = sum(1 for s in serial if s["media_type"] == "video")
    audio_count = sum(1 for s in serial if s["media_type"] == "audio")
    total_dur = sum(s["duration"] for s in serial)

    # Analisis mode siaran teringan (hanya item yang tidak hilang).
    present = [s for s in serial if not s["missing"]]
    plan = analyze_playlist_media(present)
    if plan["mode"] == "copy":
        mode_label = "Salin (ringan, tanpa re-encode)"
        mode_hint = "Video disiarkan apa adanya — CPU rendah, kualitas asli. Audio di-encode ringan ke AAC."
    else:
        mode_label = "Encode ulang (normalisasi)"
        why = "; ".join(plan["reasons"]) if plan["reasons"] else "sumber campuran"
        mode_hint = f"Video diseragamkan & di-encode ({config.PLAYLIST_RESOLUTION}). Sebab: {why}."

    return {
        "id": p.id,
        "name": p.name,
        "created_at": iso_z(p.created_at),
        "items": serial,
        "item_count": len(serial),
        "video_count": video_count,
        "audio_count": audio_count,
        "total_duration": round(total_dur, 1),
        # Siap dipakai siaran bila ada minimal 1 media valid.
        "ready": len(serial) > 0 and any(not s["missing"] for s in serial),
        # Mode siaran otomatis (untuk info di UI).
        "stream_mode": plan["mode"],            # "copy" | "encode"
        "stream_mode_label": mode_label,
        "stream_mode_hint": mode_hint,
        "stream_mode_reasons": plan["reasons"],
    }


def _get_playlist(db: Session, playlist_id: int) -> models.Playlist:
    p = db.get(models.Playlist, playlist_id)
    if not p:
        raise HTTPException(404, "Playlist tidak ditemukan.")
    return p


def _next_position(p: models.Playlist) -> int:
    return (max((it.position for it in p.items), default=-1)) + 1


# --------------------------------------------------------------------- routes
@router.get("")
def list_playlists(db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    items = db.query(models.Playlist).order_by(models.Playlist.created_at.desc()).all()
    return [serialize_playlist(p) for p in items]


@router.post("")
def create_playlist(
    payload: schemas.PlaylistCreate,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    p = models.Playlist(name=payload.name.strip())
    db.add(p)
    db.commit()
    db.refresh(p)
    return serialize_playlist(p)


@router.get("/{playlist_id}")
def get_playlist(playlist_id: int, db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    return serialize_playlist(_get_playlist(db, playlist_id))


@router.patch("/{playlist_id}")
def rename_playlist(
    playlist_id: int,
    payload: schemas.PlaylistRename,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    p = _get_playlist(db, playlist_id)
    p.name = payload.name.strip()
    db.commit()
    db.refresh(p)
    return serialize_playlist(p)


@router.delete("/{playlist_id}")
def delete_playlist(playlist_id: int, db: Session = Depends(get_db), user=Depends(security.get_current_user)):
    p = _get_playlist(db, playlist_id)
    used = db.query(models.Stream).filter(models.Stream.playlist_id == playlist_id).count()
    if used:
        raise HTTPException(400, "Playlist masih dipakai stream. Hapus stream terkait dahulu.")
    db.delete(p)
    db.commit()
    return {"ok": True}


@router.post("/{playlist_id}/items")
def add_item(
    playlist_id: int,
    payload: schemas.PlaylistItemAdd,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    p = _get_playlist(db, playlist_id)
    video = db.get(models.Video, payload.video_id)
    if not video:
        raise HTTPException(400, "Media tidak ditemukan.")
    if video.status != "ready":
        raise HTTPException(400, "Media belum siap diproses. Tunggu hingga status 'ready'.")
    item = models.PlaylistItem(
        playlist_id=p.id, video_id=video.id, position=_next_position(p),
    )
    db.add(item)
    db.commit()
    db.refresh(p)
    return serialize_playlist(p)


@router.delete("/{playlist_id}/items/{item_id}")
def remove_item(
    playlist_id: int,
    item_id: int,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    p = _get_playlist(db, playlist_id)
    item = db.get(models.PlaylistItem, item_id)
    if not item or item.playlist_id != p.id:
        raise HTTPException(404, "Item playlist tidak ditemukan.")
    db.delete(item)
    db.commit()
    # rapikan ulang posisi agar berurutan
    db.refresh(p)
    for idx, it in enumerate(sorted(p.items, key=lambda x: (x.position, x.id))):
        it.position = idx
    db.commit()
    db.refresh(p)
    return serialize_playlist(p)


@router.post("/{playlist_id}/reorder")
def reorder_items(
    playlist_id: int,
    payload: schemas.PlaylistReorder,
    db: Session = Depends(get_db),
    user=Depends(security.get_current_user),
):
    p = _get_playlist(db, playlist_id)
    by_id = {it.id: it for it in p.items}
    pos = 0
    for iid in payload.item_ids:
        it = by_id.get(iid)
        if it:
            it.position = pos
            pos += 1
    # item yang tidak disebut diletakkan di belakang (jaga konsistensi)
    for it in sorted(p.items, key=lambda x: (x.position, x.id)):
        if it.id not in payload.item_ids:
            it.position = pos
            pos += 1
    db.commit()
    db.refresh(p)
    return serialize_playlist(p)
