"""StreamManager: menjalankan & mengawasi proses FFmpeg per stream.

Inti "anti-stop": setiap stream dijalankan dalam thread watchdog. Bila proses
FFmpeg mati TAK TERDUGA (bukan stop manual / terjadwal), proses langsung
di-restart otomatis dengan backoff cerdas agar stream tidak berhenti
"apapun yang terjadi".
"""
import os
import signal
import subprocess
import threading
import time
from datetime import datetime

from . import config, models
from .database import SessionLocal
from .ffmpeg_utils import (
    analyze_playlist_media,
    build_playlist_command,
    build_stream_command,
    write_concat_list,
)


class _Runtime:
    """State runtime sebuah stream (hanya di memori)."""

    def __init__(self, stream_id: int):
        self.stream_id = stream_id
        self.process: subprocess.Popen | None = None
        self.should_run = False
        self.thread: threading.Thread | None = None
        self.stop_reason = "stopped"
        self.restart_count = 0
        self.started_at: float | None = None
        self.reconnecting = False
        self.play_offset = 0.0      # detik: posisi pemutaran utk RESUME saat reconnect
        self.video_duration = 0.0   # detik: durasi video (utk wrap posisi loop)


class StreamManager:
    def __init__(self):
        self._runtimes: dict[int, _Runtime] = {}
        self._lock = threading.RLock()
        # Hook opsional (diisi scheduler): dipanggil saat ffmpeg mati TAK
        # TERDUGA & memasuki fase reconnect — dipakai penjaga autoStop
        # broadcast. Dibungkus try di titik panggil agar tak pernah mengganggu
        # watchdog.
        self.on_feed_lost = None

    # ------------------------------------------------------------------ status
    def is_running(self, stream_id: int) -> bool:
        rt = self._runtimes.get(stream_id)
        return bool(rt and rt.process and rt.process.poll() is None)

    def is_active(self, stream_id: int) -> bool:
        rt = self._runtimes.get(stream_id)
        return bool(rt and rt.should_run)

    def runtime_info(self, stream_id: int) -> dict:
        rt = self._runtimes.get(stream_id)
        if not rt:
            return {"live": False, "active": False, "reconnecting": False,
                    "restart_count": 0, "uptime": 0, "pid": None}
        live = self.is_running(stream_id)
        uptime = int(time.time() - rt.started_at) if (rt.started_at and live) else 0
        return {
            "live": live,
            "active": rt.should_run,
            "reconnecting": rt.should_run and not live,
            "restart_count": rt.restart_count,
            "uptime": uptime,
            "pid": rt.process.pid if (rt.process and live) else None,
        }

    # ------------------------------------------------------------------ control
    def start(self, stream_id: int) -> bool:
        with self._lock:
            rt = self._runtimes.get(stream_id)
            if rt and rt.should_run:
                return False  # sudah aktif
            rt = _Runtime(stream_id)
            self._runtimes[stream_id] = rt
            rt.should_run = True
            rt.thread = threading.Thread(
                target=self._run_loop, args=(stream_id,), daemon=True,
                name=f"stream-{stream_id}",
            )
            rt.thread.start()
            return True

    def stop(self, stream_id: int, reason: str = "stopped") -> bool:
        rt = self._runtimes.get(stream_id)
        if not rt or not rt.should_run:
            self._finalize(stream_id, reason)
            return False
        rt.stop_reason = reason
        rt.should_run = False
        self._terminate(rt)
        return True

    def stop_all(self):
        for sid in list(self._runtimes.keys()):
            rt = self._runtimes.get(sid)
            if rt and rt.should_run:
                rt.should_run = False
                rt.stop_reason = "stopped"
                self._terminate(rt)

    def shutdown(self):
        """Hentikan proses ffmpeg saat aplikasi mati TANPA mengubah status DB
        menjadi 'stopped'. Status dibiarkan 'running' agar saat aplikasi nyala
        kembali, scheduler.resume() melanjutkan stream (anti-stop lintas restart)
        sekaligus mencegah proses ffmpeg yatim/ganda."""
        for sid in list(self._runtimes.keys()):
            rt = self._runtimes.get(sid)
            if rt and rt.should_run:
                rt.stop_reason = "running"  # finalize tidak mengubah status
                rt.should_run = False
                self._terminate(rt)

    def kill_stale(self, pid: int | None, needle: str = "") -> bool:
        """Bunuh proses ffmpeg "yatim" sisa crash/restart sebelumnya untuk
        mencegah DOUBLE-PUSH ke RTMP key yang sama saat resume.

        Bila `pid` tersedia, coba bunuh dulu proses itu.  Selalu scan /proc
        untuk semua ffmpeg yang command-line-nya mengandung `needle`
        (mis. stream key), agar proses yatim yang reparented ke init tetap
        ter bersihkan walau PID tersimpan di DB sudah tidak cocok.
        """
        killed = []

        def _kill(p: int, cmd: str) -> bool:
            if "ffmpeg" not in cmd:
                return False
            if needle and needle not in cmd:
                return False
            try:
                os.kill(p, signal.SIGKILL)
                return True
            except Exception:
                return False

        if pid:
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as fh:
                    cmd = fh.read().replace(b"\x00", b" ").decode("utf-8", "ignore")
                if _kill(pid, cmd):
                    killed.append(pid)
            except Exception:
                pass

        if needle:
            for name in os.listdir("/proc"):
                if not name.isdigit():
                    continue
                p = int(name)
                if p == pid:
                    continue
                try:
                    with open(f"/proc/{p}/cmdline", "rb") as fh:
                        cmd = fh.read().replace(b"\x00", b" ").decode("utf-8", "ignore")
                    if _kill(p, cmd):
                        killed.append(p)
                except Exception:
                    continue

        return bool(killed)

    # ------------------------------------------------------------------ internal
    def _terminate(self, rt: _Runtime):
        proc = rt.process
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except Exception:
                pass

    def _run_loop(self, stream_id: int):
        rt = self._runtimes[stream_id]
        consecutive_fast = 0
        while rt.should_run:
            proc, logf = self._spawn(stream_id, rt, rt.play_offset)
            if proc is None:
                rt.should_run = False
                break

            rt.reconnecting = False
            start_ts = time.time()
            rt.started_at = start_ts
            return_code = proc.wait()
            ran = time.time() - start_ts
            try:
                logf.write(f"\n=== FFmpeg keluar kode={return_code} setelah {int(ran)}s @ {datetime.utcnow()} ===\n")
                logf.flush()
                logf.close()
            except Exception:
                pass

            if not rt.should_run:
                break  # stop manual / terjadwal -> jangan restart

            # --- Batas loop MULUS: 1 putaran penuh (EOF) & berjalan cukup lama
            #     -> langsung putar lagi dari awal TANPA dihitung error/backoff. ---
            if return_code == 0 and ran >= config.FAST_FAIL_SECONDS:
                rt.play_offset = 0.0
                consecutive_fast = 0
                continue

            # --- Mati TAK TERDUGA (terputus): RESUME dari posisi terakhir ---
            # Posisi = (posisi sebelumnya + lama berjalan) mod durasi. EOF cepat /
            # durasi tak diketahui -> mulai dari awal (0) agar aman.
            dur = rt.video_duration
            if dur and dur > 0 and return_code != 0:
                rt.play_offset = (rt.play_offset + ran) % dur
            else:
                rt.play_offset = 0.0

            rt.restart_count += 1
            rt.reconnecting = True
            consecutive_fast = consecutive_fast + 1 if ran < config.FAST_FAIL_SECONDS else 0
            self._update(
                stream_id,
                restart_count=rt.restart_count,
                error=(f"FFmpeg berhenti (kode {return_code}). "
                       f"Auto-restart #{rt.restart_count} (resume @ {int(rt.play_offset)}s)."),
            )
            try:
                if self.on_feed_lost:
                    self.on_feed_lost(stream_id)
            except Exception:
                pass
            if config.MAX_RESTARTS and rt.restart_count >= config.MAX_RESTARTS:
                self._update(stream_id, status="error", pid=None,
                             error=f"Melebihi batas restart ({config.MAX_RESTARTS}).")
                rt.should_run = False
                break

            delay = min(config.RESTART_DELAY * (2 ** min(consecutive_fast, 5)), config.MAX_BACKOFF)
            slept = 0.0
            while slept < delay and rt.should_run:
                time.sleep(0.25)
                slept += 0.25

        self._finalize(stream_id, rt.stop_reason or "stopped")
        rt.process = None
        rt.reconnecting = False

    def _build_command(self, db, stream: "models.Stream", rt: _Runtime, seek: float):
        """Susun perintah ffmpeg sesuai sumber siaran.

        Return (cmd, error). error berisi pesan bila gagal (cmd=None).
        - source_type 'video'    : re-stream satu video TANPA re-encode (mendukung resume).
        - source_type 'playlist' : gabung beberapa video (visual) + MP3 (musik), RE-ENCODE.
        """
        rtmp = stream.rtmp_url or config.DEFAULT_RTMP_URL

        # --- PLAYLIST ---
        if stream.source_type == "playlist":
            rt.video_duration = 0.0  # playlist di-loop concat -> resume selalu dari awal
            playlist = db.get(models.Playlist, stream.playlist_id) if stream.playlist_id else None
            if not playlist:
                return None, "Playlist tidak ditemukan."
            items = sorted(playlist.items, key=lambda it: (it.position, it.id))
            if not items:
                return None, "Playlist kosong. Tambahkan minimal satu media."

            video_paths: list[str] = []
            audio_paths: list[str] = []
            present_meta: list[dict] = []   # metadata item yang benar-benar ada di disk
            for it in items:
                vid = it.video
                if not vid or not vid.filename:
                    continue
                p = os.path.join(str(config.VIDEO_DIR), vid.filename)
                if not os.path.exists(p):
                    continue
                present_meta.append({
                    "media_type": vid.media_type or "video",
                    "video_codec": vid.video_codec or "",
                    "audio_codec": vid.audio_codec or "",
                    "width": vid.width or 0,
                    "height": vid.height or 0,
                })
                if vid.media_type == "audio":
                    audio_paths.append(p)
                else:
                    video_paths.append(p)

            if not video_paths and not audio_paths:
                return None, "File media playlist tidak ditemukan di disk."

            video_list = audio_list = None
            if video_paths:
                video_list = write_concat_list(
                    video_paths, os.path.join(str(config.PLAYLIST_DIR), f"stream_{stream.id}_video.txt")
                )
            if audio_paths:
                audio_list = write_concat_list(
                    audio_paths, os.path.join(str(config.PLAYLIST_DIR), f"stream_{stream.id}_audio.txt")
                )

            # Pilih mode teringan otomatis: SALIN video (tanpa re-encode) bila semua
            # video H.264 + resolusi sama; selain itu re-encode (normalisasi penuh).
            plan = analyze_playlist_media(present_meta)
            cmd = build_playlist_command(
                rtmp, stream.stream_key, video_list, audio_list,
                video_copy=plan["video_can_copy"],
                video_audio=plan["use_video_audio"],
            )
            return cmd, None

        # --- VIDEO TUNGGAL ---
        video = db.get(models.Video, stream.video_id)
        if not video:
            return None, "Video tidak ditemukan."
        path = os.path.join(str(config.VIDEO_DIR), video.filename)
        if not os.path.exists(path):
            return None, "File video tidak ditemukan di disk."
        rt.video_duration = float(video.duration or 0.0)  # utk wrap posisi resume
        cmd = build_stream_command(
            path, rtmp, stream.stream_key, loop=stream.loop, seek=seek,
        )
        return cmd, None

    def _spawn(self, stream_id: int, rt: _Runtime, seek: float = 0.0):
        """Jalankan satu instans ffmpeg. Return (proc, logfile) atau (None, None)."""
        db = SessionLocal()
        try:
            stream = db.get(models.Stream, stream_id)
            if not stream:
                return None, None

            cmd, err = self._build_command(db, stream, rt, seek)
            if err:
                stream.status = "error"
                stream.error = err
                db.commit()
                return None, None

            # Bersihkan proses yatim/ganda untuk stream key ini sebelum spawn baru
            self.kill_stale(stream.pid, stream.stream_key)

            log_path = os.path.join(str(config.LOG_DIR), f"stream_{stream_id}.log")
            logf = open(log_path, "a", buffering=1)
            resume_note = f" (RESUME @ {int(seek)}s)" if seek and seek > 0 else ""
            logf.write(f"\n=== START {datetime.utcnow()}{resume_note} ===\nCMD: {' '.join(cmd)}\n")

            proc = subprocess.Popen(
                cmd, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            )
            rt.process = proc
            stream.status = "running"
            stream.error = ""  # restart berhasil -> info masalah hilang lagi
            stream.pid = proc.pid
            stream.stopped_at = None
            if not stream.started_at:
                stream.started_at = datetime.utcnow()
            db.commit()
            return proc, logf
        except Exception as exc:  # noqa: BLE001
            try:
                stream = db.get(models.Stream, stream_id)
                if stream:
                    stream.status = "error"
                    stream.error = f"Gagal menjalankan ffmpeg: {exc}"
                    db.commit()
            except Exception:
                pass
            return None, None
        finally:
            db.close()

    def _update(self, stream_id: int, **fields):
        db = SessionLocal()
        try:
            stream = db.get(models.Stream, stream_id)
            if stream:
                for key, value in fields.items():
                    setattr(stream, key, value)
                db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()

    def _finalize(self, stream_id: int, reason: str):
        db = SessionLocal()
        try:
            stream = db.get(models.Stream, stream_id)
            if stream:
                if stream.status != "error":
                    # Stream harian tidak pernah 'selesai' — kembali 'scheduled'
                    # agar pemicu cron besok tetap jalan & UI menampilkan jadwal
                    # berikutnya (berlaku utk stop manual, durasi, & ffmpeg
                    # yang berhenti sendiri).
                    if stream.schedule_type == "daily" and reason in ("stopped", "completed"):
                        stream.status = "scheduled"
                    else:
                        stream.status = reason
                    if reason in ("stopped", "completed", "running"):
                        # Kartu kembali bersih setelah stop normal — termasuk
                        # reason 'running' (app shutdown): tanpa ini, pesan
                        # restart yang tadinya sesaat bisa membeku di DB.
                        stream.error = ""
                stream.pid = None
                stream.stopped_at = datetime.utcnow()
                db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()


# Singleton dipakai di seluruh aplikasi.
manager = StreamManager()
