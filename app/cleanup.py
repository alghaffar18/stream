"""Pembersihan terjadwal (housekeeping) untuk Streambos.

Tujuan: menjaga direktori data tetap bersih dari SAMPAH kegiatan aplikasi —
upload/unduh gagal, file yatim, thumbnail yatim, file daftar concat & log dari
stream yang sudah tidak ada — TANPA PERNAH mengganggu:

- Stream yang sedang berjalan (running) atau terjadwal (scheduled).
- File media yang masih tereferensi di database (video ready / sedang diproses).
- Upload/unduh yang SEDANG berlangsung (dilindungi grace-period berbasis mtime).
- File pendukung (concat list / log) milik stream yang MASIH aktif.

Semua penghapusan bersifat konservatif: bila ragu, JANGAN hapus. Fungsi utama
``run_cleanup(dry_run=...)`` mengembalikan laporan rinci dan dapat dijalankan
sebagai preview (dry-run) tanpa menyentuh disk.
"""
from __future__ import annotations

import os
import re
import shutil
import threading
from datetime import datetime, timedelta

from . import config, models
from .database import SessionLocal
from .stream_manager import manager

# stream_{id}.log  (log ffmpeg per-stream)
_LOG_RE = re.compile(r"^stream_(\d+)\.log$")
# stream_{id}_video.txt / stream_{id}_audio.txt (daftar concat playlist)
_CONCAT_RE = re.compile(r"^stream_(\d+)_(?:video|audio)\.txt$")
# Direktori sementara dari tempfile.mkdtemp(dir=DATA_DIR) (default prefix "tmp").
_TMPDIR_RE = re.compile(r"^tmp[\w]+$")

# Status video yang sedang aktif diproses — file-nya TIDAK boleh disentuh.
_IN_PROGRESS_STATUS = ("uploading", "downloading", "processing")

# Laporan pembersihan terakhir (untuk ditampilkan di UI/endpoint status).
_lock = threading.Lock()
_last_report: dict | None = None


# --------------------------------------------------------------------- helpers
def _new_report(dry_run: bool) -> dict:
    return {
        "started_at": datetime.utcnow().isoformat() + "Z",
        "finished_at": None,
        "dry_run": dry_run,
        "freed_bytes": 0,
        "categories": {},   # nama -> {"count": int, "bytes": int, "items": [..]}
        "errors": [],
        "skipped_active": [],
    }


def _cat(report: dict, name: str) -> dict:
    return report["categories"].setdefault(name, {"count": 0, "bytes": 0, "items": []})


def _file_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _dir_size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            total += _file_size(os.path.join(root, f))
    return total


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _older_than(path: str, cutoff_ts: float) -> bool:
    """True bila mtime file/direktori lebih tua dari cutoff (aman dari race)."""
    m = _mtime(path)
    return m > 0 and m < cutoff_ts


def _remove_file(report: dict, category: str, path: str, dry_run: bool):
    size = _file_size(path)
    if not dry_run:
        try:
            os.remove(path)
        except OSError as exc:
            report["errors"].append(f"gagal hapus {path}: {exc}")
            return
    c = _cat(report, category)
    c["count"] += 1
    c["bytes"] += size
    c["items"].append(os.path.basename(path))
    report["freed_bytes"] += size


def _remove_tree(report: dict, category: str, path: str, dry_run: bool):
    size = _dir_size(path)
    if not dry_run:
        shutil.rmtree(path, ignore_errors=True)
    c = _cat(report, category)
    c["count"] += 1
    c["bytes"] += size
    c["items"].append(os.path.basename(path))
    report["freed_bytes"] += size


def _active_stream_ids(db) -> set[int]:
    """ID stream yang TIDAK boleh diganggu file pendukungnya.

    Menggabungkan sumber DB (status running/scheduled) DAN runtime manager
    (proses ffmpeg aktif / harus jalan) agar tidak ada celah race saat transisi.
    """
    ids: set[int] = set()
    for s in db.query(models.Stream).filter(
        models.Stream.status.in_(["running", "scheduled"])
    ).all():
        ids.add(s.id)
    # Lapisan kedua: apa pun yang runtime manager anggap aktif.
    for s in db.query(models.Stream.id).all():
        sid = s[0]
        try:
            if manager.is_active(sid) or manager.is_running(sid):
                ids.add(sid)
        except Exception:
            pass
    return ids


