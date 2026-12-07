"""Redis-backed rate limiting and queue backpressure helpers."""

from __future__ import annotations

import hashlib
from typing import Any

from redis import Redis

from clipsave.exceptions import QueueFullError, RateLimitError


def _client_bucket_key(client_ip: str, secret: str) -> str:
    digest = hashlib.sha256(f"{secret}:{client_ip}".encode()).hexdigest()[:24]
    return f"clipsave:rl:{digest}"


def enforce_rate_limit(
    redis_client: Redis,
    *,
    client_ip: str,
    secret: str,
    window_seconds: int,
    max_requests: int,
) -> None:
    """Enforce a fixed-window per-client request limit in Redis."""
    key = _client_bucket_key(client_ip or "unknown", secret)
    count = int(redis_client.incr(key))
    if count == 1:
        redis_client.expire(key, window_seconds)
    if count > max_requests:
        raise RateLimitError("Rate limit exceeded. Please wait before submitting more requests.")


def enforce_queue_backpressure(queue: Any, *, max_queued_jobs: int) -> None:
    """Reject new jobs with QueueFullError when queued backlog reaches capacity."""
    current = len(queue)
    if current >= max_queued_jobs:
        raise QueueFullError("Server job queue is currently full. Please retry shortly.")
