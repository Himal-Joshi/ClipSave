# ClipSave — Engineering Portfolio Summary

## 30-Second Pitch

I built **ClipSave**, an open-source media downloader and converter powered by `yt-dlp`, `ffmpeg`, FastAPI, Redis/RQ, Next.js, Docker, and a local-only Tauri desktop client. Rather than treating it as a thin wrapper around a CLI tool, I engineered it as a defense-in-depth security exercise: splitting networked fetching from offline `ffmpeg` conversion across isolated Docker networks, blocking SSRF at both the Python and egress-proxy layers, defending against malicious media playlists and polyglots, and verifying those invariants automatically in CI with unit, integration, load, and OWASP ZAP tests.

## 2-Minute Walkthrough

1. **Shared Core Engine (`clipsave/`):** A single Python package implements `MediaEngine`, strict URL/DNS/redirect SSRF validation, filename sanitization, `ffmpeg` preflight hardening, and process-tree wall-clock timeouts. Both the Click/Rich CLI and the FastAPI + RQ backend call this engine.
2. **Web API & Async Split-Worker Pipeline:** `POST /api/info` inspects URLs and issues signed `/api/thumbnail/{token}` proxy URLs (query strings stripped). `POST /api/jobs` and `POST /api/uploads` verify Cloudflare Turnstile, enforce Redis IP/session rate limits and queue/disk backpressure, and enqueue jobs. The **online worker** (`worker`) only fetches raw media through a Stripe Smokescreen egress proxy (ports `80`/`443` only, private/metadata IPs blocked); any `ffmpeg` transcode, trim, compression, subtitle, thumbnail, or ZIP job is handed off to the **offline worker** (`worker-offline`), which sits on an internal network with zero internet access and zero server secrets. Completed artifacts are served once via HMAC-signed `/api/download/{token}` URLs and deleted immediately afterward (or after 30 minutes).
3. **Local-Only Desktop Client (`desktop/`):** Because server deployments must never handle user browser cookies, I built a Tauri v2 + React desktop app (`connect-src 'none'`) that runs strictly on the user's machine with SHA-256 verified `yt-dlp`/`ffmpeg` sidecars, allowlisted argv arrays with `--` terminators, and zero persisted cookies or URLs.

---

## Engineering Challenges & Solutions

### 1. SSRF via DNS Rebinding, Obfuscated IPs, and HTTP Redirects
- **Problem:** Naive scheme/regex checks fail against decimal/hex/octal IPs (`2130706433`, `0x7f000001`, `0177.0.0.1`), IPv4-mapped IPv6 (`::ffff:127.0.0.1`), Unicode homoglyphs/full-width characters, HTTP 302 redirects to `169.254.169.254`, and TOCTOU DNS rebinding.
- **Solution:** Built `validate_url` and `reverify_url_dns` in `clipsave/security.py`, subclassed `yt_dlp.YoutubeDL` (`SafeYoutubeDL` + `_SafeRedirectHandler`) to validate redirect hops, added `safe_http_get` for proxied thumbnails, and placed `worker` on `internal: true` Docker networks forced through `egress-proxy` (Stripe Smokescreen + Go port `80`/`443` guard).

### 2. Malicious Uploads & `ffmpeg` Reading Local Files via Playlists
- **Problem:** `ffmpeg` auto-detects playlist formats like HLS `.m3u8` and `ffconcat`, allowing an attacker who uploads a text playlist renamed `.mp4` to read `/etc/passwd` or probe internal metadata endpoints.
- **Solution:** Implemented `validate_magic_and_scan_polyglot` (checking container magic bytes plus head/tail polyglot markers), forced explicit binary demuxers (`-f <demuxer>`), enforced `-protocol_whitelist file,pipe`, ran `ffprobe` preflight caps (`_MAX_STREAMS=4`, `_MAX_FPS=120`, resolution/bitrate caps) under POSIX `setrlimit`, and isolated all `ffmpeg` execution onto `worker-offline` with zero network access.

