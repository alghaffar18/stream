"""Upload video biasa (non-live) ke YouTube — resumable videos.insert.

Alur: POST metadata -> Location (resume URI) -> PUT potongan 8MB berurutan
dengan Content-Range. `resume_uri` & posisi byte disimpan di DB sehingga upload
yang terputus (restart app/PM2) dilanjutkan dari byte terakhir — session
resumable Google tetap valid berhari-hari.

Biaya kuota: videos.insert = 1.600 unit SEKALI per sesi upload (dihitung saat
sesi dibuat — sesuai penghitungan Google untuk call insert). Kuota dicatat
per-client_id sehingga upload lewat project OAuth kedua tidak mengotori
penghitung project streaming.

Laju dibatasi adaptif (_Pacer + _NetMeter) berdasar traffic NIC terukur —
bukan status stream di DB instance ini — sehingga stream dari INSTANCE
LAIN maupun proses server apa pun ikut diperhitungkan. Uplink praktis
kosong (<2 Mbps traffic lain) -> tanpa batas; ada traffic lain -> target =
peak teramati ×(1−margin) − traffic lain. Kapasitas uplink dipelajari dari
laju maksimal NIC yang pernah tercatat (bukan angka mati). Bila counter
NIC tak terbaca, fallback ke cap tetap YT_UPLOAD_LIVE_MBPS saat stream
sendiri live.
"""
import os
import re
import threading
import time
from datetime import datetime

import requests

from . import config, models
from .database import SessionLocal
from .youtube_api import (
    _creds,
    _is_quota_exceeded,
    _mark_quota_blocked,
    ensure_access_token,
    quota_blocked,
    record_quota,
)

UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
CHUNK = 8 * 1024 * 1024          # 8MB — wajib kelipatan 256KB (aturan YouTube)
MAX_CHUNK_RETRIES = 6
_PACE_SLICE = 256 * 1024         # irisan kirim — burst kecil = laju rata

_cancel: set[int] = set()


class _Pacer:
    """Pembatas laju upload (token-bucket sederhana). Laju target (Mbps)
    bisa diubah saat berjalan — saat stream live dimulai/berhenti, baseline
    di-reset agar burst sebelumnya tidak "dihutangkan"."""

    def __init__(self) -> None:
        self.mbps = 0.0          # 0 = tanpa batas
        self._t0 = time.monotonic()
        self._counted = 0

    def set_mbps(self, mbps: float) -> None:
        mbps = max(0.0, mbps)
        if mbps == self.mbps:
            return
        self.mbps = mbps
        self._t0 = time.monotonic()
        self._counted = 0

    def throttle(self, nbytes: int) -> None:
        if self.mbps <= 0:
            return
        self._counted += nbytes
        expect = self._counted / (self.mbps * 1_000_000 / 8)
        delay = self._t0 + expect - time.monotonic()
        if delay > 0:
            time.sleep(delay)


def _paced_body(chunk: bytes, pacer: _Pacer):
    """Generator body: mengirim chunk per irisan 256KB dengan jeda pacing
    sehingga laju terlihat rata (bukan burst penuh lalu diam)."""
    for i in range(0, len(chunk), _PACE_SLICE):
        piece = chunk[i:i + _PACE_SLICE]
        pacer.throttle(len(piece))
        yield piece


# ----------------------------------------------------------- metering uplink
def _default_iface() -> str | None:
    """Interface pemegang default route (eth0/ens3/dst)."""
    try:
        with open("/proc/net/route") as fh:
            for line in fh:
                f = line.split()
                if len(f) > 1 and f[1] == "00000000":
                    return f[0]
    except Exception:
        pass
    return None


def _nic_tx_bytes(iface: str | None) -> int | None:
    """Total byte TX interface uplink dari /proc/net/dev (None bila tak ada)."""
    try:
        with open("/proc/net/dev") as fh:
            for line in fh:
                if ":" not in line:
                    continue
                name, rest = line.split(":", 1)
                if name.strip() == iface:
                    return int(rest.split()[8])
    except Exception:
        pass
    return None


class _NetMeter:
    """Mengukur laju TX uplink vs laju upload kita sendiri per sampel.

    `peak` = kapasitas uplink teramati (Mbps) — prior awal dari
    YT_UPLOAD_UPLINK_MBPS, lalu tumbuh otomatis tiap kali NIC membuktikan
    mampu lebih. Target upload = peak*(1−margin) − laju_stream, dikali 1.05
    sebagai probing halus supaya kapasitas nyata ikut terpelajari."""

    def __init__(self) -> None:
        self.iface = _default_iface()
        self.peak = max(1.0, config.YT_UPLOAD_UPLINK_MBPS)
        self._t = self._tx = self._own = None

    def target_mbps(self, own_bytes: int) -> float | None:
        """Mbps target untuk pacer; None bila NIC tak terbaca (fallback cap).

        Keputusan murni dari traffic terukur — bukan status stream di DB
        instance ini — sehingga stream/aktivitas instance LAIN dan proses
        server mana pun ikut diperhitungkan otomatis."""
        now = time.monotonic()
        tx = _nic_tx_bytes(self.iface)
        t0, tx0, own0 = self._t, self._tx, self._own
        self._t, self._tx, self._own = now, tx, own_bytes
        if tx is None or tx0 is None or t0 is None:
            return None
        dt = now - t0
        if dt <= 0.2:
            return None
        nic = (tx - tx0) * 8 / dt / 1e6
        own = (own_bytes - own0) * 8 / dt / 1e6
        self.peak = max(self.peak, nic)
        other = max(0.0, nic - own)
        if other < 2.0:                    # uplink praktis kosong -> lepas
            return config.YT_UPLOAD_MBPS
        spare = self.peak * (1 - config.YT_UPLOAD_MARGIN_PCT / 100) - other
        return max(config.YT_UPLOAD_MIN_MBPS, spare * 1.05)


