"""FastAPI route handlers for ClipSave Phase 2."""

from __future__ import annotations

import secrets
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

import httpx
import yt_dlp.version
from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from redis import Redis
from rq import Queue, Retry, Worker

from clipsave.api.rate_limit import (
    enforce_disk_cap,
    enforce_ip_not_blocked,
    enforce_queue_backpressure,
    enforce_rate_limit,
    enforce_url_not_blocked,
    get_directory_size_bytes,
    issue_session_token,
    resolve_session_id,
)
from clipsave.api.schemas import (
    AudioBitrate,
    FormatItemResponse,
    HealthResponse,
    InfoRequest,
    InfoResponse,
    JobCreateRequest,
    JobCreateResponse,
    JobStatusResponse,
    JobType,
    MetricsResponse,
    UploadTargetFormat,
)
from clipsave.api.thumbnails import fetch_proxied_thumbnail, register_thumbnail_token
from clipsave.api.turnstile import verify_turnstile_token
from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import (
    ClipSaveError,
    GeoBlockedError,
    JobNotFoundError,
    LoginRequiredError,
    MediaRemovedError,
    NetworkError,
    QueueFullError,
    RateLimitError,
    RedirectBlockedError,
    SecurityError,
    TakedownError,
    TokenExpiredError,
    UnsupportedSiteError,
    ValidationError,
)
from clipsave.logging_utils import get_logger, redact_url, scrub_sensitive_text, strip_url_query
from clipsave.media_safety import (
    probe_media_safely,
    resolve_ffmpeg_binaries,
    validate_magic_and_scan_polyglot,
)
from clipsave.platforms import detect_platform
from clipsave.security import (
    ALLOWED_OUTPUT_EXTENSIONS,
    ALLOWED_UPLOAD_EXTENSIONS,
    ResolverFn,
    reverify_url_dns,
    safe_content_disposition,
    sanitize_filename,
    validate_url,
    verify_output_file,
)
from clipsave.startup import check_ffmpeg
from clipsave.worker.jobs import JobStore, execute_media_job

LEGAL_NOTICE = "Only download content you own or have permission to save."
_STREAM_CHUNK_BYTES = 65_536


def _map_api_error(exc: ClipSaveError) -> HTTPException:
    """Translate domain exceptions to generic, non-leaky HTTP error responses."""
    if isinstance(exc, (ValidationError, UnsupportedSiteError)):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or unsupported media URL.",
        )
    if isinstance(exc, RedirectBlockedError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="URL redirect blocked by security policy.",
        )
    if isinstance(exc, LoginRequiredError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Authentication is required by the source. "
                "ClipSave does not bypass login or DRM."
            ),
        )
    if isinstance(exc, GeoBlockedError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Media is restricted in the server region.",
        )
    if isinstance(exc, MediaRemovedError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Media is unavailable or has been removed.",
        )
    if isinstance(exc, JobNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found or expired.",
        )
    if isinstance(exc, TokenExpiredError):
        return HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Link has expired or already been used.",
        )
    if isinstance(exc, RateLimitError):
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please wait before retrying.",
        )
    if isinstance(exc, QueueFullError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Processing queue is currently full. Please retry shortly.",
        )
    if isinstance(exc, NetworkError):
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to reach upstream media source.",
        )
    if isinstance(exc, TakedownError):
        return HTTPException(
            status_code=status.HTTP_451_UNAVAILABLE_FOR_LEGAL_REASONS,
            detail="Content is unavailable due to an abuse or DMCA takedown block.",
        )
    if isinstance(exc, SecurityError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Request rejected by security policy.",
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Unable to process request.",
    )


def _client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _resolve_or_issue_session(request: Request, response: Response, secret: str) -> str:
    raw = request.headers.get("x-clipsave-session") or request.cookies.get("clipsave_sid")
    verified = resolve_session_id(raw, secret)
    if verified:
        return verified
    issued = issue_session_token(secret)
    response.headers["X-ClipSave-Session"] = issued
    return resolve_session_id(issued, secret) or issued


