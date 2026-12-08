import asyncio
import os
import re
import tempfile
import time
import shutil
import importlib.metadata
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field

SITE_ORIGIN = os.getenv("PIXORA_SITE_ORIGIN", "https://pixora-medya-indirici.sproutinglodge32.chatgpt.site").rstrip("/")
ACCESS_STATUS_URL = os.getenv("PIXORA_ACCESS_STATUS_URL", SITE_ORIGIN + "/api/access-status")
MAX_BYTES = 350 * 1024 * 1024
MAX_DURATION = 60 * 60 * 3
ALLOWED_HOSTS = {
    "youtube.com", "youtu.be", "youtube-nocookie.com", "youtube.com.tv",
    "tiktok.com", "instagram.com", "facebook.com", "fb.watch", "x.com", "twitter.com",
    "vimeo.com", "soundcloud.com", "dailymotion.com", "reddit.com", "twitch.tv",
}
app = FastAPI(title="PIXORA Media API", docs_url=None, redoc_url=None)
app.add_middleware(CORSMiddleware, allow_origins=[SITE_ORIGIN], allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"], max_age=600)
slots = asyncio.Semaphore(1)

class MediaRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    media_type: str = Field(default="video", pattern="^(video|audio)$")
    quality: str = Field(default="best", pattern="^(best|1080p|720p|480p|360p)$")
    format: str = Field(default="mp4", pattern="^(mp4|mkv|webm|mp3)$")


def validate_url(raw: str) -> str:
    parsed = urlparse(raw.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise HTTPException(400, "Yaln�zca g�venli https ba�lant�lar� desteklenir.")
    if not any(host == root or host.endswith("." + root) for root in ALLOWED_HOSTS):
        raise HTTPException(400, "Bu site �u anda desteklenmiyor.")
    return parsed.geturl()


async def require_approved(authorization: str | None):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "�nce PIXORA hesab�na giri� yap.")
    token = authorization[7:].strip()
    if not token or len(token) > 5000:
        raise HTTPException(401, "Oturum anahtar� ge�ersiz.")
    try:
        async with __import__("httpx").AsyncClient(timeout=10) as client:
            response = await client.post(ACCESS_STATUS_URL, headers={"Origin": SITE_ORIGIN}, json={"idToken": token})
        result = response.json()
    except Exception:
        raise HTTPException(503, "PIXORA eri�im do�rulamas� �u an kullan�lam�yor.")
    if response.status_code != 200 or result.get("approved") is not True:
        raise HTTPException(403, "PIXORA hesab� i�in eri�im onay� gerekiyor.")


def opts_for(url: str, request: MediaRequest, outdir: str, download: bool):
    if request.media_type == "audio" or request.format == "mp3":
        fmt = "bestaudio/best"
    else:
        if request.quality == "best":
            fmt = "bestvideo+bestaudio/best"
        else:
            cap = {"1080p": "1080", "720p": "720", "480p": "480", "360p": "360"}[request.quality]
            fmt = f"bestvideo[height<={cap}]+bestaudio/best[height<={cap}]/best"
    options = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "format": fmt, "outtmpl": str(Path(outdir) / "pixora.%(ext)s"),
        "max_filesize": MAX_BYTES, "socket_timeout": 15, "retries": 2,
        "extractor_retries": 1, "ignoreerrors": False,
        "restrictfilenames": True, "overwrites": True,
    }
    if request.media_type == "audio" or request.format == "mp3":
        options.update({"postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]})
    elif request.format == "mp4":
        options.update({"merge_output_format": "mp4", "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}]})
    elif request.format == "mkv":
        options["merge_output_format"] = "mkv"
    elif request.format == "webm":
        options["merge_output_format"] = "webm"
    if download:
        options["progress_hooks"] = [lambda data: (_ for _ in ()).throw(Exception("Dosya boyutu s�n�r� a��ld�.")) if data.get("downloaded_bytes", 0) > MAX_BYTES else None]
    return options


def extract(url: str, request: MediaRequest, outdir: str | None = None):
    options = opts_for(url, request, outdir or tempfile.gettempdir(), download=outdir is not None)
    with yt_dlp.YoutubeDL(options) as ydl:
        if outdir:
            info = ydl.extract_info(url, download=True)
            return info, list(Path(outdir).glob("pixora.*"))
        return ydl.extract_info(url, download=False), []


@app.get("/healthz")
def health():
    return {"ok": True, "yt_dlp": importlib.metadata.version("yt-dlp"), "deno": shutil.which("deno") is not None, "ffmpeg": shutil.which("ffmpeg") is not None}

@app.post("/api/analyze")
async def analyze(body: MediaRequest, authorization: str | None = Header(default=None)):
    await require_approved(authorization)
    url = validate_url(body.url)
    async with slots:
        try:
            info, _ = await asyncio.wait_for(asyncio.to_thread(extract, url, body), timeout=45)
            if info.get("duration") and info["duration"] > MAX_DURATION:
                raise HTTPException(413, "Video 3 saat sınırını aşıyor.")
        except asyncio.TimeoutError:
            raise HTTPException(504, "Analiz zaman a��m�na u�rad�; yeniden dene.")
        except Exception as exc:
            raise HTTPException(422, "Medya analiz edilemedi. Ba�lant�y� ve eri�im durumunu kontrol et.") from exc
    return {"title": info.get("title") or "Medya", "thumbnail": info.get("thumbnail"), "duration": info.get("duration"), "extractor": info.get("extractor_key"), "formats": len(info.get("formats") or [])}

@app.post("/api/download")
async def download(body: MediaRequest, request: Request, authorization: str | None = Header(default=None)):
    await require_approved(authorization)
    url = validate_url(body.url)
    async with slots:
        folder = tempfile.mkdtemp(prefix="pixora-")
        try:
            info, files = await asyncio.wait_for(asyncio.to_thread(extract, url, body, folder), timeout=240)
            if info.get("duration") and info["duration"] > MAX_DURATION:
                raise HTTPException(413, "Video 3 saat sınırını aşıyor.")
            file = next((p for p in files if p.is_file()), None)
            if not file:
                raise HTTPException(422, "�ndirilecek dosya olu�turulamad�.")
            if file.stat().st_size > MAX_BYTES:
                raise HTTPException(413, "Dosya 350 MB s�n�r�n� a��yor.")
            safe = re.sub(r"[^\w .()-]", "_", info.get("title") or "PIXORA medya", flags=re.UNICODE).strip(" .")[:120] or "PIXORA-medya"
            suffix = ".mp3" if body.media_type == "audio" or body.format == "mp3" else file.suffix
            return FileResponse(file, media_type="application/octet-stream", filename=safe + suffix, background=BackgroundTask(lambda: __import__("shutil").rmtree(folder, ignore_errors=True)))
        except asyncio.TimeoutError:
            __import__("shutil").rmtree(folder, ignore_errors=True)
            raise HTTPException(504, "�ndirme 4 dakika i�inde tamamlanamad�.")
        except HTTPException:
            __import__("shutil").rmtree(folder, ignore_errors=True)
            raise
        except Exception as exc:
            __import__("shutil").rmtree(folder, ignore_errors=True)
            raise HTTPException(422, "�ndirme ba�ar�s�z. Bu ba�lant� desteklenmiyor veya kaynak eri�imi k�s�tl�.") from exc

