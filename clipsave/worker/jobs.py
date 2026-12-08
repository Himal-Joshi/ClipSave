"""Redis-backed job store, RQ task execution, and automatic artifact cleanup."""

from __future__ import annotations

import contextlib
import json
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from redis import Redis

from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import (
    ClipSaveError,
    GeoBlockedError,
    JobNotFoundError,
    JobTimeoutError,
    LoginRequiredError,
    MediaRemovedError,
    NetworkError,
    RedirectBlockedError,
    SecurityError,
    TokenExpiredError,
    UnsupportedSiteError,
    ValidationError,
)
from clipsave.logging_utils import get_logger, redact_url, scrub_sensitive_text
from clipsave.security import sign_token, verify_signed_token

_CONTENT_TYPES: dict[str, str] = {
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mkv": "video/x-matroska",
    "gif": "image/gif",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "srt": "application/x-subrip; charset=utf-8",
    "vtt": "text/vtt; charset=utf-8",
    "jpg": "image/jpeg",
    "png": "image/png",
    "zip": "application/zip",
}


def _generic_error_message(exc: Exception) -> str:
    """Return a non-leaky client-facing error message for a job failure."""
    if isinstance(exc, UnsupportedSiteError):
        return "The submitted URL is not from a supported media source."
    if isinstance(exc, LoginRequiredError):
        return "This media requires authentication and cannot be downloaded."
    if isinstance(exc, GeoBlockedError):
        return "This media is restricted in the server region."
    if isinstance(exc, MediaRemovedError):
        return "This media is unavailable or has been removed."
    if isinstance(exc, JobTimeoutError):
        return "The media job timed out and was cancelled."
    if isinstance(exc, (ValidationError, SecurityError, RedirectBlockedError)):
        return "The submitted URL or media output failed security validation."
    if isinstance(exc, NetworkError):
        return "Upstream network error while retrieving media."
    return "Media processing failed. Please try again."


