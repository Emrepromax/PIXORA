# PIXORA Windows

PIXORA is a local Windows desktop media downloader and toolkit. The native Qt app downloads media with yt-dlp and saves it under `Desktop/PIXORA �ndirilenler` by default. There is no PIXORA account or upload server.

## Included features

- Media downloads from websites supported by yt-dlp
- Audio/video conversion through bundled PyAV and FFmpeg libraries
- Local speech recognition and SRT/VTT subtitle export
- AI video summary through the user's Gemini API key
- Download history, local settings, and GitHub release updater

## GitHub live updates

PIXORA is preconfigured to check the public `Emrepromax/PIXORA` repository. It checks for a newer stable GitHub Release at startup and on demand. Release assets must include `PIXORA-Setup-x.y.z.exe`; newer installer downloads are checked against GitHub's SHA-256 digest when provided. After confirmation, the installer is launched and PIXORA closes so the setup can replace the installed version.

The workflow in `.github/workflows/release.yml` builds and publishes a release when a `v*` tag is pushed. Publish a tag such as `v0.4.0` after the code is in the repository. GitHub Actions must be enabled, and the repository must be public for the unauthenticated updater. The first public release is published from this repository. Future `v*.*.*` tags build an installer and create a GitHub Release automatically; the workflow restores the bundled Whisper model from the `v0.3.0` source archive.

## Build

Install the pinned Python requirements, then run `powershell -ExecutionPolicy Bypass -File .\build.ps1`. The script builds `dist/PIXORA.exe`, bundled media helpers, and `dist/PIXORA-Setup-0.3.0.exe`. Inno Setup 6 or 7 is required.

## Limits

- The bundled yt-dlp version is 2023.12.30 in this build environment; some websites may need a newer package.
- Download support follows website availability and does not bypass DRM or access controls.
- Gemini summaries require a Gemini API key and internet; selected video is uploaded directly to Google Gemini.
- Whisper base is bundled; larger models download on first use.
- Android APK/share intents are not part of this Windows build.

