"""Hardened media inspection, ffprobe preflight, ffmpeg args, and zip-slip safe packaging."""

from __future__ import annotations

import contextlib
import json
import math
import os
import shutil
import subprocess  # nosec B404
import sys
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from clipsave.exceptions import SecurityError, ValidationError
from clipsave.security import (
    ALLOWED_AUDIO_BITRATES,
    ALLOWED_AUDIO_FORMATS,
    ALLOWED_OUTPUT_EXTENSIONS,
    ALLOWED_SUBTITLE_FORMATS,
    ALLOWED_THUMBNAIL_FORMATS,
    ALLOWED_UPLOAD_EXTENSIONS,
    ALLOWED_VIDEO_FORMATS,
    sanitize_filename,
)

# Force explicit binary demuxers; NEVER allow ffmpeg/ffprobe auto-detection on untrusted inputs
EXT_TO_FORCED_DEMUXER: dict[str, str] = {
    "mp4": "mov,mp4,m4a,3gp,3g2,mj2",
    "m4v": "mov,mp4,m4a,3gp,3g2,mj2",
    "mov": "mov,mp4,m4a,3gp,3g2,mj2",
    "m4a": "mov,mp4,m4a,3gp,3g2,mj2",
    "mkv": "matroska,webm",
    "webm": "matroska,webm",
    "mp3": "mp3",
    "wav": "wav",
    "ogg": "ogg",
    "flac": "flac",
    "gif": "gif",
}

_DISALLOWED_DEMUXERS: frozenset[str] = frozenset(
    {"hls", "applehttp", "dash", "concat", "sdp", "rtp", "rtsp", "tty", "data", "image2pipe"}
)

_ARCHIVE_OR_EXEC_PREFIXES: tuple[bytes, ...] = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"\x1f\x8b\x08",
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!\x1a\x07",
    b"BZh",
    b"\x7fELF",
    b"MZ",
    b"#!",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
)

_TEXT_PLAYLIST_MARKERS: tuple[bytes, ...] = (
    b"#extm3u",
    b"#ext-x-",
    b"<mpd",
    b"ffconcat",
    b"file:///",
    b"http://169.254.169.254",
    b"http://127.0.0.1",
    b"v=0\r\no=",
    b"v=0\no=",
    b"<!doctype html",
    b"<html",
    b"<script",
    b"<svg",
    b"<?xml",
)

_EMBEDDED_POLYGLOT_MARKERS: tuple[bytes, ...] = (
    b"#extm3u",
    b"#ext-x-",
    b"ffconcat version",
    b"file:///etc/",
    b"http://169.254.169.254",
    b"pk\x03\x04",
    b"pk\x05\x06",
    b"\x7felf",
    b"<script",
    b"<!doctype html",
)

_MAX_STREAMS = 4
_MAX_BITRATE_BPS = 50_000_000
_MAX_FPS = 120.0


@dataclass(frozen=True)
class ProbedMedia:
    """Verified ffprobe summary for an untrusted local media file."""

    forced_format: str
    duration: float | None
    width: int | None
    height: int | None
    has_video: bool
    has_audio: bool
    subtitle_count: int


def build_minimal_media_subprocess_env(
    work_dir: Path | None = None,
    *,
    ffmpeg_bin: str | None = None,
) -> dict[str, str]:
    """Construct a sterile subprocess env for ffmpeg/ffprobe without secrets or proxy vars."""
    temp_root = (
        str(work_dir.resolve())
        if work_dir is not None
        else (
            str(Path("/tmp"))  # noqa: S108  # nosec B108
            if os.name != "nt"
            else os.environ.get("TEMP", "")
        )
    )
    if os.name == "nt":
        path_parts = [p for p in (os.environ.get("SYSTEMROOT", r"C:\Windows") + r"\System32",)]
        if ffmpeg_bin:
            path_parts.insert(0, str(Path(ffmpeg_bin).resolve().parent))
        env: dict[str, str] = {
            "PATH": ";".join(path_parts),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
            "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
            "TMP": temp_root,
            "TEMP": temp_root,
            "HOME": temp_root,
        }
        return env

    path_entries = ["/usr/bin", "/bin"]
    if ffmpeg_bin:
        parent = str(Path(ffmpeg_bin).resolve().parent)
        if parent not in path_entries:
            path_entries.insert(0, parent)
    return {
        "PATH": ":".join(path_entries),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "NO_COLOR": "1",
        "HOME": temp_root,
        "TMPDIR": temp_root,
        "TMP": temp_root,
        "TEMP": temp_root,
    }


