"""Streambos Panel — API + UI untuk membuat/mengelola instance per subdomain.

Setiap instance = proses PM2 sendiri (port unik, data dir sendiri) + blok site
Caddy sendiri sehingga SSL Let's Encrypt terbit otomatis. Wizard YouTube API
dilakukan di dalam web UI masing-masing instance (sudah ada di Streambos).
"""
import shutil
import time
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, auth, config, db, provision, sysinfo


class SetupIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=128)


class LoginIn(BaseModel):
    username: str
    password: str


class InstanceIn(BaseModel):
    name: str = Field(min_length=2, max_length=30)
    domain: str | None = None             # kosong = akses via IP:port (biasa)
    instance_type: str | None = None      # 'biasa' | 'yt' (None = jangan ubah)
    yt_client_id: str | None = None
    yt_client_secret: str | None = None


class ActionIn(BaseModel):
    action: str  # start | stop | restart | retry_caddy


class AdoptIn(BaseModel):
    pm2_name: str
    name: str = Field(min_length=2, max_length=30)
    domain: str | None = None


class SettingsIn(BaseModel):
    panel_domain: str = ""


app = FastAPI(title="Streambos Panel", version=__version__)
db.init()


def _instance_dict(row: dict, statuses: dict, dns: bool = False) -> dict:
    pm2name = provision.pm2_name(row["name"])
    st = statuses.get(pm2name) or {}
    itype = row.get("instance_type") or "biasa"
    domain = row.get("domain") or ""
    url = (f"https://{domain}" if domain
           else f"http://{provision.public_ip_cached() or 'IP_SERVER'}:{row['port']}")
    out = {
        "id": row["id"],
        "name": row["name"],
        "domain": domain,
        "port": row["port"],
        "url": url,
        "caddy_ok": bool(row["caddy_ok"]),
        "created_at": row["created_at"],
        "instance_type": itype,
        # client_id aman ditampilkan; secret tidak pernah dikirim ke UI.
        "yt_client_id": row.get("yt_client_id") or "",
        "has_yt_secret": bool((row.get("yt_client_secret") or "").strip()),
        "redirect_uri": (f"https://{domain}/api/youtube/oauth/callback"
                         if itype == "yt" and domain else ""),
        # Kuota YouTube hari ini dibaca dari SQLite instance (read-only).
        "quota": sysinfo.instance_quota(
            config.INSTANCES_DIR / row["name"] / "data"),
        "pm2": st,
    }
    if dns:
        out["dns"] = provision.dns_check(domain) if domain else None
    return out


# --- setup & login -------------------------------------------------------------
@app.get("/api/setup")
def setup_status():
    return {"needs_setup": db.get_admin() is None, "version": __version__}


@app.post("/api/setup")
def do_setup(payload: SetupIn):
    if db.get_admin() is not None:
        raise HTTPException(400, "Admin sudah dibuat.")
    db.create_admin(payload.username.strip(), auth.hash_password(payload.password))
    return {"token": auth.create_token()}


@app.post("/api/login")
def login(payload: LoginIn):
    adm = db.get_admin()
    if not adm or adm["username"] != payload.username.strip() or \
            not auth.verify_password(payload.password, adm["password_hash"]):
        raise HTTPException(401, "Username atau password salah.")
    return {"token": auth.create_token()}


# --- environment ---------------------------------------------------------------
@app.get("/api/env")
def env(_=Depends(auth.require_admin)):
    """Kesiapan lingkungan: pm2/caddy/uvicorn + domain panel + IP publik."""
    return {
        "pm2": provision.pm2_available(),
        "caddy": provision.caddy_available(),
        "uvicorn": provision.uvicorn_available(),
        "panel_domain": db.get_setting("panel_domain"),
        "server_ip": provision.public_ip(),
        "port_base": config.PORT_BASE,
        "instances_dir": str(config.INSTANCES_DIR),
    }


def _domain_owner(domain: str) -> str:
    """Siapa pemilik domain: 'panel', 'instance:<nama>', 'site:<stem>', atau ''."""
    if domain and domain == db.get_setting("panel_domain"):
        return "panel"
    inst = db.find_instance(domain=domain)
    if inst:
        return f"instance:{inst['name']}"
    stem = provision.site_file_domains().get(domain)
    if stem:
        return f"site:{stem}"
    return ""