def start(upload_id: int) -> None:
    threading.Thread(target=_worker, args=(upload_id,), daemon=True).start()


def cancel(upload_id: int) -> None:
    _cancel.add(upload_id)


def recover_pending() -> None:
    """Dipanggil saat startup: lanjutkan upload queued/uploading yang terputus."""
    db = SessionLocal()
    try:
        ids = [
            r[0] for r in db.query(models.YtUpload.id)
            .filter(models.YtUpload.status.in_(("queued", "uploading")))
        ]
    finally:
        db.close()
    for uid in ids:
        start(uid)


def _set(row, db, **kw) -> None:
    for k, v in kw.items():
        setattr(row, k, v)
    row.updated_at = datetime.utcnow()
    db.commit()


def _fail(row, db, msg: str) -> None:
    _set(row, db, status="error", error=msg[:400])


def _err_text(r: requests.Response) -> str:
    try:
        err = (r.json() or {}).get("error") or {}
        first = (err.get("errors") or [{}])[0]
        return first.get("message") or err.get("message") or f"HTTP {r.status_code}"
    except Exception:
        return f"HTTP {r.status_code}"


def _query_position(resume_uri: str, total: int, token: str) -> int | None:
    """Byte berikutnya yang diminta server (setelah Range: bytes=0-N).
    None bila sesi sudah selesai/tak valid."""
    try:
        r = requests.put(
            resume_uri,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Range": f"bytes */{total}",
                "Content-Length": "0",
            },
            timeout=30,
        )
    except requests.RequestException:
        return None
    if r.status_code in (200, 201):
        return total  # upload sudah selesai di sisi server
    rng = r.headers.get("Range", "")  # "bytes=0-12345"
    if "-" in rng:
        try:
            return int(rng.rsplit("-", 1)[1]) + 1
        except ValueError:
            return None
    return 0 if r.status_code == 308 else None


def _send_chunk(resume_uri: str, chunk: bytes, start: int, end: int,
                total: int, token: str, pacer: _Pacer) -> tuple[str, dict]:
    """PUT satu potongan. Return (status, json):
    'done' (upload selesai), 'more' (308 lanjutkan), 'quota', 'unauthorized',
    'error'."""
    try:
        r = requests.put(
            resume_uri,
            data=_paced_body(chunk, pacer),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Content-Length": str(len(chunk)),
            },
            timeout=300,
        )
    except requests.RequestException as exc:
        return "error", {"msg": str(exc)[:200]}
    if _is_quota_exceeded(r):
        return "quota", {}
    if r.status_code == 401:
        return "unauthorized", {}
    if r.status_code == 308:
        return "more", {}
    if r.status_code in (200, 201):
        try:
            return "done", r.json() or {}
        except Exception:
            return "done", {}
    return "error", {"msg": _err_text(r)}


