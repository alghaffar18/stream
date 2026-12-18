"""Statistik server: bandwidth upload/download + CPU + storage real-time.

Mbps & %CPU dihitung dari delta antar-pemanggilan (dibaca dari /proc). Storage
dibaca dari partisi tempat data aplikasi berada (shutil.disk_usage). Karena
aplikasi single-user, satu sampel global sudah cukup akurat untuk ditampilkan di
UI yang melakukan polling berkala.
"""
import os
import shutil
import threading
import time

from fastapi import APIRouter, Depends

from .. import config, models, security, youtube_api
from ..database import get_db
from ..stream_manager import manager

router = APIRouter(prefix="/api/stats", tags=["stats"])

_lock = threading.Lock()
_last = {"t": None, "tx": 0, "rx": 0, "cpu_total": 0, "cpu_idle": 0}


def _read_net_bytes():
    """Total byte tx (upload) & rx (download) seluruh interface kecuali loopback."""
    tx = rx = 0
    try:
        with open("/proc/net/dev", "r", encoding="utf-8") as fh:
            for line in fh.readlines()[2:]:
                name, _, rest = line.partition(":")
                name = name.strip()
                if not name or name == "lo" or name.startswith(("docker", "veth", "br-")):
                    continue
                cols = rest.split()
                if len(cols) >= 9:
                    rx += int(cols[0])
                    tx += int(cols[8])
    except Exception:
        pass
    return tx, rx


def _read_cpu_times():
    """(total, idle) jiffies agregat dari baris 'cpu' pertama /proc/stat."""
    try:
        with open("/proc/stat", "r", encoding="utf-8") as fh:
            parts = fh.readline().split()
        if parts and parts[0] == "cpu":
            nums = [int(x) for x in parts[1:]]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)  # idle + iowait
            return sum(nums), idle
    except Exception:
        pass
    return 0, 0


def _disk_usage():
    """Pemakaian storage partisi tempat data aplikasi berada."""
    try:
        usage = shutil.disk_usage(str(config.DATA_DIR))
        pct = (usage.used / usage.total * 100) if usage.total else 0.0
        return usage.used, usage.total, pct
    except Exception:
        return 0, 0, 0.0


def _mem_usage():
    """(used, total, pct) RAM dari /proc/meminfo: MemTotal - MemAvailable."""
    try:
        info = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if parts and parts[0] in ("MemTotal:", "MemAvailable:"):
                    info[parts[0]] = int(parts[1]) * 1024  # kB -> byte
        total = info.get("MemTotal:", 0)
        used = max(0, total - info.get("MemAvailable:", 0))
        pct = (used / total * 100) if total else 0.0
        return used, total, pct
    except Exception:
        return 0, 0, 0.0


@router.get("")
def get_stats(db=Depends(get_db), user=Depends(security.get_current_user)):
    now = time.time()
    tx, rx = _read_net_bytes()
    cpu_total, cpu_idle = _read_cpu_times()
    up_mbps = down_mbps = 0.0
    cpu_percent = 0.0
    with _lock:
        if _last["t"] is not None:
            dt = now - _last["t"]
            if dt > 0.2:
                up_mbps = max(0.0, (tx - _last["tx"]) * 8 / dt / 1_000_000)
                down_mbps = max(0.0, (rx - _last["rx"]) * 8 / dt / 1_000_000)
            dt_total = cpu_total - _last["cpu_total"]
            dt_idle = cpu_idle - _last["cpu_idle"]
            if dt_total > 0:
                cpu_percent = max(0.0, min(100.0, (dt_total - dt_idle) / dt_total * 100))
        _last["t"] = now
        _last["tx"] = tx
        _last["rx"] = rx
        _last["cpu_total"] = cpu_total
        _last["cpu_idle"] = cpu_idle

    disk_used, disk_total, disk_percent = _disk_usage()
    mem_used, mem_total, mem_percent = _mem_usage()

    streams = db.query(models.Stream).all()
    live = sum(1 for s in streams if manager.runtime_info(s.id)["live"])
    quota_used = youtube_api.quota_today()
    return {
        "upload_mbps": round(up_mbps, 2),
        "download_mbps": round(down_mbps, 2),
        "cpu_percent": round(cpu_percent, 1),
        "cpu_cores": os.cpu_count() or 1,
        "mem_used": mem_used,
        "mem_total": mem_total,
        "mem_percent": round(mem_percent, 1),
        "disk_used": disk_used,
        "disk_total": disk_total,
        "disk_percent": round(disk_percent, 1),
        "live_streams": live,
        "total_streams": len(streams),
        # Kuota YouTube API hari ini (dihitung dari biaya tiap call yang
        # aplikasi lakukan; reset 00:00 Pacific Time seperti di Google).
        "yt_quota_used": quota_used,
        "yt_quota_limit": config.YOUTUBE_QUOTA_DAILY,
        "yt_quota_percent": round(quota_used / config.YOUTUBE_QUOTA_DAILY * 100, 1)
        if config.YOUTUBE_QUOTA_DAILY else 0.0,
        # True bila Google sudah membalas quotaExceeded hari ini — API berhenti
        # dipanggil sampai reset 00:00 Pacific (circuit breaker).
        "yt_quota_blocked": youtube_api.quota_blocked_for(
            youtube_api.get_settings(db)),
    }
