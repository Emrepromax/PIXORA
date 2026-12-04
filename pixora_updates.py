from __future__ import annotations

import hashlib
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

from PySide6.QtCore import QThread, Signal


USER_AGENT = "PIXORA-Desktop-Updater"
MAX_INSTALLER_BYTES = 1_000_000_000


def _version_tuple(value: str) -> tuple[int, ...]:
    match = re.fullmatch(r"v?(\d+\.\d+\.\d+)(?:[-+][0-9A-Za-z.-]+)?", value.strip(), re.I)
    if not match:
        raise ValueError(f"S�r�m bi�imi tan�nmad�: {value}")
    return tuple(int(part) for part in match.group(1).split("."))


def check_latest_release(repo: str, current_version: str) -> dict:
    repo = repo.strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("GitHub deposunu kullan�c�/depo bi�iminde gir.")
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT,
                 "X-GitHub-Api-Version": "2022-11-28"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            release = json.loads(response.read(2_000_000).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError("Bu depoda yay�nlanm�� kararl� bir GitHub Release bulunamad�.") from exc
        if exc.code == 403:
            raise RuntimeError("GitHub istek s�n�r�na ula��ld� veya depo herkese a��k de�il.") from exc
        raise RuntimeError(f"GitHub s�r�m kontrol� ba�ar�s�z oldu (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"GitHub'a ba�lan�lamad�: {exc}") from exc

    if release.get("draft") or release.get("prerelease"):
        raise RuntimeError("GitHub en son kararl� PIXORA s�r�m�n� d�nd�rmedi.")
    tag = str(release.get("tag_name") or "").strip()
    latest = _version_tuple(tag)
    current = _version_tuple(current_version)
    installer = next((asset for asset in release.get("assets", [])
                      if re.fullmatch(r"PIXORA-Setup-\d+\.\d+\.\d+\.exe", str(asset.get("name", "")), re.I)), None)
    if latest > current and installer is None:
        raise RuntimeError("Yeni s�r�m bulundu ancak release i�inde PIXORA-Setup-x.y.z.exe installer'� yok.")
    return {
        "repo": repo,
        "current_version": current_version,
        "latest_version": tag.lstrip("v"),
        "is_update": latest > current,
        "release_url": release.get("html_url", f"https://github.com/{repo}/releases/latest"),
        "release_notes": str(release.get("body") or "")[:12000],
        "asset": installer,
    }


class UpdateCheckWorker(QThread):
    checked = Signal(dict)
    failed = Signal(str)

    def __init__(self, repo: str, current_version: str):
        super().__init__()
        self.repo, self.current_version = repo, current_version

    def run(self):
        try:
            self.checked.emit(check_latest_release(self.repo, self.current_version))
        except Exception as exc:
            self.failed.emit(str(exc))


class UpdateDownloadWorker(QThread):
    progress = Signal(int)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, asset: dict, destination: str):
        super().__init__()
        self.asset, self.destination = asset, Path(destination)

    def run(self):
        partial = None
        try:
            url = str(self.asset.get("browser_download_url") or "")
            if not url.startswith("https://github.com/"):
                raise RuntimeError("G�ncelleme dosyas�n�n GitHub adresi ge�ersiz.")
            name = str(self.asset.get("name") or "")
            if not re.fullmatch(r"PIXORA-Setup-\d+\.\d+\.\d+\.exe", name, re.I):
                raise RuntimeError("GitHub release dosya ad� beklenen PIXORA installer bi�iminde de�il.")
            expected_size = int(self.asset.get("size") or 0)
            if expected_size <= 0 or expected_size > MAX_INSTALLER_BYTES:
                raise RuntimeError("G�ncelleme installer boyutu ge�ersiz veya 1 GB s�n�r�n� a��yor.")
            self.destination.mkdir(parents=True, exist_ok=True)
            target = self.destination / name
            partial = target.with_suffix(target.suffix + ".part")
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                           "Accept": "application/octet-stream"})
            digest = hashlib.sha256()
            received = 0
            with urllib.request.urlopen(request, timeout=45) as response, partial.open("wb") as output:
                final_url = response.geturl()
                if not final_url.startswith("https://"):
                    raise RuntimeError("G�ncelleme indirme ba�lant�s� g�venli HTTPS de�il.")
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > expected_size or received > MAX_INSTALLER_BYTES:
                        raise RuntimeError("�ndirilen dosya GitHub'da bildirilen boyutu a�t�.")
                    output.write(chunk)
                    digest.update(chunk)
                    self.progress.emit(min(100, int(received * 100 / expected_size)))
            if received != expected_size:
                raise RuntimeError("G�ncelleme dosyas� eksik indi; l�tfen yeniden dene.")
            expected_digest = str(self.asset.get("digest") or "")
            if expected_digest.startswith("sha256:") and digest.hexdigest().lower() != expected_digest[7:].lower():
                raise RuntimeError("Installer SHA-256 do�rulamas� ba�ar�s�z.")
            partial.replace(target)
            self.completed.emit(str(target))
        except Exception as exc:
            if partial is not None:
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass
            self.failed.emit(str(exc))
