from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal

APP_DIR = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "PIXORA"
KEY_FILE = APP_DIR / "gemini.key.dpapi"


def ffmpeg_exe() -> str:
    import shutil
    if getattr(sys,"frozen",False):
        sibling=Path(sys.executable).with_name("ffmpeg.exe")
        if sibling.exists(): return str(sibling)
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return ""


def save_gemini_key(value: str):
    import win32crypt
    APP_DIR.mkdir(parents=True, exist_ok=True)
    blob = win32crypt.CryptProtectData(value.strip().encode("utf-8"), "PIXORA Gemini key", None, None, None, 0)
    KEY_FILE.write_bytes(blob)


def load_gemini_key() -> str:
    if not KEY_FILE.exists():
        return ""
    try:
        import win32crypt
        return win32crypt.CryptUnprotectData(KEY_FILE.read_bytes(), None, None, None, 0)[1].decode("utf-8")
    except Exception:
        return ""


class ConverterWorker(QThread):
    progress = Signal(int, str)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, source: str, target: str, quality: str = "Kayna�� koru", audio_bitrate: str = "192 kbps"):
        super().__init__()
        self.source, self.target, self.quality, self.audio_bitrate = source, target, quality, audio_bitrate

    def run(self):
        try:
            target = convert_file(self.source, self.target, self.quality, self.audio_bitrate,
                                  lambda pct: self.progress.emit(pct, "D�n��t�r�l�yor�"))
            self.progress.emit(100, "D�n��t�rme tamamland�")
            self.completed.emit(str(target))
        except Exception as exc:
            self.failed.emit(str(exc))


def convert_file(source: str, target: str, quality="Kayna�� koru", audio_bitrate="192 kbps", progress=None) -> Path:
    """Transcode media with the FFmpeg libraries bundled in the PyAV wheel."""
    import av
    source, target = Path(source), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    input_container = av.open(str(source))
    duration = (input_container.duration or 0) / av.time_base
    input_video = next(iter(input_container.streams.video), None)
    input_audio = next(iter(input_container.streams.audio), None)
    audio_exts = {".mp3", ".wav", ".flac", ".aac", ".m4a", ".opus", ".ogg"}
    is_audio = target.suffix.lower() in audio_exts
    if is_audio and input_audio is None:
        raise RuntimeError("Bu dosyada ses ak��� bulunamad�.")
    if not is_audio and input_video is None:
        raise RuntimeError("Video bi�imine d�n��t�rmek i�in kaynak dosyada g�r�nt� ak��� olmal�.")
    output_container = av.open(str(target), mode="w")
    out_v = None
    if not is_audio and input_video:
        rate = input_video.average_rate or 30
        video_codec = "libvpx-vp9" if target.suffix.lower() == ".webm" else "libx264"
        video_options = {"deadline":"realtime", "cpu-used":"5", "crf":"30", "b":"0"} if video_codec=="libvpx-vp9" else {"preset":"veryfast", "crf":"22"}
        out_v = output_container.add_stream(video_codec, rate=rate, options=video_options)
        height = {"2160p (4K)":2160,"1440p":1440,"1080p":1080,"720p":720,"480p":480,"360p":360}.get(quality)
        in_h, in_w = input_video.codec_context.height, input_video.codec_context.width
        out_h = min(in_h, height) if height else in_h
        out_h -= out_h % 2
        out_w = max(2, int(in_w * out_h / in_h)); out_w -= out_w % 2
        out_v.width, out_v.height, out_v.pix_fmt = out_w, out_h, "yuv420p"
    out_a = None
    resampler = None
    if input_audio:
        ext = target.suffix.lower()
        codec = {".mp3":"libmp3lame", ".wav":"pcm_s16le", ".flac":"flac", ".aac":"aac", ".m4a":"aac", ".opus":"libopus", ".ogg":"libvorbis"}.get(ext, "libopus" if target.suffix.lower()==".webm" else "aac")
        rate = input_audio.codec_context.sample_rate or 44100
        # Opus requires 48 kHz input; opening the encoder at 44.1 kHz fails.
        if codec == "libopus":
            rate = 48000
        bitrate = int(audio_bitrate.split()[0]) * 1000
        out_a = output_container.add_stream(codec, rate=rate, options={"b":str(bitrate)})
        out_a.layout = "stereo"
        sample_format = "s16" if target.suffix.lower() == ".wav" else "fltp"
        resampler = av.AudioResampler(format=sample_format, layout="stereo", rate=rate)
    try:
        for packet in input_container.demux():
            stream_type = packet.stream.type
            if stream_type == "video" and out_v is not None:
                for frame in packet.decode():
                    frame = frame.reformat(width=out_v.width, height=out_v.height, format="yuv420p")
                    for encoded in out_v.encode(frame): output_container.mux(encoded)
                    if progress and duration and frame.time is not None: progress(min(98, int(frame.time / duration * 100)))
            elif stream_type == "audio" and out_a is not None:
                for frame in packet.decode():
                    for converted in resampler.resample(frame):
                        for encoded in out_a.encode(converted): output_container.mux(encoded)
        if resampler is not None and out_a is not None:
            for converted in resampler.resample(None):
                for encoded in out_a.encode(converted): output_container.mux(encoded)
        if out_v is not None:
            for encoded in out_v.encode(None): output_container.mux(encoded)
        if out_a is not None:
            for encoded in out_a.encode(None): output_container.mux(encoded)
    finally:
        input_container.close(); output_container.close()
    return target


