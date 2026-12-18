"""Unduh file dari Google Drive memakai Service Account (Drive API).

Lebih andal dibanding gdown: mendukung file besar, file yang memerlukan
konfirmasi virus-scan, dan file yang dibagikan langsung ke email service
account. Bila kredensial tidak tersedia, pemanggil bisa fallback ke gdown.
"""
import os
import re
from typing import Callable, Optional

from . import config

_SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]

_ID_PATTERNS = [
    r"/file/d/([a-zA-Z0-9_-]{10,})",
    r"[?&]id=([a-zA-Z0-9_-]{10,})",
    r"/d/([a-zA-Z0-9_-]{10,})",
    r"/document/d/([a-zA-Z0-9_-]{10,})",
]


def available() -> bool:
    return bool(config.GDRIVE_SA_FILE and os.path.exists(config.GDRIVE_SA_FILE))


def extract_file_id(url: str) -> Optional[str]:
    if not url:
        return None
    url = url.strip()
    for pat in _ID_PATTERNS:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    # Mungkin pengguna langsung menempel ID
    if re.fullmatch(r"[a-zA-Z0-9_-]{20,}", url):
        return url
    return None


def _service():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_file(
        config.GDRIVE_SA_FILE, scopes=_SCOPES
    )
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def get_metadata(file_id: str) -> dict:
    svc = _service()
    return svc.files().get(
        fileId=file_id, fields="id,name,size,mimeType", supportsAllDrives=True
    ).execute()


def download(url: str, dest_path: str, progress_cb: Optional[Callable[[int], None]] = None) -> dict:
    """Unduh file Drive ke dest_path. Return metadata (name, size, mimeType).

    Melempar RuntimeError dengan pesan jelas bila gagal/izin kurang.
    """
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaIoBaseDownload

    file_id = extract_file_id(url)
    if not file_id:
        raise RuntimeError("Link Google Drive tidak valid (ID file tidak ditemukan).")

    svc = _service()
    try:
        meta = svc.files().get(
            fileId=file_id, fields="id,name,size,mimeType", supportsAllDrives=True
        ).execute()
    except HttpError as exc:  # noqa: PERF203
        status = getattr(getattr(exc, "resp", None), "status", None)
        if status == 404:
            raise RuntimeError(
                "File tidak ditemukan / tidak dapat diakses. Bagikan file ke "
                f"{config.GDRIVE_SA_EMAIL or 'service account'} atau set 'Anyone with the link'."
            ) from exc
        raise RuntimeError(f"Gagal mengambil info file Drive: {exc}") from exc

    mime = meta.get("mimeType", "")
    if mime.startswith("application/vnd.google-apps"):
        raise RuntimeError("File Google Docs/Sheets tidak didukung. Gunakan file video biasa.")

    request = svc.files().get_media(fileId=file_id, supportsAllDrives=True)
    with open(dest_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request, chunksize=16 * 1024 * 1024)
        done = False
        last = -1
        while not done:
            try:
                chunk_status, done = downloader.next_chunk()
            except HttpError as exc:
                raise RuntimeError(f"Gagal mengunduh dari Drive: {exc}") from exc
            if chunk_status and progress_cb:
                pct = int(chunk_status.progress() * 100)
                if pct != last:
                    last = pct
                    progress_cb(pct)
    if progress_cb:
        progress_cb(100)
    return meta
