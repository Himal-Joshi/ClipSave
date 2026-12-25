"""ClipSave: open-source media downloader and converter CLI and Python library."""

from __future__ import annotations

from clipsave.config import Settings
from clipsave.engine import DownloadResult, FormatInfo, MediaEngine, MediaInfo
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
from clipsave.platforms import detect_platform

__version__ = "0.1.0"

__all__ = [
    "ClipSaveError",
    "DownloadResult",
    "ExtractionError",
    "FormatInfo",
    "GeoBlockedError",
    "JobTimeoutError",
    "LoginRequiredError",
    "MediaEngine",
    "MediaInfo",
    "MediaRemovedError",
    "NetworkError",
    "RedirectBlockedError",
    "SecurityError",
    "Settings",
    "UnsupportedSiteError",
    "ValidationError",
    "__version__",
    "detect_platform",
]
