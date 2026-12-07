"""FastAPI route handlers for ClipSave Phase 2."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import yt_dlp.version
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from redis import Redis
from rq import Queue, Worker

from clipsave.api.rate_limit import enforce_queue_backpressure, enforce_rate_limit
from clipsave.api.schemas import (
    FormatItemResponse,
    HealthResponse,
    InfoRequest,
    InfoResponse,
    JobCreateRequest,
    JobCreateResponse,
    JobStatusResponse,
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
    TokenExpiredError,
    UnsupportedSiteError,
    ValidationError,
)
from clipsave.logging_utils import get_logger, redact_url, scrub_sensitive_text, strip_url_query
from clipsave.platforms import detect_platform
from clipsave.security import (
    ALLOWED_OUTPUT_EXTENSIONS,
    ResolverFn,
    reverify_url_dns,
    safe_content_disposition,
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


def create_router(
    *,
    settings: Settings,
    redis_client: Redis,
    queue: Any,
    engine: MediaEngine,
    resolver: ResolverFn | None = None,
    thumbnail_transport: httpx.BaseTransport | None = None,
    turnstile_transport: httpx.BaseTransport | None = None,
) -> APIRouter:
    """Build the FastAPI router with injected dependencies for clean testing."""
    router = APIRouter(prefix="/api")
    logger = get_logger("clipsave.api", settings.log_level)
    store = JobStore(redis_client, settings)

    @router.post("/info", response_model=InfoResponse)
    def post_info(payload: InfoRequest, request: Request) -> InfoResponse:
        try:
            enforce_rate_limit(
                redis_client,
                client_ip=_client_ip(request),
                secret=settings.signing_secret,
                window_seconds=settings.rate_limit_window_seconds,
                max_requests=settings.rate_limit_max_requests,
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
    def post_jobs(payload: JobCreateRequest, request: Request) -> JobCreateResponse:
        try:
            enforce_rate_limit(
                redis_client,
                client_ip=_client_ip(request),
                secret=settings.signing_secret,
                window_seconds=settings.rate_limit_window_seconds,
                max_requests=settings.rate_limit_max_requests,
            )
            if settings.turnstile_enabled:
                verify_turnstile_token(
                    payload.turnstile_token,
                    secret=settings.turnstile_secret,
                    remote_ip=_client_ip(request),
                    proxy_url=settings.egress_proxy_url,
                    transport=turnstile_transport,
                )
            enforce_queue_backpressure(queue, max_queued_jobs=settings.max_queued_jobs)

            validated = validate_url(
                payload.url, max_length=settings.max_url_length, resolver=resolver
            )
            reverify_url_dns(validated, resolver=resolver)
            platform = detect_platform(validated.url)

            job_id = store.create_job(platform=platform, job_type=payload.type.value)
            queue.enqueue(
                execute_media_job,
                kwargs={
                    "job_id": job_id,
                    "url": validated.url,
                    "job_type": payload.type.value,
                    "quality": payload.quality.value,
                    "audio_format": payload.format.value,
                    "bitrate": payload.bitrate.value,
                },
                job_id=job_id,
                job_timeout=settings.job_timeout_seconds + 15,
                ttl=settings.job_timeout_seconds + 300,
                result_ttl=0,
                failure_ttl=300,
            )
            logger.info(
                "Enqueued job %s (%s) for %s",
                job_id,
                payload.type.value,
                redact_url(validated.url),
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
    def download_artifact(token: str) -> StreamingResponse:
        try:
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
        redis_ok = False
        workers_online = 0
        try:
            redis_ok = bool(redis_client.ping())
            if isinstance(queue, Queue):
                workers_online = len(Worker.all(connection=redis_client))
        except Exception:
            redis_ok = False

        ffmpeg_status = check_ffmpeg(settings.ffmpeg_path)
        healthy = redis_ok and ffmpeg_status.installed
        if not healthy:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

        return HealthResponse(
            status="ok" if healthy else "degraded",
            redis="ok" if redis_ok else "unavailable",
            ffmpeg="ok" if ffmpeg_status.installed else "missing",
            ytdlp_version=str(yt_dlp.version.__version__),
            workers_online=workers_online,
        )

    return router
