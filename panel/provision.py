"""Provisioning instance: port unik, proses PM2, site Caddy (SSL otomatis)."""
import json
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

import requests

from . import config, db

NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?$")
DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$")


def valid_name(name: str) -> bool:
    return bool(NAME_RE.fullmatch(name or ""))


def valid_domain(domain: str) -> bool:
    return bool(DOMAIN_RE.fullmatch(domain or ""))


def _run(cmd: list[str], timeout: int = 60) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except Exception as exc:
        return 1, str(exc)


def pm2_available() -> bool:
    return bool(shutil.which(config.PM2_BIN))


def caddy_available() -> bool:
    return bool(shutil.which("caddy"))


def uvicorn_available() -> bool:
    return Path(config.UVICORN_BIN).exists()


# --- port ---------------------------------------------------------------------
def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def allocate_port() -> int:
    used = db.used_ports()
    port = config.PORT_BASE
    while port in used or not _port_free(port):
        port += 1
        if port > config.PORT_BASE + 500:
            raise RuntimeError("Tidak ada port kosong untuk instance baru.")
    return port


# --- PM2 ----------------------------------------------------------------------
def pm2_name(name: str) -> str:
    return f"{config.APP_PREFIX}{name}"


def _ecosystem_file(name: str) -> Path:
    return config.ECO_DIR / f"{name}.config.js"


def _write_ecosystem(name: str, domain: str, port: int,
                     inst: dict | None = None) -> Path:
    """File konfigurasi PM2 per instance — env dibekukan di sini supaya
    restart/pm2 resurrect selalu memakai data dir & domain yang benar.
    `inst` = baris instance (tipe + kredensial YT); bila None dibaca dari DB.
    Tanpa domain (instance "biasa" via IP:port) -> bind 0.0.0.0; dengan domain
    -> bind 127.0.0.1 karena akses lewat reverse-proxy Caddy."""
    data_dir = config.INSTANCES_DIR / name / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    if inst is None:
        inst = db.find_instance(name=name) or {}
    yt_on = (inst.get("instance_type") or "biasa") == "yt"
    host = "127.0.0.1" if domain else "0.0.0.0"
    eco = _ecosystem_file(name)
    eco.write_text(f"""// Auto-generated oleh Streambos Panel — jangan edit manual.
module.exports = {{
  apps: [{{
    name: {json.dumps(pm2_name(name))},
    script: {json.dumps(config.UVICORN_BIN)},
    args: 'app.main:app --host {host} --port {port}',
    interpreter: 'none',
    cwd: {json.dumps(str(config.BASE_DIR))},
    autorestart: true,
    max_restarts: 100,
    restart_delay: 3000,
    min_uptime: 5000,
    kill_timeout: 12000,
    watch: false,
    env: {{
      PYTHONUNBUFFERED: '1',
      STREAMBOS_DATA_DIR: {json.dumps(str(data_dir))},
      PUBLIC_URL: {json.dumps(f"https://{domain}" if domain else "")},
      YOUTUBE_API_ENABLED: '{"1" if yt_on else "0"}',
      YOUTUBE_CLIENT_ID: {json.dumps((inst.get("yt_client_id") or "") if yt_on else "")},
      YOUTUBE_CLIENT_SECRET: {json.dumps((inst.get("yt_client_secret") or "") if yt_on else "")},
    }},
  }}],
}};
""", encoding="utf-8")
    return eco


def pm2_start(name: str, domain: str, port: int,
              inst: dict | None = None) -> tuple[bool, str]:
    eco = _write_ecosystem(name, domain, port, inst)
    rc, out = _run([config.PM2_BIN, "start", str(eco)], timeout=90)
    _run([config.PM2_BIN, "save"], timeout=30)
    return rc == 0, out


def pm2_restart(name: str, domain: str, port: int) -> tuple[bool, str]:
    """Restart dengan env terbaru (dipakai saat domain diganti)."""
    _write_ecosystem(name, domain, port)
    rc, out = _run([config.PM2_BIN, "restart", pm2_name(name), "--update-env"],
                   timeout=90)
    _run([config.PM2_BIN, "save"], timeout=30)
    return rc == 0, out


def pm2_action(name: str, action: str) -> tuple[bool, str]:
    """action: stop | start | restart | delete (nama proses pm2 penuh)."""
    rc, out = _run([config.PM2_BIN, action, name], timeout=90)
    if action == "delete":
        _run([config.PM2_BIN, "save"], timeout=30)
    return rc == 0, out


def pm2_statuses() -> dict[str, dict]:
    """Map nama proses pm2 -> {status, uptime_ms, restarts, memory}."""
    res = {}
    for p in pm2_processes():
        res[p["name"]] = {
            "status": p["status"],
            "uptime_ms": p["uptime_ms"],
            "restarts": p["restarts"],
            "memory": p["memory"],
            "cpu": p["cpu"],
        }
    return res


