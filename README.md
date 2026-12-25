# ClipSave

[![CI](https://github.com/Himal-Joshi/ClipSave/actions/workflows/ci.yml/badge.svg)](https://github.com/Himal-Joshi/ClipSave/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/clipsave.svg)](https://pypi.org/project/clipsave/)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

ClipSave: open-source media downloader and converter. Paste a link, pick a format, save video or MP3. Built on `yt-dlp` and `ffmpeg`.

> **Legal Notice:** Only download content you own or have permission to save. ClipSave does **not** bypass private, login-gated, DRM-protected, or paywalled content. See [DISCLAIMER.md](DISCLAIMER.md).

<!-- TODO capture: docs/assets/cli-demo.gif, docs/assets/web-ui.png, docs/assets/architecture.png (see docs/assets/README.md) -->

## What It Is

ClipSave is a portfolio and learning project structured as a security-focused engineering exercise. A single Python engine (`clipsave/`) powers a local CLI and a hardened web service (FastAPI, Redis/RQ, Next.js, Stripe Smokescreen, Caddy), alongside a local-only Tauri desktop client (`desktop/`) for content accessible through your own browser session.

The project is **not** deployed publicly. The Docker/Smokescreen/Caddy stack has been verified in Linux CI and a staging overlay, not on an internet-facing server.

## Features & Status

| Capability | Summary | Status |
| --- | --- | --- |
| CLI (`clipsave` / `python -m clipsave`) | `info`, `video` (MP4), `audio` (MP3/M4A/WAV/OGG), optional local `--cookies-from-browser` | Verified locally (Windows) & in CI (Linux) |
| REST API (`clipsave/api/`) | FastAPI endpoints for metadata, async jobs, uploads, single-use downloads, proxied thumbnails | Verified locally (unit/API tests) & in CI (Linux Docker) |
| Web UI (`frontend/`) | Next.js 16 + Tailwind interface with platform detection, progress polling, Turnstile slot | Verified locally (unit + mocked Playwright) & in CI (full-stack E2E) |
| Desktop App (`desktop/`) | Local-only Tauri v2 + React client with SHA-256 verified `yt-dlp`/`ffmpeg` sidecars | Verified locally (Vitest + Cargo security tests) & in CI (Linux) |
| Media Conversions | Video transcoding (`mp4`/`webm`/`mkv`/`gif`), trimming, size compression, subtitles, thumbnails, batch ZIP | Verified locally (`ffmpeg` tests) & in CI (Linux load test) |
| Local File Uploads | `POST /api/uploads` validated with magic bytes, polyglot scan, `ffprobe`, converted on offline worker | Verified locally (unit tests) & in CI (Linux Docker) |
| Grey-Cloud Download Subdomain ("Option A") | Separate unproxied download origin to satisfy Cloudflare CDN terms for large files | Planned (not implemented) |

## Quickstart (Install & Use Without Cloning)

Prerequisites: **Python 3.11+** and **`ffmpeg`** (required for `video` and `audio`; `info` works without `ffmpeg`).

```bash
# Install ffmpeg (pick your OS)
winget install Gyan.FFmpeg       # Windows
brew install ffmpeg              # macOS
sudo apt install ffmpeg          # Debian / Ubuntu
```

### 1. Install From PyPI

Pick whichever tool you prefer:

```bash
# pip (CLI + Python library)
pip install clipsave
pip install -U clipsave          # upgrade later (and pull newer yt-dlp)
pip install "clipsave[server]"   # optional: add FastAPI/Redis/RQ server extras

# pipx (recommended isolated global CLI)
pipx install clipsave
pipx upgrade clipsave

# uv (isolated global CLI, or one-off run with uvx)
uv tool install clipsave
uvx clipsave info "https://www.youtube.com/watch?v=jNQXAC9IVRw"
```

### 2. Use From the Terminal

Files are saved to `./downloads` by default (override with `CLIPSAVE_DOWNLOAD_DIR`; set `CLIPSAVE_FFMPEG_PATH` if `ffmpeg` is not on `PATH`).

```bash
# Version and help
clipsave --version
clipsave --help

# Inspect title, duration, and available formats
clipsave info "https://www.youtube.com/watch?v=jNQXAC9IVRw"

# Download video as MP4 (--quality: best, 1080, 720, 480)
clipsave video "https://www.youtube.com/watch?v=jNQXAC9IVRw"
clipsave video --quality 720 "https://www.youtube.com/watch?v=jNQXAC9IVRw"

# Extract audio (--format: mp3, m4a, wav, ogg; --bitrate: 128, 192, 320)
clipsave audio --format mp3 --bitrate 192 "https://www.youtube.com/watch?v=jNQXAC9IVRw"
clipsave audio --format m4a --bitrate 128 "https://www.youtube.com/watch?v=jNQXAC9IVRw"

# Optional: use your own logged-in local browser session (local use only)
clipsave video --cookies-from-browser chrome "https://example.com/your-accessible-video"
```

*(If `clipsave` is not on `PATH`, run `python -m clipsave ...` instead.)*

### 3. Use as a Python Library

```python
from clipsave import MediaEngine, Settings

engine = MediaEngine(Settings.from_env())
info = engine.fetch_info("https://www.youtube.com/watch?v=jNQXAC9IVRw")
print(info.platform, info.title)

result = engine.download_video("https://www.youtube.com/watch?v=jNQXAC9IVRw", quality="480")
print(result.output_path, result.size_bytes)
```

### Example Output (Verified)

```text
$ clipsave info https://www.youtube.com/watch?v=jNQXAC9IVRw
Only download content you own or have permission to save.
2026-12-11 20:06:22,848 INFO clipsave.engine: Fetching info for https://www.youtube.com/watch?[redacted] (YouTube)
Platform: YouTube
Title: Me at the zoo
Uploader: jawed
Duration: 00:19
...

$ clipsave video --quality 480 https://www.youtube.com/watch?v=jNQXAC9IVRw
Only download content you own or have permission to save.
2026-12-11 20:11:10,264 INFO clipsave.engine: Starting mp4 download for https://www.youtube.com/watch?[redacted]
Saved (YouTube): ./downloads/Me at the zoo.mp4 (521.4 KB)

$ clipsave audio --format mp3 --bitrate 192 https://www.youtube.com/watch?v=jNQXAC9IVRw
Only download content you own or have permission to save.
2026-12-11 20:11:19,327 INFO clipsave.engine: Starting mp3 download for https://www.youtube.com/watch?[redacted]
Saved (YouTube): ./downloads/Me at the zoo.mp3 (446.7 KB)
```

### Local Development (Cloning the Repo)

```powershell
# Windows PowerShell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pip install -e .
```

```bash
# Linux / macOS
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pip install -e .
```

See [docs/CLI.md](docs/CLI.md) for all flags, environment variables, exit codes, and troubleshooting.

## Architecture Overview

```mermaid
flowchart LR
    U[Browser / Client] -->|HTTPS| CF[Cloudflare Edge + Turnstile]
    CF -->|HTTPS| C[Caddy Reverse Proxy]
    C -->|/| FE[Next.js Frontend :3000]
    C -->|/api/*| API[FastAPI API :8000]
    API --> R[(Redis :6379)]
    API --> E[egress-proxy Smokescreen :4750]
    W1[Online Worker] --> R
    W1 -->|HTTP/HTTPS 80,443 only| E
    W1 -->|Staged files on shared volume| W2[Offline Worker]
    W2 -->|No network| R
```

- **Online/Offline Split:** `worker` only fetches raw media through the Smokescreen egress proxy (`ffmpeg` is disabled there); `worker-offline` runs all `ffmpeg`/`ffprobe` conversions on an internal network with zero internet or proxy access.
- **Full details:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/API.md](docs/API.md), [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md), [docs/DESKTOP.md](docs/DESKTOP.md).

## Security by Design

| Pillar | Controls Implemented | Details |
| --- | --- | --- |
| **Confidentiality** | No accounts or stored cookies; query strings/credentials redacted in logs; opaque 256-bit `job_id`; HMAC-signed single-use download & thumbnail tokens | [docs/SECURITY.md](docs/SECURITY.md) |
| **Integrity** | SSRF URL/DNS/redirect validation; Smokescreen ports 80/443 only; magic-byte + polyglot check; forced `ffmpeg` demuxers; `-protocol_whitelist file,pipe`; SHA-256 sidecar verification | [docs/SECURITY.md](docs/SECURITY.md) |
| **Availability** | Cloudflare Turnstile; Redis per-IP + session fixed-window rate limits; queue backpressure (`503`); disk cap (`2048 MB`); wall-clock timeouts + process-tree kill | [docs/SECURITY.md](docs/SECURITY.md) |

## Supported Platforms (Observed Results)

Platform extractors and anti-bot policies change frequently. Datacenter IPs (VPS/cloud hosts) are blocked much more often than residential connections.

| Platform | Observed `info` Result | Test Date | Notes |
| --- | --- | --- | --- |
| YouTube | Passed (`info` + proxy download) | 2026-12-11 | Verified via `pytest -m live tests/test_live_platforms.py` on residential connection |
| Instagram | Passed (`info`) | 2026-12-11 | Public reel sample (`tests/test_live_platforms.py`) |
| LinkedIn | Passed (`info`) | 2026-12-11 | Public post sample (`tests/test_live_platforms.py`) |
| Pinterest | Passed (`info`) | 2026-12-11 | Public pin sample (`tests/test_live_platforms.py`) |
| TikTok | Failed on prior sample link | 2026-12-11 | Reported IP/geo-restriction on tested sample; varies by IP and link |
| Facebook | Failed on prior sample link | 2026-12-11 | Reported login/authentication requirement on tested sample |
| X (Twitter) | Failed on prior sample link | 2026-12-11 | Reported missing downloadable video or auth gate on tested sample |
| Reddit | Failed on prior sample link | 2026-12-11 | Reported missing video or network/rate block on tested sample |

## Limitations

- **No public deployment:** Not hosted on a live VPS; Cloudflare origin IP lockdown and real-world DNS/SSL have not been tested on an internet-facing server.
- **Linux-only production isolation:** POSIX `resource.setrlimit`, `os.killpg(..., SIGKILL)`, and Docker internal-network isolation apply on Linux; Windows is for local development/CLI/desktop use only.
- **Single-node architecture:** Uses local Docker shared volume (`clipsave_jobs`) between API and workers; horizontal scaling across hosts would require object storage.
- **Unsigned desktop binaries:** Desktop builds have not been signed with Windows Authenticode or Apple Developer ID / notarization certificates.

## Documentation Index

- [CLI Reference](docs/CLI.md) | [REST API](docs/API.md) | [Architecture](docs/ARCHITECTURE.md) | [Security](docs/SECURITY.md)
- [Deployment](docs/DEPLOYMENT.md) | [Desktop App](docs/DESKTOP.md) | [Testing](docs/TESTING.md) | [Decisions (ADRs)](docs/DECISIONS.md) | [Portfolio Summary](docs/PORTFOLIO_SUMMARY.md)

## Contributing & License

- Contributions welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
- Released under the [MIT License](LICENSE). See [DISCLAIMER.md](DISCLAIMER.md) for legal and DMCA terms.
