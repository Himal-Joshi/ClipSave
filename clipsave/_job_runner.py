"""Isolated subprocess runner for yt-dlp/ffmpeg jobs with OS resource limits."""

from __future__ import annotations

import dataclasses
import json
import secrets
import sys
from pathlib import Path
from typing import Any

from clipsave.config import DOCKER_FFMPEG_PATH, Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import ClipSaveError, SecurityError


def _apply_posix_rlimits(memory_mb: int, max_filesize_mb: int) -> None:
    """Apply best-effort process resource caps on POSIX systems (Docker/Linux)."""
    if sys.platform == "win32":
        return
    import resource

    mem_bytes = max(memory_mb, 1536) * 1024 * 1024
    # Allow extra headroom for intermediate video/audio streams before merge
    fsize_bytes = max(max_filesize_mb * 2, 128) * 1024 * 1024
    for limit_name, cap in (
        ("RLIMIT_AS", mem_bytes),
        ("RLIMIT_FSIZE", fsize_bytes),
        ("RLIMIT_CPU", 300),
        ("RLIMIT_NOFILE", 256),
    ):
        attr = getattr(resource, limit_name, None)
        if attr is None:
            continue
        try:
            soft, hard = resource.getrlimit(attr)
            target_hard = hard if hard != resource.RLIM_INFINITY else cap
            new_hard = min(target_hard, cap) if hard != resource.RLIM_INFINITY else cap
            new_soft = min(soft, new_hard) if soft != resource.RLIM_INFINITY else new_hard
            resource.setrlimit(attr, (new_soft, new_hard))
        except (OSError, ValueError):
            continue


def _settings_from_runner_payload(payload: dict[str, Any], output_dir: Path) -> Settings:
    """Construct minimal runtime Settings from runner stdin JSON without needing server secrets."""
    server_mode = bool(payload.get("server_mode", False))
    process_role = str(payload.get("process_role", "cli"))
    ffmpeg_path = payload.get("ffmpeg_path")
    if server_mode:
        ffmpeg_path = DOCKER_FFMPEG_PATH if process_role != "worker" else None
    job_storage = Path(str(payload.get("job_storage_dir") or output_dir.parent)).resolve()
    return Settings(
        env="development",
        server_mode=server_mode,
        process_role=process_role,
        download_dir=output_dir,
        job_storage_dir=job_storage,
        max_url_length=2048,
        dns_timeout_seconds=5,
        job_timeout_seconds=int(payload.get("job_timeout_seconds", 300)),
        max_filesize_mb=int(payload.get("max_filesize_mb", 500)),
        max_duration_seconds=int(payload.get("max_duration_seconds", 3600)),
        subprocess_memory_mb=int(payload.get("subprocess_memory_mb", 1024)),
        ffmpeg_path=str(ffmpeg_path) if ffmpeg_path else None,
        skip_update_check=True,
        ytdlp_max_age_days=30,
        log_level="INFO",
        log_format="json" if server_mode else "text",
        redis_url="",
        rq_queue_name="clipsave",
        rq_convert_queue_name="clipsave-convert",
        signing_secret=secrets.token_urlsafe(16),
        frontend_origin="",
        download_ttl_seconds=1800,
        thumbnail_ttl_seconds=900,
        thumbnail_max_bytes=5_242_880,
        upload_max_mb=int(payload.get("upload_max_mb", 100)),
        max_clip_seconds=int(payload.get("max_clip_seconds", 1800)),
        max_resolution_width=int(payload.get("max_resolution_width", 3840)),
        max_resolution_height=int(payload.get("max_resolution_height", 2160)),
        batch_max_items=int(payload.get("batch_max_items", 10)),
        rate_limit_window_seconds=60,
        rate_limit_max_requests=30,
        info_rate_limit_window_seconds=60,
        info_rate_limit_max_requests=10,
        jobs_rate_limit_window_seconds=3600,
        jobs_rate_limit_max_requests=5,
        upload_rate_limit_window_seconds=3600,
        upload_rate_limit_max_requests=5,
        download_rate_limit_window_seconds=60,
        download_rate_limit_max_requests=30,
        max_queued_jobs=25,
        worker_concurrency=2,
        job_max_retries=2,
        dead_letter_ttl_seconds=86400,
        cleanup_interval_seconds=180,
        disk_cap_mb=2048,
        disk_alert_pct=80,
        redis_memory_alert_pct=80,
        egress_proxy_url=(
            None
            if process_role == "worker-offline"
            else (str(payload["egress_proxy_url"]) if payload.get("egress_proxy_url") else None)
        ),
        forwarded_allow_ips="127.0.0.1",
        turnstile_enabled=False,
        turnstile_secret="",  # nosec B106
        turnstile_site_key="",
        debug_mode=False,
    )