def pm2_processes() -> list[dict]:
    """Info lengkap semua proses pm2: nama, status, args, cwd, env."""
    rc, out = _run([config.PM2_BIN, "jlist"], timeout=30)
    if rc != 0 or not out:
        return []
    try:
        procs = json.loads(out)
    except Exception:
        return []
    res = []
    for p in procs:
        env2 = p.get("pm2_env") or {}
        mon = p.get("monit") or {}
        res.append({
            "name": p.get("name", ""),
            "status": env2.get("status", ""),
            "uptime_ms": env2.get("pm_uptime", 0),
            "restarts": env2.get("restart_time", 0),
            "memory": mon.get("memory", 0),
            "cpu": mon.get("cpu", 0),
            "cwd": env2.get("pm_cwd", ""),
            "args": env2.get("args") or [],
            "env": env2.get("env") or {},
        })
    return res


def proc_port(proc: dict) -> int:
    """Ekstrak --port dari args proses uvicorn (fallback env PORT)."""
    args = proc.get("args") or []
    if isinstance(args, str):
        args = args.split()
    for i, a in enumerate(args):
        a = str(a)
        val = None
        if a == "--port" and i + 1 < len(args):
            val = args[i + 1]
        elif a.startswith("--port="):
            val = a.split("=", 1)[1]
        if val is not None:
            try:
                return int(val)
            except (TypeError, ValueError):
                pass
    try:
        return int(proc.get("env", {}).get("PORT") or 0)
    except (TypeError, ValueError):
        return 0


def adoptable() -> list[dict]:
    """Proses pm2 streambos* yang online tapi belum terdaftar di panel.db —
    kandidat adopsi (mis. app lawas yang dulunya dijalankan via deploy.sh).
    Secret env (YOUTUBE_CLIENT_SECRET) sengaja TIDAK ikut dikembalikan."""
    rows = db.list_instances()
    used_ports = {i["port"] for i in rows}
    managed = {pm2_name(i["name"]) for i in rows}
    out = []
    for p in pm2_processes():
        n = p.get("name", "")
        if n != "streambos" and not n.startswith(config.APP_PREFIX):
            continue
        if n == "streambos-panel" or n in managed:
            continue
        if p.get("status") != "online":
            continue
        port = proc_port(p)
        if port and port in used_ports:
            continue
        env = p.get("env") or {}
        cwd = p.get("cwd") or ""
        sug = n[len(config.APP_PREFIX):] if n.startswith(config.APP_PREFIX) else "utama"
        base, i = (sug or "utama"), 2
        while db.find_instance(name=sug):
            sug, i = f"{base}-{i}", i + 1
        out.append({
            "pm2_name": n,
            "port": port,
            "cwd": cwd,
            "data_dir": env.get("STREAMBOS_DATA_DIR") or str(Path(cwd) / "data"),
            "yt_enabled": env.get("YOUTUBE_API_ENABLED", "1")
                          not in ("0", "false", "False", "no"),
            "suggested_name": sug,
        })
    return out


def pm2_logs(name: str, lines: int = 150) -> str:
    """Baca tail file log pm2 (bukan streaming)."""
    out = []
    for kind in ("error", "out"):
        f = config.PM2_LOGS / f"{name}-{kind}.log"
        if f.exists():
            try:
                tail = f.read_text(errors="replace").splitlines()[-lines:]
                out.append(f"===== {kind} =====\n" + "\n".join(tail))
            except Exception as exc:
                out.append(f"===== {kind} =====\n(gagal membaca: {exc})")
    return "\n\n".join(out) or "(belum ada log)"


# --- Caddy --------------------------------------------------------------------
def ensure_caddy_import() -> None:
    """Tambahkan satu baris import ke Caddyfile utama (idempotent)."""
    config.CADDY_DIR.mkdir(parents=True, exist_ok=True)
    line = f"import {config.CADDY_DIR}/*.caddy"
    config.CADDYFILE.parent.mkdir(parents=True, exist_ok=True)
    if not config.CADDYFILE.exists():
        config.CADDYFILE.write_text(line + "\n", encoding="utf-8")
        return
    body = config.CADDYFILE.read_text(encoding="utf-8")
    for ln in body.splitlines():
        s = ln.strip()
        if s and not s.startswith("#") and "streambos-instances" in s and "import" in s:
            return
    with config.CADDYFILE.open("a", encoding="utf-8") as fh:
        fh.write(f"\n# Streambos Panel — instance sites\n{line}\n")


