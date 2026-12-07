"""Environment-based configuration for ClipSave (CLI + Phase 2 API/Worker)."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

DOCKER_FFMPEG_PATH = "/usr/bin/ffmpeg"


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer.") from exc
    if value < minimum:
        raise ValueError(f"Environment variable {name} must be >= {minimum}.")
    return value


def _bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def validate_ffmpeg_override(raw_path: str | None, *, server_mode: bool) -> str | None:
    """Resolve and validate CLIPSAVE_FFMPEG_PATH.

    In server mode (API/Worker), CLIPSAVE_FFMPEG_PATH is ignored and the fixed
    path baked into the Docker image (/usr/bin/ffmpeg) is always used.
    In CLI mode, any configured CLIPSAVE_FFMPEG_PATH must be an absolute path
    pointing to an existing regular file.
    """
    if server_mode:
        return DOCKER_FFMPEG_PATH

    if not raw_path or not raw_path.strip():
        return None

    candidate = Path(raw_path.strip())
    if not candidate.is_absolute():
        raise ValueError("CLIPSAVE_FFMPEG_PATH must be an absolute path.")
    if candidate.is_symlink():
        raise ValueError("CLIPSAVE_FFMPEG_PATH must not be a symbolic link.")
    if not candidate.exists() or not candidate.is_file():
        raise ValueError("CLIPSAVE_FFMPEG_PATH must exist and be a regular file.")
    return str(candidate)


def validate_egress_proxy_url(raw_proxy: str | None) -> str | None:
    """Validate optional egress proxy URL, enforcing http:// scheme for yt-dlp CONNECT support."""
    if not raw_proxy or not raw_proxy.strip():
        return None
    cleaned = raw_proxy.strip()
    parts = urlsplit(cleaned)
    if parts.scheme.lower() != "http" or not parts.hostname:
        raise ValueError(
            "CLIPSAVE_EGRESS_PROXY_URL must be an http:// proxy URL (e.g. http://egress-proxy:4750)."
        )
    return cleaned