def _collect_telemetry(
    *,
    redis_client: Redis,
    queue: Any,
    settings: Settings,
) -> dict[str, Any]:
    """Gather non-sensitive operational metrics and threshold alerts."""
    redis_ok = False
    workers_online = 0
    queue_depth = 0
    dlq_depth = 0
    used_mem = 0
    max_mem = 0
    evicted = 0

    try:
        redis_ok = bool(redis_client.ping())
    except Exception:
        redis_ok = False

    if redis_ok:
        try:
            queue_depth = len(queue)
        except Exception:
            queue_depth = 0
        try:
            if isinstance(queue, Queue):
                workers_online = len(Worker.all(connection=redis_client))
        except Exception:
            workers_online = 0
        try:
            mem_info = redis_client.info("memory")
            if isinstance(mem_info, dict):
                used_mem = int(mem_info.get("used_memory") or 0)
                max_mem = int(mem_info.get("maxmemory") or 0)
        except Exception:
            used_mem = 0
            max_mem = 0
        try:
            stats_info = redis_client.info("stats")
            if isinstance(stats_info, dict):
                evicted = int(stats_info.get("evicted_keys") or 0)
        except Exception:
            evicted = 0
        try:
            dlq_depth = sum(
                1 for _ in redis_client.scan_iter(match="clipsave:dlq:*", count=100)
            )
        except Exception:
            dlq_depth = 0

    disk_used = get_directory_size_bytes(settings.job_storage_dir)
    disk_cap = settings.disk_cap_bytes
    mem_pct = round((used_mem / max_mem) * 100.0, 2) if max_mem > 0 else 0.0
    disk_pct = round((disk_used / disk_cap) * 100.0, 2) if disk_cap > 0 else 0.0

    alerts: list[str] = []
    if not redis_ok:
        alerts.append("redis_unavailable")
    if max_mem > 0 and mem_pct >= settings.redis_memory_alert_pct:
        alerts.append("redis_memory_high")
    if evicted > 0:
        alerts.append("redis_evictions_detected")
    if disk_cap > 0 and disk_pct >= settings.disk_alert_pct:
        alerts.append("disk_usage_high")
    if queue_depth >= settings.max_queued_jobs:
        alerts.append("queue_backlog_high")

    return {
        "redis_ok": redis_ok,
        "workers_online": workers_online,
        "queue_depth": queue_depth,
        "dlq_depth": dlq_depth,
        "disk_used_bytes": disk_used,
        "disk_cap_bytes": disk_cap,
        "redis_used_memory_bytes": used_mem,
        "redis_maxmemory_bytes": max_mem,
        "redis_memory_usage_pct": mem_pct,
        "redis_evicted_keys": evicted,
        "alerts": alerts,
    }


