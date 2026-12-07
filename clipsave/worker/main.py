"""RQ worker entrypoint for ClipSave Phase 2."""

from __future__ import annotations

from redis import Redis
from rq import Queue, Worker

from clipsave.config import Settings
from clipsave.logging_utils import get_logger
from clipsave.startup import check_ffmpeg
from clipsave.worker.jobs import JobStore


def main() -> int:
    """Start the ClipSave RQ worker process."""
    settings = Settings.from_env()
    logger = get_logger("clipsave.worker.main", settings.log_level)

    ffmpeg_status = check_ffmpeg(settings.ffmpeg_path)
    if not ffmpeg_status.installed:
        logger.error("Startup failed: %s", ffmpeg_status.message)
        return 1

    conn = Redis.from_url(settings.redis_url)
    store = JobStore(conn, settings)
    cleaned = store.cleanup_expired_directories()
    if cleaned:
        logger.info("Cleaned %d expired job directories on startup", cleaned)

    queue = Queue(settings.rq_queue_name, connection=conn)
    worker = Worker([queue], connection=conn)
    logger.info("Worker listening on queue '%s'", settings.rq_queue_name)
    worker.work()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
