"""Penjadwalan dengan APScheduler (seperti YouTube): waktu MULAI + DURASI.

Waktu mulai:
- none      : stream langsung jalan saat dibuat.
- scheduled : stream mulai otomatis pada start_at.
- daily     : stream mulai otomatis SETIAP HARI pada daily_time ("HH:MM" UTC).

Durasi (opsional, bisa dikombinasikan dengan ketiganya):
- Tanpa durasi -> 24/7 sampai stop manual.
- Dengan durasi -> berhenti otomatis pada stop_at (= mulai + durasi); untuk
  'daily' deadline dihitung ulang setiap kali jadwal harian terpicu.

Tidak ada jadwal selesai berbasis tanggal; deadline berhenti hanya berasal dari
durasi. Juga menangani "resume" saat aplikasi restart agar stream yang sebelumnya
berjalan dilanjutkan kembali (anti-stop lintas proses), termasuk memulihkan
deadline durasi & jadwal harian. Poller _refresh_viewers menyinkronkan siaran
YouTube (auto-live) & jumlah penonton bila akun terhubung.
"""
import threading
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler

from . import cleanup, config, models, youtube_api
from .database import SessionLocal
from .stream_manager import manager

scheduler = BackgroundScheduler(timezone="UTC")

# Throttle hemat-kuota: self-heal prepare_broadcast & pemetaan stream-key ->
# broadcast tidak boleh di-retry setiap siklus 60 detik selamanya — itu sumber
# pemakaian kuota terbesar (badai call saat prepare gagal / key tak pernah cocok).
_HEAL_RETRY_MINUTES = 15    # jeda retry prepare_broadcast yang gagal
_MAP_RETRY_SECONDS = 120    # jeda retry pemetaan stream key -> broadcast
_heal_retry_at: dict[int, datetime] = {}
_map_retry_at: dict[int, datetime] = {}
_bc_sync_at: dict[int, datetime] = {}     # jeda sinkronisasi status broadcast
_live_retry_at: dict[int, datetime] = {}  # jeda retry transisi auto-live per stream
_live_confirmed: set[str] = set()         # broadcast_id yang sudah terpantau 'live'
_pending_since: dict[str, datetime] = {}  # bid -> sejak kapan belum 'live'
_bc_poll_at: dict[str, datetime] = {}     # bid -> poll status berikutnya (adaptif)
_live_retry_n: dict[int, int] = {}        # percobaan transisi 'live' gagal beruntun
# Broadcast yang tertahan >_BC_STUCK_MINUTES tanpa jadi 'live' (mis. ffmpeg gagal
# push / key salah) diturunkan ke sinkronisasi berkala — tanpa ini bc_map ditarik
# tiap siklus selamanya = badai kuota terbesar saat ada masalah siaran.
_BC_STUCK_MINUTES = 45
# Broadcast yang autoStop-nya sedang dimatikan penjaga feed (lihat
# _job_autostop_off) — dinyalakan lagi begitu stream stabil.
_autostop_off: set[str] = set()
# Stream harian yang di-STOP MANUAL: broadcast "Mendatang" sesi berikutnya
# sengaja TIDAK digenerate dini — dibuat tepat saat trigger jadwal berikutnya
# menjalankan stream (_start_stream). Flag dibersihkan saat stream dimulai
# kembali / di-prepare ulang secara eksplisit.
_manual_stop: set[int] = set()


def mark_manual_stop(stream_id: int) -> None:
    """Stop manual -> jangan siapkan siaran 'Mendatang' lebih awal."""
    _manual_stop.add(stream_id)


def _on_feed_lost(stream_id: int) -> None:
    """Hook dari stream_manager saat ffmpeg mati tak terduga. Jadwalkan timer
    OFF — bila feed tidak kembali dalam YT_AUTOSTOP_OFF_SECONDS, autoStop
    broadcast dimatikan agar siaran YouTube tidak auto-complete."""
    if not (config.YT_AUTOSTOP_GUARD and scheduler.running):
        return
    try:
        scheduler.add_job(
            _job_autostop_off, "date",
            run_date=datetime.utcnow() + timedelta(
                seconds=config.YT_AUTOSTOP_OFF_SECONDS),
            args=[stream_id], id=f"autostop-off-{stream_id}",
            replace_existing=True)
    except Exception:
        pass