@dataclass(frozen=True)
class Settings:
    """Immutable application settings loaded from environment variables."""

    env: str
    server_mode: bool
    download_dir: Path
    job_storage_dir: Path
    max_url_length: int
    dns_timeout_seconds: int
    job_timeout_seconds: int
    max_filesize_mb: int
    max_duration_seconds: int
    subprocess_memory_mb: int
    ffmpeg_path: str | None
    skip_update_check: bool
    ytdlp_max_age_days: int
    log_level: str
    redis_url: str
    rq_queue_name: str
    signing_secret: str
    frontend_origin: str
    download_ttl_seconds: int
    thumbnail_ttl_seconds: int
    thumbnail_max_bytes: int
    rate_limit_window_seconds: int
    rate_limit_max_requests: int
    max_queued_jobs: int
    egress_proxy_url: str | None
    forwarded_allow_ips: str
    turnstile_enabled: bool
    turnstile_secret: str
    debug_mode: bool

    @property
    def max_filesize_bytes(self) -> int:
        return self.max_filesize_mb * 1024 * 1024

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> Settings:
        """Load settings from `.env` (if present) and environment variables."""
        if env_file is not None:
            load_dotenv(dotenv_path=env_file, override=False)
        else:
            load_dotenv(override=False)

        env_name = os.getenv("CLIPSAVE_ENV", "development").strip().lower() or "development"
        if env_name not in {"development", "production", "test"}:
            env_name = "development"

        server_mode = _bool_env("CLIPSAVE_SERVER_MODE", False)
        raw_dir = os.getenv("CLIPSAVE_DOWNLOAD_DIR", "./downloads").strip() or "./downloads"
        raw_job_dir = (
            os.getenv("CLIPSAVE_JOB_STORAGE_DIR", "./job_storage").strip() or "./job_storage"
        )
        raw_ffmpeg = os.getenv("CLIPSAVE_FFMPEG_PATH", "").strip() or None
        validated_ffmpeg = validate_ffmpeg_override(raw_ffmpeg, server_mode=server_mode)

        raw_level = os.getenv("CLIPSAVE_LOG_LEVEL", "INFO").strip().upper() or "INFO"
        if raw_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raw_level = "INFO"

        signing_secret = os.getenv("CLIPSAVE_SIGNING_SECRET", "").strip()
        if env_name == "production" and len(signing_secret) < 32:
            raise ValueError(
                "CLIPSAVE_SIGNING_SECRET must be set (>= 32 characters) in production."
            )
        if not signing_secret:
            signing_secret = secrets.token_urlsafe(32)

        frontend_origin = (
            os.getenv("CLIPSAVE_FRONTEND_ORIGIN", "http://localhost:3000").strip().rstrip("/")
            or "http://localhost:3000"
        )
        egress_proxy_url = validate_egress_proxy_url(os.getenv("CLIPSAVE_EGRESS_PROXY_URL", ""))
        forwarded_allow_ips = (
            os.getenv("CLIPSAVE_FORWARDED_ALLOW_IPS", "127.0.0.1").strip() or "127.0.0.1"
        )
        if env_name == "production" and forwarded_allow_ips == "*":
            raise ValueError("CLIPSAVE_FORWARDED_ALLOW_IPS must not be '*' in production.")

        turnstile_enabled = _bool_env("CLIPSAVE_TURNSTILE_ENABLED", False)
        turnstile_secret = os.getenv("CLIPSAVE_TURNSTILE_SECRET", "").strip()
        if turnstile_enabled and not turnstile_secret:
            raise ValueError(
                "CLIPSAVE_TURNSTILE_SECRET must be set when CLIPSAVE_TURNSTILE_ENABLED=1."
            )

        redis_url = os.getenv("CLIPSAVE_REDIS_URL", "redis://localhost:6379/0").strip()
        debug_mode = _bool_env("CLIPSAVE_DEBUG", False)

        if env_name == "production":
            if not turnstile_enabled or not turnstile_secret:
                raise ValueError(
                    "In production (CLIPSAVE_ENV=production), CLIPSAVE_TURNSTILE_ENABLED=1 "
                    "and CLIPSAVE_TURNSTILE_SECRET must be set."
                )
            parsed_redis = urlsplit(redis_url)
            if not parsed_redis.password:
                raise ValueError(
                    "In production (CLIPSAVE_ENV=production), CLIPSAVE_REDIS_URL must include "
                    "authentication credentials."
                )
            if debug_mode:
                raise ValueError("CLIPSAVE_DEBUG must not be enabled in production.")

        return cls(
            env=env_name,
            server_mode=server_mode,
            download_dir=Path(raw_dir).resolve(),
            job_storage_dir=Path(raw_job_dir).resolve(),
            max_url_length=_int_env("CLIPSAVE_MAX_URL_LENGTH", 2048, minimum=64),
            dns_timeout_seconds=_int_env("CLIPSAVE_DNS_TIMEOUT_SECONDS", 5, minimum=1),
            job_timeout_seconds=_int_env("CLIPSAVE_JOB_TIMEOUT_SECONDS", 300, minimum=1),
            max_filesize_mb=_int_env("CLIPSAVE_MAX_FILESIZE_MB", 500, minimum=1),
            max_duration_seconds=_int_env("CLIPSAVE_MAX_DURATION_SECONDS", 3600, minimum=10),
            subprocess_memory_mb=_int_env("CLIPSAVE_SUBPROCESS_MEMORY_MB", 1024, minimum=128),
            ffmpeg_path=validated_ffmpeg,
            skip_update_check=_bool_env("CLIPSAVE_SKIP_UPDATE_CHECK", False),
            ytdlp_max_age_days=_int_env("CLIPSAVE_YTDLP_MAX_AGE_DAYS", 30, minimum=1),
            log_level=raw_level,
            redis_url=redis_url,
            rq_queue_name=os.getenv("CLIPSAVE_RQ_QUEUE_NAME", "clipsave").strip() or "clipsave",
            signing_secret=signing_secret,
            frontend_origin=frontend_origin,
            download_ttl_seconds=_int_env("CLIPSAVE_DOWNLOAD_TTL_SECONDS", 1800, minimum=30),
            thumbnail_ttl_seconds=_int_env("CLIPSAVE_THUMBNAIL_TTL_SECONDS", 900, minimum=30),
            thumbnail_max_bytes=_int_env("CLIPSAVE_THUMBNAIL_MAX_BYTES", 5_242_880, minimum=1024),
            rate_limit_window_seconds=_int_env("CLIPSAVE_RATE_LIMIT_WINDOW_SECONDS", 60, minimum=1),
            rate_limit_max_requests=_int_env("CLIPSAVE_RATE_LIMIT_MAX_REQUESTS", 30, minimum=1),
            max_queued_jobs=_int_env("CLIPSAVE_MAX_QUEUED_JOBS", 25, minimum=1),
            egress_proxy_url=egress_proxy_url,
            forwarded_allow_ips=forwarded_allow_ips,
            turnstile_enabled=turnstile_enabled,
            turnstile_secret=turnstile_secret,
            debug_mode=debug_mode,
        )
