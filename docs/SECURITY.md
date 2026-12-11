# ClipSave Security Architecture & Threat Model

## 1. Threat Model

### Assets to Protect
- **Host & cloud metadata credentials** (e.g., `169.254.169.254`, host loopback services, internal Redis)
- **Application secrets** (`CLIPSAVE_SIGNING_SECRET`, `CLIPSAVE_REDIS_PASSWORD`, `CLIPSAVE_TURNSTILE_SECRET`)
- **User privacy & local sessions** (zero server-side cookie/account storage; local browser cookies in CLI/desktop only)
- **Server compute, memory, disk, and bandwidth** (preventing DoS via stream bombs, oversized uploads, or queue floods)

### Threat Actors
- **Remote unauthenticated web users** submitting crafted URLs (SSRF, redirect chains, DNS rebinding, command/path injection), malicious media files (`m3u8`, `ffconcat`, polyglots, decompression bombs), or automated abuse/DoS bursts.
- **Malicious upstream media servers** returning HTTP redirects to internal targets, slowloris streams, oversized responses, or malformed containers/thumbnails.
- **Compromised subprocesses (`yt-dlp` / `ffmpeg`)** resulting from parser bugs in C libraries or Python extractors.

### Entry Points
- Web API (`POST /api/info`, `POST /api/jobs`, `POST /api/uploads`, `GET /api/jobs/{id}`, `GET /api/download/{token}`, `GET /api/thumbnail/{token}`)
- CLI arguments and environment variables (`clipsave`, `CLIPSAVE_*`)
- Desktop Tauri IPC commands (`inspect_local_media`, `start_local_download`, `accept_legal_consent`, `get_sidecar_status`)

### Out of Scope
- Bypassing DRM, paywalls, login gates, or platform access controls.
- Compromised host kernel, hypervisor, or physical device access.
- DDoS mitigation above the origin without Cloudflare edge proxying.

---

## 2. Security Controls (CIA Triad)

| Pillar | Control | Threat Addressed | Verification (Test / CI Job) | Status |
| --- | --- | --- | --- | --- |
| **Confidentiality** | No accounts/cookies on server; `cli_cookies.py` isolated from API/worker | Credential exposure or cross-user session leakage | `tests/test_isolation.py` (`test_api_and_worker_never_import_cli_or_cookie_modules`) | Verified locally & in CI |
| **Confidentiality** | `redact_url` / `scrub_sensitive_text` + `_YdlSilentLogger` | Signed tokens or query params leaked in logs/errors | `tests/test_security_files.py`, `desktop/src-tauri/tests/security_tests.rs` | Verified locally & in CI |
| **Confidentiality** | 256-bit `job_id`; HMAC-SHA256 single-use download tokens + TTL purge | Guessing job IDs or replaying download URLs | `tests/test_api.py` (`test_api_jobs_lifecycle_single_use_download_and_cleanup`) | Verified locally & in CI |
| **Confidentiality** | Sterile subprocess env (`build_minimal_media_subprocess_env`) | Leaking `CLIPSAVE_*`, Redis, or proxy credentials to `ffmpeg`/`ffprobe` | `tests/test_media_safety.py`, `tests/integration/test_docker_stack.py` | Verified locally & in CI |
| **Integrity** | URL + DNS rebinding + redirect SSRF validation + Smokescreen ports 80/443 | SSRF to loopback, RFC1918, CGNAT, or cloud metadata | `tests/test_security_url.py`, `tests/test_ssrf_and_timeouts.py`, `test_docker_stack.py` | Verified locally & in CI |
| **Integrity** | Magic bytes + polyglot scan + forced demuxers + `-protocol_whitelist file,pipe` | Arbitrary file read or SSRF via `ffmpeg` playlists/polyglots | `tests/test_media_safety.py`, `test_docker_stack.py` | Verified locally & in CI |
| **Integrity** | Online/offline worker split (`worker-offline` has zero network) | Compromised `ffmpeg` making outbound connections | `tests/test_media_safety.py`, `test_docker_stack.py` | Verified locally & in CI |
| **Integrity** | Filename sanitization (`sanitize_filename`), `is_relative_to`, zip-slip checks | Path traversal, Windows reserved names, zip-slip | `tests/test_security_files.py`, `tests/test_media_safety.py` | Verified locally & in CI |
| **Integrity** | Tauri sidecar SHA-256 verification + allowlisted argv + `--` terminator | Binary tampering or CLI flag injection on desktop | `desktop/src-tauri/tests/security_tests.rs` | Verified locally & in CI |
| **Availability** | Turnstile + Redis per-IP/session rate limits + trusted `--forwarded-allow-ips` | Automated job spam and `X-Forwarded-For` spoofing | `tests/test_api.py`, `test_docker_stack.py`, `k6_burst.js` | Verified locally & in CI |
| **Availability** | Queue backpressure (`503`), `CLIPSAVE_DISK_CAP_MB`, `102MB` Caddy body cap | Queue exhaustion and disk-fill DoS | `tests/test_api.py`, `real_conversion_load.py`, CI Caddy 413 check | Verified locally & in CI |
| **Availability** | Wall-clock timeout + `os.killpg(..., SIGKILL)` + POSIX `setrlimit` | Slowloris hangs and decoder CPU/memory exhaustion | `tests/test_ssrf_and_timeouts.py`, `test_docker_stack.py` | Verified locally & in CI |

