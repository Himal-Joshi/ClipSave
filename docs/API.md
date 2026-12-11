# ClipSave REST API Reference

The FastAPI backend (`clipsave/api/app.py`, `clipsave/api/routes.py`, `clipsave/api/schemas.py`) serves JSON endpoints under `/api` and streams completed media files.

- **Interactive OpenAPI docs (`/docs`, `/redoc`, `/openapi.json`)**: Enabled in `development` mode; automatically **disabled (`404`)** when `CLIPSAVE_ENV` is `production` or `staging` (`is_hardened`).
- **Response Security Headers**: Every response includes `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin`, and `Cross-Origin-Resource-Policy: same-origin`.
- **CORS**: Restricted to the single exact `CLIPSAVE_FRONTEND_ORIGIN` (`allow_credentials=False`, methods `GET`, `POST`, `OPTIONS`, headers `Content-Type`, `X-ClipSave-Session`).
- **Session Header (`X-ClipSave-Session`)**: Optional HMAC-signed anonymous token issued in the response header when absent/invalid. Used as a secondary rate-limit key behind shared NATs; rotating or omitting it never bypasses the primary per-IP limit.

## Endpoint Summary

| Method | Path | Turnstile Required (Prod/Staging) | Default Rate Limit | Purpose |
| --- | --- | --- | --- | --- |
| `POST` | `/api/info` | No | `10` req / `60s` (`info`) | Inspect URL metadata and formats |
| `POST` | `/api/jobs` | Yes (`CLIPSAVE_TURNSTILE_ENABLED=1`) | `5` req / `3600s` (`jobs`) | Enqueue URL download/conversion/batch job |
| `POST` | `/api/uploads` | Yes (`CLIPSAVE_TURNSTILE_ENABLED=1`) | `5` req / `3600s` (`upload`) | Upload local media file for offline conversion |
| `GET` | `/api/jobs/{job_id}` | No | None (ID is 256-bit random) | Poll job status, progress, and download URL |
| `GET` | `/api/download/{token}` | No | `30` req / `60s` (`download`) | Single-use streaming download of finished artifact |
| `GET` | `/api/thumbnail/{token}` | No | None (signed token + allowlist) | Fetch proxied thumbnail image |
| `GET` | `/api/health` | No | None | Check Redis, `ffmpeg`, `yt-dlp`, workers, and alerts |
| `GET` | `/api/metrics` | Blocked (`403`) externally by Caddy | None (internal only) | Operational queue, DLQ, disk, and Redis telemetry |

> **Rate-limit override note:** If `CLIPSAVE_RATE_LIMIT_MAX_REQUESTS` is explicitly set in the environment, `info`, `jobs`, and `upload` inherit that value unless their own scope-specific variable is set.

---

## `POST /api/info`

Inspect media metadata and available formats without downloading media. Rejects non-public/SSRF URLs, blocked IPs, and DMCA-blocked URLs (`HTTP 451`).

- **Request Body (`InfoRequest`, `extra="forbid"`):**
  ```json
  {
    "url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"
  }
  ```
- **Response (`200 OK`, `InfoResponse`):**
  ```json
  {
    "notice": "Only download content you own or have permission to save.",
    "source_url": "https://www.youtube.com/watch",
    "platform": "YouTube",
    "title": "Me at the zoo",
    "uploader": "jawed",
    "duration": 19,
    "thumbnail_url": "/api/thumbnail/<signed-token>",
    "formats": [
      { "format_id": "18", "resolution": "640x360", "ext": "mp4", "filesize": 500000 }
    ]
  }
  ```
- **Errors:** `400` (invalid/SSRF/unsupported URL or blocked redirect), `403` (login required, geo-blocked, or IP blocked), `404` (media removed), `422` (schema validation), `429` (rate limit), `451` (takedown block), `502` (upstream network error).

```bash
curl -s -X POST http://127.0.0.1:8000/api/info \
  -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=jNQXAC9IVRw"}'
```

---

## `POST /api/jobs`

Validate URL(s), check Turnstile (when enabled), enforce rate limit, queue backpressure (`CLIPSAVE_MAX_QUEUED_JOBS`), and disk cap (`CLIPSAVE_DISK_CAP_MB`), then enqueue an async RQ job.

- **Request Body (`JobCreateRequest`, `extra="forbid"`):**
  - `url` (`string`, max 2048 chars; required unless `type == "batch"` with `batch_urls`)
  - `type`: `"video" | "audio" | "compress" | "subtitle" | "thumbnail" | "batch"` (`"upload_convert"` is rejected with `422`)
  - `quality`: `"best" | "1080" | "720" | "480"` (default `"best"`)
  - `format`: `"mp3" | "m4a" | "wav" | "ogg"` (default `"mp3"`)
  - `bitrate`: `"128" | "192" | "320"` (default `"192"`)
  - `target_format` (optional, validated per `type`):
    - `video`: `mp4`, `webm`, `mkv`, `gif`
    - `audio`: `mp3`, `m4a`, `wav`, `ogg`
    - `compress`: `mp4`, `webm`, `mkv` (requires `target_size_mb`)
    - `subtitle`: `srt`, `vtt`
    - `thumbnail`: `jpg`, `png`
    - `batch`: `mp4`, `webm`, `mkv`, `mp3`, `m4a`, `wav`, `ogg`
  - `start_seconds` (`float >= 0`, `<= 3600`), `end_seconds` (`float > start_seconds`, `<= 3600`; range `<= CLIPSAVE_MAX_CLIP_SECONDS`)
  - `target_size_mb` (`int 1..500`, `<= CLIPSAVE_MAX_FILESIZE_MB`)
  - `thumbnail_time_seconds` (`float 0..3600`, default `1.0`)
  - `batch_urls` (`list[string]`, max 10 items)
  - `turnstile_token` (`string | null`, max 4096 chars; required when `CLIPSAVE_TURNSTILE_ENABLED=1`)