def main() -> int:
    """Read a JSON job specification from stdin, execute in isolation, and emit JSON."""
    raw = sys.stdin.read()
    payload: dict[str, Any] = json.loads(raw)

    output_dir = Path(payload["output_dir"]).resolve()
    settings = _settings_from_runner_payload(payload, output_dir)

    _apply_posix_rlimits(settings.subprocess_memory_mb, settings.max_filesize_mb)
    engine = MediaEngine(settings=settings)

    def _on_progress(downloaded: int | None, total: int | None, status: str) -> None:
        event = {"type": "progress", "downloaded": downloaded, "total": total, "status": status}
        sys.stderr.write(json.dumps(event) + "\n")
        sys.stderr.flush()

    try:
        mode = str(payload["mode"])
        url = str(payload.get("url") or "")
        if settings.process_role == "worker-offline" and mode not in {
            "upload_convert",
            "offline_convert",
            "offline_batch",
        }:
            raise SecurityError("Offline conversion worker rejects outbound URL jobs.")
        if settings.process_role == "worker" and mode in {
            "upload_convert",
            "offline_convert",
            "offline_batch",
            "compress",
            "subtitle",
            "thumbnail",
            "audio",
            "batch",
        }:
            raise SecurityError(
                "Online fetch worker cannot perform ffmpeg conversions; use offline worker."
            )

        target_format = payload.get("target_format")
        start_seconds = payload.get("start_seconds")
        end_seconds = payload.get("end_seconds")
        target_size_mb = payload.get("target_size_mb")
        thumb_time = float(payload.get("thumbnail_time_seconds") or 1.0)
        needs_ffmpeg_convert = bool(
            start_seconds is not None
            or end_seconds is not None
            or target_size_mb is not None
            or (target_format and str(target_format).lower() != "mp4")
        )
        if settings.process_role == "worker" and mode == "video" and needs_ffmpeg_convert:
            raise SecurityError("Online worker rejects conversion modifiers; stage for offline.")

        if mode == "fetch_stage":
            stage_meta = engine.fetch_stage_source(
                url=url,
                stage_dir=output_dir,
                quality=str(payload.get("quality") or "best"),
                audio_only=bool(payload.get("audio_only", False)),
                progress_callback=_on_progress,
            )
            sys.stdout.write(json.dumps({"ok": True, **stage_meta}))
            return 0

        if mode == "fetch_batch":
            items = engine.fetch_batch_stage_sources(
                urls=[str(u) for u in (payload.get("batch_urls") or [])],
                stage_dir=output_dir,
                quality=str(payload.get("quality") or "720"),
                audio_only=bool(payload.get("audio_only", False)),
                progress_callback=_on_progress,
            )
            sys.stdout.write(json.dumps({"ok": True, "staged_items": items}))
            return 0

        if mode in {"upload_convert", "offline_convert"}:
            result = engine.convert_local_file(
                input_path=Path(str(payload["input_path"])),
                input_ext=str(payload["input_ext"]),
                target_format=str(target_format or payload.get("audio_format") or "mp4"),
                output_dir=output_dir,
                title=str(payload.get("title") or "clipsave_upload"),
                platform=str(payload.get("platform") or "Local File"),
                bitrate=str(payload.get("bitrate") or "192"),
                start_seconds=float(start_seconds) if start_seconds is not None else None,
                end_seconds=float(end_seconds) if end_seconds is not None else None,
                target_size_mb=int(target_size_mb) if target_size_mb is not None else None,
                thumbnail_time_seconds=thumb_time,
                progress_callback=_on_progress,
                timeout_seconds=settings.job_timeout_seconds,
            )
        elif mode == "offline_batch":
            result = engine.offline_batch_convert_and_zip(
                staged_items=list(payload.get("staged_items") or []),
                output_dir=output_dir,
                target_format=str(target_format or "mp4"),
                bitrate=str(payload.get("bitrate") or "192"),
                progress_callback=_on_progress,
                timeout_seconds=settings.job_timeout_seconds,
            )
        elif mode == "batch":
            result = engine.run_batch_zip(
                urls=[str(u) for u in (payload.get("batch_urls") or [])],
                output_dir=output_dir,
                mode=(
                    "audio"
                    if str(target_format or "").lower() in {"mp3", "m4a", "wav", "ogg"}
                    else "video"
                ),
                target_format=str(target_format or "mp4"),
                quality=str(payload.get("quality") or "720"),
                bitrate=str(payload.get("bitrate") or "192"),
                progress_callback=_on_progress,
            )
        elif mode in {"compress", "subtitle", "thumbnail"} or (
            mode in {"video", "audio"} and needs_ffmpeg_convert
        ):
            eff_fmt = str(
                target_format
                or (
                    "mp4"
                    if mode == "compress"
                    else (
                        "srt"
                        if mode == "subtitle"
                        else "jpg"
                        if mode == "thumbnail"
                        else payload.get("audio_format") or "mp4"
                    )
                )
            )
            result = engine.run_url_conversion(
                url=url,
                target_format=eff_fmt,
                output_dir=output_dir,
                quality=str(payload.get("quality") or "best"),
                bitrate=str(payload.get("bitrate") or "192"),
                start_seconds=float(start_seconds) if start_seconds is not None else None,
                end_seconds=float(end_seconds) if end_seconds is not None else None,
                target_size_mb=int(target_size_mb) if target_size_mb is not None else None,
                thumbnail_time_seconds=thumb_time,
                progress_callback=_on_progress,
                timeout_seconds=settings.job_timeout_seconds,
            )
        elif mode == "video":
            result = engine.download_video(
                url, quality=str(payload["quality"]), progress_callback=_on_progress
            )
        elif mode == "audio":
            result = engine.extract_audio(
                url,
                audio_format=str(payload["audio_format"]),
                bitrate=str(payload["bitrate"]),
                progress_callback=_on_progress,
            )
        else:
            raise ValueError(f"Unsupported job mode: {mode}")

        sys.stdout.write(
            json.dumps(
                dataclasses.asdict(result)
                | {
                    "ok": True,
                    "output_path": str(result.output_path),
                }
            )
        )
        return 0
    except ClipSaveError as exc:
        sys.stdout.write(
            json.dumps(
                {
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }
            )
        )
        return 1
    except Exception:
        sys.stdout.write(
            json.dumps(
                {
                    "ok": False,
                    "error_type": "ExtractionError",
                    "message": "Unexpected error during media processing.",
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
