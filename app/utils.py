"""Fungsi bantu umum: konversi waktu, slug nama file, format ukuran."""
import os
import re
from datetime import datetime, timezone
from typing import Optional


def to_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Ubah datetime (aware/naive) menjadi naive UTC untuk disimpan & dijadwalkan."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def iso_z(dt: Optional[datetime]) -> Optional[str]:
    """Serialisasi datetime naive-UTC menjadi ISO string dengan akhiran 'Z'."""
    if dt is None:
        return None
    return dt.replace(microsecond=0).isoformat() + "Z"


def slugify(name: str) -> str:
    """Bersihkan nama agar aman dipakai sebagai nama file."""
    name = (name or "").strip()
    name = re.sub(r"[^\w\-. ]", "", name, flags=re.UNICODE)
    name = name.replace(" ", "_")
    name = re.sub(r"_+", "_", name).strip("._")
    return name[:100] or "video"


def mask_key(key: str) -> str:
    """Sembunyikan stream key, hanya tampilkan 4 karakter terakhir."""
    if not key:
        return ""
    if len(key) <= 4:
        return "•" * len(key)
    return "•" * (len(key) - 4) + key[-4:]


def tail_file(path: str, max_bytes: int = 65536) -> str:
    """Baca bagian akhir file (untuk log)."""
    if not os.path.exists(path):
        return ""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            data = f.read()
        return data.decode("utf-8", errors="replace")
    except Exception:
        return ""
