"""Media metadata, video download, and audio extraction powered by yt-dlp and ffmpeg."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess  # nosec B404
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yt_dlp
import yt_dlp.networking._urllib as ydl_urllib

from clipsave.config import Settings
from clipsave.exceptions import (
    ClipSaveError,
    ExtractionError,
    GeoBlockedError,
    JobTimeoutError,
    LoginRequiredError,
    MediaRemovedError,
    NetworkError,
    RedirectBlockedError,
    SecurityError,
    UnsupportedSiteError,
    ValidationError,
)
from clipsave.logging_utils import get_logger, redact_url
from clipsave.media_safety import (
    EXT_TO_FORCED_DEMUXER,
    build_minimal_media_subprocess_env,
    build_safe_ffmpeg_command,
    package_safe_zip,
    probe_media_safely,
    resolve_ffmpeg_binaries,
    validate_magic_and_scan_polyglot,
)
from clipsave.platforms import detect_platform
from clipsave.security import (
    ALLOWED_AUDIO_BITRATES,
    ALLOWED_AUDIO_FORMATS,
    ALLOWED_OUTPUT_EXTENSIONS,
    ALLOWED_SUBTITLE_FORMATS,
    ALLOWED_THUMBNAIL_FORMATS,
    ALLOWED_VIDEO_FORMATS,
    ALLOWED_VIDEO_QUALITIES,
    ResolverFn,
    resolve_safe_output_path,
    reverify_url_dns,
    validate_url,
    verify_output_file,
)

ProgressCallback = Callable[[int | None, int | None, str], None]
YdlFactory = Callable[[dict[str, Any]], Any]


@dataclass(frozen=True)
class FormatInfo:
    """Single media format entry for display in `info` output."""

    format_id: str
    resolution: str
    ext: str
    filesize: int | None


@dataclass(frozen=True)
class MediaInfo:
    """Structured metadata returned by `info`."""

    platform: str
    title: str
    uploader: str
    duration: int | None
    thumbnail: str | None
    formats: list[FormatInfo]


@dataclass(frozen=True)
class DownloadResult:
    """Verified output file returned by `video` or `audio`."""

    platform: str
    title: str
    output_path: Path
    size_bytes: int


def _classify_ytdlp_error(exc: Exception) -> ClipSaveError:
    """Map raw yt-dlp error strings to clear, user-actionable ClipSave exceptions."""
    msg = str(exc)
    lower = msg.lower()

    if "redirect" in lower and "blocked" in lower:
        return RedirectBlockedError("Redirect target blocked by SSRF policy.")
    if "unsupported url" in lower or "no suitable extractor" in lower:
        return UnsupportedSiteError("Unsupported site or URL format.")
    if any(
        token in lower
        for token in (
            "login",
            "sign in",
            "cookies",
            "private video",
            "authentication",
            "age-restricted",
            "confirm your age",
            "members-only",
            "401",
            "403",
        )
    ):
        return LoginRequiredError(
            "Authentication or permission is required to access this media. "
            "ClipSave does not bypass login, DRM, or paywalled content."
        )
    geo_tokens = (
        "geo",
        "not available in your country",
        "blocked in your country",
        "ip address is blocked",
        "blocked from accessing",
    )
    if any(token in lower for token in geo_tokens):
        return GeoBlockedError("This media is geo-blocked or IP-restricted in your region.")
    if any(
        token in lower
        for token in (
            "video unavailable",
            "has been removed",
            "deleted",
            "does not exist",
            "404",
            "no longer available",
            "no video could be found",
        )
    ):
        return MediaRemovedError("This media has been removed or contains no downloadable video.")
    if any(
        token in lower
        for token in (
            "timed out",
            "timeout",
            "urlopen error",
            "connection",
            "temporary failure in name resolution",
            "network is unreachable",
            "unable to download webpage",
            "unable to download api page",
            "unable to download json metadata",
            "certificate verify failed",
            "ssl:",
            "http error 5",
            "http error 429",
            "too many requests",
        )
    ):
        return NetworkError("Network error while reaching the media source. Please try again.")
    return ExtractionError("Could not extract media from the provided URL.")


def _format_resolution(fmt: dict[str, Any]) -> str:
    """Format a readable resolution label from a yt-dlp format dictionary."""
    vcodec = fmt.get("vcodec")
    width = fmt.get("width")
    height = fmt.get("height")
    if vcodec == "none" and not height:
        return "audio only"
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        return f"{width}x{height}"
    if isinstance(height, int) and height > 0:
        return f"{height}p"
    res = fmt.get("resolution")
    if isinstance(res, str) and res.strip():
        return res.strip()
    return "unknown"


def _quality_format_selector(quality: str, *, allow_ffmpeg_merge: bool = True) -> str:
    """Return an allowlisted yt-dlp format selector for MP4 output."""
    if not allow_ffmpeg_merge:
        if quality == "best":
            return "best[ext=mp4]/best"
        return f"best[height<={quality}][ext=mp4]/best[height<={quality}]/best"
    if quality == "best":
        return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best"
    return (
        f"bestvideo[height<={quality}][ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={quality}]+bestaudio/"
        f"best[height<={quality}][ext=mp4]/best[height<={quality}]/best"
    )


def _unique_destination(target: Path) -> Path:
    """Avoid overwriting existing downloads while keeping the path inside download_dir."""
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    for idx in range(1, 1000):
        candidate = parent / f"{stem} ({idx}){suffix}"
        if not candidate.exists():
            return candidate
    raise ExtractionError("Too many existing files with the same name in downloads directory.")


class _YdlSilentLogger:
    """Suppress raw yt-dlp console logs so query strings and tokens are never printed."""

    def debug(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        pass


class _SafeRedirectHandler(ydl_urllib.RedirectHandler):  # type: ignore[misc]
    """Validate every HTTP redirect target against SSRF and DNS-rebinding policy."""

    def __init__(
        self,
        *,
        max_url_length: int = 2048,
        resolver: ResolverFn | None = None,
    ) -> None:
        super().__init__()
        self._max_url_length = max_url_length
        self._resolver = resolver

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        validated = validate_url(
            newurl, max_length=self._max_url_length, resolver=self._resolver
        )
        reverify_url_dns(validated, resolver=self._resolver)
        return cast(
            urllib.request.Request | None,
            super().redirect_request(req, fp, code, msg, headers, newurl),
        )


class SafeYoutubeDL(yt_dlp.YoutubeDL):  # type: ignore[misc]
    """YoutubeDL subclass that enforces SSRF checks on initial and redirected requests."""

    def __init__(
        self,
        params: dict[str, Any] | None = None,
        *,
        max_url_length: int = 2048,
        resolver: ResolverFn | None = None,
        skip_urlopen_ssrf_check: bool = False,
    ) -> None:
        super().__init__(params=params)
        self._max_url_length = max_url_length
        self._resolver = resolver
        self._skip_urlopen_ssrf_check = skip_urlopen_ssrf_check
        self._patch_urllib_redirect_handlers()

    def _patch_urllib_redirect_handlers(self) -> None:
        handlers = getattr(getattr(self, "_request_director", None), "handlers", {})
        urllib_rh = handlers.get("Urllib")
        if urllib_rh is None or not hasattr(urllib_rh, "_get_instance"):
            return
        max_len = self._max_url_length
        resolver = self._resolver
        original_get_instance = urllib_rh._get_instance

        def _safe_get_instance(*args: Any, **kwargs: Any) -> Any:
            opener = original_get_instance(*args, **kwargs)
            new_handlers = []
            for h in opener.handlers:
                if isinstance(h, ydl_urllib.RedirectHandler) and not isinstance(
                    h, _SafeRedirectHandler
                ):
                    new_handlers.append(
                        _SafeRedirectHandler(max_url_length=max_len, resolver=resolver)
                    )
                else:
                    new_handlers.append(h)
            opener.handlers = new_handlers
            opener.handle_error["http"] = [
                h for h in new_handlers if hasattr(h, "http_error_302")
            ]
            return opener

        urllib_rh._get_instance = _safe_get_instance

    def urlopen(self, req: Any) -> Any:
        target = req.url if hasattr(req, "url") else str(req)
        if not self._skip_urlopen_ssrf_check and isinstance(target, str):
            validated = validate_url(
                target, max_length=self._max_url_length, resolver=self._resolver
            )
            reverify_url_dns(validated, resolver=self._resolver)
        return super().urlopen(req)


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    """Terminate a child process and its descendants cleanly."""
    if sys.platform != "win32":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except OSError:
            pass
    proc.kill()


class MediaEngine:
    """Cookie-free media engine wrapping yt-dlp Python API and ffmpeg."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        ydl_factory: YdlFactory | None = None,
        resolver: ResolverFn | None = None,
    ) -> None:
        self.settings = settings or Settings.from_env()
        self._resolver = resolver
        self._ydl_factory: YdlFactory = ydl_factory or (
            lambda opts: SafeYoutubeDL(
                opts,
                max_url_length=self.settings.max_url_length,
                resolver=self._resolver,
                skip_urlopen_ssrf_check=(
                    self.settings.process_role == "worker"
                    and bool(self.settings.egress_proxy_url)
                ),
            )
        )
        self._logger = get_logger(
            "clipsave.engine", self.settings.log_level, self.settings.log_format
        )

    def _base_ydl_opts(self) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "geo_bypass": False,
            "logger": _YdlSilentLogger(),
            "socket_timeout": max(5, min(self.settings.job_timeout_seconds, 30)),
            "max_filesize": self.settings.max_filesize_bytes,
            "retries": 2,
        }
        if self.settings.egress_proxy_url:
            opts["proxy"] = self.settings.egress_proxy_url
        if os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE"):
            opts["compat_opts"] = ["no-certifi"]
        # Online worker only fetches media; never expose or invoke ffmpeg from online worker.
        if self.settings.process_role == "worker":
            opts["ffmpeg_location"] = os.devnull
        elif self.settings.ffmpeg_path:
            opts["ffmpeg_location"] = self.settings.ffmpeg_path
        return opts

    def _should_skip_local_dns(self) -> bool:
        # Activate ONLY in the worker role on internal-only Docker networks where external
        # DNS is disabled; API and CLI processes ALWAYS verify DNS locally.
        return (
            self.settings.process_role == "worker"
            and bool(self.settings.egress_proxy_url)
            and self._resolver is None
        )

    def _validate_and_reverify(self, url: str) -> str:
        skip_dns = self._should_skip_local_dns()
        validated = validate_url(
            url,
            max_length=self.settings.max_url_length,
            resolver=self._resolver,
            skip_dns=skip_dns,
        )
        if not skip_dns:
            reverify_url_dns(validated, resolver=self._resolver)
        return validated.url

    def fetch_info(self, url: str) -> MediaInfo:
        """Fetch platform, metadata, and available formats without downloading media."""
        safe_url = self._validate_and_reverify(url)
        platform = detect_platform(safe_url)
        self._logger.info("Fetching info for %s (%s)", redact_url(safe_url), platform)

        opts = self._base_ydl_opts()
        try:
            with self._ydl_factory(opts) as ydl:
                raw_info = ydl.extract_info(safe_url, download=False)
        except ClipSaveError:
            raise
        except Exception as exc:
            raise _classify_ytdlp_error(exc) from exc

        if not isinstance(raw_info, dict):
            raise ExtractionError("No media metadata returned for this URL.")

        duration = raw_info.get("duration")
        int_duration = int(duration) if isinstance(duration, (int, float)) else None
        raw_formats = raw_info.get("formats") or []
        formats: list[FormatInfo] = []
        for fmt in raw_formats:
            if not isinstance(fmt, dict):
                continue
            size = fmt.get("filesize") or fmt.get("filesize_approx")
            int_size = int(size) if isinstance(size, (int, float)) else None
            formats.append(
                FormatInfo(
                    format_id=str(fmt.get("format_id", "")),
                    resolution=_format_resolution(fmt),
                    ext=str(fmt.get("ext", "unknown")),
                    filesize=int_size,
                )
            )

        thumb = raw_info.get("thumbnail")
        return MediaInfo(
            platform=platform,
            title=str(raw_info.get("title") or "Untitled"),
            uploader=str(raw_info.get("uploader") or raw_info.get("channel") or "Unknown"),
            duration=int_duration,
            thumbnail=str(thumb) if isinstance(thumb, str) and thumb else None,
            formats=formats,
        )

    def _run_download(
        self,
        *,
        safe_url: str,
        extra_opts: dict[str, Any],
        expected_ext: str,
        progress_callback: ProgressCallback | None,
        output_dir: Path | None = None,
    ) -> DownloadResult:
        """Execute a download inside an isolated temp directory and verify the output file."""
        platform = detect_platform(safe_url)
        self._logger.info("Starting %s download for %s", expected_ext, redact_url(safe_url))

        with tempfile.TemporaryDirectory(prefix="clipsave_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            opts = self._base_ydl_opts()
            opts.update(extra_opts)
            opts["outtmpl"] = str(tmp_dir / "%(id)s.%(ext)s")

            if progress_callback is not None:

                def _hook(status_dict: dict[str, Any]) -> None:
                    status = str(status_dict.get("status", ""))
                    downloaded = status_dict.get("downloaded_bytes")
                    total = (
                        status_dict.get("total_bytes")
                        or status_dict.get("total_bytes_estimate")
                    )
                    d_int = int(downloaded) if isinstance(downloaded, (int, float)) else None
                    t_int = int(total) if isinstance(total, (int, float)) else None
                    progress_callback(d_int, t_int, status)

                opts["progress_hooks"] = [_hook]

            skip_dns = self._should_skip_local_dns()
            validated = validate_url(
                safe_url,
                max_length=self.settings.max_url_length,
                resolver=self._resolver,
                skip_dns=skip_dns,
            )
            if not skip_dns:
                reverify_url_dns(validated, resolver=self._resolver)

            try:
                with self._ydl_factory(opts) as ydl:
                    info = ydl.extract_info(safe_url, download=True)
            except ClipSaveError:
                raise
            except Exception as exc:
                raise _classify_ytdlp_error(exc) from exc

            if not isinstance(info, dict):
                raise ExtractionError("Download did not return media metadata.")

            duration = info.get("duration")
            if (
                isinstance(duration, (int, float))
                and duration > self.settings.max_duration_seconds
            ):
                raise ValidationError(
                    f"Media duration ({int(duration)}s) exceeds limit "
                    f"({self.settings.max_duration_seconds}s)."
                )

            produced_files = [
                p
                for p in tmp_dir.iterdir()
                if p.is_file() and p.suffix.lower() == f".{expected_ext}"
            ]
            if not produced_files:
                produced_files = [
                    p
                    for p in tmp_dir.iterdir()
                    if p.is_file() and not p.name.endswith((".part", ".ytdl"))
                ]
            if not produced_files:
                raise ExtractionError(f"Expected .{expected_ext} output file was not produced.")

            produced = max(produced_files, key=lambda p: p.stat().st_size)
            verify_output_file(
                produced,
                expected_extensions={expected_ext},
                max_bytes=self.settings.max_filesize_bytes,
            )

            title = str(info.get("title") or "clipsave_media")
            target_dir = output_dir if output_dir is not None else self.settings.download_dir
            safe_dest = _unique_destination(
                resolve_safe_output_path(target_dir, title, expected_ext)
            )
            shutil.move(str(produced), str(safe_dest))
            verify_output_file(
                safe_dest,
                expected_extensions={expected_ext},
                max_bytes=self.settings.max_filesize_bytes,
            )

            return DownloadResult(
                platform=platform,
                title=title,
                output_path=safe_dest,
                size_bytes=safe_dest.stat().st_size,
            )

    def download_video(
        self,
        url: str,
        *,
        quality: str = "best",
        progress_callback: ProgressCallback | None = None,
        output_dir: Path | None = None,
    ) -> DownloadResult:
        """Download and merge video into MP4 in the configured output directory."""
        if quality not in ALLOWED_VIDEO_QUALITIES:
            allowed = ", ".join(sorted(ALLOWED_VIDEO_QUALITIES))
            raise ValidationError(f"Invalid quality '{quality}'. Allowed values: {allowed}.")

        safe_url = self._validate_and_reverify(url)
        allow_merge = self.settings.process_role != "worker"
        extra_opts: dict[str, Any] = {
            "format": _quality_format_selector(quality, allow_ffmpeg_merge=allow_merge),
        }
        if allow_merge:
            extra_opts["merge_output_format"] = "mp4"
        return self._run_download(
            safe_url=safe_url,
            extra_opts=extra_opts,
            expected_ext="mp4",
            progress_callback=progress_callback,
            output_dir=output_dir,
        )

    def extract_audio(
        self,
        url: str,
        *,
        audio_format: str = "mp3",
        bitrate: str = "192",
        progress_callback: ProgressCallback | None = None,
        output_dir: Path | None = None,
    ) -> DownloadResult:
        """Download and extract audio in an allowlisted format and bitrate."""
        if self.settings.process_role == "worker":
            raise SecurityError(
                "Online worker may only fetch raw media; audio conversion must run offline."
            )
        fmt = audio_format.lower().strip()
        if fmt not in ALLOWED_AUDIO_FORMATS:
            allowed = ", ".join(sorted(ALLOWED_AUDIO_FORMATS))
            raise ValidationError(f"Invalid audio format '{audio_format}'. Allowed: {allowed}.")
        if bitrate not in ALLOWED_AUDIO_BITRATES:
            allowed_br = ", ".join(sorted(ALLOWED_AUDIO_BITRATES))
            raise ValidationError(f"Invalid bitrate '{bitrate}'. Allowed: {allowed_br}.")

        safe_url = self._validate_and_reverify(url)

        extra_opts: dict[str, Any] = {
            "format": "bestaudio/best",
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": fmt,
                    "preferredquality": bitrate,
                }
            ],
        }
        return self._run_download(
            safe_url=safe_url,
            extra_opts=extra_opts,
            expected_ext=fmt,
            progress_callback=progress_callback,
            output_dir=output_dir,
        )

    def convert_local_file(
        self,
        *,
        input_path: Path,
        input_ext: str,
        target_format: str,
        output_dir: Path,
        title: str = "clipsave_converted",
        platform: str = "Local File",
        bitrate: str = "192",
        start_seconds: float | None = None,
        end_seconds: float | None = None,
        target_size_mb: int | None = None,
        thumbnail_time_seconds: float = 1.0,
        progress_callback: ProgressCallback | None = None,
        timeout_seconds: int | None = None,
    ) -> DownloadResult:
        """Convert/trim/compress/extract an untrusted local media file via hardened ffmpeg."""
        if self.settings.process_role == "worker":
            raise SecurityError(
                "Online worker is restricted to media fetching; conversions must run offline."
            )
        fmt = target_format.lower().lstrip(".")
        if fmt not in ALLOWED_OUTPUT_EXTENSIONS or fmt == "zip":
            raise ValidationError(f"Unsupported conversion format: {target_format}")
        if start_seconds is not None and end_seconds is not None:
            if end_seconds <= start_seconds:
                raise ValidationError("Trim end time must be greater than start time.")
            if (end_seconds - start_seconds) > self.settings.max_clip_seconds:
                raise ValidationError("Requested trim range exceeds maximum allowed duration.")
        if target_size_mb is not None and (
            target_size_mb < 1 or target_size_mb > self.settings.max_filesize_mb
        ):
            raise ValidationError("Requested target size exceeds allowed file size bounds.")

        forced_demuxer = validate_magic_and_scan_polyglot(
            input_path,
            expected_ext=input_ext,
            max_bytes=max(self.settings.upload_max_bytes, self.settings.max_filesize_bytes),
        )
        ffmpeg_bin, ffprobe_bin = resolve_ffmpeg_binaries(self.settings.ffmpeg_path)
        probed = probe_media_safely(
            input_path,
            forced_format=forced_demuxer,
            ffprobe_bin=ffprobe_bin,
            max_duration_seconds=self.settings.max_duration_seconds,
            max_width=self.settings.max_resolution_width,
            max_height=self.settings.max_resolution_height,
            max_filesize_bytes=max(
                self.settings.upload_max_bytes, self.settings.max_filesize_bytes
            ),
            memory_mb=min(512, self.settings.subprocess_memory_mb),
        )
        if fmt in ALLOWED_SUBTITLE_FORMATS and probed.subtitle_count <= 0:
            raise ValidationError("No subtitle stream was found in the media file.")
        if (
            fmt in ALLOWED_VIDEO_FORMATS or fmt in ALLOWED_THUMBNAIL_FORMATS
        ) and not probed.has_video:
            raise ValidationError("Video conversion requires a video stream in the source media.")
        if fmt in ALLOWED_AUDIO_FORMATS and not probed.has_audio:
            raise ValidationError("Audio extraction requires an audio stream in the source media.")

        if progress_callback is not None:
            progress_callback(10, 100, "converting")

        with tempfile.TemporaryDirectory(prefix="clipsave_conv_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            tmp_out = tmp_dir / f"output.{fmt}"
            cmd = build_safe_ffmpeg_command(
                ffmpeg_bin=ffmpeg_bin,
                input_path=input_path,
                forced_input_format=forced_demuxer,
                output_path=tmp_out,
                target_format=fmt,
                max_filesize_bytes=self.settings.max_filesize_bytes,
                max_duration_seconds=self.settings.max_clip_seconds
                if (start_seconds is not None or end_seconds is not None)
                else self.settings.max_duration_seconds,
                bitrate_kbps=bitrate,
                start_seconds=start_seconds,
                end_seconds=end_seconds,
                target_size_mb=target_size_mb,
                probed_duration=probed.duration,
                thumbnail_time_seconds=thumbnail_time_seconds,
            )

            eff_timeout = timeout_seconds or self.settings.job_timeout_seconds
            minimal_env = build_minimal_media_subprocess_env(
                work_dir=tmp_dir, ffmpeg_bin=ffmpeg_bin
            )
            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "shell": False,
                "env": minimal_env,
            }
            if os.name != "nt":
                popen_kwargs["start_new_session"] = True

            # Fixed binary + allowlisted argument list with shell=False.
            proc = subprocess.Popen(cmd, **popen_kwargs)  # noqa: S603  # nosec B603
            try:
                _, _stderr_data = proc.communicate(timeout=eff_timeout)
            except subprocess.TimeoutExpired as exc:
                _kill_process_tree(proc)
                proc.communicate()
                raise JobTimeoutError(
                    f"Conversion exceeded wall-clock timeout ({eff_timeout}s) and was killed."
                ) from exc

            if proc.returncode != 0 or not tmp_out.exists():
                tail = ""
                if _stderr_data:
                    tail = _stderr_data.strip().splitlines()[-1][:160]
                self._logger.warning(
                    "ffmpeg conversion failed (rc=%s, exists=%s): %s",
                    proc.returncode,
                    tmp_out.exists(),
                    tail,
                )
                raise ExtractionError(
                    f"Media conversion failed during ffmpeg processing "
                    f"(rc={proc.returncode}): {tail}"
                )

            verify_output_file(
                tmp_out,
                expected_extensions={fmt},
                max_bytes=self.settings.max_filesize_bytes,
            )
            safe_dest = _unique_destination(resolve_safe_output_path(output_dir, title, fmt))
            shutil.move(str(tmp_out), str(safe_dest))
            verify_output_file(
                safe_dest,
                expected_extensions={fmt},
                max_bytes=self.settings.max_filesize_bytes,
            )

        if progress_callback is not None:
            progress_callback(100, 100, "finished")
        return DownloadResult(
            platform=platform,
            title=title,
            output_path=safe_dest,
            size_bytes=safe_dest.stat().st_size,
        )

    def _download_raw_for_conversion(
        self,
        url: str,
        *,
        quality: str = "best",
        audio_only: bool = False,
        progress_callback: ProgressCallback | None = None,
        tmp_dir: Path,
    ) -> tuple[str, str, Path, str]:
        """Download source media into a temporary staging folder without calling ffmpeg."""
        safe_url = self._validate_and_reverify(url)
        platform = detect_platform(safe_url)
        opts = self._base_ydl_opts()
        opts["format"] = (
            "bestaudio/best"
            if audio_only
            else _quality_format_selector(
                quality if quality in ALLOWED_VIDEO_QUALITIES else "best",
                allow_ffmpeg_merge=False,
            )
        )
        opts["outtmpl"] = str(tmp_dir / "%(id)s.%(ext)s")
        if progress_callback is not None:
            opts["progress_hooks"] = [
                lambda d: progress_callback(
                    int(d["downloaded_bytes"])
                    if isinstance(d.get("downloaded_bytes"), (int, float))
                    else None,
                    int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0) or None,
                    str(d.get("status", "")),
                )
            ]

        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(safe_url, download=True)
        except ClipSaveError:
            raise
        except Exception as exc:
            raise _classify_ytdlp_error(exc) from exc

        if not isinstance(info, dict):
            raise ExtractionError("Download did not return media metadata.")
        files = [
            p for p in tmp_dir.iterdir() if p.is_file() and not p.name.endswith((".part", ".ytdl"))
        ]
        if not files:
            raise ExtractionError("Source download produced no media file.")
        src = max(files, key=lambda p: p.stat().st_size)
        src_ext = src.suffix.lower().lstrip(".")
        if src_ext not in EXT_TO_FORCED_DEMUXER:
            raise ValidationError(f"Downloaded container .{src_ext} is not in allowlist.")
        title = str(info.get("title") or "clipsave_media")
        return platform, title, src, src_ext

    def run_url_conversion(
        self,
        *,
        url: str,
        target_format: str,
        output_dir: Path,
        quality: str = "best",
        bitrate: str = "192",
        start_seconds: float | None = None,
        end_seconds: float | None = None,
        target_size_mb: int | None = None,
        thumbnail_time_seconds: float = 1.0,
        progress_callback: ProgressCallback | None = None,
        timeout_seconds: int | None = None,
    ) -> DownloadResult:
        """Download a public URL and convert/trim/compress/extract it cleanly."""
        fmt = target_format.lower().lstrip(".")
        with tempfile.TemporaryDirectory(prefix="clipsave_stage_") as stage_dir_str:
            stage_dir = Path(stage_dir_str)
            platform, title, src, src_ext = self._download_raw_for_conversion(
                url,
                quality=quality,
                audio_only=(fmt in ALLOWED_AUDIO_FORMATS),
                progress_callback=progress_callback,
                tmp_dir=stage_dir,
            )
            return self.convert_local_file(
                input_path=src,
                input_ext=src_ext,
                target_format=fmt,
                output_dir=output_dir,
                title=title,
                platform=platform,
                bitrate=bitrate,
                start_seconds=start_seconds,
                end_seconds=end_seconds,
                target_size_mb=target_size_mb,
                thumbnail_time_seconds=thumbnail_time_seconds,
                progress_callback=progress_callback,
                timeout_seconds=timeout_seconds,
            )

    def run_batch_zip(
        self,
        *,
        urls: list[str],
        output_dir: Path,
        mode: str = "video",
        target_format: str = "mp4",
        quality: str = "720",
        bitrate: str = "192",
        progress_callback: ProgressCallback | None = None,
    ) -> DownloadResult:
        """Download multiple validated URLs and bundle them into a zip-slip-safe archive."""
        if not urls or len(urls) > self.settings.batch_max_items:
            raise ValidationError(
                f"Batch URL count must be between 1 and {self.settings.batch_max_items}."
            )
        fmt = target_format.lower().lstrip(".")
        collected: list[tuple[str, Path]] = []
        cumulative_bytes = 0
        with tempfile.TemporaryDirectory(prefix="clipsave_batch_") as stage_dir_str:
            stage_dir = Path(stage_dir_str)
            for idx, item_url in enumerate(urls, start=1):
                if progress_callback is not None:
                    progress_callback(idx - 1, len(urls), "downloading")
                if mode == "audio" or fmt in ALLOWED_AUDIO_FORMATS:
                    res = self.extract_audio(
                        item_url,
                        audio_format=fmt if fmt in ALLOWED_AUDIO_FORMATS else "mp3",
                        bitrate=bitrate,
                        output_dir=stage_dir,
                    )
                else:
                    res = self.download_video(
                        item_url,
                        quality=quality,
                        output_dir=stage_dir,
                    )
                cumulative_bytes += res.size_bytes
                if cumulative_bytes > self.settings.max_filesize_bytes:
                    raise ValidationError(
                        "Batch combined media size exceeds maximum allowed limit."
                    )
                collected.append((res.title or f"item_{idx}", res.output_path))

            dest_zip = resolve_safe_output_path(output_dir, "clipsave_batch", "zip")
            package_safe_zip(
                collected,
                dest_zip,
                max_items=self.settings.batch_max_items,
                max_total_bytes=self.settings.max_filesize_bytes,
            )
        if progress_callback is not None:
            progress_callback(len(urls), len(urls), "finished")
        return DownloadResult(
            platform="Batch Archive",
            title="clipsave_batch",
            output_path=dest_zip,
            size_bytes=dest_zip.stat().st_size,
        )

    def fetch_stage_source(
        self,
        *,
        url: str,
        stage_dir: Path,
        quality: str = "best",
        audio_only: bool = False,
        progress_callback: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Fetch raw source media (no ffmpeg) into stage_dir for offline conversion."""
        stage_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(stage_dir), prefix="fetch_") as tmp_sub:
            platform, title, src, src_ext = self._download_raw_for_conversion(
                url,
                quality=quality,
                audio_only=audio_only,
                progress_callback=progress_callback,
                tmp_dir=Path(tmp_sub),
            )
            dest = stage_dir / f"staged_{secrets.token_urlsafe(12)}.{src_ext}"
            shutil.move(str(src), str(dest))
        return {
            "platform": platform,
            "title": title,
            "staged_path": str(dest),
            "staged_ext": src_ext,
        }

    def fetch_batch_stage_sources(
        self,
        *,
        urls: list[str],
        stage_dir: Path,
        quality: str = "720",
        audio_only: bool = False,
        progress_callback: ProgressCallback | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch raw source files for a batch job (no ffmpeg conversions on online worker)."""
        if not urls or len(urls) > self.settings.batch_max_items:
            raise ValidationError(
                f"Batch URL count must be between 1 and {self.settings.batch_max_items}."
            )
        stage_dir.mkdir(parents=True, exist_ok=True)
        staged: list[dict[str, Any]] = []
        cumulative_bytes = 0
        for idx, item_url in enumerate(urls, start=1):
            if progress_callback is not None:
                progress_callback(idx - 1, len(urls), "fetching")
            item = self.fetch_stage_source(
                url=item_url,
                stage_dir=stage_dir,
                quality=quality,
                audio_only=audio_only,
                progress_callback=None,
            )
            fsize = Path(item["staged_path"]).stat().st_size
            cumulative_bytes += fsize
            if cumulative_bytes > self.settings.max_filesize_bytes:
                raise ValidationError(
                    "Batch combined media size exceeds maximum allowed limit."
                )
            staged.append(item)
        return staged

    def offline_batch_convert_and_zip(
        self,
        *,
        staged_items: list[dict[str, Any]],
        output_dir: Path,
        target_format: str = "mp4",
        bitrate: str = "192",
        progress_callback: ProgressCallback | None = None,
        timeout_seconds: int | None = None,
    ) -> DownloadResult:
        """Convert staged batch files inside worker-offline and package as a safe ZIP."""
        if self.settings.process_role == "worker":
            raise SecurityError(
                "Online worker is restricted to media fetching; batch conversion must run offline."
            )
        if not staged_items or len(staged_items) > self.settings.batch_max_items:
            raise ValidationError("Invalid staged batch item count.")
        fmt = target_format.lower().lstrip(".")
        collected: list[tuple[str, Path]] = []
        cumulative_bytes = 0
        with tempfile.TemporaryDirectory(prefix="clipsave_offbatch_") as conv_dir_str:
            conv_dir = Path(conv_dir_str)
            for idx, item in enumerate(staged_items, start=1):
                if progress_callback is not None:
                    progress_callback(idx - 1, len(staged_items), "converting")
                src_path = Path(str(item["staged_path"]))
                src_ext = str(item["staged_ext"]).lower().lstrip(".")
                title = str(item.get("title") or f"item_{idx}")
                res = self.convert_local_file(
                    input_path=src_path,
                    input_ext=src_ext,
                    target_format=fmt,
                    output_dir=conv_dir,
                    title=title,
                    platform="Batch Item",
                    bitrate=bitrate,
                    timeout_seconds=timeout_seconds,
                )
                cumulative_bytes += res.size_bytes
                if cumulative_bytes > self.settings.max_filesize_bytes:
                    raise ValidationError(
                        "Batch combined media size exceeds maximum allowed limit."
                    )
                collected.append((title, res.output_path))

            dest_zip = resolve_safe_output_path(output_dir, "clipsave_batch", "zip")
            package_safe_zip(
                collected,
                dest_zip,
                max_items=self.settings.batch_max_items,
                max_total_bytes=self.settings.max_filesize_bytes,
            )
        if progress_callback is not None:
            progress_callback(len(staged_items), len(staged_items), "finished")
        return DownloadResult(
            platform="Batch Archive",
            title="clipsave_batch",
            output_path=dest_zip,
            size_bytes=dest_zip.stat().st_size,
        )

    def _build_runner_env(self, *, output_dir: Path) -> dict[str, str]:
        """Build a secret-free environment for isolated _job_runner subprocesses."""
        env = build_minimal_media_subprocess_env(work_dir=output_dir)
        # Preserve Python import resolution without leaking Redis/Turnstile/signing secrets
        for passthrough in ("PYTHONPATH", "VIRTUAL_ENV", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
            val = os.environ.get(passthrough)
            if val:
                env[passthrough] = val
        # Only non-offline worker/API contexts get the egress proxy URL
        if self.settings.process_role != "worker-offline" and self.settings.egress_proxy_url:
            env["CLIPSAVE_EGRESS_PROXY_URL"] = self.settings.egress_proxy_url
            env["HTTP_PROXY"] = self.settings.egress_proxy_url
            env["HTTPS_PROXY"] = self.settings.egress_proxy_url
            env["NO_PROXY"] = os.environ.get("NO_PROXY", "127.0.0.1,localhost")
        return env

    def _run_runner_subprocess(
        self,
        payload: dict[str, Any],
        *,
        output_dir: Path,
        effective_timeout: int,
        progress_callback: ProgressCallback | None,
    ) -> dict[str, Any]:
        """Run clipsave._job_runner with sterile env and hard wall-clock process-tree kill."""
        runner_payload = {
            **payload,
            "server_mode": self.settings.server_mode,
            "process_role": self.settings.process_role,
            "job_timeout_seconds": effective_timeout,
            "max_filesize_mb": self.settings.max_filesize_mb,
            "max_duration_seconds": self.settings.max_duration_seconds,
            "subprocess_memory_mb": self.settings.subprocess_memory_mb,
            "upload_max_mb": self.settings.upload_max_mb,
            "max_clip_seconds": self.settings.max_clip_seconds,
            "max_resolution_width": self.settings.max_resolution_width,
            "max_resolution_height": self.settings.max_resolution_height,
            "batch_max_items": self.settings.batch_max_items,
            "ffmpeg_path": self.settings.ffmpeg_path,
            "egress_proxy_url": (
                None
                if self.settings.process_role == "worker-offline"
                else self.settings.egress_proxy_url
            ),
            "job_storage_dir": str(self.settings.job_storage_dir.resolve()),
        }
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "shell": False,
            "env": self._build_runner_env(output_dir=output_dir),
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True

        # Fixed python executable and internal module with shell=False and zero secrets in env.
        proc = subprocess.Popen(  # nosec B603
            [sys.executable, "-m", "clipsave._job_runner"],
            **popen_kwargs,
        )
        try:
            stdout_data, stderr_data = proc.communicate(
                input=json.dumps(runner_payload), timeout=effective_timeout
            )
        except subprocess.TimeoutExpired as exc:
            _kill_process_tree(proc)
            proc.communicate()
            raise JobTimeoutError(
                f"Job exceeded hard wall-clock timeout ({effective_timeout}s) and was terminated."
            ) from exc

        if progress_callback is not None and stderr_data:
            for line in stderr_data.splitlines():
                try:
                    evt = json.loads(line)
                except ValueError:
                    continue
                if isinstance(evt, dict) and evt.get("type") == "progress":
                    progress_callback(
                        evt.get("downloaded"),
                        evt.get("total"),
                        str(evt.get("status", "")),
                    )

        try:
            result_data: dict[str, Any] = json.loads(stdout_data.strip() or "{}")
        except ValueError as exc:
            raise ExtractionError("Isolated job runner returned invalid output.") from exc

        if proc.returncode != 0 or not result_data.get("ok"):
            err_type = str(result_data.get("error_type", "ExtractionError"))
            err_msg = str(result_data.get("message", "Media processing failed."))
            exc_map: dict[str, type[ClipSaveError]] = {
                "ValidationError": ValidationError,
                "SecurityError": SecurityError,
                "RedirectBlockedError": RedirectBlockedError,
                "UnsupportedSiteError": UnsupportedSiteError,
                "NetworkError": NetworkError,
                "LoginRequiredError": LoginRequiredError,
                "GeoBlockedError": GeoBlockedError,
                "MediaRemovedError": MediaRemovedError,
                "JobTimeoutError": JobTimeoutError,
            }
            exc_cls = exc_map.get(err_type, ExtractionError)
            raise exc_cls(err_msg)
        return result_data

    def run_isolated_fetch_stage(
        self,
        *,
        mode: str,
        url: str = "",
        stage_dir: Path,
        quality: str = "best",
        audio_only: bool = False,
        batch_urls: list[str] | None = None,
        progress_callback: ProgressCallback | None = None,
        timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Fetch raw media inside an isolated subprocess on online worker (zero ffmpeg)."""
        if mode == "fetch_batch":
            candidate_urls = batch_urls or ([url] if url else [])
            if not candidate_urls or len(candidate_urls) > self.settings.batch_max_items:
                raise ValidationError(
                    f"Batch URL count must be between 1 and {self.settings.batch_max_items}."
                )
            validated_batch = [self._validate_and_reverify(u) for u in candidate_urls]
            safe_url = validated_batch[0]
        else:
            validated_batch = []
            safe_url = self._validate_and_reverify(url)

        stage_dir.mkdir(parents=True, exist_ok=True)
        effective_timeout = timeout_seconds or self.settings.job_timeout_seconds
        return self._run_runner_subprocess(
            {
                "mode": mode,
                "url": safe_url,
                "output_dir": str(stage_dir.resolve()),
                "quality": quality,
                "audio_only": audio_only,
                "batch_urls": validated_batch,
            },
            output_dir=stage_dir,
            effective_timeout=effective_timeout,
            progress_callback=progress_callback,
        )

    def run_isolated_job(
        self,
        *,
        mode: str,
        url: str = "",
        output_dir: Path,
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
        staged_items: list[dict[str, Any]] | None = None,
        title: str | None = None,
        platform: str | None = None,
        progress_callback: ProgressCallback | None = None,
        timeout_seconds: int | None = None,
    ) -> DownloadResult:
        """Run a download/convert job in a dedicated subprocess with a hard wall-clock kill."""
        safe_url = ""
        validated_batch: list[str] = []
        if mode in {"upload_convert", "offline_convert", "offline_batch"}:
            if mode != "offline_batch" and (not input_path or not input_ext):
                raise ValidationError("Offline conversion requires staged input file metadata.")
            if mode == "offline_batch" and not staged_items:
                raise ValidationError("Offline batch requires staged items.")
        elif mode == "batch":
            candidate_urls = batch_urls or ([url] if url else [])
            if not candidate_urls or len(candidate_urls) > self.settings.batch_max_items:
                raise ValidationError(
                    f"Batch URL count must be between 1 and {self.settings.batch_max_items}."
                )
            validated_batch = [self._validate_and_reverify(u) for u in candidate_urls]
            safe_url = validated_batch[0]
        else:
            safe_url = self._validate_and_reverify(url)

        effective_timeout = timeout_seconds or self.settings.job_timeout_seconds
        payload = {
            "mode": mode,
            "url": safe_url,
            "output_dir": str(output_dir.resolve()),
            "quality": quality,
            "audio_format": audio_format,
            "bitrate": bitrate,
            "target_format": target_format,
            "start_seconds": start_seconds,
            "end_seconds": end_seconds,
            "target_size_mb": target_size_mb,
            "thumbnail_time_seconds": thumbnail_time_seconds,
            "input_path": input_path,
            "input_ext": input_ext,
            "batch_urls": validated_batch,
            "staged_items": staged_items,
            "title": title,
            "platform": platform,
        }
        result_data = self._run_runner_subprocess(
            payload,
            output_dir=output_dir,
            effective_timeout=effective_timeout,
            progress_callback=progress_callback,
        )

        out_path = Path(str(result_data["output_path"]))
        expected_ext = str(
            target_format
            or (
                "zip"
                if mode in {"batch", "offline_batch"}
                else ("mp4" if mode in {"video", "compress"} else audio_format)
            )
        ).lower()
        verify_output_file(
            out_path,
            expected_extensions={expected_ext}
            if expected_ext in ALLOWED_OUTPUT_EXTENSIONS
            else ALLOWED_OUTPUT_EXTENSIONS,
            max_bytes=self.settings.max_filesize_bytes,
        )
        return DownloadResult(
            platform=str(result_data["platform"]),
            title=str(result_data["title"]),
            output_path=out_path,
            size_bytes=int(result_data["size_bytes"]),
        )