def resolve_ffmpeg_binaries(ffmpeg_override: str | None) -> tuple[str, str]:
    """Resolve verified ffmpeg and sibling ffprobe binary paths."""
    if ffmpeg_override:
        ffmpeg_path = Path(ffmpeg_override)
        if not (
            ffmpeg_path.is_absolute() and ffmpeg_path.is_file() and not ffmpeg_path.is_symlink()
        ):
            raise SecurityError("Invalid configured ffmpeg path.")
        ffmpeg_bin = str(ffmpeg_path)
    else:
        found = shutil.which("ffmpeg")
        if not found:
            raise SecurityError("ffmpeg binary is not installed.")
        ffmpeg_bin = found

    sibling_name = "ffprobe.exe" if sys.platform == "win32" else "ffprobe"
    sibling = Path(ffmpeg_bin).parent / sibling_name
    if sibling.is_file() and not sibling.is_symlink():
        ffprobe_bin = str(sibling)
    else:
        found_probe = shutil.which("ffprobe")
        if not found_probe:
            raise SecurityError("ffprobe binary is not installed.")
        ffprobe_bin = found_probe
    return ffmpeg_bin, ffprobe_bin


def _matches_magic_signature(ext: str, header: bytes) -> bool:
    """Check binary file header against expected allowlisted container magic bytes."""
    if ext in {"mp4", "m4v", "mov", "m4a"}:
        # ISO Base Media File Format: 4-byte box size + b"ftyp" at offset 4
        return len(header) >= 12 and header[4:8] == b"ftyp"
    if ext in {"mkv", "webm"}:
        if not header.startswith(b"\x1a\x45\xdf\xa3"):
            return False
        return not (ext == "webm" and b"matroska" in header[:256] and b"webm" not in header[:256])
    if ext == "mp3":
        return header.startswith(b"ID3") or (
            len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0
        )
    if ext == "wav":
        return len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE"
    if ext == "ogg":
        return header.startswith(b"OggS")
    if ext == "flac":
        return header.startswith(b"fLaC")
    if ext == "gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    return False


def validate_magic_and_scan_polyglot(
    file_path: Path,
    *,
    expected_ext: str,
    max_bytes: int,
) -> str:
    """Validate uploaded or local file extension, magic bytes, and reject playlists/polyglots."""
    ext = expected_ext.lower().lstrip(".")
    if ext not in ALLOWED_UPLOAD_EXTENSIONS or ext not in EXT_TO_FORCED_DEMUXER:
        raise ValidationError(f"Unsupported input media extension: .{ext}")

    if not file_path.exists() or not file_path.is_file() or file_path.is_symlink():
        raise SecurityError("Media input must be an existing regular file.")

    size = file_path.stat().st_size
    if size <= 0:
        raise ValidationError("Uploaded file is empty.")
    if size > max_bytes:
        raise ValidationError(f"Uploaded file exceeds maximum allowed size ({max_bytes} bytes).")

    with file_path.open("rb") as fh:
        header = fh.read(8192)
        if size > 8192:
            fh.seek(max(0, size - 65536))
            tail = fh.read(65536)
        else:
            tail = b""

    for prefix in _ARCHIVE_OR_EXEC_PREFIXES:
        if header.startswith(prefix):
            raise ValidationError(
                "Archives, executables, and static images are not valid media inputs."
            )

    header_lower = header.lower().lstrip()
    for marker in _TEXT_PLAYLIST_MARKERS:
        if header_lower.startswith(marker) or marker in header_lower[:1024]:
            raise ValidationError("Text playlists, scripts, and markup files are not allowed.")

    combined_lower = header.lower() + b"\n" + tail.lower()
    for marker in _EMBEDDED_POLYGLOT_MARKERS:
        if marker in combined_lower:
            raise ValidationError("Suspicious polyglot payload detected in media file.")

    if not _matches_magic_signature(ext, header):
        raise ValidationError(f"File magic bytes do not match .{ext} media format.")

    return EXT_TO_FORCED_DEMUXER[ext]


def _parse_fps(raw_fps: Any) -> float:
    if not isinstance(raw_fps, str) or "/" not in raw_fps:
        return 0.0
    num_s, den_s = raw_fps.split("/", 1)
    try:
        num = float(num_s)
        den = float(den_s)
    except ValueError:
        return 0.0
    if den <= 0 or not math.isfinite(num) or not math.isfinite(den):
        return 0.0
    return num / den


