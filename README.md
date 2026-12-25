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

## Quickstart (CLI & Library)

Prerequisites: **Python 3.11+** and **`ffmpeg`** (on `PATH`, or pointed to by `CLIPSAVE_FFMPEG_PATH` for `video` and `audio`). `python -m clipsave` works everywhere; `clipsave` works after install.

### Install From PyPI (No Repo Clone)

```bash
# Recommended: isolated global CLI
pipx install clipsave

# Run once without installing permanently
uvx clipsave info "https://www.youtube.com/watch?v=jNQXAC9IVRw"

# Or install as a Python library (add [server] for FastAPI/Redis/RQ extras)
pip install clipsave
pip install "clipsave[server]"
```

```python
from clipsave import MediaEngine, Settings

engine = MediaEngine(Settings.from_env())
info = engine.fetch_info("https://www.youtube.com/watch?v=jNQXAC9IVRw")
print(info.platform, info.title)
```

### Local Development Install (Windows PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
```

### Local Development Install (Linux / macOS)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

### Example Commands (Verified Output)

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
