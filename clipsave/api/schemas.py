"""Strict Pydantic v2 schemas and allowlist enums for the ClipSave API."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class JobType(StrEnum):
    """Allowed media job types."""

    video = "video"
    audio = "audio"
    compress = "compress"
    subtitle = "subtitle"
    thumbnail = "thumbnail"
    batch = "batch"
    upload_convert = "upload_convert"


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
    ogg = "ogg"


class AudioBitrate(StrEnum):
    """Allowlisted audio bitrates in kbps."""

    b128 = "128"
    b192 = "192"
    b320 = "320"


class UploadTargetFormat(StrEnum):
    """Allowlisted conversion output formats for uploaded media."""

    mp4 = "mp4"
    webm = "webm"
    mkv = "mkv"
    gif = "gif"
    mp3 = "mp3"
    m4a = "m4a"
    wav = "wav"
    ogg = "ogg"
    srt = "srt"
    vtt = "vtt"
    jpg = "jpg"
    png = "png"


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

    url: str = Field(default="", max_length=2048)
    type: JobType
    quality: VideoQuality = VideoQuality.best
    format: AudioFormat = AudioFormat.mp3
    bitrate: AudioBitrate = AudioBitrate.b192
    target_format: UploadTargetFormat | None = None
    start_seconds: float | None = Field(default=None, ge=0.0, le=3600.0)
    end_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)
    target_size_mb: int | None = Field(default=None, ge=1, le=500)
    thumbnail_time_seconds: float = Field(default=1.0, ge=0.0, le=3600.0)
    batch_urls: list[str] | None = Field(default=None, max_length=10)
    turnstile_token: str | None = Field(default=None, max_length=4096)

    @model_validator(mode="after")
    def _validate_mode_and_ranges(self) -> JobCreateRequest:
        if self.type == JobType.upload_convert:
            raise ValueError("Use POST /api/uploads for local file conversion.")
        if (
            self.start_seconds is not None
            and self.end_seconds is not None
            and self.end_seconds <= self.start_seconds
        ):
            raise ValueError("end_seconds must be strictly greater than start_seconds.")

        if self.type == JobType.batch:
            cleaned_batch = [u.strip() for u in (self.batch_urls or []) if u.strip()]
            if not cleaned_batch and not self.url:
                raise ValueError("Batch jobs require url or non-empty batch_urls.")
            self.batch_urls = cleaned_batch
        elif not self.url:
            raise ValueError("url is required for this job type.")

        if self.type == JobType.compress and self.target_size_mb is None:
            raise ValueError("target_size_mb is required for compress jobs.")

        if self.target_format is not None:
            fmt = self.target_format.value
            if self.type == JobType.video and fmt not in {"mp4", "webm", "mkv", "gif"}:
                raise ValueError("Invalid video target_format.")
            if self.type == JobType.audio and fmt not in {"mp3", "m4a", "wav", "ogg"}:
                raise ValueError("Invalid audio target_format.")
            if self.type == JobType.compress and fmt not in {"mp4", "webm", "mkv"}:
                raise ValueError("Invalid compression target_format.")
            if self.type == JobType.subtitle and fmt not in {"srt", "vtt"}:
                raise ValueError("Invalid subtitle target_format.")
            if self.type == JobType.thumbnail and fmt not in {"jpg", "png"}:
                raise ValueError("Invalid thumbnail target_format.")
            if self.type == JobType.batch and fmt not in {
                "mp4",
                "webm",
                "mkv",
                "mp3",
                "m4a",
                "wav",
                "ogg",
            }:
                raise ValueError("Invalid batch target_format.")
        return self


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