def _job_autostop_off(stream_id: int):
    """Feed masih mati melewati ambang -> matikan autoStop broadcast supaya
    siaran bertahan (penonton melihat layar 'terputus' & auto-resume saat
    feed kembali). Feed yang pulih < ambang tidak memicu call sama sekali."""
    db = SessionLocal()
    try:
        s = db.get(models.Stream, stream_id)
        if not s or not s.yt_broadcast_id or s.yt_broadcast_id in _autostop_off:
            return
        if not manager.runtime_info(stream_id).get("reconnecting"):
            return  # feed sudah pulih sebelum ambang -> tidak perlu apa-apa
        acct = youtube_api.stream_account(db, s)
        if not acct or not acct.connected:
            return
        if youtube_api.set_autostop(db, acct, s.yt_broadcast_id, False):
            _autostop_off.add(s.yt_broadcast_id)
    except Exception:
        pass
    finally:
        db.close()


def start():
    if not scheduler.running:
        scheduler.start()
    manager.on_feed_lost = _on_feed_lost  # penjaga autoStop saat feed putus
    # Poller sinkronisasi YouTube (lifecycle broadcast, self-heal, pemetaan key).
    # Interval siklus lewat YT_POLL_SECONDS (default 60). Di dalam siklus, call
    # API dithrottle lebih jauh: status broadcast hanya disinkron saat actionable
    # (YT_BC_SYNC_SECONDS) & transisi auto-live diberi backoff
    # (YT_LIVE_RETRY_SECONDS) — lihat _refresh_viewers. Penonton live tidak lagi
    # dipoll: keputusan auto-extend membaca nilai SEGAR sendiri saat deadline.
    scheduler.add_job(
        _refresh_viewers, "interval", seconds=config.YOUTUBE_POLL_SECONDS,
        id="refresh-viewers",
        replace_existing=True, max_instances=1, coalesce=True,
    )
    # Pembersihan terjadwal (housekeeping) — tidak mengganggu stream/jadwal aktif.
    if config.CLEANUP_ENABLED:
        scheduler.add_job(
            _job_cleanup, "interval", minutes=config.CLEANUP_INTERVAL_MINUTES,
            id="cleanup", replace_existing=True, max_instances=1, coalesce=True,
            # Jalankan sekali ~2 menit setelah start (beri waktu resume stream dulu).
            next_run_time=datetime.utcnow() + timedelta(minutes=2),
        )


def shutdown():
    if scheduler.running:
        scheduler.shutdown(wait=False)


# --------------------------------------------------------------------- jobs
def _start_stream(stream_id: int):
    """Mulai SESI BARU sebuah stream (dipakai pemicu terjadwal & harian).

    - Reset started_at agar uptime dihitung sejak sekarang.
    - Hitung ulang stop_at dari durasi ("N menit setelah MULAI").
    - yt_auto: buat broadcast + stream key YouTube baru, lalu dorong ke sana.
      Kegagalan persiapan -> status 'error' & stream tidak dijalankan."""
    db = SessionLocal()
    stop_at = None
    try:
        s = db.get(models.Stream, stream_id)
        if not s:
            return
        _manual_stop.discard(stream_id)  # mulai terjadwal lagi -> regen normal
        now = datetime.utcnow()
        s.started_at = None
        s.error = ""
        s.status = "running"
        s.extend_count = 0
        s.stop_at = (now + timedelta(minutes=s.duration_minutes)
                     if s.duration_minutes else None)
        db.commit()
        stop_at = s.stop_at
        if s.yt_auto:
            try:
                # Pakai broadcast terjadwal yg sudah dibuat bila masih pending.
                youtube_api.prepare_broadcast(db, s, now)
            except Exception as exc:
                s.status = "error"
                s.error = f"Gagal menyiapkan siaran YouTube: {exc}"
                db.commit()
                return
        # Bila pengguna menekan Stop saat persiapan async berjalan -> batal.
        try:
            db.refresh(s)
        except Exception:
            return
        if s.status != "running":
            return
    except Exception:
        db.rollback()
        return
    finally:
        db.close()
    manager.start(stream_id)
    if stop_at:
        arm_stop(stream_id, stop_at)