@app.post("/api/settings")
def save_settings(payload: SettingsIn, _=Depends(auth.require_admin)):
    dom = payload.panel_domain.strip().lower()
    if dom:
        if not provision.valid_domain(dom):
            raise HTTPException(400, "Domain panel tidak valid.")
        if not provision.caddy_available():
            raise HTTPException(400, "Caddy belum terpasang di server.")
        owner = _domain_owner(dom)
        if owner and owner != "panel":
            raise HTTPException(409, f"Domain sudah dipakai oleh {owner}.")
        ok, msg = provision.write_site("panel", dom, config.PANEL_PORT)
        if not ok:
            raise HTTPException(500, f"Gagal menulis site panel: {msg}")
        db.set_setting("panel_domain", dom)
    else:
        db.set_setting("panel_domain", "")
        if provision.caddy_available():
            provision.remove_site("panel")
    return {"panel_domain": dom}


@app.get("/api/dns-check")
def dns_check(domain: str, _=Depends(auth.require_admin)):
    if not provision.valid_domain(domain):
        raise HTTPException(400, "Domain tidak valid.")
    return provision.dns_check(domain)


# --- system --------------------------------------------------------------------
@app.get("/api/system")
def system(_=Depends(auth.require_admin)):
    """Metrik server: Mbps, CPU, RAM, storage — realtime dari /proc."""
    return sysinfo.system_stats(config.INSTANCES_DIR)


# --- instances -----------------------------------------------------------------
@app.get("/api/instances")
def list_instances(_=Depends(auth.require_admin)):
    st = provision.pm2_statuses()
    return {"instances": [_instance_dict(r, st) for r in db.list_instances()]}


@app.post("/api/instances")
def create_instance(payload: InstanceIn, _=Depends(auth.require_admin)):
    name = payload.name.strip().lower()
    domain = (payload.domain or "").strip().lower()
    if not provision.valid_name(name):
        raise HTTPException(400, "Nama instance: huruf kecil/angka/strip, 2-30 karakter.")
    itype = (payload.instance_type or "biasa").strip().lower()
    if itype not in ("biasa", "yt"):
        raise HTTPException(400, "Tipe instance tidak dikenal (biasa / yt).")
    if itype == "yt" and not domain:
        raise HTTPException(400, "Instance YouTube API wajib subdomain — redirect "
                                 "OAuth Google harus memakai HTTPS.")
    if domain:
        if not provision.valid_domain(domain):
            raise HTTPException(400, "Domain tidak valid (mis. tv2.example.com).")
        owner = _domain_owner(domain)
        if owner:
            raise HTTPException(409, f"Domain sudah dipakai oleh {owner}.")
        if domain in provision.caddy_configured_domains():
            raise HTTPException(409, "Domain sudah dipakai site lain di Caddyfile.")
    if db.find_instance(name=name):
        raise HTTPException(409, "Nama instance sudah dipakai.")
    if not provision.pm2_available():
        raise HTTPException(500, "PM2 tidak ditemukan di server.")
    if not provision.uvicorn_available():
        raise HTTPException(500, ".venv/uvicorn belum ada — jalankan deploy.sh dulu.")

    cid = (payload.yt_client_id or "").strip()
    csec = (payload.yt_client_secret or "").strip()
    if itype == "yt" and (not cid or not csec):
        raise HTTPException(400, "Instance YouTube API wajib Client ID & Client Secret "
                                 "(dari Google Cloud Console).")

    port = provision.allocate_port()
    # Teruskan tipe+kredensial secara eksplisit — baris DB belum ditulis di sini.
    inst_env = {"instance_type": itype, "yt_client_id": cid, "yt_client_secret": csec}
    ok, out = provision.pm2_start(name, domain, port, inst_env)
    if not ok:
        raise HTTPException(500, f"PM2 gagal menjalankan instance: {out[:300]}")

    caddy_ok, caddy_msg = (False, "Tanpa domain — akses via IP:port.")
    if domain:
        caddy_ok, caddy_msg = (False, "Caddy belum terpasang — domain belum aktif.")
        if provision.caddy_available():
            caddy_ok, caddy_msg = provision.write_site(name, domain, port)
    inst_id = db.add_instance(name, domain or None, port, caddy_ok, itype, cid, csec)

    row = db.get_instance(inst_id)
    return {
        "instance": _instance_dict(row, provision.pm2_statuses()),
        "caddy_ok": caddy_ok,
        "caddy_msg": caddy_msg,
        "dns": provision.dns_check(domain),
    }


