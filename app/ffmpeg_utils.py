"""Helper FFmpeg/FFprobe: probe metadata, thumbnail, dan pembentukan perintah
re-stream tanpa re-encode (-c copy)."""
import json
import os
import re
import shutil
import subprocess
from typing import List

from . import config


def _audio_is_silent(path: str, sample_seconds: int = 120) -> bool:
    """True jika track audio ada tapi praktis hening (dummy/diam).

    Sampel awal audio; max_volume di bawah -75 dB dianggap tanpa audio nyata.
    File tanpa stream audio tidak dianggap silent di sini (caller cek stream dulu).
    """
    try:
        out = subprocess.run(
            [
                config.FFMPEG_BIN, "-hide_banner", "-nostats",
                "-i", path, "-t", str(sample_seconds), "-vn",
                "-af", "volumedetect", "-f", "null", "-",
            ],
            capture_output=True, text=True, timeout=180,
            stdin=subprocess.DEVNULL,
        )
        m = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", out.stderr or "")
        return bool(m) and float(m.group(1)) <= -75.0
    except Exception:
        return False


def probe_video(path: str) -> dict:
    """Ambil metadata video memakai ffprobe. Selalu mengembalikan dict (aman)."""
    info = {
        "duration": 0.0,
        "width": 0,
        "height": 0,
        "video_codec": "",
        "audio_codec": "",
    }
    try:
        cmd = [
            config.FFPROBE_BIN, "-v", "quiet", "-print_format", "json",
            "-show_format", "-show_streams", path,
        ]
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60,
            stdin=subprocess.DEVNULL,
        )
        data = json.loads(out.stdout or "{}")
        fmt = data.get("format", {})
        try:
            info["duration"] = float(fmt.get("duration", 0) or 0)
        except (TypeError, ValueError):
            pass
        for s in data.get("streams", []):
            ctype = s.get("codec_type")
            if ctype == "video" and not info["video_codec"]:
                info["video_codec"] = s.get("codec_name", "")
                info["width"] = int(s.get("width", 0) or 0)
                info["height"] = int(s.get("height", 0) or 0)
            elif ctype == "audio" and not info["audio_codec"]:
                info["audio_codec"] = s.get("codec_name", "")
        # Track audio yang ada tapi hening total (dummy) dianggap tanpa audio —
        # video seperti ini tidak bisa jadi sumber stream langsung.
        if info["audio_codec"] and _audio_is_silent(path):
            info["audio_codec"] = ""
    except Exception:
        pass
    return info


def _moov_is_first(path: str) -> bool:
    """True bila atom 'moov' mp4 sudah di depan (faststart) — browser bisa
    langsung memutar tanpa mengunduh seluruh file."""
    try:
        with open(path, "rb") as f:
            head = f.read(262144)
        moov = head.find(b"moov")
        mdat = head.find(b"mdat")
        return moov != -1 and (mdat == -1 or moov < mdat)
    except OSError:
        return True