def _apply_probe_rlimits(memory_mb: int) -> None:
    if sys.platform == "win32":
        return
    import resource

    mem_bytes = memory_mb * 1024 * 1024
    for attr_name, cap in (("RLIMIT_AS", mem_bytes), ("RLIMIT_CPU", 15), ("RLIMIT_NOFILE", 128)):
        attr = getattr(resource, attr_name, None)
        if attr is None:
            continue
        with contextlib.suppress(OSError, ValueError):
            soft, hard = resource.getrlimit(attr)
            new_hard = min(hard, cap) if hard != resource.RLIM_INFINITY else cap
            new_soft = min(soft, new_hard) if soft != resource.RLIM_INFINITY else new_hard
            resource.setrlimit(attr, (new_soft, new_hard))


def inspect_probe_payload(
    payload: dict[str, Any],
    *,
    forced_format: str,
    max_duration_seconds: int,
    max_width: int,
    max_height: int,
    max_filesize_bytes: int,
) -> ProbedMedia:
    """Validate parsed ffprobe JSON against playlist demuxers, stream bombs, and resource caps."""
    fmt = payload.get("format")
    streams = payload.get("streams")
    if not isinstance(fmt, dict) or not isinstance(streams, list) or not streams:
        raise ValidationError("Invalid or unrecognizable media container.")

    fmt_name = str(fmt.get("format_name") or "").lower()
    if any(bad in fmt_name for bad in _DISALLOWED_DEMUXERS):
        raise ValidationError("Playlist and network streaming containers are prohibited.")

    raw_size = fmt.get("size")
    if raw_size is not None:
        try:
            if int(raw_size) > max_filesize_bytes:
                raise ValidationError("Media container size exceeds allowed limit.")
        except (TypeError, ValueError) as exc:
            raise ValidationError("Malformed media container size field.") from exc

    raw_bitrate = fmt.get("bit_rate")
    if raw_bitrate is not None:
        try:
            if int(raw_bitrate) > _MAX_BITRATE_BPS:
                raise ValidationError("Media bitrate exceeds maximum allowed limit.")
        except (TypeError, ValueError) as exc:
            raise ValidationError("Malformed media bitrate metadata.") from exc

    raw_duration = fmt.get("duration")
    duration: float | None = None
    if raw_duration is not None:
        try:
            duration = float(raw_duration)
        except (TypeError, ValueError) as exc:
            raise ValidationError("Malformed media duration metadata.") from exc
        if not math.isfinite(duration) or duration < 0 or duration > max_duration_seconds:
            raise ValidationError("Media duration exceeds maximum allowed limit.")

    if len(streams) > _MAX_STREAMS:
        raise ValidationError("Media contains too many streams.")

    video_count = 0
    audio_count = 0
    subtitle_count = 0
    max_w: int | None = None
    max_h: int | None = None

    for stream in streams:
        if not isinstance(stream, dict):
            raise ValidationError("Malformed stream metadata.")
        ctype = str(stream.get("codec_type") or "").lower()
        if ctype not in {"video", "audio", "subtitle"}:
            raise ValidationError("Media contains unsupported data or attachment streams.")

        if ctype == "video":
            video_count += 1
            if video_count > 1:
                raise ValidationError("Media contains unexpected multiple video streams.")
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
            if width <= 0 or height <= 0:
                raise ValidationError("Video stream has invalid dimensions.")
            if (
                width > max_width
                or height > max_height
                or (width * height) > (max_width * max_height)
            ):
                raise ValidationError("Video resolution exceeds safety bounds.")
            fps = max(
                _parse_fps(stream.get("r_frame_rate")),
                _parse_fps(stream.get("avg_frame_rate")),
            )
            if fps > _MAX_FPS:
                raise ValidationError("Video frame rate exceeds safety bounds.")
            max_w = width
            max_h = height
        elif ctype == "audio":
            audio_count += 1
            if audio_count > 2:
                raise ValidationError("Media contains unexpected multiple audio streams.")
        else:
            subtitle_count += 1

    if video_count == 0 and audio_count == 0:
        raise ValidationError("Media file contains no video or audio streams.")

    return ProbedMedia(
        forced_format=forced_format,
        duration=duration,
        width=max_w,
        height=max_h,
        has_video=video_count > 0,
        has_audio=audio_count > 0,
        subtitle_count=subtitle_count,
    )


