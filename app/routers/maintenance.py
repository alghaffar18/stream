"""Router pemeliharaan (housekeeping): preview & jalankan pembersihan manual.

Pembersihan otomatis dijadwalkan di scheduler; endpoint ini memungkinkan
pengguna melihat pratinjau (dry-run), menjalankan pembersihan seketika, dan
membaca laporan/konfigurasi terakhir dari UI.
"""
from fastapi import APIRouter, Depends

from .. import cleanup, config, security

router = APIRouter(prefix="/api/maintenance", tags=["maintenance"])


def _config_info() -> dict:
    return {
        "enabled": config.CLEANUP_ENABLED,
        "interval_minutes": config.CLEANUP_INTERVAL_MINUTES,
        "error_retention_hours": config.CLEANUP_ERROR_RETENTION_HOURS,
        "orphan_grace_hours": config.CLEANUP_ORPHAN_GRACE_HOURS,
    }


@router.get("/cleanup/status")
def cleanup_status(user=Depends(security.get_current_user)):
    """Konfigurasi housekeeping + laporan pembersihan terakhir (bila ada)."""
    return {"config": _config_info(), "last_report": cleanup.last_report()}


@router.get("/cleanup/preview")
def cleanup_preview(user=Depends(security.get_current_user)):
    """Pratinjau tanpa menghapus apa pun (dry-run)."""
    return {"config": _config_info(), "report": cleanup.run_cleanup(dry_run=True)}


@router.post("/cleanup/run")
def cleanup_run(user=Depends(security.get_current_user)):
    """Jalankan pembersihan sekarang (aman untuk stream/jadwal yang aktif)."""
    return {"config": _config_info(), "report": cleanup.run_cleanup(dry_run=False)}
