"""Entry point FastAPI Streambos.

- Membuat tabel database.
- Memasang router API (auth, videos, streams).
- Menyajikan frontend (SPA) dari folder static.
- Lifespan: resume stream aktif saat start, matikan ffmpeg & scheduler saat stop.
"""
import hashlib
import shutil
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from . import __version__, config, migrations, scheduler, yt_upload
from .routers import auth, maintenance, playlists, render, stats, streams, videos, youtube
from .stream_manager import manager

STATIC_DIR = config.BASE_DIR / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    migrations.run()  # buat/upgrade skema secara additif (non-destruktif)
    videos.recover_pending_videos()  # selamatkan video yang prosesnya terputus
    yt_upload.recover_pending()      # lanjutkan upload YouTube yang terputus
    scheduler.start()
    scheduler.resume()  # lanjutkan stream yang sebelumnya aktif (anti-stop)
    yield
    # Shutdown
    manager.shutdown()
    scheduler.shutdown()


app = FastAPI(title="Streambos", version=__version__, lifespan=lifespan)

# -- Middleware: Cache-Control untuk asset statis (mencegah browser cache basi) --
class NoCacheStaticMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response

app.add_middleware(NoCacheStaticMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(videos.router)
app.include_router(playlists.router)
app.include_router(render.router)
app.include_router(streams.router)
app.include_router(stats.router)
app.include_router(maintenance.router)
app.include_router(youtube.router)
app.include_router(youtube.legal_router)


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "version": __version__,
        "ffmpeg": shutil.which(config.FFMPEG_BIN) or "",
        "ffprobe": shutil.which(config.FFPROBE_BIN) or "",
        "ffmpeg_available": bool(shutil.which(config.FFMPEG_BIN)),
        "gdrive_enabled": config.GDRIVE_ENABLED,
        "gdrive_service_account": config.GDRIVE_SA_EMAIL,
    }


# --- Frontend (SPA) ----------------------------------------------------------
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return JSONResponse({"detail": "Frontend belum tersedia."}, status_code=404)
    # Sisipkan cache-bust query pada <script src="/static/app.js"> agar browser
    # selalu memuat versi terbaru setelah deploy/restart.
    html = index_file.read_text(encoding="utf-8")
    js_file = STATIC_DIR / "app.js"
    if js_file.exists():
        bust = hashlib.md5(str(js_file.stat().st_mtime).encode()).hexdigest()[:8]
    else:
        bust = __version__
    html = html.replace(
        'src="/static/app.js"',
        f'src="/static/app.js?v={bust}"',
    )
    css_file = STATIC_DIR / "styles.css"
    if css_file.exists():
        css_bust = hashlib.md5(str(css_file.stat().st_mtime).encode()).hexdigest()[:8]
        html = html.replace(
            'href="/static/styles.css"',
            f'href="/static/styles.css?v={css_bust}"',
        )
    return HTMLResponse(html)


@app.get("/favicon.ico")
def favicon():
    fav = STATIC_DIR / "favicon.svg"
    if fav.exists():
        return FileResponse(str(fav))
    return JSONResponse({}, status_code=204)
