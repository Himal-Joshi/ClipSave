"""RQ worker entrypoint with periodic artifact cleanup and concurrency support."""

from __future__ import annotations

import multiprocessing
import signal
import threading
import time

from redis import Redis
from rq import Queue, Worker

from clipsave.api.rate_limit import get_directory_size_bytes
from clipsave.config import Settings
from clipsave.logging_utils import get_logger
from clipsave.startup import check_ffmpeg
from clipsave.worker.jobs import JobStore


def _cleanup_loop(stop_event: threading.Event, settings: Settings) -> None:
    """Periodically purge expired temp job directories and monitor storage cap."""
    logger = get_logger("clipsave.worker.cleanup", settings.log_level, settings.log_format)
    conn = Redis.from_url(settings.redis_url)
    store = JobStore(conn, settings)
    while not stop_event.wait(settings.cleanup_interval_seconds):
        try:
            removed = store.cleanup_expired_directories()
            used_bytes = get_directory_size_bytes(settings.job_storage_dir)
            pct = (
                (used_bytes / settings.disk_cap_bytes) * 100.0
                if settings.disk_cap_bytes > 0
                else 0.0
            )
            if removed:
                logger.info("Cleanup sweep removed %d expired job directories", removed)
            if pct >= settings.disk_alert_pct:
                logger.warning(
                    "Job storage disk usage alert: %d/%d bytes (%.1f%%)",
                    used_bytes,
                    settings.disk_cap_bytes,
                    pct,
                )
        except Exception as exc:
            logger.warning("Cleanup loop error: %s", type(exc).__name__)


def _run_rq_worker(redis_url: str, queue_name: str, log_level: str, log_format: str) -> None:
    """Run a single RQ worker process on the configured queue."""
    conn = Redis.from_url(redis_url)
    queue = Queue(queue_name, connection=conn)
    worker = Worker([queue], connection=conn)
    logger = get_logger("clipsave.worker.main", log_level, log_format)
    logger.info("Worker process listening on queue '%s'", queue_name)
    worker.work()


def main() -> int:
    """Start ClipSave RQ worker(s) and periodic cleanup supervisor."""
    settings = Settings.from_env()
    logger = get_logger("clipsave.worker.main", settings.log_level, settings.log_format)

    ffmpeg_status = check_ffmpeg(settings.ffmpeg_path)
    if not ffmpeg_status.installed:
        logger.error("Startup failed: %s", ffmpeg_status.message)
        return 1

    conn = Redis.from_url(settings.redis_url)
    store = JobStore(conn, settings)
    cleaned = store.cleanup_expired_directories()
    if cleaned:
        logger.info("Cleaned %d expired job directories on startup", cleaned)

    stop_event = threading.Event()
    cleanup_thread = threading.Thread(
        target=_cleanup_loop,
        args=(stop_event, settings),
        name="clipsave-cleanup",
        daemon=True,
    )
    cleanup_thread.start()

    active_queue_name = (
        settings.rq_convert_queue_name
        if settings.process_role == "worker-offline"
        else settings.rq_queue_name
    )
    concurrency = max(1, settings.worker_concurrency)
    if concurrency == 1:
        try:
            _run_rq_worker(
                settings.redis_url,
                active_queue_name,
                settings.log_level,
                settings.log_format,
            )
        finally:
            stop_event.set()
        return 0

    ctx = multiprocessing.get_context("spawn")
    procs = [
        ctx.Process(
            target=_run_rq_worker,
            args=(
                settings.redis_url,
                active_queue_name,
                settings.log_level,
                settings.log_format,
            ),
            name=f"clipsave-rq-{idx}",
        )
        for idx in range(concurrency)
    ]

    def _shutdown_handler(signum: int, frame: object) -> None:
        stop_event.set()
        for proc in procs:
            if proc.is_alive():
                proc.terminate()

    signal.signal(signal.SIGTERM, _shutdown_handler)
    signal.signal(signal.SIGINT, _shutdown_handler)

    for proc in procs:
        proc.start()

    try:
        while any(proc.is_alive() for proc in procs):
            time.sleep(0.5)
    finally:
        stop_event.set()
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
            proc.join(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