---

## 3. SSRF Defense in Depth

ClipSave enforces SSRF protections across four independent layers (`clipsave/security.py`, `clipsave/engine.py`, `docker/smokescreen/main.go`, `docker-compose.yml`):

1. **Syntactic & Encoding Validation (`validate_url`)**:
   - Rejects non-`http`/`https` schemes (`file://`, `ftp://`, `gopher://`, `javascript:`, `data:`), lengths > `2048`, whitespace, backslashes, and `Cc`/`Cf`/`Cs` invisible/control Unicode characters.
   - Rejects embedded credentials (`user:pass@`, `@`, `%40`) and non-NFKC authority characters (such as full-width `＠` or `１２７`).
   - Blocks non-canonical numeric host encodings (decimal `2130706433`, hex `0x7f000001`, octal `0177.0.0.1`, shorthand `127.1`) via `_NUMERIC_LABEL_RE`.
   - Checks IDNA-encoded hostnames against `_BLOCKED_HOSTNAMES` (`localhost`, `metadata.google.internal`, `metadata.goog`, `instance-data`, etc.) and suffixes (`.localhost`, `.local`, `.internal`).
   - Validates literal IPv4 and IPv6 addresses (including IPv4-mapped `::ffff:127.0.0.1`, 6to4, and Teredo) with `_is_public_ip`, blocking loopback, RFC1918, CGNAT `100.64.0.0/10`, link-local `169.254.0.0/16`, benchmarking, multicast, documentation, and reserved ranges.
2. **DNS Verification & Rebinding Mitigation (`reverify_url_dns`)**:
   - Resolves hostnames via `socket.getaddrinfo` and verifies every returned IP is globally routable, then re-resolves immediately before network access.
   - **Role-scoped DNS behavior (`_should_skip_local_dns`):** In `worker` mode (`CLIPSAVE_PROCESS_ROLE=worker`) with `CLIPSAVE_EGRESS_PROXY_URL` configured and no custom test resolver injected, the worker container sits on `internal: true` Docker networks where external DNS is disabled; local DNS lookup is skipped in Python so the request passes to Smokescreen, which performs DNS resolution and IP validation at connection time. `api` and `cli` processes always verify DNS locally.
3. **Redirect Hop Validation (`_SafeRedirectHandler`, `safe_http_get`)**:
   - `SafeYoutubeDL` replaces `yt-dlp`'s urllib `RedirectHandler` with `_SafeRedirectHandler`, validating and DNS-reverifying every HTTP `301`/`302`/`303`/`307`/`308` `Location` target before following it.
   - Thumbnail proxying (`safe_http_get`) disables automatic redirects (`follow_redirects=False`), validates every hop up to `max_redirects=3`, and enforces `THUMBNAIL_ALLOWED_DOMAINS` on every hop.
4. **Network Isolation & Smokescreen Egress Guard**:
   - `worker` has no route to `public-net` or the host (`proxy-net` and `backend-net` are `internal: true`).
   - `egress-proxy` runs `docker/smokescreen/main.go` wrapping Stripe Smokescreen `v1.0.1`, permitting **only ports 80 and 443** (rejecting `Host` port smuggling and non-80/443 `CONNECT` targets) and blocking private/loopback/metadata IPs after DNS resolution.

---

## 4. Malicious-File Defense & `ffmpeg` Hardening

Untrusted uploaded files (`POST /api/uploads`) and staged URL sources go through `clipsave/media_safety.py` before reaching `worker-offline`:

| Attack Input | Defense Behavior | Verifying Test (`tests/test_media_safety.py`) |
| --- | --- | --- |
| `.m3u8` playlist referencing `file:///etc/passwd` | Rejected by playlist marker scan & magic-byte check | `test_malicious_m3u8_file_etc_passwd_rejected` |
| `.m3u8` with `#EXT-X-KEY` pointing to `169.254.169.254` | Rejected by playlist/metadata marker scan & forced demuxer | `test_malicious_m3u8_metadata_ip_rejected` |
| `ffconcat version 1.0` list disguised as `.mp4` | Rejected by `ffconcat` marker scan & magic-byte check | `test_malicious_ffmpeg_concat_list_rejected` |
| Fake extension (PNG renamed `.mp4`, ZIP renamed `.mp3`) | Rejected by `_ARCHIVE_OR_EXEC_PREFIXES` & `_matches_magic_signature` | `test_malicious_fake_extension_rejected` |
| Polyglot (valid `ftyp` MP4 header + embedded `#EXTM3U` / `PK\x05\x06`) | Rejected by head + tail `_EMBEDDED_POLYGLOT_MARKERS` scan | `test_malicious_polyglot_payload_rejected` |
| Decompression / stream bomb (`16384x16384`, `10000` fps, `attachment` stream, `hls` demuxer) | Rejected by `inspect_probe_payload` caps (`_MAX_STREAMS=4`, `_MAX_FPS=120`, resolution, bitrate, disallowed demuxers) | `test_malicious_decompression_bomb_rejected` |
| Oversized upload (`> CLIPSAVE_UPLOAD_MAX_MB`) | Aborted during streaming read & checked against `max_bytes` | `test_malicious_oversized_upload_rejected` |
| Path traversal filename (`../../etc/passwd`, `..\..\Windows\System32\cmd.exe`) | Flattened to safe stem via `sanitize_filename`; zip-slip double-checked | `test_malicious_path_traversal_filename_rejected` |

**`ffmpeg` / `ffprobe` Runtime Hardening:**
- **Forced demuxers (`EXT_TO_FORCED_DEMUXER`)**: Always passes `-f <forced_format>`; auto-detection is never permitted.
- **Protocol whitelist**: Passes `-protocol_whitelist file,pipe` to both `ffprobe` and `ffmpeg` (no `http`, `https`, `tcp`, `udp`, `concat`, `crypto`, or `subfile`).
- **Preflight probe (`probe_media_safely`)**: Runs `ffprobe` under `RLIMIT_AS` (capped at `min(512, subprocess_memory_mb)` MB), `RLIMIT_CPU=15s`, `RLIMIT_NOFILE=128`, and `timeout=10s` on POSIX.
- **Allowlisted argv + `shell=False`**: `build_safe_ffmpeg_command` injects `-nostdin`, `-threads 2`, `-map_metadata -1`, `-max_muxing_queue_size 1024`, `-t <max_duration>`, and `-fs <max_filesize_bytes>`.
- **Sterile environment**: `build_minimal_media_subprocess_env` strips all `CLIPSAVE_*`, Redis, proxy, and cloud credential environment variables.

---

## 5. Abuse Controls & Resource Limits

- **Cloudflare Turnstile**: `POST /api/jobs` and `POST /api/uploads` verify tokens against `https://challenges.cloudflare.com/turnstile/v0/siteverify` via `egress-proxy` when `CLIPSAVE_TURNSTILE_ENABLED=1`.
- **Rate Limiting (`clipsave/api/rate_limit.py`)**: Redis fixed-window counters keyed by HMAC-SHA256 hashed client IP (`_client_bucket_key`) and secondary signed session (`_session_bucket_key`). Defaults: `info` 10/60s, `jobs` 5/3600s, `upload` 5/3600s, `download` 30/60s. Uvicorn runs with `--proxy-headers` and `CLIPSAVE_FORWARDED_ALLOW_IPS` scoped strictly to Caddy (`172.28.0.10`).
- **Backpressure & Caps**: `CLIPSAVE_MAX_QUEUED_JOBS=25` (`503`), `CLIPSAVE_DISK_CAP_MB=2048` (`503` + oldest-first eviction down to 90%), `CLIPSAVE_UPLOAD_MAX_MB=100` (Caddy `102MB`), `CLIPSAVE_MAX_FILESIZE_MB=500`, `CLIPSAVE_MAX_DURATION_SECONDS=3600`, `CLIPSAVE_MAX_CLIP_SECONDS=1800`.
- **Wall-Clock Timeouts & Process-Tree Kill**: `_job_runner` runs in a new POSIX session (`start_new_session=True`) with `RLIMIT_AS`, `RLIMIT_FSIZE`, `RLIMIT_CPU`, `RLIMIT_NOFILE`. On `TimeoutExpired`, `_kill_process_tree` calls `os.killpg(proc.pid, signal.SIGKILL)` on Linux/POSIX (`proc.kill()` on Windows).