# --------------------------------------------------------------------- steps
def _clean_error_videos(db, report: dict, dry_run: bool):
    """Hapus record video gagal (status error) yang sudah melewati retensi.

    Melindungi: record yang masih dipakai stream/playlist, dan yang masih baru
    (belum melewati retensi) agar pengguna sempat melihat pesan errornya.
    """
    cutoff = datetime.utcnow() - timedelta(hours=config.CLEANUP_ERROR_RETENTION_HOURS)
    errored = db.query(models.Video).filter(models.Video.status == "error").all()
    for v in errored:
        if v.created_at and v.created_at > cutoff:
            continue  # masih dalam masa tenggang — biarkan terlihat di UI
        used_by_stream = db.query(models.Stream).filter(
            models.Stream.video_id == v.id
        ).count()
        in_playlist = db.query(models.PlaylistItem).filter(
            models.PlaylistItem.video_id == v.id
        ).count()
        if used_by_stream or in_playlist:
            report["skipped_active"].append(f"video#{v.id} (dipakai stream/playlist)")
            continue
        # Hapus file media (bila ada) + thumbnail, lalu record DB.
        if v.filename:
            fpath = os.path.join(str(config.VIDEO_DIR), v.filename)
            if os.path.exists(fpath):
                _remove_file(report, "failed_uploads", fpath, dry_run)
        tpath = os.path.join(str(config.THUMB_DIR), f"{v.file_uid}.jpg")
        if os.path.exists(tpath):
            _remove_file(report, "failed_uploads", tpath, dry_run)
        c = _cat(report, "failed_uploads")
        c["count"] += 1
        c["items"].append(f"record video#{v.id}")
        if not dry_run:
            try:
                db.delete(v)
                db.commit()
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                report["errors"].append(f"gagal hapus record video#{v.id}: {exc}")


def _clean_orphan_videos(db, report: dict, dry_run: bool, cutoff_ts: float):
    """File di VIDEO_DIR yang tidak tereferensi record video mana pun."""
    referenced = {
        v.filename for v in db.query(models.Video).all() if v.filename
    }
    vdir = str(config.VIDEO_DIR)
    try:
        entries = os.listdir(vdir)
    except OSError:
        return
    for name in entries:
        path = os.path.join(vdir, name)
        if not os.path.isfile(path):
            continue
        if name in referenced:
            continue
        if not _older_than(path, cutoff_ts):
            continue  # mungkin upload yang sedang berjalan — lindungi
        _remove_file(report, "orphan_media", path, dry_run)


def _clean_orphan_thumbnails(db, report: dict, dry_run: bool, cutoff_ts: float):
    """Thumbnail (.jpg) tanpa record video (berdasarkan file_uid)."""
    uids = {v.file_uid for v in db.query(models.Video).all() if v.file_uid}
    tdir = str(config.THUMB_DIR)
    try:
        entries = os.listdir(tdir)
    except OSError:
        return
    for name in entries:
        path = os.path.join(tdir, name)
        if not os.path.isfile(path) or not name.lower().endswith(".jpg"):
            continue
        uid = name[:-4]
        if uid in uids:
            continue
        if not _older_than(path, cutoff_ts):
            continue
        _remove_file(report, "orphan_thumbnails", path, dry_run)