@app.post("/api/instances/{inst_id}/action")
def instance_action(inst_id: int, payload: ActionIn, _=Depends(auth.require_admin)):
    row = db.get_instance(inst_id)
    if not row:
        raise HTTPException(404, "Instance tidak ditemukan.")
    pm2name = provision.pm2_name(row["name"])
    act = payload.action
    if act in ("start", "stop", "restart"):
        cmd = "start" if act == "start" else act
        if act == "start":
            ok, out = provision.pm2_start(row["name"], row["domain"], row["port"])
        else:
            ok, out = provision.pm2_action(pm2name, cmd)
        if not ok:
            raise HTTPException(500, f"pm2 {act} gagal: {out[:300]}")
        return {"ok": True}
    if act == "retry_caddy":
        if not provision.caddy_available():
            raise HTTPException(400, "Caddy belum terpasang.")
        ok, msg = provision.write_site(row["name"], row["domain"], row["port"])
        db.update_instance(inst_id, caddy_ok=ok)
        return {"ok": ok, "msg": msg}
    raise HTTPException(400, "Aksi tidak dikenal.")


@app.patch("/api/instances/{inst_id}")
def update_domain(inst_id: int, payload: InstanceIn, _=Depends(auth.require_admin)):
    """Ubah domain / tipe / kredensial YouTube instance. Field yang None di payload
    tidak diubah. Setelah update: site Caddy + proses di-restart dgn env baru."""
    row = db.get_instance(inst_id)
    if not row:
        raise HTTPException(404, "Instance tidak ditemukan.")
    name = row["name"]
    domain = (payload.domain or "").strip().lower()
    if name != payload.name.strip().lower():
        raise HTTPException(400, "Nama instance tidak bisa diganti.")
    if domain and not provision.valid_domain(domain):
        raise HTTPException(400, "Domain tidak valid.")
    if domain:
        owner = _domain_owner(domain)
        if owner and owner != f"instance:{name}":
            raise HTTPException(409, f"Domain sudah dipakai oleh {owner}.")

    fields: dict = {}
    if payload.instance_type is not None:
        it = payload.instance_type.strip().lower()
        if it not in ("biasa", "yt"):
            raise HTTPException(400, "Tipe instance tidak dikenal (biasa / yt).")
        fields["instance_type"] = it
    if payload.yt_client_id is not None:
        fields["yt_client_id"] = payload.yt_client_id.strip()
    if payload.yt_client_secret is not None and payload.yt_client_secret.strip():
        fields["yt_client_secret"] = payload.yt_client_secret.strip()

    # Bila hasil akhir tipe='yt', domain + kredensial efektif wajib lengkap.
    new_type = fields.get("instance_type", row.get("instance_type") or "biasa")
    eff_cid = fields.get("yt_client_id", row.get("yt_client_id") or "")
    eff_sec = fields.get("yt_client_secret", row.get("yt_client_secret") or "")
    if new_type == "yt" and not domain:
        raise HTTPException(400, "Tipe YouTube API wajib subdomain (redirect OAuth HTTPS).")
    if new_type == "yt" and (not eff_cid or not eff_sec):
        raise HTTPException(400, "Tipe YouTube API wajib Client ID & Client Secret.")

    old_domain = row.get("domain") or ""
    caddy_ok = row["caddy_ok"]
    if domain != old_domain and provision.caddy_available():
        if old_domain:
            provision.remove_site(name)
        caddy_ok = False
        if domain:
            caddy_ok, msg = provision.write_site(name, domain, row["port"])
            if not caddy_ok:
                raise HTTPException(500, f"Gagal update Caddy: {msg}")
    fields["domain"] = domain or None
    fields["caddy_ok"] = bool(caddy_ok) if domain else False
    # Tulis DB dulu supaya ecosystem yang digenerate membawa env terbaru.
    db.update_instance(inst_id, **fields)
    ok, out = provision.pm2_restart(name, domain, row["port"])
    if not ok:
        raise HTTPException(500, f"Restart gagal: {out[:300]}")
    return {"ok": True, "caddy_ok": bool(fields["caddy_ok"])}


@app.delete("/api/instances/{inst_id}")
def delete_instance(inst_id: int, delete_data: bool = False,
                    _=Depends(auth.require_admin)):
    row = db.get_instance(inst_id)
    if not row:
        raise HTTPException(404, "Instance tidak ditemukan.")
    provision.pm2_action(provision.pm2_name(row["name"]), "delete")
    (config.ECO_DIR / f"{row['name']}.config.js").unlink(missing_ok=True)
    if row.get("domain") and provision.caddy_available():
        provision.remove_site(row["name"])
    if delete_data:
        shutil.rmtree(config.INSTANCES_DIR / row["name"], ignore_errors=True)
    db.delete_instance(inst_id)
    return {"ok": True}


@app.get("/api/adoptable")
def list_adoptable(_=Depends(auth.require_admin)):
    """Proses streambos* yang berjalan tapi belum terdaftar di panel."""
    return {"processes": provision.adoptable()}