class JobStore:
    """Ephemeral Redis-backed store for job status and single-use signed download tokens."""

    def __init__(self, redis_client: Redis, settings: Settings) -> None:
        self._redis = redis_client
        self._settings = settings

    @staticmethod
    def _job_key(job_id: str) -> str:
        return f"clipsave:job:{job_id}"

    @staticmethod
    def _dl_key(token_id: str) -> str:
        return f"clipsave:dl:{token_id}"

    def _job_dir(self, job_id: str) -> Path:
        base = self._settings.job_storage_dir.resolve()
        candidate = (base / job_id).resolve()
        if not candidate.is_relative_to(base):
            raise SecurityError("Invalid job directory path.")
        return candidate

    def create_job(self, *, platform: str, job_type: str) -> str:
        """Create a new queued job record with a 256-bit cryptographically random ID."""
        job_id = secrets.token_urlsafe(32)
        now = int(time.time())
        ttl = self._settings.download_ttl_seconds + 300
        record: dict[str, Any] = {
            "job_id": job_id,
            "status": "queued",
            "progress": 0,
            "platform": platform,
            "job_type": job_type,
            "title": None,
            "filename": None,
            "content_type": None,
            "size_bytes": None,
            "output_path": None,
            "artifact_handle": None,
            "error": None,
            "created_at": now,
            "expires_at": now + ttl,
        }
        self._redis.set(self._job_key(job_id), json.dumps(record), ex=ttl)
        return job_id

    def get_job(self, job_id: str) -> dict[str, Any]:
        """Retrieve a job record by ID, raising JobNotFoundError if missing/expired."""
        if not job_id or len(job_id) > 128:
            raise JobNotFoundError("Job not found or expired.")
        raw = self._redis.get(self._job_key(job_id))
        if not raw:
            raise JobNotFoundError("Job not found or expired.")
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
        return dict(data)

    def update_job(self, job_id: str, **updates: Any) -> dict[str, Any]:
        """Update fields on an existing job record while preserving TTL bounds."""
        record = self.get_job(job_id)
        record.update(updates)
        ttl = max(60, int(record.get("expires_at", time.time() + 600)) - int(time.time()))
        if record.get("status") in {"done", "failed"}:
            ttl = self._settings.download_ttl_seconds
            record["expires_at"] = int(time.time()) + ttl
        self._redis.set(self._job_key(job_id), json.dumps(record), ex=ttl)
        return record

    def get_or_issue_download_token(self, job_id: str) -> str:
        """Issue (or return existing) signed, expiring single-use download token."""
        record = self.get_job(job_id)
        if record.get("status") != "done":
            raise JobNotFoundError("Job output is not ready.")

        existing = record.get("artifact_handle")
        if isinstance(existing, str) and existing:
            try:
                token_id = verify_signed_token(existing, self._settings.signing_secret)
                if self._redis.exists(self._dl_key(token_id)):
                    return existing
            except TokenExpiredError:
                pass

        token_id = secrets.token_urlsafe(32)
        signed = sign_token(token_id, self._settings.signing_secret)
        dl_payload = {
            "job_id": job_id,
            "output_path": record["output_path"],
            "job_dir": str(self._job_dir(job_id)),
            "filename": record["filename"],
            "content_type": record["content_type"],
            "size_bytes": record["size_bytes"],
            "claimed": False,
        }
        self._redis.set(
            self._dl_key(token_id),
            json.dumps(dl_payload),
            ex=self._settings.download_ttl_seconds,
        )
        self.update_job(job_id, artifact_handle=signed)
        return signed

    def claim_download(self, signed_token: str) -> dict[str, Any]:
        """Verify a signed download token and atomically claim it for single-use streaming."""
        token_id = verify_signed_token(signed_token, self._settings.signing_secret)
        key = self._dl_key(token_id)
        raw = self._redis.get(key)
        if not raw:
            raise TokenExpiredError("Download link has expired or already been used.")
        payload = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
        if payload.get("claimed"):
            raise TokenExpiredError("Download link has already been used.")
        payload["claimed"] = True
        self._redis.set(key, json.dumps(payload), ex=300)
        payload["token_id"] = token_id
        return dict(payload)

    def finalize_download_cleanup(self, job_id: str, token_id: str, job_dir: str) -> None:
        """Delete job metadata, download token, and isolated temp directory after download."""
        self._redis.delete(self._dl_key(token_id), self._job_key(job_id))
        base = self._settings.job_storage_dir.resolve()
        target = Path(job_dir).resolve()
        if target.is_relative_to(base) and target != base:
            shutil.rmtree(target, ignore_errors=True)

    @staticmethod
    def _dlq_key(job_id: str) -> str:
        return f"clipsave:dlq:{job_id}"

    def record_dead_letter(
        self,
        *,
        job_id: str,
        platform: str,
        job_type: str,
        error_type: str,
        message: str,
    ) -> None:
        """Record a permanently failed job metadata entry in the bounded-TTL dead-letter store."""
        payload = {
            "job_id": job_id,
            "platform": platform,
            "job_type": job_type,
            "error_type": error_type,
            "message": scrub_sensitive_text(message)[:240],
            "failed_at": int(time.time()),
        }
        self._redis.set(
            self._dlq_key(job_id),
            json.dumps(payload),
            ex=self._settings.dead_letter_ttl_seconds,
        )

    def cleanup_expired_directories(self) -> int:
        """Remove expired temp directories and enforce the hard storage cap."""
        base = self._settings.job_storage_dir.resolve()
        if not base.exists():
            return 0
        removed = 0
        now = time.time()
        max_age = self._settings.download_ttl_seconds + 300
        survivors: list[tuple[float, int, Path]] = []

        for child in base.iterdir():
            if not child.is_dir():
                continue
            try:
                mtime = child.stat().st_mtime
            except OSError:
                continue
            job_exists = bool(self._redis.exists(self._job_key(child.name)))
            age = now - mtime
            if (not job_exists and age > 60) or age > max_age:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
                continue
            dir_bytes = 0
            for item in child.rglob("*"):
                if item.is_file() and not item.is_symlink():
                    with contextlib.suppress(OSError):
                        dir_bytes += item.stat().st_size
            survivors.append((mtime, dir_bytes, child))

        # Enforce hard disk cap by evicting oldest directories first down to 90% of cap.
        total_bytes = sum(size for _, size, _ in survivors)
        target_cap = int(self._settings.disk_cap_bytes * 0.9)
        if total_bytes > self._settings.disk_cap_bytes:
            survivors.sort(key=lambda item: item[0])
            for _, size, dir_path in survivors:
                if total_bytes <= target_cap:
                    break
                shutil.rmtree(dir_path, ignore_errors=True)
                self._redis.delete(self._job_key(dir_path.name))
                total_bytes -= size
                removed += 1
        return removed


