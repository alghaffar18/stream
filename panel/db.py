"""Penyimpanan panel (SQLite stdlib — sengaja terpisah dari DB instance)."""
import sqlite3
import threading
from datetime import datetime

from . import config

_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(config.DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def init() -> None:
    with _lock, _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS admin(
            id INTEGER PRIMARY KEY CHECK(id=1),
            username TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS instances(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            domain TEXT UNIQUE,
            port INTEGER NOT NULL,
            caddy_ok INTEGER NOT NULL DEFAULT 0,
            instance_type TEXT NOT NULL DEFAULT 'biasa',
            yt_client_id TEXT NOT NULL DEFAULT '',
            yt_client_secret TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        """)
        # Migrasi additif untuk panel.db lama (kolom belum ada).
        cols = {r[1] for r in c.execute("PRAGMA table_info(instances)")}
        if "instance_type" not in cols:
            c.execute("ALTER TABLE instances ADD COLUMN instance_type TEXT NOT NULL DEFAULT 'biasa'")
            # Instance yang sudah ada sebelumnya berfitur penuh -> tandai 'yt'
            # agar perilaku tidak berubah (menu YouTube tetap tampil).
            c.execute("UPDATE instances SET instance_type='yt'")
        if "yt_client_id" not in cols:
            c.execute("ALTER TABLE instances ADD COLUMN yt_client_id TEXT NOT NULL DEFAULT ''")
        if "yt_client_secret" not in cols:
            c.execute("ALTER TABLE instances ADD COLUMN yt_client_secret TEXT NOT NULL DEFAULT ''")
        # Kolom domain lama NOT NULL -> rebuild agar NULL diizinkan
        # (instance "biasa" boleh tanpa domain = akses langsung via IP:port).
        info = {r[1]: r for r in c.execute("PRAGMA table_info(instances)")}
        if info.get("domain") and info["domain"][3]:
            c.executescript("""
            CREATE TABLE instances_n(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                domain TEXT UNIQUE,
                port INTEGER NOT NULL,
                caddy_ok INTEGER NOT NULL DEFAULT 0,
                instance_type TEXT NOT NULL DEFAULT 'biasa',
                yt_client_id TEXT NOT NULL DEFAULT '',
                yt_client_secret TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            INSERT INTO instances_n
              (id,name,domain,port,caddy_ok,instance_type,yt_client_id,
               yt_client_secret,created_at)
              SELECT id,name,domain,port,caddy_ok,instance_type,yt_client_id,
                     yt_client_secret,created_at FROM instances;
            DROP TABLE instances;
            ALTER TABLE instances_n RENAME TO instances;
            """)


def _row_to_dict(r: sqlite3.Row | None) -> dict | None:
    return dict(r) if r is not None else None


# --- admin -------------------------------------------------------------------
def get_admin() -> dict | None:
    with _conn() as c:
        return _row_to_dict(c.execute("SELECT * FROM admin WHERE id=1").fetchone())


def create_admin(username: str, password_hash: str) -> None:
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO admin(id, username, password_hash, created_at) VALUES(1,?,?,?)",
            (username, password_hash, datetime.utcnow().isoformat()),
        )


# --- instances ----------------------------------------------------------------
def list_instances() -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM instances ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def get_instance(inst_id: int) -> dict | None:
    with _conn() as c:
        return _row_to_dict(
            c.execute("SELECT * FROM instances WHERE id=?", (inst_id,)).fetchone())


def find_instance(name: str = "", domain: str = "") -> dict | None:
    q, args = ("", [])
    if name:
        q, args = "SELECT * FROM instances WHERE name=?", (name,)
    elif domain:
        q, args = "SELECT * FROM instances WHERE domain=?", (domain,)
    else:
        return None
    with _conn() as c:
        return _row_to_dict(c.execute(q, args).fetchone())


def add_instance(name: str, domain: str, port: int, caddy_ok: bool,
                 instance_type: str = "biasa", yt_client_id: str = "",
                 yt_client_secret: str = "") -> int:
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO instances(name, domain, port, caddy_ok, instance_type, "
            "yt_client_id, yt_client_secret, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (name, domain, port, 1 if caddy_ok else 0, instance_type,
             yt_client_id, yt_client_secret, datetime.utcnow().isoformat()),
        )
        return int(cur.lastrowid)


def update_instance(inst_id: int, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with _lock, _conn() as c:
        c.execute(f"UPDATE instances SET {cols} WHERE id=?",
                  (*fields.values(), inst_id))


def delete_instance(inst_id: int) -> None:
    with _lock, _conn() as c:
        c.execute("DELETE FROM instances WHERE id=?", (inst_id,))


def used_ports() -> set[int]:
    with _conn() as c:
        return {r[0] for r in c.execute("SELECT port FROM instances")}


# --- settings -----------------------------------------------------------------
def get_setting(key: str, default: str = "") -> str:
    with _conn() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def set_setting(key: str, value: str) -> None:
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
