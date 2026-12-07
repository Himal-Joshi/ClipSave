# ClipSave

Open-source media downloader and converter built with `yt-dlp` (Python API), `ffmpeg`, FastAPI, Redis + RQ, Next.js + Tailwind, and Docker.

> **Legal & Ethical Notice:** Only download content you own or have permission to save. ClipSave does not bypass login-gated, private, DRM-protected, or paywalled content.

## Platform Support & Environment Guarantees

- **Linux (Production Verified):** Full production security controls—Docker internal-only networks, Stripe Smokescreen egress proxy, read-only root filesystems, POSIX `resource.setrlimit` caps, `os.killpg(..., SIGKILL)` process-group wall-clock timeouts, Redis ACL/command disabling, and `uvicorn --proxy-headers`—are designed for and verified on **Linux** (and enforced in GitHub Actions on `ubuntu-latest`).
- **Windows (Development Only):** Windows is supported for local CLI prototyping and backend/frontend unit tests (`.venv` + `fakeredis`). Process-group `SIGKILL`, `RLIMIT_*`, and Docker internal-network isolation do not apply identically on Windows; do not deploy Windows as a production server.

## Architecture

- **Core (`clipsave/`):**
  - SSRF-safe URL validator (`http`/`https` only, length cap, no embedded credentials, Unicode normalization checks, private/loopback/link-local/metadata IP blocking, DNS rebinding re-verification, and HTTP redirect target validation).
  - Cookie-free `MediaEngine` with isolated subprocess execution (`clipsave._job_runner`) enforcing hard wall-clock timeouts and POSIX resource limits.
  - Sanitized filenames, strict directory confinement, and output file type/size verification.
  - CLI-only browser cookie module (`clipsave/cli_cookies.py`), isolated from `clipsave.api` and `clipsave/worker`.
- **FastAPI Backend (`clipsave/api/`):**
  - `POST /api/info` — Metadata & formats with query-stripped URLs and signed thumbnail proxy paths (`/api/thumbnail/{token}`).
  - `POST /api/jobs` — Strict Pydantic validation + allowlist enums, optional Cloudflare Turnstile verification (`CLIPSAVE_TURNSTILE_ENABLED`), rate limiting, queue backpressure, and 256-bit random `job_id`.
  - `GET /api/jobs/{job_id}` — Job status, progress, and 30-minute expiring HMAC-signed download URL when complete.
  - `GET /api/download/{token}` — Single-use streaming download with safe `Content-Disposition`; deletes job directory & token upon completion.
  - `GET /api/thumbnail/{token}` — Domain-allowlisted, SSRF/redirect-checked, size-capped (`5 MB`), content-type-checked image proxy.
  - `GET /api/health` — Redis, `ffmpeg`, `yt-dlp`, and RQ worker health check.
- **Next.js + Tailwind Frontend (`frontend/`):**
  - Dark-mode accessible UI with URL input, Paste button, live platform auto-detection, format/quality/bitrate picker, Cloudflare Turnstile slot, live polling progress bar, download button with 30-minute countdown, and `/terms`, `/privacy`, `/dmca` routes.
  - Strict CSP & security headers in `frontend/next.config.ts`; zero secrets in client bundle.
- **Docker Stack (`Dockerfile`, `docker-compose.yml`):**
  - `egress-proxy` (Stripe Smokescreen `v1.0.1`) blocks private, loopback, link-local, and cloud metadata IPs including after DNS resolution and redirects.
  - `worker` runs on internal `proxy-net` + `backend-net` only (no direct internet or host route; `ffmpeg` cannot make direct outbound connections).
  - `redis` requires auth (`--requirepass`), sets `maxmemory 256mb` + `volatile-lru`, disables admin commands, and binds to `backend-net` only.
  - `api` runs `uvicorn` via `python -m clipsave.api.server` with `--proxy-headers` and `--forwarded-allow-ips` restricted to the reverse proxy.

## Backend Setup

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

pip install -r requirements.txt
pip install -r requirements-dev.txt
cp .env.example .env
```

## Frontend Setup

```bash
cd frontend
npm install
cp .env.example .env.local
npm run dev
```

## Testing & Security Scans

```bash
# Backend
pytest
pytest -m live
ruff check .
mypy clipsave
bandit -r clipsave -c pyproject.toml
pip-audit -r requirements.txt

# Frontend
cd frontend
npm run lint
npm run typecheck
npm test
npm run build
npm run test:e2e
```