- **Response (`202 Accepted`, `JobCreateResponse`):**
  ```json
  {
    "job_id": "<256-bit-urlsafe-id>",
    "status": "queued",
    "notice": "Only download content you own or have permission to save."
  }
  ```
- **Errors:** `400` (SSRF/invalid URL or missing Turnstile token), `403` (Turnstile failed or IP blocked), `422` (Pydantic validation), `429` (rate limit), `451` (takedown block), `502` (Turnstile siteverify unreachable), `503` (queue full or disk cap reached).

```bash
curl -s -X POST http://127.0.0.1:8000/api/jobs \
  -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=jNQXAC9IVRw","type":"video","quality":"480"}'
```

---

## `POST /api/uploads`

Upload a local media file (`multipart/form-data`) for conversion strictly on `worker-offline`.

- **Form Fields:**
  - `file` (required): allowed extensions `mp4`, `mov`, `m4v`, `mkv`, `webm`, `mp3`, `m4a`, `wav`, `ogg`, `flac`, `gif`; max `CLIPSAVE_UPLOAD_MAX_MB` (`100 MB` default; `413` enforced at Caddy edge at `102MB`)
  - `target_format`: `mp4 | webm | mkv | gif | mp3 | m4a | wav | ogg | srt | vtt | jpg | png` (default `mp4`)
  - `bitrate`: `128 | 192 | 320` (default `192`)
  - `start_seconds`, `end_seconds`, `target_size_mb`, `thumbnail_time_seconds`, `turnstile_token` (optional)
- **Server-side Preflight:** Streams upload with running byte-cap check, verifies magic bytes and scans for playlists/polyglots (`validate_magic_and_scan_polyglot`), and runs `probe_media_safely` (forced demuxer, `-protocol_whitelist file,pipe`) before enqueueing to `clipsave-convert`.
- **Response (`202 Accepted`):** Same as `POST /api/jobs`.

```bash
curl -s -X POST http://127.0.0.1:8000/api/uploads \
  -F "file=@sample.mp4" \
  -F "target_format=mp3" \
  -F "bitrate=128"
```

---

## `GET /api/jobs/{job_id}`

Poll job execution status. When `status == "done"`, issues (or returns) an HMAC-SHA256 signed single-use download path (`/api/download/{token}`).

- **Response (`200 OK`, `JobStatusResponse`):**
  ```json
  {
    "job_id": "<job_id>",
    "status": "done",
    "progress": 100,
    "platform": "YouTube",
    "title": "Me at the zoo",
    "download_url": "/api/download/<signed-token>",
    "error": null
  }
  ```
- **Errors:** `404` (`Job not found or expired.`).

```bash
curl -s http://127.0.0.1:8000/api/jobs/<job_id>
```

---

## `GET /api/download/{token}`

Atomically claims the signed download token, streams the verified file in `64 KB` chunks with sanitized `Content-Disposition: attachment; filename="..."; filename*=UTF-8''...` and `Cache-Control: no-store`, and deletes the Redis job record, download token, and temporary job directory upon stream completion.

- **Response (`200 OK`):** Binary file stream (`Content-Length` set).
- **Errors:** `410 Gone` (`Link has expired or already been used.`), `429` (rate limit), `403` (IP blocked or path verification failure).

```bash
curl -OJ http://127.0.0.1:8000/api/download/<signed-token>
```

---

## `GET /api/thumbnail/{token}`

Proxies thumbnails only from `THUMBNAIL_ALLOWED_DOMAINS` (YouTube, Vimeo, Meta/Instagram, X, Reddit, Pinterest, LinkedIn, TikTok CDNs) with SSRF/DNS-rebinding/redirect validation, `CLIPSAVE_THUMBNAIL_MAX_BYTES` (`5 MB`) cap, and `ALLOWED_IMAGE_CONTENT_TYPES` (`image/jpeg`, `image/png`, `image/webp`, `image/gif`).

- **Response (`200 OK`):** Image bytes with `Cache-Control: private, max-age=300` and `X-Content-Type-Options: nosniff`.
- **Errors:** `410 Gone` (expired/invalid token), `400` (redirect/validation failure), `403` (disallowed Content-Type or security rejection), `502` (upstream failure).

---

## `GET /api/health`

Checks Redis connectivity, `ffmpeg` availability, `yt-dlp` version, active RQ workers, and alert conditions. Returns `503 Service Unavailable` with `status: "degraded"` if Redis is unreachable or `ffmpeg` is missing.

```bash
curl -s http://127.0.0.1:8000/api/health
```

```json
{
  "status": "ok",
  "redis": "ok",
  "ffmpeg": "ok",
  "ytdlp_version": "2026.12.06",
  "workers_online": 2,
  "alerts": []
}
```

---

## `GET /api/metrics`

Returns queue depth, online workers, dead-letter queue depth, job storage disk usage vs. cap, Redis memory usage, evicted keys, and active alert flags (`redis_unavailable`, `redis_memory_high`, `redis_evictions_detected`, `disk_usage_high`, `queue_backlog_high`).

In production/staging (`deploy/caddy/Caddyfile` and `deploy/nginx/clipsave.conf`), `/api/metrics` is blocked externally with **`403 Forbidden`** and should only be queried internally from the host (`docker compose exec api curl -s http://127.0.0.1:8000/api/metrics`).
