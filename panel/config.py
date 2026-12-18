"""Konfigurasi & path untuk Streambos Panel."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent          # root repo streambos
PANEL_DIR = BASE_DIR / "panel"
STATIC_DIR = PANEL_DIR / "static"
DATA_DIR = Path(os.getenv("PANEL_DATA_DIR", str(BASE_DIR / "panel_data")))
INSTANCES_DIR = Path(os.getenv("STREAMBOS_INSTANCES_DIR", str(BASE_DIR / "instances")))
ECO_DIR = DATA_DIR / "ecosystem"                            # file pm2 per instance
DB_PATH = DATA_DIR / "panel.db"

for _d in (DATA_DIR, INSTANCES_DIR, ECO_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# Port aplikasi panel itu sendiri.
PANEL_PORT = int(os.getenv("PANEL_PORT", "9000"))
# Port pertama yang dialokasikan untuk instance (app utama memakai 8000).
PORT_BASE = int(os.getenv("PANEL_PORT_BASE", "8001"))

UVICORN_BIN = str(BASE_DIR / ".venv" / "bin" / "uvicorn")

# Caddy: tiap instance mendapat file site sendiri di folder ini; Caddyfile utama
# cukup berisi satu baris `import .../streambos-instances/*.caddy`.
CADDYFILE = Path("/etc/caddy/Caddyfile")
CADDY_DIR = Path(os.getenv("PANEL_CADDY_DIR", "/etc/caddy/streambos-instances"))
PANEL_CADDY_FILE = "_panel.caddy"                           # site khusus panel

PM2_BIN = os.getenv("PM2_BIN", "pm2")
PM2_LOGS = Path(os.getenv("PM2_HOME", str(Path.home() / ".pm2"))) / "logs"

APP_PREFIX = "streambos-"                                   # nama proses pm2 instance
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("PANEL_TOKEN_MINUTES", str(60 * 24 * 7)))
JWT_ALGORITHM = "HS256"


def load_secret() -> str:
    env = os.getenv("PANEL_SECRET")
    if env:
        return env
    f = DATA_DIR / ".secret"
    if f.exists():
        return f.read_text().strip()
    v = secrets.token_hex(32)
    f.write_text(v)
    return v


SECRET_KEY = load_secret()
