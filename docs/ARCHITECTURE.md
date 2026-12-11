# ClipSave Architecture

ClipSave separates **user-facing request handling**, **untrusted outbound media fetching**, **untrusted media transcoding**, and **local-session desktop execution** into distinct trust zones.

## 1. System Overview

```mermaid
flowchart TB
    subgraph ClientSide["User Devices"]
        CLI["CLI (clipsave / python -m clipsave)"]
        DESK["Tauri v2 Desktop App (local-only)"]
        WEB["Web Browser"]
    end

    subgraph SharedCore["Shared Core Engine (clipsave/)"]
        ENG["MediaEngine + security.py + media_safety.py"]
    end

    subgraph Edge["Internet Edge"]
        CF["Cloudflare (DNS, WAF, Turnstile)"]
        CADDY["Caddy HTTPS Reverse Proxy (:80/:443)"]
    end

    subgraph AppTier["Application Tier (Docker Compose)"]
        FE["Next.js Frontend (:3000)"]
        API["FastAPI Server (:8000)"]
        REDIS[("Redis 7.4 (:6379)")]
        VOL[("Shared Volume /var/lib/clipsave/jobs")]
        W_ON["Online Worker (process_role=worker)"]
        W_OFF["Offline Worker (process_role=worker-offline)"]
        PROXY["egress-proxy (Smokescreen :4750)"]
    end

    CLI --> ENG
    WEB -->|HTTPS| CF --> CADDY
    CADDY -->|"/"| FE
    CADDY -->|"/api/*"| API
    API --> ENG
    API --> REDIS
    API --> VOL
    API -->|HTTPS Turnstile / Thumbnails| PROXY
    W_ON --> REDIS
    W_ON --> VOL
    W_ON -->|HTTP/HTTPS 80,443| PROXY
    W_OFF --> REDIS
    W_OFF --> VOL
    DESK -->|"Allowlisted argv + SHA-256 sidecars"| LOCAL_BIN["Local yt-dlp + ffmpeg"]
```

- **CLI & Web Backend** share the same Python package (`clipsave/engine.py`, `clipsave/security.py`, `clipsave/media_safety.py`).
- **Desktop App (`desktop/`)** does not contact any ClipSave server; its Rust backend enforces equivalent SSRF, argv allowlist, checksum, and privacy checks locally before spawning bundled `yt-dlp` and `ffmpeg` sidecars.

## 2. Web Request Flow (URL Download / Conversion)

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant FE as Next.js Frontend
    participant API as FastAPI API
    participant R as Redis
    participant W1 as Online Worker (yt-dlp)
    participant P as Smokescreen Proxy
    participant W2 as Offline Worker (ffmpeg)

    User->>FE: Paste media URL & click Inspect
    FE->>API: POST /api/info {url}
    API->>API: validate_url + reverify_url_dns + rate limit + blocklist check
    API->>P: Fetch metadata via SafeYoutubeDL (through proxy in server mode)
    API->>R: Store signed thumbnail token (TTL 900s)
    API-->>FE: InfoResponse + /api/thumbnail/{token} + X-ClipSave-Session

    User->>FE: Select format/quality + complete Turnstile + Submit
    FE->>API: POST /api/jobs {url, type, ..., turnstile_token}
    API->>P: Verify Turnstile token (challenges.cloudflare.com)
    API->>R: Create job record (256-bit job_id) + enqueue to clipsave queue
    API-->>FE: 202 Accepted {job_id, status: "queued"}

    W1->>R: Pop job from clipsave queue
    W1->>P: Fetch media via SafeYoutubeDL (ports 80/443, non-public IPs blocked)
    alt Raw MP4 (no ffmpeg conversion needed)
        W1->>R: Mark job done + output_path
    else Needs ffmpeg (audio, gif, webm, mkv, trim, compress, subtitle, thumbnail, batch)
        W1->>R: Update progress=50, enqueue to clipsave-convert queue
        W2->>W2: Magic-byte/polyglot scan + ffprobe + ffmpeg (-protocol_whitelist file,pipe)
        W2->>R: Mark job done + output_path; delete staged raw files
    end

    FE->>API: Poll GET /api/jobs/{job_id}
    API->>R: Issue HMAC-signed single-use token (TTL 1800s)
    API-->>FE: {status: "done", download_url: "/api/download/{token}"}
    User->>API: GET /api/download/{token}
    API->>R: Claim token atomically (replay -> 410 Gone)
    API-->>User: Stream file with safe Content-Disposition
    API->>R: Delete job key, dl token, and /var/lib/clipsave/jobs/{job_id}