def _requires_offline_conversion(
    *,
    job_type: str,
    target_format: str | None,
    start_seconds: float | None,
    end_seconds: float | None,
    target_size_mb: int | None,
) -> bool:
    """Return True whenever a job involves any ffmpeg conversion, trim, extraction, or ZIP."""
    if job_type in {"upload_convert", "audio", "compress", "subtitle", "thumbnail", "batch"}:
        return True
    if start_seconds is not None or end_seconds is not None or target_size_mb is not None:
        return True
    return bool(target_format and target_format.lower().lstrip(".") != "mp4")


def _cleanup_staged_files(job_dir: Path, staged_paths: list[str]) -> None:
    """Remove staged intermediate media files while preserving final output artifacts."""
    for raw_p in staged_paths:
        with contextlib.suppress(OSError):
            p = Path(raw_p).resolve()
            if p.is_relative_to(job_dir) and p.is_file():
                p.unlink(missing_ok=True)
    stage_sub = job_dir / "staged"
    if stage_sub.is_dir():
        shutil.rmtree(stage_sub, ignore_errors=True)


def _handle_job_failure(
    *,
    exc: Exception,
    job_id: str,
    job_type: str,
    job_dir: Path,
    store: JobStore,
    logger: Any,
    allow_transient_retry: bool,
) -> None:
    """Purge temp artifacts, log scrubbed reason, handle RQ retry, or write bounded DLQ."""
    if isinstance(exc, ClipSaveError):
        logger.warning(
            "Job %s failed (%s): %s",
            job_id,
            type(exc).__name__,
            scrub_sensitive_text(str(exc)),
        )
        msg = _generic_error_message(exc)
        is_transient = allow_transient_retry and isinstance(exc, (NetworkError, JobTimeoutError))
    else:
        logger.error("Unexpected failure in job %s: %s", job_id, type(exc).__name__)
        msg = "Media processing failed. Please try again."
        is_transient = allow_transient_retry

    shutil.rmtree(job_dir, ignore_errors=True)
    current_job = None
    if is_transient:
        with contextlib.suppress(Exception):
            from rq import get_current_job

            current_job = get_current_job()
    retries_left = getattr(current_job, "retries_left", 0) or 0
    if is_transient and retries_left > 0:
        with contextlib.suppress(JobNotFoundError):
            store.update_job(job_id, status="retrying", progress=0, error=None)
        raise exc

    with contextlib.suppress(JobNotFoundError):
        rec = store.update_job(
            job_id,
            status="failed",
            progress=0,
            error=msg,
            output_path=None,
        )
        store.record_dead_letter(
            job_id=job_id,
            platform=str(rec.get("platform") or "unknown"),
            job_type=job_type,
            error_type=type(exc).__name__,
            message=msg,
        )