def _job_start(stream_id: int):
    """Dipicu saat waktu mulai terjadwal (one-shot) tiba."""
    _start_stream(stream_id)


def prepare_pending_async(stream_id: int, start: datetime):
    """Buat/pastikan broadcast "Mendatang" di thread terpisah — agar request
    create/edit tidak menunggu beberapa panggilan YouTube API."""
    def work():
        db = SessionLocal()
        try:
            s = db.get(models.Stream, stream_id)
            if not s or not s.yt_auto:
                return
            _manual_stop.discard(stream_id)  # prepare eksplisit -> regen normal
            youtube_api.prepare_broadcast(db, s, start)
            if s.error and s.error.startswith("Gagal membuat siaran"):
                s.error = ""
                db.commit()
        except Exception as exc:
            try:
                s = db.get(models.Stream, stream_id)
                if s:
                    s.error = f"Gagal membuat siaran YouTube: {exc}"
                    db.commit()
            except Exception:
                pass
        finally:
            db.close()
    threading.Thread(target=work, daemon=True).start()


def start_now(stream_id: int):
    """_start_stream di thread terpisah — respons API tidak menunggu
    persiapan broadcast YouTube (bisa beberapa detik)."""
    threading.Thread(target=_start_stream, args=(stream_id,), daemon=True).start()


def _job_daily_start(stream_id: int):
    """Dipicu cron harian. Dilewati bila stream masih berjalan (mis. 24/7)
    atau jadwal sudah diganti."""
    db = SessionLocal()
    try:
        s = db.get(models.Stream, stream_id)
        if not s or s.schedule_type != "daily":
            return
    finally:
        db.close()
    if manager.is_active(stream_id):
        return
    _start_stream(stream_id)


def _job_cleanup():
    """Job interval: bersihkan sampah kegiatan aplikasi (aman untuk stream aktif)."""
    try:
        cleanup.run_cleanup(dry_run=False)
    except Exception:
        pass


def _live_viewers(db, stream: models.Stream) -> int | None:
    """Jumlah penonton live — dibaca SEGAR dari API bila memungkinkan
    (keputusan auto-extend tak boleh pakai cache 60 dtk); fallback ke
    last_viewers. None bila tak terbaca -> dianggap di bawah ambang."""
    acct = youtube_api.stream_account(db, stream)
    if not acct or not acct.connected or not stream.yt_video_id:
        # Akun diputus / tak ada -> JANGAN pakai cache basi: anggap di bawah
        # ambang agar auto-extend tidak berjalan selamanya.
        return None
    try:
        v = youtube_api.viewers_by_video(db, acct, [stream.yt_video_id]).get(stream.yt_video_id)
        if v is not None:
            stream.last_viewers = v
            db.commit()
            return v
    except Exception:
        pass
    return stream.last_viewers  # akun terhubung tapi fetch gagal -> cache


def _job_stop(stream_id: int):
    """Dipicu saat deadline durasi tercapai.

    Bila auto_extend aktif & MASIH ADA penonton live -> durasi diperpanjang
    (+AUTO_EXTEND_MINUTES) tanpa menghentikan siaran. Selain itu, hentikan
    (status 'completed')."""
    db = SessionLocal()
    try:
        s = db.get(models.Stream, stream_id)
        if not s:
            return
        if s.auto_extend and manager.is_active(stream_id):
            viewers = _live_viewers(db, s)
            if viewers is not None and viewers >= config.AUTO_EXTEND_MIN_VIEWERS:
                now = datetime.utcnow()
                base = s.stop_at if (s.stop_at and s.stop_at > now) else now
                new_stop = base + timedelta(minutes=config.AUTO_EXTEND_MINUTES)
                s.stop_at = new_stop
                s.extend_count = (s.extend_count or 0) + 1
                db.commit()
                arm_stop(stream_id, new_stop)
                return
    finally:
        db.close()
    # Stream harian kembali 'scheduled' otomatis di _finalize (stream_manager).
    manager.stop(stream_id, reason="completed")