def ensure_faststart(path: str) -> bool:
    """Remux mp4/mov agar 'moov' pindah ke depan (progressive playback).

    Hasil ditulis ke file sementara lalu os.replace — aman walau file sedang
    dibaca proses lain (ffmpeg stream memegang inode lama)."""
    if os.path.splitext(path)[1].lower() not in (".mp4", ".m4v", ".mov"):
        return False
    if _moov_is_first(path):
        return False
    tmp = path + ".fstmp.mp4"  # akhiran .mp4 agar ffmpeg mengenali format output
    prefix = []
    if shutil.which("nice"):
        prefix += ["nice", "-n", "19"]
    if shutil.which("ionice"):
        prefix += ["ionice", "-c", "3"]
    try:
        subprocess.run(
            prefix + [
                config.FFMPEG_BIN, "-hide_banner", "-loglevel", "error",
                "-nostdin", "-y", "-i", path, "-c", "copy",
                "-movflags", "+faststart", tmp,
            ],
            check=True, capture_output=True, timeout=600,
            stdin=subprocess.DEVNULL,
        )
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def make_thumbnail(video_path: str, thumb_path: str, ts: int = 3) -> bool:
    """Ekstrak 1 frame sebagai thumbnail (bukan re-encode stream, hanya 1 gambar)."""
    for seek in (ts, 0):
        try:
            cmd = [
                config.FFMPEG_BIN, "-nostdin", "-y", "-ss", str(seek), "-i", video_path,
                "-frames:v", "1", "-vf", "scale=640:-2", thumb_path,
            ]
            subprocess.run(cmd, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            if os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0:
                return True
        except Exception:
            continue
    return False


def build_stream_command(
    input_path: str, rtmp_url: str, stream_key: str,
    loop: bool = True, seek: float = 0.0,
) -> List[str]:
    """Bangun perintah ffmpeg untuk re-stream ke RTMP TANPA re-encode.

    Inti: `-c copy` => video/audio disalin apa adanya (hemat CPU, kualitas asli).
    `-re` => baca input sesuai kecepatan nyata (wajib untuk live).
    `-stream_loop -1` => ulang video tanpa henti (24/7).

    RESUME (`seek` > 0): saat ffmpeg terputus, kita melanjutkan dari POSISI
    terakhir, bukan dari awal. `-ss` dipasang SEKALI (tanpa `-stream_loop`),
    karena menggabungkan `-ss` dengan `-stream_loop` membuat ffmpeg mengulang
    seek di SETIAP iterasi loop (bagian 0..seek tidak pernah diputar). Setelah
    pass ini selesai (EOF), watchdog akan men-spawn ulang dgn loop mulus dari 0.
    """
    target = f"{rtmp_url.rstrip('/')}/{stream_key}"
    cmd = [
        config.FFMPEG_BIN,
        "-hide_banner",
        "-loglevel", "warning",
        "-nostdin",
        "-re",
    ]
    if seek and seek > 0:
        cmd += ["-ss", f"{seek:.3f}"]   # lanjut dari posisi (sekali, tanpa loop)
    elif loop:
        cmd += ["-stream_loop", "-1"]   # loop mulus 24/7 dari awal
    cmd += ["-i", input_path, "-c", "copy"]

    # Untuk sumber MPEG-TS/FLV, AAC perlu difilter agar valid di FLV.
    ext = os.path.splitext(input_path)[1].lower()
    if ext in (".ts", ".m2ts", ".mts", ".flv"):
        cmd += ["-bsf:a", "aac_adtstoasc"]

    cmd += [
        "-f", "flv",
        "-flvflags", "no_duration_filesize",
        target,
    ]
    return cmd


# --------------------------------------------------------------------- playlist
def write_concat_list(paths: List[str], dest_path: str) -> str:
    """Tulis file daftar untuk concat demuxer ffmpeg.

    Format: satu baris `file '<path>'` per item. Tanda kutip tunggal di-escape
    agar path apa pun aman.
    """
    with open(dest_path, "w", encoding="utf-8") as fh:
        for p in paths:
            safe = p.replace("'", "'\\''")
            fh.write(f"file '{safe}'\n")
    return dest_path


def analyze_playlist_media(items: List[dict]) -> dict:
    """Tentukan CARA paling ringan menyiarkan sebuah playlist.

    `items` = daftar dict terurut, tiap dict punya kunci: media_type, video_codec,
    audio_codec, width, height, duration.

    Mode:
    - "copy"   : video DISALIN apa adanya (TANPA re-encode) -> ringan & kualitas
                 asli. Syarat: semua item video berkodek H.264 dan RESOLUSI SAMA
                 (RTMP/YouTube tak boleh ganti resolusi di tengah siaran).
                 Audio tetap di-encode ringan ke AAC (murah) demi kompat YouTube.
    - "encode" : perlu re-encode video (libx264). Dipakai bila resolusi/kodek
                 video beragam, ada campuran, atau tak ada video (latar dibuat).

    Return dict berisi flag & alasan (untuk ditampilkan di UI).
    """
    videos = [it for it in items if (it.get("media_type") or "video") != "audio"]
    audios = [it for it in items if (it.get("media_type") or "video") == "audio"]
    has_video = len(videos) > 0
    has_audio = len(audios) > 0

    reasons: list[str] = []
    video_can_copy = False
    if has_video:
        codecs = {(v.get("video_codec") or "").lower() for v in videos}
        resolutions = {(v.get("width") or 0, v.get("height") or 0) for v in videos}
        all_h264 = codecs <= {"h264"}
        valid_dims = (0, 0) not in resolutions
        same_res = len(resolutions) == 1 and valid_dims
        video_can_copy = all_h264 and same_res
        if not all_h264:
            other = sorted(c for c in codecs if c and c != "h264") or ["tidak diketahui"]
            reasons.append(f"kodek video bukan H.264 semua ({', '.join(other)})")
        if not same_res and valid_dims:
            reasons.append("resolusi antar-video berbeda")
        if not valid_dims:
            reasons.append("resolusi video belum terbaca")

    # Audio dari video sendiri hanya dipakai bila TAK ada MP3 & semua video
    # memang punya track audio (syarat concat -c copy agar tidak error).
    all_videos_have_audio = has_video and all((v.get("audio_codec") or "") for v in videos)
    use_video_audio = video_can_copy and not has_audio and all_videos_have_audio

    if not has_video:
        mode = "encode"
        reasons.append("tidak ada item video (latar hitam dibuat)")
    elif video_can_copy:
        mode = "copy"
    else:
        mode = "encode"

    return {
        "mode": mode,                       # "copy" | "encode"
        "video_can_copy": video_can_copy,
        "use_video_audio": use_video_audio,
        "has_video": has_video,
        "has_audio": has_audio,
        "video_count": len(videos),
        "audio_count": len(audios),
        "reasons": reasons,
    }


def build_playlist_command(
    rtmp_url: str,
    stream_key: str,
    video_list: str | None,
    audio_list: str | None,
    *,
    video_copy: bool = False,
    video_audio: bool = False,
) -> List[str]:
    """Bangun perintah ffmpeg untuk menyiarkan PLAYLIST.

    Dua mode (dipilih otomatis lewat `analyze_playlist_media`):

    A. MODE SALIN (video_copy=True) — RINGAN, kualitas video ASLI:
       Video di-`-c:v copy` (tanpa re-encode). Audio:
         - ada MP3      -> musik (di-encode ke AAC, murah).
         - `video_audio`-> pakai audio bawaan video (di-encode AAC).
         - selain itu   -> senyap (anullsrc).
       Syarat: semua video H.264 + resolusi sama (dicek pemanggil).

    B. MODE ENCODE (video_copy=False) — normalisasi penuh (libx264 + AAC):
       Video item -> VISUAL, MP3 -> MUSIK, digabung & diseragamkan (resolusi,
       fps, SAR, pixfmt). Dipakai bila sumber beragam / tak ada video.
    """
    target = f"{rtmp_url.rstrip('/')}/{stream_key}"
    cmd = [config.FFMPEG_BIN, "-hide_banner", "-loglevel", "warning", "-nostdin"]

    # ------------------------------------------------- MODE SALIN (no re-encode)
    if video_copy and video_list:
        # Input 0: rangkaian video (di-loop 24/7) -> disalin apa adanya.
        cmd += ["-re", "-stream_loop", "-1", "-f", "concat", "-safe", "0", "-i", video_list]
        if audio_list:
            # Input 1: rangkaian MP3 (musik) -> di-loop, di-encode AAC.
            cmd += ["-re", "-stream_loop", "-1", "-f", "concat", "-safe", "0", "-i", audio_list]
            a_map = "1:a"
        elif video_audio:
            # Pakai audio bawaan video (input 0).
            a_map = "0:a"
        else:
            # Tak ada musik & video tanpa audio -> track senyap.
            cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
            a_map = "1:a"
        cmd += [
            "-map", "0:v", "-map", a_map,
            "-c:v", "copy",                    # <-- inti hemat CPU: video disalin
            "-c:a", "aac", "-b:a", config.PLAYLIST_AUDIO_BITRATE, "-ar", "44100",
            "-f", "flv",
            "-flvflags", "no_duration_filesize",
            target,
        ]
        return cmd

    # ------------------------------------------------- MODE ENCODE (re-encode)
    res = config.PLAYLIST_RESOLUTION
    w, _, h = res.partition("x")
    fps = config.PLAYLIST_FPS

    # --- Input video (visual) ---
    if video_list:
        cmd += ["-re", "-stream_loop", "-1", "-f", "concat", "-safe", "0", "-i", video_list]
        v_in = "0:v"
    else:
        cmd += ["-re", "-f", "lavfi", "-i", f"color=c=black:s={res}:r={fps}"]
        v_in = "0:v"

    # --- Input audio (musik) ---
    if audio_list:
        cmd += ["-re", "-stream_loop", "-1", "-f", "concat", "-safe", "0", "-i", audio_list]
        a_in = "1:a"
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
        a_in = "1:a"

    # --- Normalisasi visual: scale + pad (jaga rasio) + sar + fps + pixfmt ---
    vf = (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p"
    )
    cmd += [
        "-filter_complex", f"[{v_in}]{vf}[v]",
        "-map", "[v]",
        "-map", a_in,
    ]

    # --- Encoder ---
    cmd += [
        "-c:v", "libx264", "-preset", config.PLAYLIST_PRESET,
        "-b:v", config.PLAYLIST_VIDEO_BITRATE,
        "-maxrate", config.PLAYLIST_VIDEO_BITRATE,
        "-bufsize", config.PLAYLIST_VIDEO_BITRATE,
        "-pix_fmt", "yuv420p",
        "-g", str(config.PLAYLIST_GOP),
        "-r", str(fps),
        "-c:a", "aac", "-b:a", config.PLAYLIST_AUDIO_BITRATE, "-ar", "44100",
        "-fps_mode", "cfr",   # paksa frame rate konstan (hindari drift A/V)
        "-f", "flv",
        "-flvflags", "no_duration_filesize",
        target,
    ]
    return cmd