def _worker(upload_id: int) -> None:
    db = SessionLocal()
    try:
        row = db.get(models.YtUpload, upload_id)
        if not row or row.status in ("done", "cancelled"):
            return
        video = db.get(models.Video, row.video_id)
        acct = db.get(models.YouTubeSettings, row.youtube_account_id)
        if not video or not acct:
            _fail(row, db, "Media atau akun YouTube tidak ditemukan.")
            return
        path = os.path.join(str(config.VIDEO_DIR), video.filename or "")
        if not os.path.exists(path):
            _fail(row, db, "File media hilang dari disk.")
            return
        client = _creds(acct)[0]
        if quota_blocked(client):
            _fail(row, db, "Kuota YouTube project ini habis — reset 00:00 Pacific.")
            return

        token = ensure_access_token(db, acct)
        if not token:
            _fail(row, db, "Token YouTube tidak valid — hubungkan ulang akun.")
            return
        total = os.path.getsize(path)

        # ---------------- sesi resumable (hanya bila belum ada) ----------------
        if not row.resume_uri:
            meta = {
                "snippet": {
                    "title": row.title[:100],
                    "description": row.description or "",
                    "tags": [t.strip() for t in (row.tags or "").split(",") if t.strip()],
                },
                "status": {
                    "privacyStatus": row.privacy or "unlisted",
                    "selfDeclaredMadeForKids": False,
                },
            }
            def _init_session(tok: str):
                return requests.post(
                    UPLOAD_URL,
                    params={"uploadType": "resumable", "part": "snippet,status"},
                    json=meta,
                    headers={
                        "Authorization": f"Bearer {tok}",
                        "X-Upload-Content-Type": "video/mp4",
                        "X-Upload-Content-Length": str(total),
                    },
                    timeout=30,
                )
            try:
                r = _init_session(token)
            except requests.RequestException as exc:
                _fail(row, db, f"Gagal membuat sesi upload: {exc}")
                return
            if r.status_code == 401:
                acct.token_expiry = None
                db.commit()
                token = ensure_access_token(db, acct)
                if not token:
                    _fail(row, db, "Token YouTube ditolak — hubungkan ulang akun.")
                    return
                try:
                    r = _init_session(token)   # ulangi dengan token baru
                except requests.RequestException as exc:
                    _fail(row, db, f"Gagal membuat sesi upload: {exc}")
                    return
            if _is_quota_exceeded(r):
                _mark_quota_blocked(client)
                _fail(row, db, "Kuota YouTube project ini habis — reset 00:00 Pacific.")
                return
            if r.status_code >= 400 or not r.headers.get("Location"):
                _fail(row, db, f"Sesi upload gagal: {_err_text(r)}")
                return
            record_quota(1600, client=client)  # videos.insert = 1.600 unit/sesi
            row.resume_uri = r.headers["Location"]

        _set(row, db, status="uploading", total_bytes=total,
             error="", uploaded_bytes=row.uploaded_bytes or 0)

        # ---------------- posisi lanjut (resume) ----------------
        sent = _query_position(row.resume_uri, total, token)
        if sent is None:
            sent = row.uploaded_bytes or 0
        sent = max(0, min(sent, total))
        row.uploaded_bytes = sent
        row.progress = int(sent / total * 100) if total else 0
        db.commit()

        # ---------------- loop potongan ----------------
        retries = 0
        pacer = _Pacer()
        meter = _NetMeter()
        with open(path, "rb") as fh:
            fh.seek(sent)
            while sent < total:
                if upload_id in _cancel:
                    _cancel.discard(upload_id)
                    _set(row, db, status="cancelled")
                    return
                target = meter.target_mbps(sent)
                if target is None:
                    # NIC tak terbaca -> fallback: jatai bila stream sendiri live.
                    live = db.query(models.Stream.id).filter(
                        models.Stream.status == "running").count()
                    target = (config.YT_UPLOAD_LIVE_MBPS if live
                              else config.YT_UPLOAD_MBPS)
                pacer.set_mbps(target)
                chunk = fh.read(CHUNK)
                if not chunk:
                    break
                end = sent + len(chunk) - 1
                kind, js = _send_chunk(
                    row.resume_uri, chunk, sent, end, total, token, pacer)

                if kind == "unauthorized":
                    acct.token_expiry = None
                    db.commit()
                    token = ensure_access_token(db, acct)
                    if token:
                        kind, js = _send_chunk(
                            row.resume_uri, chunk, sent, end, total, token, pacer)

                if kind == "quota":
                    _mark_quota_blocked(client)
                    _fail(row, db, "Kuota YouTube project ini habis — reset 00:00 Pacific.")
                    return
                if kind == "done":
                    _set(row, db, status="done", progress=100,
                         uploaded_bytes=total,
                         yt_video_id=(js or {}).get("id", ""))
                    return
                if kind == "more":
                    retries = 0
                    sent = end + 1
                    cur = db.get(models.YtUpload, upload_id)
                    if cur is None:      # row dihapus saat upload -> berhenti
                        return
                    row = cur
                    row.uploaded_bytes = sent
                    row.progress = int(sent / total * 100)
                    row.updated_at = datetime.utcnow()
                    db.commit()
                    continue

                # kind == "error" -> coba lagi potongan yang sama dgn backoff,
                # lalu tanyakan posisi resmi ke server bila masih gagal.
                retries += 1
                if retries > MAX_CHUNK_RETRIES:
                    _fail(row, db, f"Upload gagal berulang: {js.get('msg', '?')}")
                    return
                time.sleep(min(2 ** retries, 30))
                pos = _query_position(row.resume_uri, total, token)
                if pos is not None and pos != sent:
                    sent = pos
                    fh.seek(sent)

        # loop selesai tanpa 'done' -> verifikasi posisi akhir
        pos = _query_position(row.resume_uri, total, token)
        if pos == total:
            _set(row, db, status="done", progress=100, uploaded_bytes=total)
        elif pos is None:
            _fail(row, db, "Sesi upload kedaluwarsa — mulai ulang upload.")
        else:
            _fail(row, db, "Upload berhenti di tengah — coba lagi (dilanjutkan otomatis).")
    except Exception as exc:  # noqa: BLE001
        try:
            row = db.get(models.YtUpload, upload_id)
            if row and row.status not in ("done", "cancelled"):
                _fail(row, db, f"Upload error: {exc}")
        except Exception:
            pass
    finally:
        db.close()
