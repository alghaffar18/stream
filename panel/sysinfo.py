"""Info server (Mbps/CPU/RAM/storage) + kuota YouTube per-instance untuk Panel.

Metrik server dibaca dari /proc — Mbps & %CPU dari delta antar-panggilan
(satu sampel global cukup: UI melakukan polling berkala). Kuota tiap instance
dibaca langsung dari SQLite instance secara READ-ONLY — tabel quota_usage
memakai day='YYYY-MM-DD' atau 'YYYY-MM-DD@client_id' (Pacific Time), sehingga
penggunaan project OAuth berbeda bisa ditampilkan terpisah per instance.
"""
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_PT = ZoneInfo("America/Los_Angeles")          # hari kuota Google = Pacific Time
QUOTA_DAILY = int(os.getenv("YT_QUOTA_DAILY", "10000"))

_lock = threading.Lock()
_last = {"t": None, "tx": 0, "rx": 0, "cpu_total": 0, "cpu_idle": 0}


def _net_bytes() -> tuple[int, int]:
    """Total byte tx & rx seluruh interface fisik (skip loopback/virtual)."""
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


def _cpu_times() -> tuple[int, int]:
    try:
        with open("/proc/stat", "r", encoding="utf-8") as fh:
            parts = fh.readline().split()
        if parts and parts[0] == "cpu":
            nums = [int(x) for x in parts[1:]]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            return sum(nums), idle
    except Exception:
        pass
    return 0, 0


def _mem_usage() -> tuple[int, int, float]:
    try:
        info = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if parts and parts[0] in ("MemTotal:", "MemAvailable:"):
                    info[parts[0]] = int(parts[1]) * 1024
        total = info.get("MemTotal:", 0)
        used = max(0, total - info.get("MemAvailable:", 0))
        return used, total, (used / total * 100) if total else 0.0
    except Exception:
        return 0, 0, 0.0


def system_stats(data_dir: Path) -> dict:
    """Snapshot metrik server — dipanggil berkala oleh polling UI panel."""
    now = time.time()
    tx, rx = _net_bytes()
    cpu_total, cpu_idle = _cpu_times()
    up = down = cpu_pct = 0.0
    with _lock:
        if _last["t"] is not None:
            dt = now - _last["t"]
            if dt > 0.2:
                up = max(0.0, (tx - _last["tx"]) * 8 / dt / 1_000_000)
                down = max(0.0, (rx - _last["rx"]) * 8 / dt / 1_000_000)
            d_total = cpu_total - _last["cpu_total"]
            d_idle = cpu_idle - _last["cpu_idle"]
            if d_total > 0:
                cpu_pct = max(0.0, min(100.0, (d_total - d_idle) / d_total * 100))
        _last.update(t=now, tx=tx, rx=rx, cpu_total=cpu_total, cpu_idle=cpu_idle)

    try:
        usage = shutil.disk_usage(str(data_dir))
        disk = (usage.used, usage.total,
                usage.used / usage.total * 100 if usage.total else 0.0)
    except Exception:
        disk = (0, 0, 0.0)
    mem_used, mem_total, mem_pct = _mem_usage()
    return {
        "upload_mbps": round(up, 2),
        "download_mbps": round(down, 2),
        "cpu_percent": round(cpu_pct, 1),
        "cpu_cores": os.cpu_count() or 1,
        "mem_used": mem_used, "mem_total": mem_total,
        "mem_percent": round(mem_pct, 1),
        "disk_used": disk[0], "disk_total": disk[1],
        "disk_percent": round(disk[2], 1),
    }


def instance_quota(data_dir: Path) -> dict | None:
    """Kuota YouTube terpakai hari ini (Pacific) dari DB instance — read-only.

    Return {used, limit, projects:{client_tail:units}}; None bila DB belum
    ada/tak terbaca (instance belum pernah jalan atau dihapus)."""
    dbfile = Path(data_dir) / "streambos.db"
    if not dbfile.exists():
        return None
    today = datetime.now(_PT).strftime("%Y-%m-%d")
    try:
        conn = sqlite3.connect(f"file:{dbfile}?mode=ro", uri=True, timeout=2)
        try:
            rows = conn.execute(
                "SELECT day, units FROM quota_usage WHERE day LIKE ?",
                (today + "%",)).fetchall()
        finally:
            conn.close()
    except Exception:
        return None
    projects: dict[str, int] = {}
    total = 0
    for day, units in rows:
        client = day.split("@", 1)[1] if "@" in day else ""
        tail = ("…" + client[-6:]) if client else "default"
        u = int(units or 0)
        projects[tail] = projects.get(tail, 0) + u
        total += u
    return {"used": total, "limit": QUOTA_DAILY, "projects": projects}
