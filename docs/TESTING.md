# ClipSave Testing & Verification Guide

ClipSave uses layered automated verification across Python, TypeScript/Next.js, Rust/Tauri, and Linux Docker Compose.

## 1. Test Layers & Observed Results

| Layer | Command | Latest Observed Count / Result | Where Verified |
| --- | --- | --- | --- |
| Backend unit & security | `pytest -v` | **151 passed**, 17 deselected (`live`/`integration`) | Local (Windows, Python 3.12.0) & CI (`ubuntu-latest`) |
| Backend lint & types | `ruff check .` & `mypy clipsave` | 0 Ruff issues; 0 Mypy issues across 25 source files | Local & CI |
| Backend SAST & SCA | `bandit -r clipsave -c pyproject.toml` & `pip-audit -r requirements.txt` | 0 Bandit issues (5,631 lines); 0 known vulnerabilities | Local & CI |
| Live platform checks | `pytest -m live tests/test_live_platforms.py -v` | **5 passed** (YouTube, Instagram, LinkedIn, Pinterest `info` + YouTube proxy download) on 2026-12-11 | Local (Windows) & Weekly CI (`ytdlp-update.yml`) |
| Docker security & isolation | `pytest -m integration tests/integration/test_docker_stack.py -v` | **12 tests** | CI (`docker-and-fullstack-e2e-linux`); not run locally (Docker daemon off) |
| Frontend lint, types, unit | `cd frontend && npm run lint && npm run typecheck && npm test` | 0 lint/TS errors; **6 passed** across 2 Vitest files; 0 `npm audit` vulns | Local & CI (`frontend-unit-and-bundle-check`) |
| Frontend mocked E2E | `cd frontend && npx playwright test` | **1 passed** (`e2e/clipsave.spec.ts` on Chromium) | Local & CI (`frontend-unit-and-bundle-check`) |
| Frontend full-stack E2E | `cd frontend && npx playwright test --config=playwright.fullstack.config.ts` | **1 test** against live Docker Compose + Turnstile test keys | CI (`docker-and-fullstack-e2e-linux`); not run locally |
| Real conversion load test | `python deploy/load/real_conversion_load.py` | **30** concurrent uploads across `mp3`/`gif`/`ogg` (`24` threads, queue cap `5`), verifies `503` backpressure & 0 orphan procs/files | CI (`docker-and-fullstack-e2e-linux`); not run locally |
| Staging hardening + k6 + ZAP | `.github/workflows/ci.yml` (`deploy-staging-zap-and-load`) | Verifies Caddy HTTPS, `308` redirect, `403` `/api/metrics`, `413` body cap, XFF spoof rejection, k6 `429` burst, OWASP ZAP baseline | CI (`deploy-staging-zap-and-load`); not run locally |
| Desktop UI & Rust security | `cd desktop && npm run typecheck && npm test && cd src-tauri && cargo test --locked && cargo clippy --all-targets -- -D warnings` | **1 passed** (Vitest), **4 passed** (`security_tests.rs`), 0 Clippy warnings, 0 `npm audit` vulns (`cargo audit` in CI) | Local (Windows) & CI (`desktop-tauri-security-and-audit`) |
| Secret & container scans | `gitleaks`, `Trivy` (API, Smokescreen, Frontend) | Enforced in CI on every push/PR | CI (`secret-scan`, `docker-and-fullstack-e2e-linux`) |

### Backend Test Breakdown by File (151 Default + 17 Opt-In = 168 Total)

| File | Tests | Scope |
| --- | --- | --- |
| `tests/test_api.py` | 18 | Endpoints, headers, Turnstile, session & IP rate limits, backpressure, uploads, DLQ, DMCA `451`, `ops` CLI |
| `tests/test_cli.py` | 4 | Click CLI commands, legal notice, `ffmpeg` requirement, `--cookies-from-browser`, clean errors |
| `tests/test_engine.py` | 14 | Metadata parsing, yt-dlp error mapping, downloads, filename collisions, conversion validation |
| `tests/test_isolation.py` | 4 | AST/import isolation of `cli_cookies.py`, browser allowlist, `CLIPSAVE_FFMPEG_PATH` rules |
| `tests/test_media_safety.py` | 12 | Malicious playlists, fake extensions, polyglots, bombs, zip-slip, online/offline split, env scrubbing, real `ffmpeg` |
| `tests/test_platforms.py` | 16 | Hostname-to-platform detection across supported domains |
| `tests/test_security_files.py` | 11 | Filename sanitization, Windows reserved names, path confinement, output verification, URL redaction |
| `tests/test_security_url.py` | 59 | URL schemes, credentials, Unicode tricks, decimal/hex/octal/IPv6-mapped SSRF, DNS rebinding, `skip_dns` |
| `tests/test_ssrf_and_timeouts.py` | 8 | Redirect SSRF blocking, DNS rebinding in `safe_http_get`, hard wall-clock timeout kill, HTTP CONNECT proxy routing |
| `tests/test_startup.py` | 5 | `ffmpeg` detection and `yt-dlp` CalVer age checks |
| `tests/test_live_platforms.py` | 5 (`-m live`) | Live `fetch_info` (YouTube, Instagram, LinkedIn, Pinterest) + live HTTPS proxy download |
| `tests/integration/test_docker_stack.py` | 12 (`-m integration`) | Linux Docker Compose network, proxy, Redis, timeout, and isolation proofs |