def execute_offline_conversion_job(
    *,
    job_id: str,
    job_type: str,
    mode: str,
    bitrate: str = "192",
    target_format: str = "mp4",
    start_seconds: float | None = None,
    end_seconds: float | None = None,
    target_size_mb: int | None = None,
    thumbnail_time_seconds: float = 1.0,
    input_path: str | None = None,
    input_ext: str | None = None,
    staged_items: list[dict[str, Any]] | None = None,
    title: str | None = None,
    platform: str = "Public Link",
    redis_client: Redis | None = None,
    settings: Settings | None = None,
    engine: MediaEngine | None = None,
    use_subprocess_isolation: bool = True,
) -> None:
    """Offline conversion worker entrypoint (zero network): runs ffmpeg/ffprobe/ZIP cleanly."""
    cfg = settings or Settings.from_env()
    logger = get_logger("clipsave.worker.offline", cfg.log_level, cfg.log_format)
    conn = redis_client or Redis.from_url(cfg.redis_url)
    store = JobStore(conn, cfg)

    job_dir = (cfg.job_storage_dir.resolve() / job_id).resolve()
    if not job_dir.is_relative_to(cfg.job_storage_dir.resolve()):
        raise SecurityError("Invalid job directory.")
    job_dir.mkdir(parents=True, exist_ok=True)

    staged_paths: list[str] = []
    if input_path:
        staged_paths.append(input_path)
    for item in staged_items or []:
        if item.get("staged_path"):
            staged_paths.append(str(item["staged_path"]))

    try:
        store.update_job(job_id, status="processing", progress=55)
    except JobNotFoundError:
        shutil.rmtree(job_dir, ignore_errors=True)
        return

    logger.info("Offline conversion job %s (%s -> %s)", job_id, mode, target_format)

    def _on_progress(downloaded: int | None, total: int | None, status: str) -> None:
        pct = 95 if status == "finished" else 75
        if total and total > 0 and downloaded is not None:
            pct = max(55, min(95, 55 + int((downloaded / total) * 40)))
        with contextlib.suppress(JobNotFoundError):
            store.update_job(job_id, progress=pct)

    try:
        runner_engine = engine or MediaEngine(settings=cfg)
        if engine is not None and not use_subprocess_isolation:
            if mode == "offline_batch":
                result = engine.offline_batch_convert_and_zip(
                    staged_items=staged_items or [],
                    output_dir=job_dir,
                    target_format=target_format,
                    bitrate=bitrate,
                    progress_callback=_on_progress,
                    timeout_seconds=cfg.job_timeout_seconds,
                )
            else:
                if not input_path or not input_ext:
                    raise ValidationError("Missing staged input file metadata.")
                result = engine.convert_local_file(
                    input_path=Path(input_path),
                    input_ext=input_ext,
                    target_format=target_format,
                    output_dir=job_dir,
                    title=title or "clipsave_converted",
                    platform=platform,
                    bitrate=bitrate,
                    start_seconds=start_seconds,
                    end_seconds=end_seconds,
                    target_size_mb=target_size_mb,
                    thumbnail_time_seconds=thumbnail_time_seconds,
                    progress_callback=_on_progress,
                    timeout_seconds=cfg.job_timeout_seconds,
                )
        else:
            result = runner_engine.run_isolated_job(
                mode=mode,
                output_dir=job_dir,
                bitrate=bitrate,
                target_format=target_format,
                start_seconds=start_seconds,
                end_seconds=end_seconds,
                target_size_mb=target_size_mb,
                thumbnail_time_seconds=thumbnail_time_seconds,
                input_path=input_path,
                input_ext=input_ext,
                staged_items=staged_items,
                title=title,
                platform=platform,
                progress_callback=_on_progress,
                timeout_seconds=cfg.job_timeout_seconds,
            )

        ext = result.output_path.suffix.lower().lstrip(".")
        store.update_job(
            job_id,
            status="done",
            progress=100,
            platform=result.platform,
            title=result.title,
            filename=result.output_path.name,
            content_type=_CONTENT_TYPES.get(ext, "application/octet-stream"),
            size_bytes=result.size_bytes,
            output_path=str(result.output_path),
            error=None,
        )
        logger.info("Completed offline conversion %s (%d bytes)", job_id, result.size_bytes)
    except Exception as exc:
        _handle_job_failure(
            exc=exc,
            job_id=job_id,
            job_type=job_type,
            job_dir=job_dir,
            store=store,
            logger=logger,
            allow_transient_retry=False,
        )
    finally:
        _cleanup_staged_files(job_dir, staged_paths)
        store.cleanup_expired_directories()