---

## 6. Production Fail-Closed Mode

When `CLIPSAVE_ENV=production` or `CLIPSAVE_ENV=staging` (`clipsave/config.py`), `Settings.from_env()` raises `ValueError` and refuses to start if any of the following hold:

- `CLIPSAVE_SIGNING_SECRET` is unset or shorter than 32 characters (except `worker-offline`)
- `CLIPSAVE_TURNSTILE_ENABLED` is not enabled or `CLIPSAVE_TURNSTILE_SECRET` is missing (except `worker-offline`)
- `CLIPSAVE_REDIS_URL` does not contain a password
- `CLIPSAVE_EGRESS_PROXY_URL` is unset (or set on `worker-offline`, which forbids it)
- `CLIPSAVE_FORWARDED_ALLOW_IPS` is `*`
- `CLIPSAVE_DEBUG` is enabled (`1`/`true`)
- In `production` specifically: `CLIPSAVE_TURNSTILE_SECRET` or Turnstile site key matches Cloudflare's `1x`/`2x`/`3x` test keys

---

## 7. Supply-Chain & CI Security

- **GitHub Actions**: All third-party actions in `.github/workflows/ci.yml` and `ytdlp-update.yml` are pinned by full commit SHA.
- **Container Images**: Base images in `Dockerfile`, `docker-compose.yml`, `deploy/docker-compose.prod.yml`, `docker/smokescreen/Dockerfile`, `frontend/Dockerfile`, and `grafana/k6` in CI are pinned by SHA-256 digest.
- **Automated Updates**: `.github/dependabot.yml` checks GitHub Actions, Docker, pip, and npm weekly; `ytdlp-update.yml` tests weekly `yt-dlp` bumps against unit, live platform, `bandit`, and `pip-audit` checks before opening a PR.
- **Automated Scanners**: `gitleaks` (secret scan), `ruff`, `mypy --strict`, `bandit`, `pip-audit`, `npm audit`, `Trivy` (CRITICAL/HIGH unfixed-ignored on API, Smokescreen, and Frontend images), `cargo-audit`, `cargo clippy -D warnings`, and OWASP ZAP Baseline (`zaproxy/action-baseline`).

---

## 8. Known Limitations & Accepted Risks

- **CSP `style-src 'unsafe-inline'` (Web Frontend)**: `frontend/next.config.ts` includes `'unsafe-inline'` in `style-src` for Next.js / Tailwind runtime styles (`script-src` remains `'self' https://challenges.cloudflare.com` with `object-src 'none'`). The desktop app enforces strict `style-src 'self'` without `'unsafe-inline'`.
- **Missing `Cross-Origin-Embedder-Policy` (`COEP`)**: `COEP` is intentionally not set so Cloudflare Turnstile's iframe and embedded assets are not blocked; `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy: same-origin` are enforced.
- **Cloudflare Origin Lockdown Unverified on Live VPS**: `ufw` IP allowlisting for Cloudflare CIDRs is documented in [deploy/docs/PRODUCTION_RUNBOOK.md](../deploy/docs/PRODUCTION_RUNBOOK.md) and [docs/DEPLOYMENT.md](DEPLOYMENT.md), but has not been verified against a live public VPS.
- **Extractor Volatility**: Upstream platform HTML/API changes can break `yt-dlp` extractors without notice; datacenter IPs are blocked more aggressively than residential connections.
- **Single-Node Scale**: API and workers share a single Docker volume (`clipsave_jobs`) and single Redis instance.
- **Unsigned Desktop Builds**: Windows Authenticode and macOS Developer ID / notarization signing are documented in [desktop/docs/CODE_SIGNING.md](../desktop/docs/CODE_SIGNING.md), not yet provisioned with paid certificates.

---

## 9. Responsible Disclosure

If you discover a security vulnerability in ClipSave, please report it privately rather than opening a public GitHub issue:

- **Contact:** `<SECURITY_CONTACT_EMAIL>`
- Include steps to reproduce, affected component/commit, and potential impact.