def _refresh_viewers():
    """Job interval: sinkronkan siaran YouTube (bila akun terhubung).

    - yt_auto: pantau lifecycle broadcast -> transisi ke LIVE bila 'ready'/
      'testing' (cadangan enableAutoStart). Broadcast yang stream-nya sudah
      berhenti -> 'complete' (cadangan enableAutoStop).
    - stream manual: petakan stream key -> broadcast aktif.
    """
    db = SessionLocal()
    try:
        accounts = youtube_api.connected_accounts(db)
        if not accounts:
            return
        streams = db.query(models.Stream).all()
        running_ids = {s.id for s in streams if manager.is_active(s.id)}
        if not running_ids and not any(s.yt_broadcast_id for s in streams):
            return

        now = datetime.utcnow()
        # Self-healing status harian yang tersangkut (account-agnostic).
        for s in streams:
            if s.id in running_ids:
                continue
            if (s.schedule_type == "daily" and s.daily_time
                    and s.status in ("completed", "stopped", "idle")):
                s.status = "scheduled"
                db.commit()

        # Kelompokkan stream per channel. Stream tanpa pilihan akun (data lama)
        # -> akun pertama; stream yang akunnya diputus -> di-skip dari API ops.
        acct_map = {a.id: a for a in accounts}
        default_acct = accounts[0]

        def acct_of(s) -> models.YouTubeSettings | None:
            if s.youtube_account_id:
                return acct_map.get(s.youtube_account_id)
            return default_acct

        # Self-healing broadcast "Mendatang" utk stream terjadwal yt_auto.
        # Backoff per-stream: attempt yang gagal dicoba lagi setelah
        # _HEAL_RETRY_MINUTES — bukan tiap 60 dtk (badai kuota).
        for s in streams:
            if (s.id in running_ids or not s.yt_auto or s.yt_broadcast_id
                    or s.id in _manual_stop):
                continue
            if s.status == "error":
                continue  # error perlu tindakan user — jangan spam API
            if (_heal_retry_at.get(s.id) or datetime.min) > now:
                continue
            nxt = None
            if s.schedule_type == "daily" and s.daily_time:
                nxt = youtube_api.next_daily_run(s.daily_time, now)
            elif (s.schedule_type == "scheduled" and s.status == "scheduled"
                  and s.start_at and s.start_at > now):
                nxt = s.start_at
            if nxt and acct_of(s) is not None:
                try:
                    youtube_api.prepare_broadcast(db, s, nxt)
                    _heal_retry_at.pop(s.id, None)
                except Exception:
                    _heal_retry_at[s.id] = now + timedelta(
                        minutes=_HEAL_RETRY_MINUTES)

        for acct in accounts:
            ss = [s for s in streams if acct_of(s) is acct]
            if not ss:
                continue

            # Ambil SEMUA broadcast channel dalam 1 call — bukan broadcast_state
            # per stream (hemat kuota: N stream -> 1 call per siklus).
            # bc_map hanya ditarik bila ada yang perlu ditindak siklus ini:
            #  - broadcast milik stream BERJALAN yang belum terkonfirmasi 'live'
            #    (untuk transisi auto-live — dicek tiap siklus), atau
            #  - sinkronisasi berkala sudah jatuh tempo (cleanup broadcast idle
            #    & deteksi perubahan eksternal) — tiap YT_BC_SYNC_SECONDS.
            # Setelah semua broadcast stream-berjalan 'live', polling per-menit
            # tidak menghasilkan aksi apa pun -> dihemat (~1400 unit/hari/akun).
            bc_map = None
            if any(s.yt_broadcast_id for s in ss):
                pending_live = False
                for s in ss:
                    if not (s.id in running_ids and s.yt_broadcast_id
                            and s.yt_broadcast_id not in _live_confirmed):
                        continue
                    since = _pending_since.setdefault(s.yt_broadcast_id, now)
                    if now - since >= timedelta(minutes=_BC_STUCK_MINUTES):
                        continue
                    # Poll adaptif: 60 dtk pada 10 menit pertama (transisi
                    # biasanya cepat), lalu 5 menit sampai cutoff — broadcast
                    # yang lama nyangkut tak lagi dipoll tiap menit.
                    if (_bc_poll_at.get(s.yt_broadcast_id) or datetime.min) > now:
                        continue
                    pending_live = True
                    step = 60 if now - since < timedelta(minutes=10) else 300
                    _bc_poll_at[s.yt_broadcast_id] = now + timedelta(seconds=step)
                sync_due = (_bc_sync_at.get(acct.id) or datetime.min) <= now
                if pending_live or sync_due:
                    if sync_due:
                        _bc_sync_at[acct.id] = now + timedelta(
                            seconds=config.YT_BC_SYNC_SECONDS)
                    try:
                        js = youtube_api.api_call(
                            db, acct, "GET", "/liveBroadcasts",
                            params={"part": "status,contentDetails",
                                    "broadcastStatus": "all", "maxResults": 50})
                        bc_map = {
                            it.get("id", ""): (
                                (it.get("status") or {}).get("lifeCycleStatus", ""),
                                (it.get("contentDetails") or {}).get("boundStreamId", ""))
                            for it in js.get("items") or []}
                        for bid, (lc, _b) in bc_map.items():
                            if lc == "live":
                                _live_confirmed.add(bid)
                                _pending_since.pop(bid, None)
                                _bc_poll_at.pop(bid, None)
                    except Exception:
                        bc_map = None

            # Broadcast yang stream-nya sudah berhenti: akhiri & lepas pemetaan.
            # Broadcast 'created'/'ready' yang masih menunggu jadwal dibiarkan —
            # itu adalah siaran "Mendatang" di YouTube Studio.
            for s in ss:
                if not s.yt_broadcast_id or s.id in running_ids:
                    continue
                if bc_map is None:
                    break  # API gagal -> jangan sentuh pemetaan apa pun siklus ini
                    # (dulu: exception -> lc="",bound="" -> broadcast dibersihkan
                    #  seolah hilang -> cascade hapus saat kuota/API bermasalah)
                lc, bound = bc_map.get(s.yt_broadcast_id, ("", ""))
                has_next = (
                    (s.schedule_type == "daily" and bool(s.daily_time)) or
                    (s.schedule_type == "scheduled" and s.status == "scheduled"
                     and s.start_at and s.start_at > now)
                )
                if lc in ("created", "ready") and has_next and bound:
                    continue  # terjadwal & terikat -> tunggu sesi berikutnya
                try:
                    if lc in ("testing", "live"):
                        youtube_api.transition(db, acct, s.yt_broadcast_id, "complete")
                    elif lc in ("created", "ready"):
                        youtube_api.delete_broadcast(db, acct, s.yt_broadcast_id)
                except Exception:
                    pass
                _live_confirmed.discard(s.yt_broadcast_id)
                _pending_since.pop(s.yt_broadcast_id, None)
                _bc_poll_at.pop(s.yt_broadcast_id, None)
                _autostop_off.discard(s.yt_broadcast_id)
                s.yt_broadcast_id = None
                s.last_viewers = None
                db.commit()
                # yt_auto harian: broadcast "Mendatang" utk hari berikutnya.
                # Stop manual -> lewati: broadcast dibuat tepat saat trigger
                # jadwal berikutnya menjalankan stream (_start_stream).
                if (s.yt_auto and s.schedule_type == "daily" and s.daily_time
                        and s.id not in _manual_stop):
                    try:
                        youtube_api.prepare_broadcast(db, s, youtube_api.next_daily_run(s.daily_time, now))
                    except Exception:
                        pass

            # Pemetaan via stream key untuk stream manual (non-yt_auto).
            # Lewati yang sudah punya yt_video_id (penonton sudah terbaca) dan
            # throttle retry — tanpa ini lookup yang tak pernah cocok diulang
            # tiap 60 dtk selamanya (pemborosan kuota terbesar).
            unmapped = [s for s in ss
                        if s.id in running_ids and not s.yt_broadcast_id
                        and not s.yt_video_id and s.stream_key
                        and (_map_retry_at.get(s.id) or datetime.min) <= now]
            if unmapped:
                try:
                    key2sid = youtube_api.stream_key_map(db, acct)
                    sid2bid = youtube_api.active_broadcast_map(db, acct)
                    for s in unmapped:
                        bid = sid2bid.get(key2sid.get(s.stream_key, ""), "")
                        if bid:
                            s.yt_broadcast_id = bid
                            s.yt_video_id = bid  # broadcast id == video id
                            db.commit()
                            _map_retry_at.pop(s.id, None)
                        else:
                            _map_retry_at[s.id] = now + timedelta(
                                seconds=_MAP_RETRY_SECONDS)
                except Exception:
                    for s in unmapped:
                        _map_retry_at[s.id] = now + timedelta(
                            seconds=_MAP_RETRY_SECONDS)

            # Auto-live: transisi broadcast yang sudah siap (cadangan autoStart).
            # Pakai bc_map yang sudah diambil — tanpa call tambahan per stream.
            # Retry dithrottle per stream: broadcast yang lama tertahan di
            # ready/testing tidak di-call tiap siklus (dulu 1 unit/menit selamanya).
            for s in ss:
                if s.yt_broadcast_id and s.id in running_ids and bc_map is not None:
                    try:
                        if bc_map.get(s.yt_broadcast_id, ("", ""))[0] in ("ready", "testing"):
                            if (_live_retry_at.get(s.id) or datetime.min) > now:
                                continue
                            # Backoff eksponensial per stream: transisi 'live'
                            # yang terus gagal (feed mati/key salah) dulunya
                            # di-retry tiap 120 dtk = ~50 unit/2 mnt = badai
                            # kuota saat outage. Sekarang 120→240→480→900 dtk.
                            n = _live_retry_n.get(s.id, 0)
                            _live_retry_at[s.id] = now + timedelta(
                                seconds=min(
                                    config.YT_LIVE_RETRY_SECONDS * (2 ** n),
                                    900))
                            _live_retry_n[s.id] = n + 1
                            if youtube_api.transition(db, acct, s.yt_broadcast_id, "live"):
                                _live_confirmed.add(s.yt_broadcast_id)
                                _pending_since.pop(s.yt_broadcast_id, None)
                                _bc_poll_at.pop(s.yt_broadcast_id, None)
                                _live_retry_at.pop(s.id, None)
                                _live_retry_n.pop(s.id, None)
                    except Exception:
                        pass

            # Penonton live sengaja TIDAK dipoll (hemat kuota): angka UI dihapus,
            # dan keputusan auto-extend membaca nilai SEGAR sendiri saat deadline
            # lewat _job_stop -> _live_viewers.

            # Pulih dari gangguan feed: stream hidup stabil >=
            # YT_AUTOSTOP_ON_STABLE_SECONDS -> nyalakan lagi autoStop broadcast
            # yang sempat dimatikan penjaga (kembali ke safety-net YouTube).
            for s in ss:
                if not (s.yt_broadcast_id and s.yt_broadcast_id in _autostop_off):
                    continue
                rt = manager.runtime_info(s.id)
                if rt.get("live") and rt.get("uptime", 0) >= \
                        config.YT_AUTOSTOP_ON_STABLE_SECONDS:
                    try:
                        if youtube_api.set_autostop(
                                db, acct, s.yt_broadcast_id, True):
                            _autostop_off.discard(s.yt_broadcast_id)
                    except Exception:
                        pass

        # Pass 2: stream manual TANPA akun eksplisit yang key-nya tak ketemu di
        # akun default — coba channel lain; yang cocok dikunci akun-nya.
        leftovers = [s for s in streams
                     if s.id in running_ids and not s.yt_broadcast_id
                     and not s.yt_video_id and s.stream_key
                     and not s.youtube_account_id
                     and (_map_retry_at.get(s.id) or datetime.min) <= now]
        if leftovers and len(accounts) > 1:
            for s in leftovers:
                found = False
                for acct in accounts[1:]:
                    try:
                        bid = youtube_api.active_broadcast_map(db, acct).get(
                            youtube_api.stream_key_map(db, acct).get(s.stream_key, ""), "")
                    except Exception:
                        bid = ""
                    if bid:
                        s.yt_broadcast_id = bid
                        s.yt_video_id = bid
                        s.youtube_account_id = acct.id
                        db.commit()
                        _map_retry_at.pop(s.id, None)
                        found = True
                        break
                if not found:
                    _map_retry_at[s.id] = now + timedelta(
                        seconds=_MAP_RETRY_SECONDS)
    finally:
        db.close()


