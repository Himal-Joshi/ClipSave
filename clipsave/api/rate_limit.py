"""Redis-backed per-IP/session rate limiting, blocklists, disk cap, and backpressure."""

from __future__ import annotations

import hashlib
import secrets
from pathlib import Path
from typing import Any

from redis import Redis

from clipsave.exceptions import (
    QueueFullError,
    RateLimitError,
    SecurityError,
    TakedownError,
    TokenExpiredError,
)
from clipsave.logging_utils import strip_url_query
from clipsave.security import sign_token, verify_signed_token

_DEFAULT_BLOCK_TTL_SECONDS = 30 * 24 * 3600


def _bucket_digest(identifier: str, secret: str) -> str:
    return hashlib.sha256(f"{secret}:{identifier}".encode()).hexdigest()[:24]


def _client_bucket_key(client_ip: str, secret: str, *, scope: str = "global") -> str:
    digest = _bucket_digest(client_ip, secret)
    return f"clipsave:rl:{scope}:ip:{digest}"


def _session_bucket_key(session_id: str, secret: str, *, scope: str = "global") -> str:
    digest = _bucket_digest(session_id, secret)
    return f"clipsave:rl:{scope}:sess:{digest}"


def _ip_block_key(client_ip: str, secret: str) -> str:
    return f"clipsave:block:ip:{_bucket_digest(client_ip.strip(), secret)}"


def _url_block_key(url: str) -> str:
    canonical = strip_url_query(url).strip().lower() or url.strip().lower()
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    return f"clipsave:block:url:{digest}"


def issue_session_token(secret: str) -> str:
    """Create a stateless HMAC-signed anonymous session ID for per-session rate limiting."""
    return sign_token(secrets.token_urlsafe(16), secret)


def resolve_session_id(raw_token: str | None, secret: str) -> str | None:
    """Extract and verify a signed session token, returning None if absent or invalid."""
    if not raw_token:
        return None
    try:
        return verify_signed_token(raw_token.strip(), secret)
    except TokenExpiredError:
        return None


def _increment_fixed_window(
    redis_client: Redis,
    *,
    key: str,
    window_seconds: int,
    max_requests: int,
) -> None:
    count = int(redis_client.incr(key))
    if count == 1 or int(redis_client.ttl(key)) < 0:
        redis_client.expire(key, window_seconds)
    if count > max_requests:
        raise RateLimitError("Rate limit exceeded. Please wait before submitting more requests.")


def enforce_rate_limit(
    redis_client: Redis,
    *,
    client_ip: str,
    secret: str,
    window_seconds: int,
    max_requests: int,
    scope: str = "global",
    session_id: str | None = None,
) -> None:
    """Enforce Redis fixed-window limits independently per client IP and verified session."""
    _increment_fixed_window(
        redis_client,
        key=_client_bucket_key(client_ip or "unknown", secret, scope=scope),
        window_seconds=window_seconds,
        max_requests=max_requests,
    )
    if session_id:
        _increment_fixed_window(
            redis_client,
            key=_session_bucket_key(session_id, secret, scope=scope),
            window_seconds=window_seconds,
            max_requests=max_requests,
        )


def block_ip(
    redis_client: Redis,
    *,
    client_ip: str,
    secret: str,
    ttl_seconds: int = _DEFAULT_BLOCK_TTL_SECONDS,
) -> str:
    """Block an abusive client IP in Redis with a bounded TTL."""
    key = _ip_block_key(client_ip, secret)
    redis_client.set(key, "1", ex=max(60, ttl_seconds))
    return key


def unblock_ip(redis_client: Redis, *, client_ip: str, secret: str) -> bool:
    """Remove an IP block entry from Redis."""
    return bool(redis_client.delete(_ip_block_key(client_ip, secret)))


def enforce_ip_not_blocked(redis_client: Redis, *, client_ip: str, secret: str) -> None:
    """Reject requests from a blocked client IP."""
    if client_ip and redis_client.exists(_ip_block_key(client_ip, secret)):
        raise SecurityError("Client address has been blocked for abuse.")


def block_url(
    redis_client: Redis,
    *,
    url: str,
    reason: str = "takedown",
    ttl_seconds: int = _DEFAULT_BLOCK_TTL_SECONDS,
) -> str:
    """Block a URL (canonicalized without query string) for DMCA or abuse takedown."""
    key = _url_block_key(url)
    redis_client.set(key, reason[:128], ex=max(60, ttl_seconds))
    return key


def unblock_url(redis_client: Redis, *, url: str) -> bool:
    """Remove a URL takedown entry from Redis."""
    return bool(redis_client.delete(_url_block_key(url)))


def enforce_url_not_blocked(redis_client: Redis, *, url: str) -> None:
    """Reject URLs listed on the DMCA / abuse blocklist."""
    if redis_client.exists(_url_block_key(url)):
        raise TakedownError("Media URL is unavailable due to a takedown or abuse block.")


def get_directory_size_bytes(directory: Path) -> int:
    """Compute total disk usage in bytes under a job storage directory."""
    base = directory.resolve()
    if not base.exists():
        return 0
    total = 0
    for item in base.rglob("*"):
        if item.is_file() and not item.is_symlink():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


def enforce_disk_cap(job_storage_dir: Path, *, disk_cap_bytes: int) -> int:
    """Reject new jobs when job artifact storage has reached the configured disk cap."""
    used = get_directory_size_bytes(job_storage_dir)
    if used >= disk_cap_bytes:
        raise QueueFullError("Temporary storage capacity reached. Please retry shortly.")
    return used


def enforce_queue_backpressure(queue: Any, *, max_queued_jobs: int) -> None:
    """Reject new jobs with QueueFullError when queued backlog reaches capacity."""
    current = len(queue)
    if current >= max_queued_jobs:
        raise QueueFullError("Server job queue is currently full. Please retry shortly.")