@app.post("/api/adopt")
def adopt_instance(payload: AdoptIn, _=Depends(auth.require_admin)):
    """Daftarkan proses pm2 streambos* yang sudah berjalan sebagai instance panel.
    Data dir proses dipetakan ke instances/<nama>/data via symlink; proses
    dijalankan ulang lewat ecosystem panel (restart sebentar). Secret env
    (mis. YT client secret) disalin dari env proses — tidak lewat browser."""
    name = payload.name.strip().lower()
    domain = (payload.domain or "").strip().lower()
    if not provision.valid_name(name):
        raise HTTPException(400, "Nama instance: huruf kecil/angka/strip, 2-30 karakter.")
    if db.find_instance(name=name):
        raise HTTPException(409, "Nama instance sudah dipakai.")
    if domain:
        if not provision.valid_domain(domain):
            raise HTTPException(400, "Domain tidak valid (mis. tv2.example.com).")
        owner = _domain_owner(domain)
        if owner:
            raise HTTPException(409, f"Domain sudah dipakai oleh {owner}.")
        if domain in provision.caddy_configured_domains():
            raise HTTPException(409, "Domain sudah dipakai site lain di Caddyfile.")

    proc = next((p for p in provision.pm2_processes()
                 if p.get("name") == payload.pm2_name), None)
    if not proc:
        raise HTTPException(404, "Proses PM2 tidak ditemukan (mungkin baru berhenti).")
    port = provision.proc_port(proc)
    if not port:
        raise HTTPException(400, "Port proses tidak terdeteksi.")
    env = proc.get("env") or {}
    data_dir = Path(env.get("STREAMBOS_DATA_DIR") or (Path(proc.get("cwd") or ".") / "data"))
    if not data_dir.exists():
        raise HTTPException(400, f"Data dir proses tidak ditemukan: {data_dir}")

    std_data = config.INSTANCES_DIR / name / "data"
    if data_dir.resolve() != std_data.resolve():
        std_data.parent.mkdir(parents=True, exist_ok=True)
        if std_data.is_symlink():
            if std_data.resolve() != data_dir.resolve():
                raise HTTPException(409, f"{std_data} sudah menunjuk lokasi lain.")
        elif std_data.exists():
            if std_data.is_dir() and not any(std_data.iterdir()):
                std_data.rmdir()
                std_data.symlink_to(data_dir)
            else:
                raise HTTPException(409, f"{std_data} sudah ada dan tidak kosong.")
        else:
            std_data.symlink_to(data_dir)

    yt_on = env.get("YOUTUBE_API_ENABLED", "1") not in ("0", "false", "False", "no")
    inst_env = {
        "instance_type": "yt" if yt_on else "biasa",
        "yt_client_id": env.get("YOUTUBE_CLIENT_ID", ""),
        "yt_client_secret": env.get("YOUTUBE_CLIENT_SECRET", ""),
    }
    provision.pm2_action(payload.pm2_name, "delete")
    ok, out = provision.pm2_start(name, domain, port, inst_env)
    if not ok:
        raise HTTPException(500, f"Proses dilepas tapi gagal start ulang: {out[:300]}")
    caddy_ok, caddy_msg = (False, "")
    if domain:
        if provision.caddy_available():
            caddy_ok, caddy_msg = provision.write_site(name, domain, port)
    inst_id = db.add_instance(name, domain or None, port, caddy_ok,
                              inst_env["instance_type"], inst_env["yt_client_id"],
                              inst_env["yt_client_secret"])
    return {"instance": _instance_dict(db.get_instance(inst_id), provision.pm2_statuses()),
            "caddy_ok": caddy_ok, "caddy_msg": caddy_msg}


@app.get("/api/instances/{inst_id}/logs")
def instance_logs(inst_id: int, _=Depends(auth.require_admin)):
    row = db.get_instance(inst_id)
    if not row:
        raise HTTPException(404, "Instance tidak ditemukan.")
    return {"logs": provision.pm2_logs(provision.pm2_name(row["name"]))}


# --- UI ------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


@app.get("/")
def index():
    f = config.STATIC_DIR / "index.html"
    if not f.exists():
        return JSONResponse({"detail": "UI panel belum tersedia."}, 404)
    return HTMLResponse(f.read_text(encoding="utf-8"))


@app.get("/favicon.ico")
def favicon():
    f = config.STATIC_DIR / "favicon.svg"
    if f.exists():
        return FileResponse(str(f))
    return JSONResponse({}, status_code=204)