### 3. Linux vs. Windows Runtime & Container Differences Caught in CI
- **Problem:** Controls like POSIX `resource.setrlimit`, `os.killpg(..., SIGKILL)`, and Docker `internal: true` networks behave differently on Linux than on a local Windows development machine—including the online `worker` failing local DNS checks when placed on an internal Docker network with no external DNS resolver.
- **Solution:** Added role-scoped DNS delegation (`_should_skip_local_dns` activates only when `process_role == "worker"` with `egress_proxy_url` set, delegating resolution to Smokescreen while keeping local DNS checks mandatory for `api` and `cli`) and wrote 12 live Linux Docker Compose integration tests (`tests/integration/test_docker_stack.py`) running on `ubuntu-latest`.

### 4. Preventing Secrets from Leaking into Subprocesses or Client Bundles
- **Problem:** `CLIPSAVE_SIGNING_SECRET`, `CLIPSAVE_REDIS_PASSWORD`, `CLIPSAVE_TURNSTILE_SECRET`, and proxy credentials exist in server environments, and Next.js builds can accidentally inline env vars into `.next/static`.
- **Solution:** Built `build_minimal_media_subprocess_env` and `_build_runner_env` so `_job_runner`, `ffmpeg`, and `ffprobe` start with a sterile environment containing zero `CLIPSAVE_*`, Redis, or secret keys (verified by a subprocess env-spy test in both unit and Docker tests). Added a CI check grepping `.next/static` for `CLIPSAVE_` and test secrets.

### 5. Rate-Limit Bypass via Spoofed Headers & Session Rotation
- **Problem:** Attackers can spoof `X-Forwarded-For` / `CF-Connecting-Ip` directly against the API or rotate anonymous session tokens to evade rate limits.
- **Solution:** Configured Caddy to trust `Cf-Connecting-Ip` / `X-Forwarded-For` only from Cloudflare's CIDR list, configured Uvicorn `--proxy-headers` with `CLIPSAVE_FORWARDED_ALLOW_IPS` locked to Caddy's IP (`172.28.0.10`), and enforced primary per-IP Redis counters alongside secondary `X-ClipSave-Session` counters so rotating sessions never resets the IP limit (`test_minting_new_sessions_does_not_reset_ip_rate_limit`).

### 6. Handling Authenticated Local Content Without Server-Side Cookie Liability
- **Problem:** Passing user browser cookies to a remote server introduces credential theft risk, cross-user leakage, and platform abuse risk.
- **Solution:** Kept the server completely cookie-free (enforced statically via AST import checks in `tests/test_isolation.py`) and built both a local-only CLI flag (`--cookies-from-browser`) and a local-only Tauri desktop client (`connect-src 'none'`) that keep all session access on the user's own device.

### 7. Cloudflare Plan Limits vs. Large Video Downloads
- **Problem:** Cloudflare Free/Pro plans cap proxied upload bodies at `100 MB` and restrict serving large non-HTML video streams through the orange-cloud CDN proxy.
- **Solution:** Matched FastAPI (`CLIPSAVE_UPLOAD_MAX_MB=100`) and Caddy (`102MB`) to the upload cap, and documented the planned grey-cloud download subdomain architecture ("Option A") for separating control-plane WAF/Turnstile traffic from direct Caddy download streams.

---

## Measurable Facts (Verified in This Repo)

- **Automated Test Counts:**
  - **151** Python unit & security tests passed locally (`pytest -v`) and in CI
  - **12** Linux Docker Compose integration tests (`tests/integration/test_docker_stack.py`, run in CI)
  - **5** live platform tests (`tests/test_live_platforms.py`, passed locally on 2026-12-11)
  - **6** Next.js frontend Vitest component/lib tests + **1** Playwright mocked E2E + **1** Playwright full-stack E2E (CI)
  - **1** Desktop Vitest test + **4** Rust Tauri security tests (`desktop/src-tauri/tests/security_tests.rs`)