def create_router(
    *,
    settings: Settings,
    redis_client: Redis,
    queue: Any,
    offline_queue: Any = None,
    engine: MediaEngine,
    resolver: ResolverFn | None = None,
    thumbnail_transport: httpx.BaseTransport | None = None,
    turnstile_transport: httpx.BaseTransport | None = None,
) -> APIRouter:
    """Build the FastAPI router with injected dependencies for clean testing."""
    router = APIRouter(prefix="/api")
    logger = get_logger("clipsave.api", settings.log_level, settings.log_format)
    store = JobStore(redis_client, settings)
    convert_queue = offline_queue if offline_queue is not None else queue

    @router.post("/info", response_model=InfoResponse)
    def post_info(payload: InfoRequest, request: Request, response: Response) -> InfoResponse:
        try:
            client_ip = _client_ip(request)
            enforce_ip_not_blocked(
                redis_client, client_ip=client_ip, secret=settings.signing_secret
            )
            enforce_url_not_blocked(redis_client, url=payload.url)
            session_id = _resolve_or_issue_session(request, response, settings.signing_secret)
            enforce_rate_limit(
                redis_client,
                client_ip=client_ip,
                secret=settings.signing_secret,
                window_seconds=settings.info_rate_limit_window_seconds,
                max_requests=settings.info_rate_limit_max_requests,
                scope="info",
                session_id=session_id,
            )
            media = engine.fetch_info(payload.url)
            thumb_path = register_thumbnail_token(
                media.thumbnail,
                redis_client=redis_client,
                settings=settings,
                resolver=resolver,
            )
            return InfoResponse(
                notice=LEGAL_NOTICE,
                source_url=strip_url_query(payload.url),
                platform=media.platform,
                title=media.title,
                uploader=media.uploader,
                duration=media.duration,
                thumbnail_url=thumb_path,
                formats=[
                    FormatItemResponse(
                        format_id=f.format_id,
                        resolution=f.resolution,
                        ext=f.ext,
                        filesize=f.filesize,
                    )
                    for f in media.formats
                ],
            )
        except ClipSaveError as exc:
            logger.warning(
                "POST /api/info rejected (%s) for %s: %s",
                type(exc).__name__,
                redact_url(payload.url),
                scrub_sensitive_text(str(exc)),
            )
            raise _map_api_error(exc) from exc

    @router.post(
        "/jobs",
        response_model=JobCreateResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def post_jobs(
        payload: JobCreateRequest, request: Request, response: Response
    ) -> JobCreateResponse:
        try:
            client_ip = _client_ip(request)
            enforce_ip_not_blocked(
                redis_client, client_ip=client_ip, secret=settings.signing_secret
            )
            if payload.url:
                enforce_url_not_blocked(redis_client, url=payload.url)
            for item_url in payload.batch_urls or []:
                enforce_url_not_blocked(redis_client, url=item_url)
            session_id = _resolve_or_issue_session(request, response, settings.signing_secret)
            enforce_rate_limit(
                redis_client,
                client_ip=client_ip,
                secret=settings.signing_secret,
                window_seconds=settings.jobs_rate_limit_window_seconds,
                max_requests=settings.jobs_rate_limit_max_requests,
                scope="jobs",
                session_id=session_id,
            )
            if settings.turnstile_enabled:
                verify_turnstile_token(
                    payload.turnstile_token,
                    secret=settings.turnstile_secret,
                    remote_ip=client_ip,
                    proxy_url=settings.egress_proxy_url,
                    transport=turnstile_transport,
                )
            enforce_queue_backpressure(queue, max_queued_jobs=settings.max_queued_jobs)
            enforce_disk_cap(settings.job_storage_dir, disk_cap_bytes=settings.disk_cap_bytes)

            if (
                payload.start_seconds is not None
                and payload.end_seconds is not None
                and (payload.end_seconds - payload.start_seconds) > settings.max_clip_seconds
            ):
                raise ValidationError("Requested trim range exceeds maximum allowed duration.")
            if (
                payload.target_size_mb is not None
                and payload.target_size_mb > settings.max_filesize_mb
            ):
                raise ValidationError("Requested target size exceeds maximum allowed file size.")

            validated_batch: list[str] = []
            if payload.type == JobType.batch:
                raw_urls = payload.batch_urls or ([payload.url] if payload.url else [])
                if len(raw_urls) > settings.batch_max_items:
                    raise ValidationError("Batch URL count exceeds maximum allowed items.")
                for item_url in raw_urls:
                    item_val = validate_url(
                        item_url, max_length=settings.max_url_length, resolver=resolver
                    )
                    reverify_url_dns(item_val, resolver=resolver)
                    enforce_url_not_blocked(redis_client, url=item_val.url)
                    validated_batch.append(item_val.url)
                primary_url = validated_batch[0]
                platform = "Batch Archive"
            else:
                validated = validate_url(
                    payload.url, max_length=settings.max_url_length, resolver=resolver
                )
                reverify_url_dns(validated, resolver=resolver)
                enforce_url_not_blocked(redis_client, url=validated.url)
                primary_url = validated.url
                platform = detect_platform(validated.url)

            job_id = store.create_job(platform=platform, job_type=payload.type.value)
            enqueue_kwargs: dict[str, Any] = {
                "kwargs": {
                    "job_id": job_id,
                    "url": primary_url,
                    "job_type": payload.type.value,
                    "quality": payload.quality.value,
                    "audio_format": payload.format.value,
                    "bitrate": payload.bitrate.value,
                    "target_format": payload.target_format.value
                    if payload.target_format
                    else None,
                    "start_seconds": payload.start_seconds,
                    "end_seconds": payload.end_seconds,
                    "target_size_mb": payload.target_size_mb,
                    "thumbnail_time_seconds": payload.thumbnail_time_seconds,
                    "batch_urls": validated_batch or None,
                },
                "job_id": job_id,
                "job_timeout": settings.job_timeout_seconds + 15,
                "ttl": settings.job_timeout_seconds + 300,
                "result_ttl": 0,
                "failure_ttl": settings.dead_letter_ttl_seconds,
            }
            if isinstance(queue, Queue) and settings.job_max_retries > 0:
                enqueue_kwargs["retry"] = Retry(max=settings.job_max_retries, interval=[5, 15])
            queue.enqueue(execute_media_job, **enqueue_kwargs)
            logger.info(
                "Enqueued job %s (%s) for %s",
                job_id,
                payload.type.value,
                redact_url(primary_url),
            )
            return JobCreateResponse(
                job_id=job_id,
                status="queued",
                notice=LEGAL_NOTICE,
            )
        except ClipSaveError as exc:
            logger.warning(
                "POST /api/jobs rejected (%s) for %s: %s",
                type(exc).__name__,
                redact_url(payload.url),
                scrub_sensitive_text(str(exc)),
            )
            raise _map_api_error(exc) from exc

    @router.post(
        "/uploads",
        response_model=JobCreateResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def post_uploads(
        request: Request,
        response: Response,
        file: Annotated[UploadFile, File()],
        target_format: Annotated[UploadTargetFormat, Form()] = UploadTargetFormat.mp4,
        bitrate: Annotated[AudioBitrate, Form()] = AudioBitrate.b192,
        start_seconds: Annotated[float | None, Form()] = None,
        end_seconds: Annotated[float | None, Form()] = None,
        target_size_mb: Annotated[int | None, Form()] = None,
        thumbnail_time_seconds: Annotated[float, Form()] = 1.0,
        turnstile_token: Annotated[str | None, Form()] = None,
    ) -> JobCreateResponse:
        job_dir: Path | None = None
        job_id: str | None = None
        try:
            client_ip = _client_ip(request)
            enforce_ip_not_blocked(
                redis_client, client_ip=client_ip, secret=settings.signing_secret
            )
            session_id = _resolve_or_issue_session(request, response, settings.signing_secret)
            enforce_rate_limit(
                redis_client,
                client_ip=client_ip,
                secret=settings.signing_secret,
                window_seconds=settings.upload_rate_limit_window_seconds,
                max_requests=settings.upload_rate_limit_max_requests,
                scope="upload",
                session_id=session_id,
            )
            if settings.turnstile_enabled:
                verify_turnstile_token(
                    turnstile_token,
                    secret=settings.turnstile_secret,
                    remote_ip=client_ip,
                    proxy_url=settings.egress_proxy_url,
                    transport=turnstile_transport,
                )
            enforce_queue_backpressure(convert_queue, max_queued_jobs=settings.max_queued_jobs)
            enforce_disk_cap(settings.job_storage_dir, disk_cap_bytes=settings.disk_cap_bytes)

            if start_seconds is not None and (start_seconds < 0 or start_seconds > 3600):
                raise ValidationError("Invalid trim start time.")
            if end_seconds is not None and (
                end_seconds <= (start_seconds or 0.0)
                or (end_seconds - (start_seconds or 0.0)) > settings.max_clip_seconds
            ):
                raise ValidationError("Invalid trim end time.")
            if target_size_mb is not None and (
                target_size_mb < 1 or target_size_mb > settings.max_filesize_mb
            ):
                raise ValidationError("Target size out of bounds.")

            raw_name = Path((file.filename or "upload").replace("\\", "/")).name
            input_ext = Path(raw_name).suffix.lower().lstrip(".")
            if not input_ext or input_ext not in ALLOWED_UPLOAD_EXTENSIONS:
                raise ValidationError("Unsupported upload file extension.")

            safe_title = sanitize_filename(Path(raw_name).stem, max_length=80)
            job_id = store.create_job(platform="Local File", job_type=JobType.upload_convert.value)
            base_dir = settings.job_storage_dir.resolve()
            job_dir = (base_dir / job_id).resolve()
            if not job_dir.is_relative_to(base_dir):
                raise SecurityError("Invalid job directory path.")
            job_dir.mkdir(parents=True, exist_ok=True)

            stored_name = f"upload_{secrets.token_urlsafe(12)}.{input_ext}"
            upload_path = (job_dir / stored_name).resolve()
            if not upload_path.is_relative_to(job_dir):
                raise SecurityError("Invalid upload destination path.")

            written = 0
            try:
                with upload_path.open("wb") as out_fh:
                    while chunk := await file.read(_STREAM_CHUNK_BYTES):
                        written += len(chunk)
                        if written > settings.upload_max_bytes:
                            raise ValidationError("Uploaded file exceeds size cap.")
                        out_fh.write(chunk)
            finally:
                await file.close()

            forced_demuxer = validate_magic_and_scan_polyglot(
                upload_path,
                expected_ext=input_ext,
                max_bytes=settings.upload_max_bytes,
            )

            if settings.server_mode or shutil.which("ffprobe"):
                _, ffprobe_bin = resolve_ffmpeg_binaries(settings.ffmpeg_path)
                probed = probe_media_safely(
                    upload_path,
                    forced_format=forced_demuxer,
                    ffprobe_bin=ffprobe_bin,
                    max_duration_seconds=settings.max_duration_seconds,
                    max_width=settings.max_resolution_width,
                    max_height=settings.max_resolution_height,
                    max_filesize_bytes=settings.upload_max_bytes,
                    memory_mb=min(512, settings.subprocess_memory_mb),
                )
                if target_format.value in {"srt", "vtt"} and probed.subtitle_count <= 0:
                    raise ValidationError("Uploaded media contains no subtitle stream.")

            enqueue_kwargs: dict[str, Any] = {
                "kwargs": {
                    "job_id": job_id,
                    "url": "",
                    "job_type": JobType.upload_convert.value,
                    "bitrate": bitrate.value,
                    "target_format": target_format.value,
                    "start_seconds": start_seconds,
                    "end_seconds": end_seconds,
                    "target_size_mb": target_size_mb,
                    "thumbnail_time_seconds": thumbnail_time_seconds,
                    "input_path": str(upload_path),
                    "input_ext": input_ext,
                    "title": safe_title,
                },
                "job_id": job_id,
                "job_timeout": settings.job_timeout_seconds + 15,
                "ttl": settings.job_timeout_seconds + 300,
                "result_ttl": 0,
                "failure_ttl": settings.dead_letter_ttl_seconds,
            }
            if isinstance(convert_queue, Queue) and settings.job_max_retries > 0:
                enqueue_kwargs["retry"] = Retry(max=settings.job_max_retries, interval=[5, 15])
            convert_queue.enqueue(execute_media_job, **enqueue_kwargs)
            logger.info(
                "Enqueued offline upload conversion %s (%s -> %s)",
                job_id,
                input_ext,
                target_format.value,
            )
            return JobCreateResponse(
                job_id=job_id,
                status="queued",
                notice=LEGAL_NOTICE,
            )
        except ClipSaveError as exc:
            if job_dir is not None:
                shutil.rmtree(job_dir, ignore_errors=True)
            if job_id is not None:
                redis_client.delete(store._job_key(job_id))
            logger.warning(
                "POST /api/uploads rejected (%s): %s",
                type(exc).__name__,
                scrub_sensitive_text(str(exc)),
            )
            raise _map_api_error(exc) from exc

    @router.get("/jobs/{job_id}", response_model=JobStatusResponse)
    def get_job_status(job_id: str) -> JobStatusResponse:
        try:
            record = store.get_job(job_id)
            download_url: str | None = None
            if record.get("status") == "done":
                signed = store.get_or_issue_download_token(job_id)
                download_url = f"/api/download/{signed}"

            return JobStatusResponse(
                job_id=str(record["job_id"]),
                status=str(record["status"]),
                progress=int(record.get("progress", 0)),
                platform=record.get("platform"),
                title=record.get("title"),
                download_url=download_url,
                error=record.get("error"),
            )
        except ClipSaveError as exc:
            raise _map_api_error(exc) from exc

    @router.get("/download/{token}")
    def download_artifact(token: str, request: Request, response: Response) -> StreamingResponse:
        try:
            client_ip = _client_ip(request)
            enforce_ip_not_blocked(
                redis_client, client_ip=client_ip, secret=settings.signing_secret
            )
            session_id = _resolve_or_issue_session(request, response, settings.signing_secret)
            enforce_rate_limit(
                redis_client,
                client_ip=client_ip,
                secret=settings.signing_secret,
                window_seconds=settings.download_rate_limit_window_seconds,
                max_requests=settings.download_rate_limit_max_requests,
                scope="download",
                session_id=session_id,
            )
            claim = store.claim_download(token)
            out_path = Path(str(claim["output_path"])).resolve()
            job_dir = str(claim["job_dir"])
            base_dir = settings.job_storage_dir.resolve()
            if not out_path.is_relative_to(base_dir):
                raise SecurityError("Artifact path escapes job storage directory.")

            verify_output_file(
                out_path,
                expected_extensions=ALLOWED_OUTPUT_EXTENSIONS,
                max_bytes=settings.max_filesize_bytes,
            )
        except ClipSaveError as exc:
            logger.warning("GET /api/download rejected (%s)", type(exc).__name__)
            raise _map_api_error(exc) from exc

        filename = str(claim.get("filename") or out_path.name)
        content_type = str(claim.get("content_type") or "application/octet-stream")
        job_id = str(claim["job_id"])
        token_id = str(claim["token_id"])
        file_size = out_path.stat().st_size

        def _stream_and_cleanup() -> Iterator[bytes]:
            completed = False
            try:
                with out_path.open("rb") as fh:
                    while chunk := fh.read(_STREAM_CHUNK_BYTES):
                        yield chunk
                completed = True
            finally:
                if completed:
                    store.finalize_download_cleanup(job_id, token_id, job_dir)
                    logger.info("Completed download and purged job %s", job_id)

        headers = {
            "Content-Disposition": safe_content_disposition(filename),
            "Content-Length": str(file_size),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        return StreamingResponse(
            _stream_and_cleanup(),
            media_type=content_type,
            headers=headers,
        )

    @router.get("/thumbnail/{token}")
    def get_thumbnail(token: str) -> Response:
        try:
            body, content_type = fetch_proxied_thumbnail(
                token,
                redis_client=redis_client,
                settings=settings,
                resolver=resolver,
                transport=thumbnail_transport,
            )
            return Response(
                content=body,
                media_type=content_type,
                headers={
                    "Cache-Control": "private, max-age=300",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        except ClipSaveError as exc:
            logger.warning("GET /api/thumbnail rejected (%s)", type(exc).__name__)
            raise _map_api_error(exc) from exc

    @router.get("/health", response_model=HealthResponse)
    def health(response: Response) -> HealthResponse:
        telemetry = _collect_telemetry(
            redis_client=redis_client, queue=queue, settings=settings
        )
        ffmpeg_status = check_ffmpeg(settings.ffmpeg_path)
        healthy = bool(telemetry["redis_ok"]) and ffmpeg_status.installed
        alerts: list[str] = list(telemetry["alerts"])
        if not ffmpeg_status.installed:
            alerts.append("ffmpeg_missing")
        if alerts:
            logger.warning("Operational alerts active: %s", ",".join(alerts))
        if not healthy:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

        return HealthResponse(
            status="ok" if healthy else "degraded",
            redis="ok" if telemetry["redis_ok"] else "unavailable",
            ffmpeg="ok" if ffmpeg_status.installed else "missing",
            ytdlp_version=str(yt_dlp.version.__version__),
            workers_online=int(telemetry["workers_online"]),
            alerts=alerts,
        )

    @router.get("/metrics", response_model=MetricsResponse)
    def metrics(response: Response) -> MetricsResponse:
        telemetry = _collect_telemetry(
            redis_client=redis_client, queue=queue, settings=settings
        )
        if not telemetry["redis_ok"]:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return MetricsResponse(
            status="ok" if telemetry["redis_ok"] else "degraded",
            queue_depth=int(telemetry["queue_depth"]),
            workers_online=int(telemetry["workers_online"]),
            dlq_depth=int(telemetry["dlq_depth"]),
            disk_used_bytes=int(telemetry["disk_used_bytes"]),
            disk_cap_bytes=int(telemetry["disk_cap_bytes"]),
            redis_used_memory_bytes=int(telemetry["redis_used_memory_bytes"]),
            redis_maxmemory_bytes=int(telemetry["redis_maxmemory_bytes"]),
            redis_memory_usage_pct=float(telemetry["redis_memory_usage_pct"]),
            redis_evicted_keys=int(telemetry["redis_evicted_keys"]),
            alerts=list(telemetry["alerts"]),
        )

    return router