def _caddy_block(domain: str, port: int) -> str:
    return f"""{domain} {{
\treverse_proxy 127.0.0.1:{port}
\tencode zstd gzip
\theader {{
\t\tX-Content-Type-Options nosniff
\t\tX-Frame-Options DENY
\t\tReferrer-Policy strict-origin-when-cross-origin
\t\t-Server
\t}}
}}
"""


def _short_err(out: str) -> str:
    """Ambil baris 'Error: ...' dari output caddy yang verbose (JSON logs)."""
    for ln in reversed(out.splitlines()):
        s = ln.strip()
        if s.lower().startswith("error"):
            return s
    return out.strip()[-300:]


def _caddy_reload() -> tuple[bool, str]:
    """Validasi lalu reload; validasi gagal -> konfigurasi aktif tak tersentuh."""
    rc_v, out_v = _run(["caddy", "validate", "--config", str(config.CADDYFILE)],
                       timeout=60)
    if rc_v != 0:
        return False, f"caddy validate gagal: {_short_err(out_v)}"
    if shutil.which("systemctl"):
        rc, out = _run(["systemctl", "reload", "caddy"], timeout=60)
        if rc == 0:
            return True, ""
    rc, out = _run(["caddy", "reload", "--config", str(config.CADDYFILE)],
                   timeout=60)
    if rc != 0:
        rc, out = _run(["caddy", "start", "--config", str(config.CADDYFILE)],
                       timeout=60)
    return rc == 0, _short_err(out)


def write_site(file_stem: str, domain: str, port: int) -> tuple[bool, str]:
    """Tulis <stem>.caddy berisi `domain -> 127.0.0.1:port`, lalu reload.
    Bila validasi gagal, file dikembalikan/dihapus agar tidak meracuni
    reload berikutnya. SSL Let's Encrypt terbit otomatis setelah DNS benar."""
    f = config.CADDY_DIR / f"{file_stem}.caddy"
    try:
        old = f.read_text(encoding="utf-8") if f.exists() else None
    except Exception:
        old = None
    try:
        ensure_caddy_import()
        f.write_text(_caddy_block(domain, port), encoding="utf-8")
    except Exception as exc:
        return False, f"gagal menulis site Caddy: {exc}"
    ok, msg = _caddy_reload()
    if not ok:
        # Kembalikan isi lama (atau hapus file baru) lalu restore config aktif.
        try:
            f.write_text(old, encoding="utf-8") if old is not None \
                else f.unlink(missing_ok=True)
        except Exception:
            pass
        _caddy_reload()
    return ok, msg


def site_file_domains() -> dict[str, str]:
    """Map domain -> nama stem file site di CADDY_DIR (panel + semua instance)."""
    out = {}
    try:
        for f in config.CADDY_DIR.glob("*.caddy"):
            head = f.read_text(encoding="utf-8").lstrip().split(None, 1)[0]
            if head:
                out[head.lower()] = f.stem
    except Exception:
        pass
    return out


def remove_site(file_stem: str) -> tuple[bool, str]:
    try:
        (config.CADDY_DIR / f"{file_stem}.caddy").unlink(missing_ok=True)
    except Exception as exc:
        return False, str(exc)
    return _caddy_reload()


def caddy_configured_domains() -> set[str]:
    """Domain yang sudah punya blok di Caddyfile utama (mis. ditambah deploy.sh)
    — mencegah double-block yang membuat validate gagal."""
    try:
        body = config.CADDYFILE.read_text(encoding="utf-8")
    except Exception:
        return set()
    return {ln.split()[0].strip("{}")
            for ln in body.splitlines()
            if ln.strip() and not ln.strip().startswith(("#", "import"))}


# --- DNS ----------------------------------------------------------------------
def public_ip() -> str:
    try:
        r = requests.get("https://api.ipify.org", timeout=5)
        return r.text.strip() if r.ok else ""
    except Exception:
        return ""


_ip_cache = {"ip": "", "at": 0.0}


def public_ip_cached() -> str:
    """IP publik dengan cache 5 menit — dipakai untuk URL instance tanpa domain."""
    now = time.time()
    if not _ip_cache["ip"] or now - _ip_cache["at"] > 300:
        _ip_cache["ip"] = public_ip()
        _ip_cache["at"] = now
    return _ip_cache["ip"]


def dns_check(domain: str) -> dict:
    dom_ip = ""
    try:
        dom_ip = socket.gethostbyname(domain)
    except Exception:
        pass
    srv_ip = public_ip()
    return {
        "domain_ip": dom_ip,
        "server_ip": srv_ip,
        "resolved": bool(dom_ip),
        "match": bool(dom_ip and srv_ip and dom_ip == srv_ip),
    }