---

## 2. Running Tests Locally

### Python Unit, Security & Static Checks

```bash
# Activate venv first
pytest -v
ruff check .
mypy clipsave
bandit -r clipsave -c pyproject.toml
pip-audit -r requirements.txt
```

### Live Platform Checks (Requires Network Access)

```bash
pytest -m live tests/test_live_platforms.py -v
```

### Frontend Checks

```bash
cd frontend
npm run lint
npm run typecheck
npm test
npm run build
npx playwright test
```

### Desktop Checks

```bash
cd desktop
npm run typecheck
npm test
npm audit
cd src-tauri
cargo test --locked
cargo clippy --all-targets -- -D warnings
```

### Linux Docker Integration Tests (Linux / Active Docker Engine Required)

```bash
export CLIPSAVE_REDIS_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
export CLIPSAVE_SIGNING_SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')
export CLIPSAVE_ENV=staging
export CLIPSAVE_TURNSTILE_ENABLED=1
export CLIPSAVE_TURNSTILE_SECRET=1x0000000000000000000000000000000AA
docker compose up --build -d
pytest -m integration tests/integration/test_docker_stack.py -v
docker compose down -v
```

---

## 3. Docker Integration Test Matrix (`tests/integration/test_docker_stack.py`)

Each test in `TestDockerSecurityStack` executes against live containers in Linux CI (`docker-and-fullstack-e2e-linux`):

| Test Method | Security Property Proved |
| --- | --- |
| `test_worker_cannot_reach_private_metadata_host_or_direct_internet` | Online `worker` cannot open direct TCP sockets to `127.0.0.1:8000`, `169.254.169.254:80`, `1.1.1.1:443`, or the Linux default gateway. |
| `test_egress_proxy_blocks_loopback_metadata_redis_and_dns_rebinding` | `egress-proxy` (Smokescreen) rejects HTTP requests to loopback, metadata IP, internal `redis:6379`, Docker bridge `172.17.0.1`, and `sslip.io` DNS-rebinding domains. |
| `test_redirects_to_loopback_and_metadata_are_blocked` | `_SafeRedirectHandler` blocks HTTP `302` redirects targeting `127.0.0.1` or `169.254.169.254`. |
| `test_public_https_works_through_egress_proxy_from_worker` | Direct `httpx` without proxy fails inside `worker`, while HTTPS via `http://egress-proxy:4750` succeeds. |
| `test_ffmpeg_inside_worker_cannot_make_direct_outbound_connections` | `/usr/bin/ffmpeg` inside `worker` with proxy env vars stripped fails to connect to `1.1.1.1` or `169.254.169.254`. |
| `test_linux_wall_clock_timeout_kills_ytdlp_and_ffmpeg_children` | `_kill_process_tree` (`os.killpg(..., SIGKILL)`) terminates child `ffmpeg` processes and `run_isolated_job` leaves zero orphan `_job_runner`/`ffmpeg`/`yt-dlp` PIDs in `/proc` after a 1s timeout. |
| `test_real_redis_hardening_and_ttls` | Unauthenticated Redis fails; `CONFIG`/`FLUSHALL`/`FLUSHDB` are disabled; `maxmemory_policy == volatile-lru`; `/docs` & `/openapi.json` return `404`; Turnstile rejects missing tokens; every `clipsave:*` Redis key family has `TTL > 0`. |
| `test_api_ignores_spoofed_x_forwarded_for_from_untrusted_source` | `uvicorn` ignores spoofed `X-Forwarded-For` headers from untrusted callers and rate-limits by real socket peer IP. |
| `test_egress_proxy_restricts_ports_to_80_and_443_only` | `egress-proxy` rejects requests to ports `8080`, `8443`, `22`, and `25` with `403`/`502`. |
| `test_offline_worker_has_no_network_and_processes_upload` | `worker-offline` cannot reach `egress-proxy`, `1.1.1.1`, `169.254.169.254`, or `127.0.0.1:8000`; rejects `.m3u8` disguised as `.mp4`; converts a real uploaded MP4 to MP3 end-to-end. |
| `test_online_worker_never_runs_ffmpeg_and_routes_conversions_offline` | Online `worker` raises `SecurityError` on `convert_local_file`; staged media on `clipsave-convert` is converted to GIF by `worker-offline`. |
| `test_offline_worker_minimal_env_mount_and_seccomp_hardening` | `worker-offline` runs with `NoNewPrivs=1`, `CapEff=0`, read-only rootfs, zero proxy/signing/Turnstile secrets in env, no `/app/downloads` mount, and passes zero `CLIPSAVE_*`/`REDIS`/`SECRET`/`PROXY` vars to `ffprobe`. |