```

## 3. Online vs. Offline Worker Split

ClipSave enforces a strict separation between **networked fetching** and **media parsing/transcoding**:

```mermaid
flowchart LR
    Q1[("RQ Queue: clipsave")] --> W1["Online Worker (worker)<br/>CLIPSAVE_PROCESS_ROLE=worker<br/>ffmpeg_location=/dev/null"]
    W1 -->|Refuses convert_local_file / extract_audio| ERR["SecurityError"]
    W1 -->|Fetch raw media via Smokescreen| STG["/var/lib/clipsave/jobs/{job_id}/staged/"]
    W1 -->|Enqueue conversion| Q2[("RQ Queue: clipsave-convert")]
    Q2 --> W2["Offline Worker (worker-offline)<br/>CLIPSAVE_PROCESS_ROLE=worker-offline<br/>Zero internet, zero egress-proxy"]
    STG --> W2
    UP["POST /api/uploads"] --> Q2
    W2 -->|"validate_magic_and_scan_polyglot -> ffprobe -> ffmpeg"| OUT["/var/lib/clipsave/jobs/{job_id}/output.*"]
```

**Why this split exists:**
- `ffmpeg` and `ffprobe` are complex C parsers exposed to untrusted remote streams and uploaded files. If an attacker crafts a malicious media container or playlist (such as an `.m3u8` referencing `http://169.254.169.254/` or an internal service), running `ffmpeg` in a container with network access could trigger SSRF or exfiltrate secrets.
- `worker` sets `ffmpeg_location = os.devnull` in `_base_ydl_opts()` and raises `SecurityError` if any conversion method (`extract_audio`, `convert_local_file`, `offline_batch_convert_and_zip`) or `_job_runner` conversion mode is invoked.
- `worker-offline` sits **only** on `backend-net` (`internal: true`), has no `CLIPSAVE_EGRESS_PROXY_URL`, no `CLIPSAVE_SIGNING_SECRET`, no `CLIPSAVE_TURNSTILE_SECRET`, and spawns `ffmpeg`/`ffprobe` with a sterile environment (`build_minimal_media_subprocess_env`).

## 4. Network Isolation (Docker Compose)

```mermaid
flowchart TB
    INET(("Internet"))
    subgraph EdgeNet["edge-net (172.28.0.0/24 - prod overlay)"]
        CADDY["caddy (172.28.0.10)<br/>Ports 80, 443"]
        FE["frontend (172.28.0.30)<br/>Port 3000"]
        API_E["api (172.28.0.20)"]
    end
    subgraph PubNet["public-net (bridge)"]
        API_P["api"]
        PROXY["egress-proxy (Smokescreen :4750)<br/>Allowed outbound ports: 80, 443 only"]
    end
    subgraph ProxyNet["proxy-net (internal: true)"]
        PROXY_I["egress-proxy"]
        W_ON["worker"]
        API_X["api"]
    end
    subgraph BackNet["backend-net (internal: true)"]
        REDIS["redis (:6379, auth required)"]
        API_B["api"]
        W_ON_B["worker"]
        W_OFF["worker-offline (NO other network)"]
    end

    INET <--> CADDY
    CADDY --> FE
    CADDY --> API_E
    PROXY <-->|80/443 public IPs only| INET
    W_ON --> PROXY_I
    API_X --> PROXY_I
    API_B --> REDIS
    W_ON_B --> REDIS
    W_OFF --> REDIS
```

- `worker` is attached only to `proxy-net` (`internal: true`) and `backend-net` (`internal: true`). It has no direct route to the host or internet.
- `worker-offline` is attached **only** to `backend-net` (`internal: true`). Even if compromised, it cannot open outbound TCP/UDP connections or reach `egress-proxy`.
- `egress-proxy` runs `docker/smokescreen/main.go` in front of Stripe Smokescreen `v1.0.1`, enforcing ports `80` and `443` only and blocking all private, loopback, link-local, and cloud metadata IPs after DNS resolution.