- **Security & Quality Scanners:** `ruff`, `mypy --strict` (25 source files), `bandit` (5,631 lines), `pip-audit`, `npm audit` (frontend & desktop), `gitleaks`, `Trivy` (3 images), `cargo clippy -D warnings`, `cargo-audit`, OWASP ZAP Baseline, `k6` burst test (`6` VUs / `24` iterations), and `real_conversion_load.py` (`30` concurrent `ffmpeg` jobs across `24` threads).
- **CI Pipeline (`.github/workflows/ci.yml`):** 5 jobs (`secret-scan`, `backend-unit-and-security`, `frontend-unit-and-bundle-check`, `docker-and-fullstack-e2e-linux`, `deploy-staging-zap-and-load`, plus `desktop-tauri-security-and-audit`) with SHA-pinned Actions and digest-pinned container images.

---

## What I Would Do Next

1. Provision a Linux VPS to verify the pre-launch checklist end-to-end (Cloudflare `ufw` origin lockdown, Let's Encrypt Full Strict TLS, and real client IP preservation).
2. Implement the planned grey-cloud download subdomain ("Option A") in Caddy and the frontend download URL resolver.
3. Provision Windows Authenticode and macOS Apple Developer ID signing/notarization certificates for automated desktop release artifacts.

## What I Would Do Differently

- **Design for `src/` package layout from day one:** Using a flat root layout caused editable `pip install -e .` discovery collisions once `deploy/`, `docker/`, `desktop/`, and `frontend/` directories were added alongside `clipsave/`.
- **Separate public media streaming concerns earlier:** Planning the unproxied download origin upfront alongside the control-plane API avoids coupling large binary downloads to CDN proxy terms.

---

## Likely Interview Questions & Short Answers

**Q: Why split `worker` and `worker-offline` instead of just disabling network flags in `ffmpeg`?**  
A: Application flags like `-protocol_whitelist file,pipe` reduce parser attack surface, but if a memory-corruption bug in a C demuxer/codec were exploited, in-process flags wouldn't stop shellcode or a child process from making syscalls. Putting `worker-offline` on `internal: true` `backend-net` with no `egress-proxy` and no secrets enforces containment at the Linux network namespace level.

**Q: How do you prevent DNS rebinding in SSRF checks?**  
A: `validate_url` resolves DNS and checks every IP against public-only ranges, `reverify_url_dns` re-resolves immediately before network access, `_SafeRedirectHandler` / `safe_http_get` re-validate every HTTP redirect hop, and in Docker Compose the online worker routes all traffic through Stripe Smokescreen, which re-resolves and blocks private/metadata IPs at socket connection time.

**Q: How do you ensure rate limits aren't bypassed by header spoofing?**  
A: Caddy only trusts `Cf-Connecting-Ip` / `X-Forwarded-For` from Cloudflare's static IPv4/IPv6 CIDR list, and Uvicorn's `--forwarded-allow-ips` only trusts Caddy's static IP (`172.28.0.10`). Direct callers cannot inject spoofed client IPs, and rotating `X-ClipSave-Session` never resets the primary per-IP Redis bucket.

**Q: What happens if a media download hangs or sends a 10 GB stream?**  
A: `yt-dlp` enforces `max_filesize` and `socket_timeout`, and `_job_runner` runs in a new POSIX session (`start_new_session=True`) under `RLIMIT_AS`, `RLIMIT_FSIZE`, `RLIMIT_CPU`, and `RLIMIT_NOFILE`. On wall-clock timeout, `_kill_process_tree` sends `SIGKILL` to the entire process group (`os.killpg`) so no orphan `ffmpeg` or `yt-dlp` children survive.

**Q: How do you handle private or login-gated videos?**  
A: The web service refuses cookies completely and returns `403` when an upstream source requires login. For content a user legitimately has access to on their own device, only the local CLI (`--cookies-from-browser`) and local-only Tauri desktop client (`connect-src 'none'`) can read the user's local browser session in memory without storing or transmitting cookies.