class SummaryWorker(QThread):
    progress = Signal(str)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, source: str, api_key: str, prompt: str = ""):
        super().__init__()
        self.source, self.api_key, self.prompt = source.strip(), api_key.strip(), prompt.strip()

    def run(self):
        temp_dir = None
        remote_file = None
        try:
            if not self.api_key:
                raise RuntimeError("Ayarlar b�l�m�ne Gemini API anahtar�n� ekle.")
            source = self.source
            if re.match(r"^https?://", source, re.I):
                self.progress.emit("Video ba�lant�s� indiriliyor�")
                temp_dir = tempfile.TemporaryDirectory(prefix="pixora-summary-")
                import yt_dlp
                options = {"quiet": True, "no_warnings": True, "noplaylist": True,
                           "format": "best[ext=mp4]/best", "outtmpl": str(Path(temp_dir.name) / "%(title).120B.%(ext)s"),
                           "windowsfilenames": True, "retries": 3, "socket_timeout": 25}
                exe = ffmpeg_exe()
                if exe: options["ffmpeg_location"] = exe
                with yt_dlp.YoutubeDL(options) as ydl:
                    info = ydl.extract_info(source, download=True)
                    source = ydl.prepare_filename(info)
                    candidate = Path(source)
                    if not candidate.exists():
                        files = list(Path(temp_dir.name).glob("*"))
                        if files: source = str(files[0])
            source_path = Path(source)
            if not source_path.is_file():
                raise RuntimeError("Video dosyas� bulunamad�. Bir video ba�lant�s� veya yerel medya dosyas� se�.")
            if source_path.stat().st_size > 2_000_000_000:
                raise RuntimeError("Gemini'ye g�nderilecek dosya 2 GB s�n�r�n� a��yor.")
            self.progress.emit("Video Gemini'ye g�venli ba�lant�yla y�kleniyor�")
            from google import genai
            from google.genai import types
            client = genai.Client(api_key=self.api_key)
            remote_file = client.files.upload(file=str(source_path), config=types.UploadFileConfig(display_name=source_path.name))
            name = getattr(remote_file, "name", None)
            for _ in range(180):
                state = getattr(getattr(remote_file, "state", None), "name", "ACTIVE")
                if state == "ACTIVE": break
                if state == "FAILED": raise RuntimeError("Gemini video dosyas�n� i�leyemedi.")
                time.sleep(2)
                remote_file = client.files.get(name=name)
                self.progress.emit("Gemini videoyu i�liyor�")
            else:
                raise RuntimeError("Video analizi zaman a��m�na u�rad�. Daha k�sa video deneyebilirsin.")
            instructions = self.prompt or "Videoyu T�rk�e �zetle. Ba�l�k, 4-8 maddelik ana fikirler, �nemli zaman damgalar� ve k�sa sonu� b�l�mleri olu�tur. ��erikte olmayan bilgileri uydurma."
            self.progress.emit("�zet haz�rlan�yor�")
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=[remote_file, instructions],
                config=types.GenerateContentConfig(temperature=0.2),
            )
            result = getattr(response, "text", None)
            if not result:
                raise RuntimeError("Gemini bo� yan�t verdi.")
            self.completed.emit(result.strip())
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if remote_file is not None:
                try:
                    from google import genai
                    client = genai.Client(api_key=self.api_key)
                    client.files.delete(name=remote_file.name)
                except Exception: pass
            if temp_dir is not None:
                temp_dir.cleanup()


class SubtitleWorker(QThread):
    progress = Signal(str)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, media_path: str, language: str = "auto", model_size: str = "small"):
        super().__init__()
        self.media_path, self.language, self.model_size = media_path, language, model_size

    @staticmethod
    def stamp(seconds: float, separator=","):
        ms = int(seconds * 1000); hours, ms = divmod(ms, 3_600_000); minutes, ms = divmod(ms, 60_000); secs, ms = divmod(ms, 1000)
        return f"{hours:02}:{minutes:02}:{secs:02}{separator}{ms:03}"

    def run(self):
        try:
            media = Path(self.media_path)
            if not media.is_file(): raise RuntimeError("�nce bir video veya ses dosyas� se�.")
            self.progress.emit(f"Yerel konu�ma modeli haz�rlan�yor ({self.model_size})�")
            from faster_whisper import WhisperModel
            bundle_root=Path(getattr(__import__("sys"), "_MEIPASS", Path(__file__).parent)) / "assets" / "whisper-base"
            model_source=str(bundle_root) if self.model_size=="base" and (bundle_root/"model.bin").exists() else self.model_size
            model = WhisperModel(model_source, device="cpu", compute_type="int8")
            lang = None if self.language == "Otomatik" else {"T�rk�e":"tr", "�ngilizce":"en", "Almanca":"de", "Frans�zca":"fr", "�spanyolca":"es", "Arap�a":"ar"}.get(self.language)
            segments, meta = model.transcribe(str(media), language=lang, vad_filter=True, beam_size=5)
            srt, vtt = [], ["WEBVTT", ""]
            for idx, seg in enumerate(segments, 1):
                a, b = self.stamp(seg.start), self.stamp(seg.end)
                text = seg.text.strip()
                srt.extend([str(idx), f"{a} --> {b}", text, ""])
                vtt.extend([f"{self.stamp(seg.start, '.')} --> {self.stamp(seg.end, '.')}", text, ""])
                if idx % 10 == 0: self.progress.emit(f"Konu�ma yaz�ya �evriliyor� {idx} par�a")
            if len(srt) <= 2: raise RuntimeError("Konu�ma alg�lanamad�.")
            srt_path = media.with_suffix(".srt")
            vtt_path = media.with_suffix(".vtt")
            srt_path.write_text("\n".join(srt), encoding="utf-8-sig")
            vtt_path.write_text("\n".join(vtt), encoding="utf-8")
            self.completed.emit(f"{srt_path}\n{vtt_path}")
        except Exception as exc:
            self.failed.emit(str(exc))