## 5. Component Inventory

| Component | Responsibility | Technology | Trust Level |
| --- | --- | --- | --- |
| `CF Edge` | DNS proxy, WAF, DDoS mitigation, Turnstile | Cloudflare | Trusted edge |
| `caddy` | TLS termination, security headers, `/api/metrics` block, `102MB` body cap | Caddy 2 Alpine | Trusted reverse proxy (`172.28.0.10`) |
| `frontend` | User interface, client-side validation, Turnstile widget | Next.js 16 + React 19 + Tailwind | Untrusted client runtime (zero secrets) |
| `api` | Input validation, Turnstile check, rate limits, job creation, single-use streaming, thumbnail proxy | FastAPI + Uvicorn (`--proxy-headers`) | Trusted backend |
| `redis` | Job state, rate-limit counters, blocklists, DLQ, RQ queues | Redis 7.4 Alpine (auth, `volatile-lru`, dangerous cmds disabled) | Internal state store |
| `egress-proxy` | SSRF-filtering HTTP/HTTPS CONNECT proxy (ports 80/443, public IPs only) | Go guard + Stripe Smokescreen v1.0.1 | Network boundary enforcer |
| `worker` | Raw media fetching from public URLs via `yt-dlp` | Python 3.12 + RQ + `_job_runner` | Semi-trusted (handles untrusted URLs/responses; no `ffmpeg`) |
| `worker-offline` | Magic/polyglot inspection, `ffprobe`, `ffmpeg` conversion, ZIP packaging | Python 3.12 + RQ + `ffmpeg` | Isolated parser sandbox (zero network, no secrets) |
| `clipsave` CLI | Local CLI sharing core `MediaEngine` + optional local `--cookies-from-browser` | Python 3.11+ + Click + Rich | Local user-trusted process |
| `desktop` | Local-only GUI wrapping SHA-256 verified `yt-dlp`/`ffmpeg` sidecars | Tauri v2 (Rust) + React 19 | Local user-trusted process |

## 6. Data Lifecycle

ClipSave stores **no user accounts, no login credentials, and no browser cookies server-side**.

| Data Item | Where Stored | Retention / TTL | When Deleted |
| --- | --- | --- | --- |
| Job metadata (`clipsave:job:{job_id}`) | Redis | `download_ttl_seconds + 300` while queued (`2100s` default); `download_ttl_seconds` (`1800s`) when `done`/`failed` | Immediately upon completed `/api/download/{token}` stream, or on TTL expiry |
| Download token (`clipsave:dl:{token_id}`) | Redis | `1800s` (`CLIPSAVE_DOWNLOAD_TTL_SECONDS`); `300s` once claimed | Immediately after download stream completes (`finalize_download_cleanup`) or TTL expiry |
| Thumbnail proxy entry (`clipsave:thumb:{thumb_id}`) | Redis | `900s` (`CLIPSAVE_THUMBNAIL_TTL_SECONDS`) | On TTL expiry |
| Rate-limit counters (`clipsave:rl:*`) | Redis | Window TTL (`60s` info/download; `3600s` jobs/upload by default) | On window expiry (identifiers are HMAC-SHA256 hashed with `signing_secret`) |
| Blocklists (`clipsave:block:ip:*`, `clipsave:block:url:*`) | Redis | Configurable (default 30 days = `2592000s`) | Manual unblock via `clipsave.ops` or TTL expiry |
| Dead-letter records (`clipsave:dlq:{job_id}`) | Redis | `86400s` (`CLIPSAVE_DEAD_LETTER_TTL_SECONDS`) | On TTL expiry (URLs scrubbed via `scrub_sensitive_text`) |
| Job media files & staged uploads | `/var/lib/clipsave/jobs/{job_id}/` | Ephemeral (`<= 1800s + 300s`) | Staged files deleted right after offline conversion; final artifact deleted immediately after first download, on job failure, by periodic cleanup sweep (`cleanup_expired_directories` every `180s`), or oldest-first eviction when `CLIPSAVE_DISK_CAP_MB` (`2048 MB`) is reached |
