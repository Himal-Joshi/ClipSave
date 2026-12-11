# Architecture & Design Decisions (ADRs)

## ADR-001: Use `yt-dlp` (Python API) + `ffmpeg` Instead of Custom Extractors

- **Context:** Supporting multiple video platforms requires handling constantly changing web page structures, adaptive DASH/HLS streams, and media container remuxing/transcoding.
- **Decision:** Embed `yt-dlp` via its Python API (`SafeYoutubeDL` subclass) and invoke `ffmpeg`/`ffprobe` with strict `shell=False` argument lists, pinned versions in `requirements.txt`/`pyproject.toml`, and automated weekly update PRs (`.github/workflows/ytdlp-update.yml`).
- **Consequences:** Rapid format coverage and community extractor maintenance without reinventing protocol parsers. Requires pinning and auditing `yt-dlp` updates and isolating `ffmpeg` from untrusted inputs and networks.

## ADR-002: Long-Lived Containers (FastAPI + Redis + RQ) Instead of Serverless Functions

- **Context:** Media downloads and `ffmpeg` transcoding routinely take tens of seconds to minutes, require local temporary scratch disk, need persistent `ffmpeg` binaries, and benefit from strict process/network sandboxing.
- **Decision:** Run a stateful-at-edge Docker Compose stack (`api`, `worker`, `worker-offline`, `redis`, `egress-proxy`, `caddy`, `frontend`) with Redis-backed RQ queues and ephemeral local job directories.
- **Consequences:** Avoids serverless request timeouts, binary size limits, and cold-start overhead, and enables Linux `setrlimit`, `killpg`, and `internal: true` Docker networks. Trade-off is single-node coupling via the shared `clipsave_jobs` volume unless replaced by object storage later.

## ADR-003: Split Online Fetch Worker and Offline Conversion Worker

- **Context:** `ffmpeg` and `ffprobe` are complex C media parsers. Passing untrusted remote files or user uploads directly to `ffmpeg` inside a container that also has outbound network access and server secrets risks SSRF (via playlists/demuxers) or credential exfiltration if a parser bug is exploited.
- **Decision:** Separate `worker` (`CLIPSAVE_PROCESS_ROLE=worker`, `ffmpeg_location=/dev/null`, refuses conversion jobs) from `worker-offline` (`CLIPSAVE_PROCESS_ROLE=worker-offline`, placed exclusively on `backend-net` with `internal: true`, zero egress proxy, and zero API/Turnstile/signing secrets).
- **Consequences:** Even if a crafted container compromises `ffmpeg`, the process has no network route, no proxy, and no secrets in memory or subprocess environment. Adds one extra queue handoff (`clipsave` -> `clipsave-convert`) and shared-volume staging step for jobs that require transcoding.

## ADR-004: Smokescreen Egress Proxy + Internal Networks Instead of Only Python URL Checks

- **Context:** Pure application-level URL checks in Python are vulnerable to TOCTOU DNS rebinding, subtle `urllib`/library parser differentials, or child binaries (`yt-dlp` sub-libraries or `ffmpeg`) bypassing Python hooks.
- **Decision:** Combine Python URL/DNS/redirect validation (`clipsave/security.py`, `_SafeRedirectHandler`) with Docker `internal: true` networks and Stripe Smokescreen (`docker/smokescreen/main.go`) restricting egress to ports `80` and `443` on public IPs only.
- **Consequences:** Defense in depth: even if Python validation were bypassed or a subprocess ignored `HTTP_PROXY`, the container kernel has no route to the internet or host metadata service (`169.254.169.254`). Requires role-scoped DNS validation (`_should_skip_local_dns`) so the online worker delegates DNS to Smokescreen.

## ADR-005: Private/DRM/Login Bypass Out of Scope; Legitimate Local-Session Alternative

- **Context:** Users sometimes want to save media they have legitimate access to (e.g., age-checked or account-scoped clips), while public web downloaders must never collect third-party user credentials or circumvent DRM/paywalls.
- **Decision:** Explicitly prohibit DRM, paywall, and private-content bypasses. Forbid cookies in the web API and server workers (`tests/test_isolation.py` enforces that `cli_cookies.py` is never imported there), and offer `--cookies-from-browser` exclusively in the local CLI and local desktop client.
- **Consequences:** Zero user credentials or cookies ever touch the server, eliminating cross-user session leakage and credential liability.

## ADR-006: Tauri Desktop App (Not a Browser Extension) for Local Sessions

- **Context:** Supporting user-authenticated local downloads requires invoking `yt-dlp` and `ffmpeg` binaries on the user's machine. Browser extensions run in a restricted sandbox and require separate native-messaging host installers to launch external executables.
- **Decision:** Build a standalone local-only Tauri v2 desktop app (`desktop/`) bundling SHA-256 verified `yt-dlp` and `ffmpeg` sidecars with `connect-src 'none'`, zero shell/fs WebView permissions, and Rust-enforced SSRF and argv validation.
- **Consequences:** Self-contained single-installer distribution with cryptographic sidecar verification and zero reliance on browser extension stores or native-messaging shims. Requires platform code signing (Authenticode / Apple Developer ID) before distributing public installers.

## ADR-007: Cloudflare Plan Limits & Planned Grey-Cloud Download Subdomain ("Option A")

- **Context:** Cloudflare Free and Pro plans cap proxied HTTP request bodies at `100 MB` and restrict serving disproportionate non-HTML/video traffic through Cloudflare's orange-cloud CDN proxy.
- **Decision:** Enforce `CLIPSAVE_UPLOAD_MAX_MB=100` (and `102MB` at Caddy) to stay within proxied upload bounds, and design "Option A" (**Planned, not implemented**): keep the UI and control API behind Cloudflare proxy (WAF + Turnstile), while routing `/api/download/{token}` large media streams directly to a DNS-only (grey-cloud) subdomain (`dl.<YOUR_DOMAIN>`) terminated by Caddy.
- **Consequences:** Respects Cloudflare proxy limits while retaining WAF/Turnstile protection on job creation. Remains unimplemented until a public VPS deployment is provisioned.

## ADR-008: Shared Core Engine Across CLI and Web Backend (and Mirrored Security Invariants on Desktop)

- **Context:** Maintaining separate download, validation, and filename-sanitization implementations for CLI and web API creates drift and security regressions.
- **Decision:** Centralize `MediaEngine`, URL/SSRF checks, filename sanitization, and `ffmpeg` safety in `clipsave/`, reused by both `clipsave.cli` and `clipsave.api`/`clipsave.worker`. Because the Tauri desktop app ships without a Python runtime, its Rust backend (`desktop/src-tauri/src/`) mirrors the same SSRF, filename sanitization, query redaction, and allowlist rules.
- **Consequences:** Security fixes in `clipsave/security.py` and `clipsave/media_safety.py` automatically protect both CLI and server jobs; desktop parity is verified independently via `desktop/src-tauri/tests/security_tests.rs`.