def probe_media_safely(
    file_path: Path,
    *,
    forced_format: str,
    ffprobe_bin: str,
    max_duration_seconds: int,
    max_width: int,
    max_height: int,
    max_filesize_bytes: int,
    memory_mb: int = 512,
) -> ProbedMedia:
    """Execute ffprobe with forced demuxer and file,pipe protocol whitelist before conversion."""
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-f",
        forced_format,
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(file_path),
    ]
    preexec = (lambda: _apply_probe_rlimits(memory_mb)) if sys.platform != "win32" else None
    minimal_env = build_minimal_media_subprocess_env(
        file_path.parent, ffmpeg_bin=ffprobe_bin
    )
    try:
        # Fixed binary + arg list with shell=False, file,pipe whitelist, and zero secrets/proxy env.
        proc = subprocess.run(  # noqa: S603  # nosec B603
            cmd,
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            check=False,
            env=minimal_env,
            preexec_fn=preexec,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValidationError("Failed to inspect media input.") from exc

    if proc.returncode != 0 or not proc.stdout.strip():
        raise ValidationError("Media file failed structural verification.")

    try:
        payload = json.loads(proc.stdout)
    except ValueError as exc:
        raise ValidationError("Unparseable media metadata.") from exc
    if not isinstance(payload, dict):
        raise ValidationError("Invalid ffprobe output structure.")

    return inspect_probe_payload(
        payload,
        forced_format=forced_format,
        max_duration_seconds=max_duration_seconds,
        max_width=max_width,
        max_height=max_height,
        max_filesize_bytes=max_filesize_bytes,
    )


def build_safe_ffmpeg_command(
    *,
    ffmpeg_bin: str,
    input_path: Path,
    forced_input_format: str,
    output_path: Path,
    target_format: str,
    max_filesize_bytes: int,
    max_duration_seconds: int,
    bitrate_kbps: str = "192",
    start_seconds: float | None = None,
    end_seconds: float | None = None,
    target_size_mb: int | None = None,
    probed_duration: float | None = None,
    thumbnail_time_seconds: float = 1.0,
) -> list[str]:
    """Construct an allowlisted ffmpeg argument list with zero shell interpolation."""
    fmt = target_format.lower().lstrip(".")
    if fmt not in ALLOWED_OUTPUT_EXTENSIONS or fmt == "zip":
        raise ValidationError(f"Unsupported ffmpeg target format: {target_format}")
    if bitrate_kbps not in ALLOWED_AUDIO_BITRATES:
        raise ValidationError(f"Unsupported audio bitrate: {bitrate_kbps}")

    cmd: list[str] = [
        ffmpeg_bin,
        "-nostdin",
        "-y",
        "-threads",
        "2",
        "-protocol_whitelist",
        "file,pipe",
        "-f",
        forced_input_format,
    ]

    if start_seconds is not None:
        if not math.isfinite(start_seconds) or start_seconds < 0:
            raise ValidationError("Invalid trim start time.")
        cmd.extend(["-ss", f"{start_seconds:.3f}"])

    if fmt in ALLOWED_THUMBNAIL_FORMATS:
        t_pos = max(0.0, float(thumbnail_time_seconds))
        if start_seconds is None:
            cmd.extend(["-ss", f"{t_pos:.3f}"])

    cmd.extend(["-i", str(input_path)])

    if end_seconds is not None:
        if not math.isfinite(end_seconds) or end_seconds <= (start_seconds or 0.0):
            raise ValidationError("Trim end time must exceed start time.")
        clip_duration = end_seconds - (start_seconds or 0.0)
        if clip_duration > max_duration_seconds:
            raise ValidationError("Trimmed clip duration exceeds allowed maximum.")
        cmd.extend(["-t", f"{clip_duration:.3f}"])
    else:
        cmd.extend(["-t", str(max_duration_seconds)])

    # Always strip untrusted metadata and bound muxing memory
    cmd.extend(["-map_metadata", "-1", "-max_muxing_queue_size", "1024"])

    if fmt in ALLOWED_VIDEO_FORMATS:
        if fmt == "gif":
            cmd.extend(
                [
                    "-an",
                    "-vf",
                    "fps=12,scale=min(480\\,iw):-2:flags=lanczos,"
                    "split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse",
                    "-f",
                    "gif",
                ]
            )
        elif target_size_mb is not None:
            dur = probed_duration or 60.0
            if start_seconds is not None and end_seconds is not None:
                dur = max(1.0, end_seconds - start_seconds)
            dur = max(1.0, min(dur, float(max_duration_seconds)))
            total_kbps = int((target_size_mb * 8192) / dur)
            audio_kbps = 96
            video_kbps = max(128, min(15_000, total_kbps - audio_kbps))
            vcodec = "libvpx-vp9" if fmt == "webm" else "libx264"
            acodec = "libopus" if fmt == "webm" else "aac"
            cmd.extend(
                [
                    "-c:v",
                    vcodec,
                    "-b:v",
                    f"{video_kbps}k",
                    "-maxrate",
                    f"{video_kbps}k",
                    "-bufsize",
                    f"{video_kbps * 2}k",
                    "-c:a",
                    acodec,
                    "-b:a",
                    f"{audio_kbps}k",
                    "-ac",
                    "2",
                ]
            )
        elif fmt == "webm":
            cmd.extend(["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-c:a", "libopus"])
        else:
            cmd.extend(
                [
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-c:a",
                    "aac",
                    "-b:a",
                    f"{bitrate_kbps}k",
                ]
            )
        if fmt == "mp4":
            cmd.extend(["-movflags", "+faststart", "-f", "mp4"])
        elif fmt == "mkv":
            cmd.extend(["-f", "matroska"])
        elif fmt == "webm":
            cmd.extend(["-f", "webm"])
    elif fmt in ALLOWED_AUDIO_FORMATS:
        codec_map = {
            "mp3": ("libmp3lame", "mp3"),
            "m4a": ("aac", "ipod"),
            "wav": ("pcm_s16le", "wav"),
            "ogg": ("libvorbis", "ogg"),
        }
        acodec, out_muxer = codec_map[fmt]
        cmd.extend(["-vn", "-c:a", acodec, "-ac", "2"])
        if fmt != "wav":
            cmd.extend(["-b:a", f"{bitrate_kbps}k"])
        cmd.extend(["-f", out_muxer])
    elif fmt in ALLOWED_SUBTITLE_FORMATS:
        sub_mux = "webvtt" if fmt == "vtt" else "srt"
        cmd.extend(["-vn", "-an", "-map", "0:s:0", "-c:s", sub_mux, "-f", sub_mux])
    elif fmt in ALLOWED_THUMBNAIL_FORMATS:
        vcodec = "png" if fmt == "png" else "mjpeg"
        cmd.extend(
            [
                "-an",
                "-frames:v",
                "1",
                "-vf",
                "scale=min(1280\\,iw):-2",
                "-c:v",
                vcodec,
                "-f",
                "image2",
            ]
        )

    cmd.extend(["-fs", str(max_filesize_bytes), str(output_path)])
    return cmd


def package_safe_zip(
    entries: Sequence[tuple[str, Path]],
    dest_zip: Path,
    *,
    max_items: int,
    max_total_bytes: int,
) -> Path:
    """Create a zip-slip-safe archive enforcing item count and uncompressed/compressed byte caps."""
    if not entries:
        raise ValidationError("Batch archive requires at least one item.")
    if len(entries) > max_items:
        raise ValidationError(f"Batch item count ({len(entries)}) exceeds limit ({max_items}).")

    seen_names: dict[str, int] = {}
    total_input_bytes = 0
    resolved_dest = dest_zip.resolve()
    resolved_dest.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(resolved_dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for raw_name, src_path in entries:
            resolved_src = src_path.resolve()
            if not resolved_src.exists() or not resolved_src.is_file() or resolved_src.is_symlink():
                raise SecurityError("Zip entry source must be a regular file.")
            fsize = resolved_src.stat().st_size
            total_input_bytes += fsize
            if total_input_bytes > max_total_bytes:
                raise SecurityError("Batch total uncompressed size exceeds maximum limit.")

            ext = resolved_src.suffix.lower().lstrip(".")
            if ext not in ALLOWED_OUTPUT_EXTENSIONS or ext == "zip":
                raise SecurityError("Disallowed file type in batch archive.")

            # Force a single flat basename with zero path separators or traversal sequences
            base_stem = sanitize_filename(Path(raw_name.replace("\\", "/")).stem, max_length=80)
            arcname = f"{base_stem}.{ext}"
            if arcname in seen_names:
                seen_names[arcname] += 1
                arcname = f"{base_stem}_{seen_names[arcname]}.{ext}"
            else:
                seen_names[arcname] = 0

            # Double-check invariant against zip-slip
            if "/" in arcname or "\\" in arcname or ".." in arcname:
                raise SecurityError("Sanitized zip entry name failed safety check.")

            zf.write(resolved_src, arcname=arcname)

    zip_size = resolved_dest.stat().st_size
    if zip_size <= 0 or zip_size > max_total_bytes:
        resolved_dest.unlink(missing_ok=True)
        raise SecurityError("Generated zip archive violates size limits.")
    return resolved_dest