def _clean_orphan_playlist_files(db, report: dict, dry_run: bool, cutoff_ts: float,
                                 active_ids: set[int]):
    """File daftar concat milik stream yang sudah tidak ada / tidak aktif.

    File ini di-generate ulang setiap stream start, sehingga aman dihapus untuk
    stream yang TIDAK aktif. Untuk stream aktif -> JANGAN sentuh (dibaca ffmpeg).
    """
    existing_ids = {s.id for s in db.query(models.Stream.id).all()}
    pdir = str(config.PLAYLIST_DIR)
    try:
        entries = os.listdir(pdir)
    except OSError:
        return
    for name in entries:
        path = os.path.join(pdir, name)
        if not os.path.isfile(path):
            continue
        m = _CONCAT_RE.match(name)
        if not m:
            continue
        sid = int(m.group(1))
        if sid in active_ids:
            report["skipped_active"].append(f"concat {name} (stream aktif)")
            continue
        # Stream masih ada tapi tidak aktif: aman dihapus, namun beri grace agar
        # tidak menghapus file milik stream yang baru saja di-arm untuk start.
        if sid in existing_ids and not _older_than(path, cutoff_ts):
            continue
        _remove_file(report, "orphan_playlist_files", path, dry_run)


def _clean_orphan_logs(db, report: dict, dry_run: bool):
    """Log ffmpeg milik stream yang recordnya sudah dihapus.

    Log stream yang MASIH ADA dipertahankan (riwayat berguna & sedang ditulis
    untuk yang berjalan)."""
    existing_ids = {s.id for s in db.query(models.Stream.id).all()}
    ldir = str(config.LOG_DIR)
    try:
        entries = os.listdir(ldir)
    except OSError:
        return
    for name in entries:
        path = os.path.join(ldir, name)
        if not os.path.isfile(path):
            continue
        m = _LOG_RE.match(name)
        if not m:
            continue
        sid = int(m.group(1))
        if sid in existing_ids:
            continue
        _remove_file(report, "orphan_logs", path, dry_run)


def _clean_temp_dirs(report: dict, dry_run: bool, cutoff_ts: float):
    """Direktori sementara sisa unduhan Google Drive yang crash/terputus.

    Dibuat via tempfile.mkdtemp(dir=DATA_DIR). Hanya yang lebih tua dari grace
    yang dihapus, agar unduhan yang SEDANG berjalan tidak ikut terbuang.
    """
    ddir = str(config.DATA_DIR)
    protected = {
        str(config.VIDEO_DIR), str(config.THUMB_DIR),
        str(config.LOG_DIR), str(config.PLAYLIST_DIR),
    }
    try:
        entries = os.listdir(ddir)
    except OSError:
        return
    for name in entries:
        path = os.path.join(ddir, name)
        if not os.path.isdir(path) or path in protected:
            continue
        if not _TMPDIR_RE.match(name):
            continue
        if not _older_than(path, cutoff_ts):
            continue
        _remove_tree(report, "temp_dirs", path, dry_run)


# --------------------------------------------------------------------- API
def run_cleanup(dry_run: bool = False) -> dict:
    """Jalankan seluruh langkah pembersihan dan kembalikan laporan.

    Aman dipanggil kapan saja (termasuk saat stream berjalan). Dengan
    ``dry_run=True`` tidak ada file/record yang dihapus — hanya laporan.
    """
    report = _new_report(dry_run)
    grace = timedelta(hours=config.CLEANUP_ORPHAN_GRACE_HOURS).total_seconds()
    cutoff_ts = datetime.utcnow().timestamp() - grace
    db = SessionLocal()
    try:
        active_ids = _active_stream_ids(db)
        _clean_error_videos(db, report, dry_run)
        _clean_orphan_videos(db, report, dry_run, cutoff_ts)
        _clean_orphan_thumbnails(db, report, dry_run, cutoff_ts)
        _clean_orphan_playlist_files(db, report, dry_run, cutoff_ts, active_ids)
        _clean_orphan_logs(db, report, dry_run)
        _clean_temp_dirs(report, dry_run, cutoff_ts)
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(f"kesalahan tak terduga: {exc}")
    finally:
        db.close()
    report["finished_at"] = datetime.utcnow().isoformat() + "Z"
    report["total_items"] = sum(c["count"] for c in report["categories"].values())
    if not dry_run:
        with _lock:
            global _last_report
            _last_report = report
    return report


def last_report() -> dict | None:
    with _lock:
        return _last_report
