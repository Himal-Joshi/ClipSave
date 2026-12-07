"""Isolated subprocess runner for yt-dlp/ffmpeg jobs with OS resource limits."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import ClipSaveError, SecurityError


def _apply_posix_rlimits(memory_mb: int, max_filesize_mb: int) -> None:
    """Apply best-effort process resource caps on POSIX systems (Docker/Linux)."""
    if sys.platform == "win32":
        return
    import resource

    mem_bytes = memory_mb * 1024 * 1024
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


def main() -> int:
    """Read a JSON job specification from stdin, execute in isolation, and emit JSON."""
    raw = sys.stdin.read()
    payload: dict[str, Any] = json.loads(raw)

    base_settings = Settings.from_env()
    output_dir = Path(payload["output_dir"]).resolve()
    settings = dataclasses.replace(
        base_settings,
        server_mode=bool(payload.get("server_mode", base_settings.server_mode)),
        process_role=str(payload.get("process_role", base_settings.process_role)),
        download_dir=output_dir,
        job_timeout_seconds=int(
            payload.get("job_timeout_seconds", base_settings.job_timeout_seconds)
        ),
        max_filesize_mb=int(payload.get("max_filesize_mb", base_settings.max_filesize_mb)),
        max_duration_seconds=int(
            payload.get("max_duration_seconds", base_settings.max_duration_seconds)
        ),
        skip_update_check=True,
    )

    _apply_posix_rlimits(settings.subprocess_memory_mb, settings.max_filesize_mb)
    engine = MediaEngine(settings=settings)

    def _on_progress(downloaded: int | None, total: int | None, status: str) -> None:
        event = {"type": "progress", "downloaded": downloaded, "total": total, "status": status}
        sys.stderr.write(json.dumps(event) + "\n")
        sys.stderr.flush()

    try:
        mode = str(payload["mode"])
        url = str(payload.get("url") or "")
        if settings.process_role == "worker-offline" and mode != "upload_convert":
            raise SecurityError("Offline conversion worker rejects outbound URL jobs.")

        target_format = payload.get("target_format")
        start_seconds = payload.get("start_seconds")
        end_seconds = payload.get("end_seconds")
        target_size_mb = payload.get("target_size_mb")
        thumb_time = float(payload.get("thumbnail_time_seconds") or 1.0)
        needs_ffmpeg_convert = bool(
            start_seconds is not None
            or end_seconds is not None
            or target_size_mb is not None
            or (target_format and str(target_format).lower() not in {"mp4", "mp3", "m4a", "wav"})
        )

        if mode == "upload_convert":
            result = engine.convert_local_file(
                input_path=Path(str(payload["input_path"])),
                input_ext=str(payload["input_ext"]),
                target_format=str(target_format or payload.get("audio_format") or "mp4"),
                output_dir=output_dir,
                title=str(payload.get("title") or "clipsave_upload"),
                bitrate=str(payload.get("bitrate") or "192"),
                start_seconds=float(start_seconds) if start_seconds is not None else None,
                end_seconds=float(end_seconds) if end_seconds is not None else None,
                target_size_mb=int(target_size_mb) if target_size_mb is not None else None,
                thumbnail_time_seconds=thumb_time,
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
                {
                    "ok": True,
                    "platform": result.platform,
                    "title": result.title,
                    "output_path": str(result.output_path),
                    "size_bytes": result.size_bytes,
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