def arm_start(stream_id: int, run_date: datetime):
    scheduler.add_job(
        _job_start, "date", run_date=run_date, args=[stream_id],
        id=f"start-{stream_id}", replace_existing=True, misfire_grace_time=3600,
    )


def arm_stop(stream_id: int, run_date: datetime):
    scheduler.add_job(
        _job_stop, "date", run_date=run_date, args=[stream_id],
        id=f"stop-{stream_id}", replace_existing=True, misfire_grace_time=3600,
    )


def arm_daily(stream_id: int, hhmm: str):
    """Pasang pemicu harian: mulai otomatis tiap hari pada "HH:MM" (UTC)."""
    try:
        hh, mm = (hhmm or "0:0").split(":")
        hh, mm = int(hh), int(mm)
    except Exception:
        hh, mm = 0, 0
    scheduler.add_job(
        _job_daily_start, "cron", hour=hh, minute=mm, args=[stream_id],
        id=f"daily-{stream_id}", replace_existing=True, misfire_grace_time=3600,
    )


def cancel_stop(stream_id: int):
    """Batalkan HANYA job auto-stop (durasi). Job start terjadwal dipertahankan."""
    try:
        scheduler.remove_job(f"stop-{stream_id}")
    except Exception:
        pass


def cancel_jobs(stream_id: int):
    for jid in (f"start-{stream_id}", f"stop-{stream_id}", f"daily-{stream_id}"):
        try:
            scheduler.remove_job(jid)
        except Exception:
            pass


