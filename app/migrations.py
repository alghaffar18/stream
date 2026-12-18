"""Migrasi database yang AMAN & idempotent untuk Streambos.

Strategi non-destruktif (cocok untuk server produksi yang sedang live):
- Hanya `ADD COLUMN` untuk kolom baru (operasi atomik & cepat di SQLite).
- `create_all` untuk membuat tabel baru yang belum ada (playlists, dst).
- TIDAK pernah men-DROP / merebuild tabel yang sudah ada, sehingga data &
  stream yang sedang berjalan tidak terganggu.

Aman dipanggil berulang kali saat startup.
"""
from sqlalchemy import inspect, text

from .database import Base, engine
from . import models  # noqa: F401  (pastikan semua model ter-register di metadata)

# Kolom baru per-tabel: (nama_kolom, definisi SQL untuk ADD COLUMN).
_NEW_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "videos": [
        ("media_type", "VARCHAR(16) DEFAULT 'video'"),
    ],
    "streams": [
        ("source_type", "VARCHAR(16) DEFAULT 'video'"),
        ("playlist_id", "INTEGER"),
        ("auto_extend", "BOOLEAN DEFAULT 0"),
        ("extend_count", "INTEGER DEFAULT 0"),
        ("yt_video_id", "VARCHAR(32)"),
        ("yt_broadcast_id", "VARCHAR(64)"),
        ("last_viewers", "INTEGER"),
        ("daily_time", "VARCHAR(5)"),
        ("yt_auto", "BOOLEAN DEFAULT 0"),
        ("yt_privacy", "VARCHAR(16) DEFAULT 'unlisted'"),
        ("yt_stream_id", "VARCHAR(64)"),
        ("yt_template_id", "VARCHAR(64)"),
        ("youtube_account_id", "INTEGER"),
    ],
    "youtube_settings": [
        ("public_url", "TEXT DEFAULT ''"),
        ("app_name", "VARCHAR(120) DEFAULT 'Streambos'"),
        ("contact_email", "VARCHAR(255) DEFAULT ''"),
        ("upload_defaults", "TEXT DEFAULT ''"),
    ],
}


def _existing_columns(conn, table: str) -> set[str]:
    rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
    return {r[1] for r in rows}


def _table_exists(conn, table: str) -> bool:
    row = conn.execute(
        text("SELECT name FROM sqlite_master WHERE type='table' AND name=:n"),
        {"n": table},
    ).fetchone()
    return bool(row)


def run() -> None:
    """Jalankan migrasi additif lalu buat tabel baru yang belum ada."""
    # 1) Tambah kolom baru ke tabel yang sudah ada (idempotent).
    with engine.begin() as conn:
        for table, columns in _NEW_COLUMNS.items():
            if not _table_exists(conn, table):
                continue  # tabel belum ada -> akan dibuat create_all dgn skema penuh
            have = _existing_columns(conn, table)
            for name, ddl in columns:
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))

    # 2) Buat tabel baru (playlists, playlist_items, youtube_settings, dll.)
    #    create_all hanya membuat tabel yang BELUM ada; tidak mengubah yg lama.
    Base.metadata.create_all(bind=engine)

    # 3) Backfill nilai default yang masuk akal untuk baris lama (idempotent).
    with engine.begin() as conn:
        if _table_exists(conn, "videos"):
            conn.execute(text(
                "UPDATE videos SET media_type='video' WHERE media_type IS NULL OR media_type=''"
            ))
        if _table_exists(conn, "streams"):
            conn.execute(text(
                "UPDATE streams SET source_type='video' WHERE source_type IS NULL OR source_type=''"
            ))
            conn.execute(text(
                "UPDATE streams SET auto_extend=0 WHERE auto_extend IS NULL"
            ))
            conn.execute(text(
                "UPDATE streams SET extend_count=0 WHERE extend_count IS NULL"
            ))