def execute_media_job(
    *,
    job_id: str,
    url: str = "",
    job_type: str,
    quality: str = "best",
    audio_format: str = "mp3",
    bitrate: str = "192",
    target_format: str | None = None,
    start_seconds: float | None = None,
    end_seconds: float | None = None,
    target_size_mb: int | None = None,
    thumbnail_time_seconds: float = 1.0,
    input_path: str | None = None,
    input_ext: str | None = None,
    batch_urls: list[str] | None = None,
    title: str | None = None,
    redis_client: Redis | None = None,
    settings: Settings | None = None,
    engine: MediaEngine | None = None,
    offline_queue: Any = None,
    use_subprocess_isolation: bool = True,
) -> None:
    """Online/upload RQ job entrypoint: online fetches only; all conversions run offline."""
    cfg = settings or Settings.from_env()
    if job_type == "upload_convert":
        execute_offline_conversion_job(
            job_id=job_id,
            job_type=job_type,
            mode="upload_convert",
            bitrate=bitrate,
            target_format=target_format or audio_format or "mp4",
            start_seconds=start_seconds,
            end_seconds=end_seconds,
            target_size_mb=target_size_mb,
            thumbnail_time_seconds=thumbnail_time_seconds,
            input_path=input_path,
            input_ext=input_ext,
            title=title or "clipsave_upload",
            platform="Local File",
            redis_client=redis_client,
            settings=cfg,
            engine=engine,
            use_subprocess_isolation=use_subprocess_isolation,
        )
        return

    logger = get_logger("clipsave.worker", cfg.log_level, cfg.log_format)
    conn = redis_client or Redis.from_url(cfg.redis_url)
    store = JobStore(conn, cfg)

    job_dir = (cfg.job_storage_dir.resolve() / job_id).resolve()
    if not job_dir.is_relative_to(cfg.job_storage_dir.resolve()):
        raise SecurityError("Invalid job directory.")
    job_dir.mkdir(parents=True, exist_ok=True)

    try:
        store.update_job(job_id, status="processing", progress=5)
    except JobNotFoundError:
        shutil.rmtree(job_dir, ignore_errors=True)
        return

    log_target = redact_url(url) if url else "<local-upload>"
    logger.info("Processing job %s (%s) for %s", job_id, job_type, log_target)

    last_reported = {"pct": 5}

    def _on_progress(downloaded: int | None, total: int | None, status: str) -> None:
        pct = last_reported["pct"]
        if total and total > 0 and downloaded is not None:
            pct = max(5, min(90, int((downloaded / total) * 85) + 5))
        elif status == "finished":
            pct = 90
        if pct > last_reported["pct"]:
            last_reported["pct"] = pct
            with contextlib.suppress(JobNotFoundError):
                store.update_job(job_id, progress=pct)

    handed_off_offline = False
    try:
        runner_engine = engine or MediaEngine(settings=cfg)
        needs_convert = _requires_offline_conversion(
            job_type=job_type,
            target_format=target_format,
            start_seconds=start_seconds,
            end_seconds=end_seconds,
            target_size_mb=target_size_mb,
        )

        # In server online-worker mode (or whenever offline_queue is wired), online worker
        # ONLY fetches raw media and delegates ALL conversions to worker-offline.
        if needs_convert and (cfg.process_role == "worker" or offline_queue is not None):
            stage_dir = job_dir / "staged"
            from rq import Queue

            target_convert_q = (
                offline_queue
                if offline_queue is not None
                else Queue(cfg.rq_convert_queue_name, connection=conn)
            )
            eff_fmt = (
                target_format
                or (
                    "mp4"
                    if job_type == "compress"
                    else (
                        "srt"
                        if job_type == "subtitle"
                        else "jpg"
                        if job_type == "thumbnail"
                        else (audio_format if job_type == "audio" else "mp4")
                    )
                )
            ).lower().lstrip(".")
            audio_only = eff_fmt in {"mp3", "m4a", "wav", "ogg"}

            if job_type == "batch":
                urls_list = batch_urls or ([url] if url else [])
                if engine is not None and not use_subprocess_isolation:
                    staged_items = engine.fetch_batch_stage_sources(
                        urls=urls_list,
                        stage_dir=stage_dir,
                        quality=quality,
                        audio_only=audio_only,
                        progress_callback=_on_progress,
                    )
                else:
                    stage_res = runner_engine.run_isolated_fetch_stage(
                        mode="fetch_batch",
                        url=url,
                        stage_dir=stage_dir,
                        quality=quality,
                        audio_only=audio_only,
                        batch_urls=urls_list,
                        progress_callback=_on_progress,
                        timeout_seconds=cfg.job_timeout_seconds,
                    )
                    staged_items = list(stage_res.get("staged_items") or [])
                store.update_job(job_id, status="processing", progress=50, title="clipsave_batch")
                target_convert_q.enqueue(
                    execute_offline_conversion_job,
                    kwargs={
                        "job_id": job_id,
                        "job_type": job_type,
                        "mode": "offline_batch",
                        "bitrate": bitrate,
                        "target_format": eff_fmt,
                        "staged_items": staged_items,
                    },
                    job_id=f"{job_id}_convert",
                    job_timeout=cfg.job_timeout_seconds + 15,
                    ttl=cfg.job_timeout_seconds + 300,
                    result_ttl=0,
                    failure_ttl=cfg.dead_letter_ttl_seconds,
                )
            else:
                if engine is not None and not use_subprocess_isolation:
                    stage_meta = engine.fetch_stage_source(
                        url=url,
                        stage_dir=stage_dir,
                        quality=quality,
                        audio_only=audio_only,
                        progress_callback=_on_progress,
                    )
                else:
                    stage_meta = runner_engine.run_isolated_fetch_stage(
                        mode="fetch_stage",
                        url=url,
                        stage_dir=stage_dir,
                        quality=quality,
                        audio_only=audio_only,
                        progress_callback=_on_progress,
                        timeout_seconds=cfg.job_timeout_seconds,
                    )
                store.update_job(
                    job_id,
                    status="processing",
                    progress=50,
                    platform=str(stage_meta["platform"]),
                    title=str(stage_meta["title"]),
                )
                target_convert_q.enqueue(
                    execute_offline_conversion_job,
                    kwargs={
                        "job_id": job_id,
                        "job_type": job_type,
                        "mode": "offline_convert",
                        "bitrate": bitrate,
                        "target_format": eff_fmt,
                        "start_seconds": start_seconds,
                        "end_seconds": end_seconds,
                        "target_size_mb": target_size_mb,
                        "thumbnail_time_seconds": thumbnail_time_seconds,
                        "input_path": str(stage_meta["staged_path"]),
                        "input_ext": str(stage_meta["staged_ext"]),
                        "title": str(stage_meta["title"]),
                        "platform": str(stage_meta["platform"]),
                    },
                    job_id=f"{job_id}_convert",
                    job_timeout=cfg.job_timeout_seconds + 15,
                    ttl=cfg.job_timeout_seconds + 300,
                    result_ttl=0,
                    failure_ttl=cfg.dead_letter_ttl_seconds,
                )
            handed_off_offline = True
            logger.info("Staged fetched media for job %s onto offline conversion queue", job_id)
            return

        if engine is not None and not use_subprocess_isolation:
            if job_type == "batch":
                result = engine.run_batch_zip(
                    urls=batch_urls or ([url] if url else []),
                    output_dir=job_dir,
                    mode="audio"
                    if (target_format or "").lower() in {"mp3", "m4a", "wav", "ogg"}
                    else "video",
                    target_format=target_format or "mp4",
                    quality=quality,
                    bitrate=bitrate,
                    progress_callback=_on_progress,
                )
            elif needs_convert:
                eff_fmt = target_format or (
                    "mp4"
                    if job_type == "compress"
                    else (
                        "srt"
                        if job_type == "subtitle"
                        else "jpg"
                        if job_type == "thumbnail"
                        else audio_format
                    )
                )
                result = engine.run_url_conversion(
                    url=url,
                    target_format=eff_fmt,
                    output_dir=job_dir,
                    quality=quality,
                    bitrate=bitrate,
                    start_seconds=start_seconds,
                    end_seconds=end_seconds,
                    target_size_mb=target_size_mb,
                    thumbnail_time_seconds=thumbnail_time_seconds,
                    progress_callback=_on_progress,
                    timeout_seconds=cfg.job_timeout_seconds,
                )
            elif job_type == "video":
                result = engine.download_video(
                    url, quality=quality, progress_callback=_on_progress, output_dir=job_dir
                )
            else:
                result = engine.extract_audio(
                    url,
                    audio_format=audio_format,
                    bitrate=bitrate,
                    progress_callback=_on_progress,
                    output_dir=job_dir,
                )
        else:
            result = runner_engine.run_isolated_job(
                mode=job_type,
                url=url,
                output_dir=job_dir,
                quality=quality,
                audio_format=audio_format,
                bitrate=bitrate,
                target_format=target_format,
                start_seconds=start_seconds,
                end_seconds=end_seconds,
                target_size_mb=target_size_mb,
                thumbnail_time_seconds=thumbnail_time_seconds,
                batch_urls=batch_urls,
                title=title,
                progress_callback=_on_progress,
                timeout_seconds=cfg.job_timeout_seconds,
            )

        ext = result.output_path.suffix.lower().lstrip(".")
        store.update_job(
            job_id,
            status="done",
            progress=100,
            platform=result.platform,
            title=result.title,
            filename=result.output_path.name,
            content_type=_CONTENT_TYPES.get(ext, "application/octet-stream"),
            size_bytes=result.size_bytes,
            output_path=str(result.output_path),
            error=None,
        )
        logger.info("Completed job %s (%d bytes)", job_id, result.size_bytes)
    except Exception as exc:
        _handle_job_failure(
            exc=exc,
            job_id=job_id,
            job_type=job_type,
            job_dir=job_dir,
            store=store,
            logger=logger,
            allow_transient_retry=True,
        )
    finally:
        if not handed_off_offline:
            store.cleanup_expired_directories()