# --------------------------------------------------------------------- API
def resume():
    """Dipanggil saat startup: lanjutkan stream yang aktif & jadwal yang tertunda."""
    start()
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        running = db.query(models.Stream).filter(models.Stream.status == "running").all()
        scheduled = db.query(models.Stream).filter(models.Stream.status == "scheduled").all()

        # Pasang ulang pemicu harian (job APScheduler hilang saat restart),
        # baik untuk stream yang sedang berjalan maupun yang menunggu jadwal.
        daily = db.query(models.Stream).filter(models.Stream.schedule_type == "daily").all()
        for s in daily:
            if s.daily_time:
                arm_daily(s.id, s.daily_time)
            # Stream harian tidak pernah 'selesai' — normalkan status sisa
            # proses berhenti agar UI menampilkan jadwal berikutnya.
            if s.status in ("completed", "stopped", "idle"):
                s.status = "scheduled"
                db.commit()

        for s in running:
            manager.kill_stale(s.pid, s.stream_key)  # cegah double-push sisa crash
            if s.stop_at and s.stop_at <= now:
                manager.stop(s.id, reason="completed")  # durasi habis saat downtime
            else:
                manager.start(s.id)
                if s.stop_at and s.stop_at > now:
                    arm_stop(s.id, s.stop_at)

        for s in scheduled:
            if s.schedule_type == "daily":
                # Stream harian menunggu pemicu cron berikutnya — pasang ulang
                # job-nya (job APScheduler hilang saat proses restart).
                if s.daily_time:
                    arm_daily(s.id, s.daily_time)
                continue
            manager.kill_stale(s.pid, s.stream_key)  # cegah double-push sisa crash
            if s.stop_at and s.stop_at <= now:
                manager.stop(s.id, reason="completed")  # window sudah lewat seluruhnya
                continue
            if s.start_at and s.start_at > now:
                arm_start(s.id, s.start_at)
            else:
                s.started_at = None  # sesi baru -> uptime mulai dari sekarang
                db.commit()
                manager.start(s.id)
            if s.stop_at and s.stop_at > now:
                arm_stop(s.id, s.stop_at)
    finally:
        db.close()
