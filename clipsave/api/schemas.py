"""Strict Pydantic v2 schemas and allowlist enums for the ClipSave API."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class JobType(StrEnum):
    """Allowed media job types."""

    video = "video"
    audio = "audio"


class VideoQuality(StrEnum):
    """Allowlisted MP4 video resolution targets."""

    q1080 = "1080"
    q720 = "720"
    q480 = "480"
    best = "best"


class AudioFormat(StrEnum):
    """Allowlisted extracted audio formats."""

    mp3 = "mp3"
    m4a = "m4a"
    wav = "wav"


class AudioBitrate(StrEnum):
    """Allowlisted audio bitrates in kbps."""

    b128 = "128"
    b192 = "192"
    b320 = "320"


class InfoRequest(BaseModel):
    """Request body for POST /api/info."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: str = Field(min_length=1, max_length=2048)


class FormatItemResponse(BaseModel):
    """Single media format entry returned by POST /api/info."""

    model_config = ConfigDict(extra="forbid")

    format_id: str
    resolution: str
    ext: str
    filesize: int | None = None


class InfoResponse(BaseModel):
    """Response body for POST /api/info."""

    model_config = ConfigDict(extra="forbid")

    notice: str
    source_url: str
    platform: str
    title: str
    uploader: str
    duration: int | None = None
    thumbnail_url: str | None = None
    formats: list[FormatItemResponse]


class JobCreateRequest(BaseModel):
    """Request body for POST /api/jobs."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: str = Field(min_length=1, max_length=2048)
    type: JobType
    quality: VideoQuality = VideoQuality.best
    format: AudioFormat = AudioFormat.mp3
    bitrate: AudioBitrate = AudioBitrate.b192
    turnstile_token: str | None = Field(default=None, max_length=4096)


class JobCreateResponse(BaseModel):
    """Response body for POST /api/jobs."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    status: str
    notice: str


class JobStatusResponse(BaseModel):
    """Response body for GET /api/jobs/{job_id}."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    status: str
    progress: int
    platform: str | None = None
    title: str | None = None
    download_url: str | None = None
    error: str | None = None


class HealthResponse(BaseModel):
    """Response body for GET /api/health."""

    model_config = ConfigDict(extra="forbid")

    status: str
    redis: str
    ffmpeg: str
    ytdlp_version: str
    workers_online: int
    alerts: list[str] = Field(default_factory=list)


class MetricsResponse(BaseModel):
    """Non-sensitive operational telemetry for monitoring and alerting."""

    model_config = ConfigDict(extra="forbid")

    status: str
    queue_depth: int
    workers_online: int
    dlq_depth: int
    disk_used_bytes: int
    disk_cap_bytes: int
    redis_used_memory_bytes: int
    redis_maxmemory_bytes: int
    redis_memory_usage_pct: float
    redis_evicted_keys: int
    alerts: list[str] = Field(default_factory=list)
