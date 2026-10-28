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
            domain TEXT UNIQUE NOT NULL,
            port INTEGER NOT NULL,
            caddy_ok INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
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


def add_instance(name: str, domain: str, port: int, caddy_ok: bool) -> int:
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO instances(name, domain, port, caddy_ok, created_at) "
            "VALUES(?,?,?,?,?)",
            (name, domain, port, 1 if caddy_ok else 0,
             datetime.utcnow().isoformat()),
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
