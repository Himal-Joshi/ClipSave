"""Startup environment checks for ffmpeg and yt-dlp."""

from __future__ import annotations

import http.client
import json
import shutil
import subprocess  # nosec B404
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yt_dlp.version


@dataclass(frozen=True)
class FfmpegStatus:
    """Result of checking whether ffmpeg is installed and runnable."""

    installed: bool
    version: str | None
    message: str


@dataclass(frozen=True)
class YtdlpStatus:
    """Result of checking installed yt-dlp version currency."""

    installed_version: str
    is_current: bool
    message: str
    latest_version: str | None = None


@dataclass(frozen=True)
class StartupReport:
    """Combined startup check status."""

    ffmpeg: FfmpegStatus
    ytdlp: YtdlpStatus


def check_ffmpeg(ffmpeg_path: str | None = None) -> FfmpegStatus:
    """Verify ffmpeg is available without using a shell."""
    resolved: str | None = None
    if ffmpeg_path:
        candidate = Path(ffmpeg_path)
        if candidate.is_absolute() and candidate.is_file() and not candidate.is_symlink():
            resolved = str(candidate)
    else:
        resolved = shutil.which("ffmpeg")

    if not resolved:
        return FfmpegStatus(
            installed=False,
            version=None,
            message=(
                "ffmpeg is not installed or not on PATH. "
                "Video merging and audio extraction require ffmpeg."
            ),
        )

    try:
        # Fixed binary path & argument list with shell=False.
        proc = subprocess.run(  # noqa: S603  # nosec B603
            [resolved, "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return FfmpegStatus(
            installed=False,
            version=None,
            message=f"Failed to execute ffmpeg: {exc}",
        )

    if proc.returncode != 0:
        return FfmpegStatus(
            installed=False,
            version=None,
            message=f"ffmpeg exited with status {proc.returncode}.",
        )

    first_line = (proc.stdout or "").splitlines()[0] if proc.stdout else "ffmpeg detected"
    return FfmpegStatus(
        installed=True,
        version=first_line.strip(),
        message=first_line.strip(),
    )


def _parse_calver_date(version_str: str) -> date | None:
    """Parse yt-dlp CalVer versions such as '2026.12.06' or '2026.6.9'."""
    parts = version_str.strip().split(".")
    if len(parts) < 3:
        return None
    try:
        year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
        return date(year, month, day)
    except ValueError:
        return None


def _fetch_latest_pypi_ytdlp_version() -> str | None:
    """Fetch latest yt-dlp version string from PyPI over HTTPS with a short timeout."""
    conn: http.client.HTTPSConnection | None = None
    try:
        conn = http.client.HTTPSConnection("pypi.org", timeout=3)
        conn.request("GET", "/pypi/yt-dlp/json", headers={"Accept": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            return None
        payload = json.loads(resp.read().decode("utf-8"))
        info = payload.get("info", {})
        version = info.get("version")
        return str(version) if isinstance(version, str) else None
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        if conn is not None:
            conn.close()


def check_ytdlp_version(
    installed_version: str | None = None,
    *,
    today: date | None = None,
    max_age_days: int = 30,
    skip_online_check: bool = False,
) -> YtdlpStatus:
    """Check whether the installed yt-dlp version is reasonably up to date."""
    current_ver = installed_version or str(yt_dlp.version.__version__)
    latest_ver: str | None = None

    if not skip_online_check:
        latest_ver = _fetch_latest_pypi_ytdlp_version()
        if latest_ver is not None:
            installed_date = _parse_calver_date(current_ver)
            latest_date = _parse_calver_date(latest_ver)
            if installed_date and latest_date:
                if installed_date >= latest_date:
                    return YtdlpStatus(
                        installed_version=current_ver,
                        latest_version=latest_ver,
                        is_current=True,
                        message=f"yt-dlp {current_ver} is current (latest: {latest_ver}).",
                    )
                age_gap = (latest_date - installed_date).days
                if age_gap > max_age_days:
                    return YtdlpStatus(
                        installed_version=current_ver,
                        latest_version=latest_ver,
                        is_current=False,
                        message=(
                            f"yt-dlp {current_ver} is outdated (latest: {latest_ver}). "
                            "Consider upgrading."
                        ),
                    )
                return YtdlpStatus(
                    installed_version=current_ver,
                    latest_version=latest_ver,
                    is_current=True,
                    message=f"yt-dlp {current_ver} is recent (latest: {latest_ver}).",
                )

    ref_today = today or date.today()
    installed_date = _parse_calver_date(current_ver)
    if installed_date is not None:
        age_days = (ref_today - installed_date).days
        if age_days > max_age_days:
            return YtdlpStatus(
                installed_version=current_ver,
                latest_version=latest_ver,
                is_current=False,
                message=(
                    f"yt-dlp {current_ver} is outdated ({age_days} days old). "
                    "Consider upgrading."
                ),
            )
    return YtdlpStatus(
        installed_version=current_ver,
        latest_version=latest_ver,
        is_current=True,
        message=f"yt-dlp {current_ver} is current.",
    )


def run_startup_checks(
    *,
    ffmpeg_path: str | None = None,
    skip_online_check: bool = False,
    max_age_days: int = 30,
) -> StartupReport:
    """Run all startup dependency checks."""
    return StartupReport(
        ffmpeg=check_ffmpeg(ffmpeg_path=ffmpeg_path),
        ytdlp=check_ytdlp_version(
            skip_online_check=skip_online_check,
            max_age_days=max_age_days,
        ),
    )
