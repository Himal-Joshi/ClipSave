"""Environment-based configuration for ClipSave (CLI + Phase 2 API/Worker)."""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

DOCKER_FFMPEG_PATH = "/usr/bin/ffmpeg"

CLOUDFLARE_TEST_TURNSTILE_SITE_KEYS: frozenset[str] = frozenset(
    {
        "1x00000000000000000000AA",
        "2x00000000000000000000AB",
        "1x00000000000000000000BB",
        "2x00000000000000000000BB",
        "3x00000000000000000000FF",
    }
)
CLOUDFLARE_TEST_TURNSTILE_SECRETS: frozenset[str] = frozenset(
    {
        "1x0000000000000000000000000000000AA",
        "2x0000000000000000000000000000000AA",
        "3x0000000000000000000000000000000AA",
    }
)
_CLOUDFLARE_TEST_KEY_RE = re.compile(r"^[123]x0{15,}[a-z0-9]*$", re.IGNORECASE)


def _is_cloudflare_test_key(value: str) -> bool:
    cleaned = value.strip()
    if not cleaned:
        return False
    return (
        cleaned in CLOUDFLARE_TEST_TURNSTILE_SITE_KEYS
        or cleaned in CLOUDFLARE_TEST_TURNSTILE_SECRETS
        or bool(_CLOUDFLARE_TEST_KEY_RE.match(cleaned))
    )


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
    process_role: str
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
    log_format: str
    redis_url: str
    rq_queue_name: str
    rq_convert_queue_name: str
    signing_secret: str
    frontend_origin: str
    download_ttl_seconds: int
    thumbnail_ttl_seconds: int
    thumbnail_max_bytes: int
    upload_max_mb: int
    max_clip_seconds: int
    max_resolution_width: int
    max_resolution_height: int
    batch_max_items: int
    rate_limit_window_seconds: int
    rate_limit_max_requests: int
    info_rate_limit_window_seconds: int
    info_rate_limit_max_requests: int
    jobs_rate_limit_window_seconds: int
    jobs_rate_limit_max_requests: int
    upload_rate_limit_window_seconds: int
    upload_rate_limit_max_requests: int
    download_rate_limit_window_seconds: int
    download_rate_limit_max_requests: int
    max_queued_jobs: int
    worker_concurrency: int
    job_max_retries: int
    dead_letter_ttl_seconds: int
    cleanup_interval_seconds: int
    disk_cap_mb: int
    disk_alert_pct: int
    redis_memory_alert_pct: int
    egress_proxy_url: str | None
    forwarded_allow_ips: str
    turnstile_enabled: bool
    turnstile_secret: str
    turnstile_site_key: str
    debug_mode: bool

    @property
    def max_filesize_bytes(self) -> int:
        return self.max_filesize_mb * 1024 * 1024

    @property
    def upload_max_bytes(self) -> int:
        return self.upload_max_mb * 1024 * 1024

    @property
    def disk_cap_bytes(self) -> int:
        return self.disk_cap_mb * 1024 * 1024

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def is_hardened(self) -> bool:
        return self.env in {"production", "staging"}

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> Settings:
        """Load settings from `.env` (if present) and environment variables."""
        if env_file is not None:
            load_dotenv(dotenv_path=env_file, override=False)
        else:
            load_dotenv(override=False)

        env_name = os.getenv("CLIPSAVE_ENV", "development").strip().lower() or "development"
        if env_name not in {"development", "production", "staging", "test"}:
            env_name = "development"

        server_mode = _bool_env("CLIPSAVE_SERVER_MODE", False)
        default_role = "api" if server_mode else "cli"
        process_role = (
            os.getenv("CLIPSAVE_PROCESS_ROLE", default_role).strip().lower() or default_role
        )
        if process_role not in {"cli", "api", "worker", "worker-offline"}:
            raise ValueError(
                "CLIPSAVE_PROCESS_ROLE must be one of: cli, api, worker, worker-offline."
            )

        raw_dir = os.getenv("CLIPSAVE_DOWNLOAD_DIR", "./downloads").strip() or "./downloads"
        raw_job_dir = (
            os.getenv("CLIPSAVE_JOB_STORAGE_DIR", "./job_storage").strip() or "./job_storage"
        )
        raw_ffmpeg = os.getenv("CLIPSAVE_FFMPEG_PATH", "").strip() or None
        validated_ffmpeg = validate_ffmpeg_override(raw_ffmpeg, server_mode=server_mode)

        raw_level = os.getenv("CLIPSAVE_LOG_LEVEL", "INFO").strip().upper() or "INFO"
        if raw_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raw_level = "INFO"

        default_log_format = "json" if server_mode else "text"
        log_format = (
            os.getenv("CLIPSAVE_LOG_FORMAT", default_log_format).strip().lower()
            or default_log_format
        )
        if log_format not in {"text", "json"}:
            log_format = default_log_format

        hardened_env = env_name in {"production", "staging"}

        signing_secret = os.getenv("CLIPSAVE_SIGNING_SECRET", "").strip()
        if hardened_env and process_role != "worker-offline" and len(signing_secret) < 32:
            raise ValueError(
                "CLIPSAVE_SIGNING_SECRET must be set (>= 32 characters) in production/staging."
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
        if hardened_env and forwarded_allow_ips == "*":
            raise ValueError(
                "CLIPSAVE_FORWARDED_ALLOW_IPS must not be '*' in production/staging."
            )

        turnstile_enabled = _bool_env("CLIPSAVE_TURNSTILE_ENABLED", False)
        turnstile_secret = os.getenv("CLIPSAVE_TURNSTILE_SECRET", "").strip()
        turnstile_site_key = (
            os.getenv("CLIPSAVE_TURNSTILE_SITE_KEY", "").strip()
            or os.getenv("NEXT_PUBLIC_TURNSTILE_SITE_KEY", "").strip()
        )
        if turnstile_enabled and not turnstile_secret and process_role != "worker-offline":
            raise ValueError(
                "CLIPSAVE_TURNSTILE_SECRET must be set when CLIPSAVE_TURNSTILE_ENABLED=1."
            )

        redis_url = os.getenv("CLIPSAVE_REDIS_URL", "redis://localhost:6379/0").strip()
        debug_mode = _bool_env("CLIPSAVE_DEBUG", False)

        if hardened_env:
            if process_role != "worker-offline" and (not turnstile_enabled or not turnstile_secret):
                raise ValueError(
                    f"In {env_name} (CLIPSAVE_ENV={env_name}), CLIPSAVE_TURNSTILE_ENABLED=1 "
                    "and CLIPSAVE_TURNSTILE_SECRET must be set."
                )
            parsed_redis = urlsplit(redis_url)
            if not parsed_redis.password:
                raise ValueError(
                    f"In {env_name} (CLIPSAVE_ENV={env_name}), CLIPSAVE_REDIS_URL must include "
                    "authentication credentials."
                )
            if process_role == "worker-offline":
                if egress_proxy_url is not None:
                    raise ValueError(
                        "Offline conversion worker (worker-offline) must NOT have "
                        "CLIPSAVE_EGRESS_PROXY_URL configured."
                    )
            elif not egress_proxy_url:
                raise ValueError(
                    f"In {env_name} (CLIPSAVE_ENV={env_name}), CLIPSAVE_EGRESS_PROXY_URL must "
                    "be set so workers cannot bypass SSRF egress filtering."
                )
            if debug_mode:
                raise ValueError(f"CLIPSAVE_DEBUG must not be enabled in {env_name}.")

        if env_name == "production" and process_role != "worker-offline":
            if _is_cloudflare_test_key(turnstile_secret):
                raise ValueError(
                    "In production, CLIPSAVE_TURNSTILE_SECRET must not use Cloudflare's "
                    "test/dummy keys."
                )
            if _is_cloudflare_test_key(turnstile_site_key):
                raise ValueError(
                    "In production, Turnstile site key must not use Cloudflare's "
                    "test/dummy keys."
                )

        base_rl_window = _int_env("CLIPSAVE_RATE_LIMIT_WINDOW_SECONDS", 60, minimum=1)
        base_rl_max = _int_env("CLIPSAVE_RATE_LIMIT_MAX_REQUESTS", 30, minimum=1)
        explicit_base_rl = bool(os.getenv("CLIPSAVE_RATE_LIMIT_MAX_REQUESTS", "").strip())
        info_default_max = base_rl_max if explicit_base_rl else 10
        jobs_default_max = base_rl_max if explicit_base_rl else 5
        jobs_default_window = base_rl_window if explicit_base_rl else 3600

        return cls(
            env=env_name,
            server_mode=server_mode,
            process_role=process_role,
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
            log_format=log_format,
            redis_url=redis_url,
            rq_queue_name=os.getenv("CLIPSAVE_RQ_QUEUE_NAME", "clipsave").strip() or "clipsave",
            rq_convert_queue_name=(
                os.getenv("CLIPSAVE_RQ_CONVERT_QUEUE_NAME", "clipsave-convert").strip()
                or "clipsave-convert"
            ),
            signing_secret=signing_secret,
            frontend_origin=frontend_origin,
            download_ttl_seconds=_int_env("CLIPSAVE_DOWNLOAD_TTL_SECONDS", 1800, minimum=30),
            thumbnail_ttl_seconds=_int_env("CLIPSAVE_THUMBNAIL_TTL_SECONDS", 900, minimum=30),
            thumbnail_max_bytes=_int_env("CLIPSAVE_THUMBNAIL_MAX_BYTES", 5_242_880, minimum=1024),
            upload_max_mb=_int_env("CLIPSAVE_UPLOAD_MAX_MB", 100, minimum=1),
            max_clip_seconds=_int_env("CLIPSAVE_MAX_CLIP_SECONDS", 1800, minimum=10),
            max_resolution_width=_int_env("CLIPSAVE_MAX_RESOLUTION_WIDTH", 3840, minimum=320),
            max_resolution_height=_int_env("CLIPSAVE_MAX_RESOLUTION_HEIGHT", 2160, minimum=240),
            batch_max_items=_int_env("CLIPSAVE_BATCH_MAX_ITEMS", 10, minimum=1),
            rate_limit_window_seconds=base_rl_window,
            rate_limit_max_requests=base_rl_max,
            info_rate_limit_window_seconds=_int_env(
                "CLIPSAVE_INFO_RATE_LIMIT_WINDOW_SECONDS", base_rl_window, minimum=1
            ),
            info_rate_limit_max_requests=_int_env(
                "CLIPSAVE_INFO_RATE_LIMIT_MAX_REQUESTS", info_default_max, minimum=1
            ),
            jobs_rate_limit_window_seconds=_int_env(
                "CLIPSAVE_JOBS_RATE_LIMIT_WINDOW_SECONDS", jobs_default_window, minimum=1
            ),
            jobs_rate_limit_max_requests=_int_env(
                "CLIPSAVE_JOBS_RATE_LIMIT_MAX_REQUESTS", jobs_default_max, minimum=1
            ),
            upload_rate_limit_window_seconds=_int_env(
                "CLIPSAVE_UPLOAD_RATE_LIMIT_WINDOW_SECONDS", jobs_default_window, minimum=1
            ),
            upload_rate_limit_max_requests=_int_env(
                "CLIPSAVE_UPLOAD_RATE_LIMIT_MAX_REQUESTS", jobs_default_max, minimum=1
            ),
            download_rate_limit_window_seconds=_int_env(
                "CLIPSAVE_DOWNLOAD_RATE_LIMIT_WINDOW_SECONDS", 60, minimum=1
            ),
            download_rate_limit_max_requests=_int_env(
                "CLIPSAVE_DOWNLOAD_RATE_LIMIT_MAX_REQUESTS", 30, minimum=1
            ),
            max_queued_jobs=_int_env("CLIPSAVE_MAX_QUEUED_JOBS", 25, minimum=1),
            worker_concurrency=_int_env("CLIPSAVE_WORKER_CONCURRENCY", 2, minimum=1),
            job_max_retries=_int_env("CLIPSAVE_JOB_MAX_RETRIES", 2, minimum=0),
            dead_letter_ttl_seconds=_int_env(
                "CLIPSAVE_DEAD_LETTER_TTL_SECONDS", 86400, minimum=60
            ),
            cleanup_interval_seconds=_int_env(
                "CLIPSAVE_CLEANUP_INTERVAL_SECONDS", 180, minimum=10
            ),
            disk_cap_mb=_int_env("CLIPSAVE_DISK_CAP_MB", 2048, minimum=64),
            disk_alert_pct=_int_env("CLIPSAVE_DISK_ALERT_PCT", 80, minimum=10),
            redis_memory_alert_pct=_int_env("CLIPSAVE_REDIS_MEMORY_ALERT_PCT", 80, minimum=10),
            egress_proxy_url=egress_proxy_url,
            forwarded_allow_ips=forwarded_allow_ips,
            turnstile_enabled=turnstile_enabled,
            turnstile_secret=turnstile_secret,
            turnstile_site_key=turnstile_site_key,
            debug_mode=debug_mode,
        )
