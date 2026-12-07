"""Typed exception hierarchy for ClipSave."""

from __future__ import annotations


class ClipSaveError(Exception):
    """Base exception for all ClipSave errors."""


class ValidationError(ClipSaveError):
    """Raised when user input or parameters fail validation."""


class SecurityError(ClipSaveError):
    """Raised when a security check (path safety, output verification, etc.) fails."""


class RedirectBlockedError(SecurityError):
    """Raised when an HTTP redirect targets a disallowed or non-public destination."""


class TokenExpiredError(SecurityError):
    """Raised when a signed download or thumbnail token is invalid or expired."""


class StartupCheckError(ClipSaveError):
    """Raised when a required runtime dependency (e.g., ffmpeg) is missing."""


class UnsupportedSiteError(ClipSaveError):
    """Raised when yt-dlp does not support the target URL."""


class NetworkError(ClipSaveError):
    """Raised when a network, DNS, or timeout error occurs."""


class LoginRequiredError(ClipSaveError):
    """Raised when content requires authentication or is private."""


class GeoBlockedError(ClipSaveError):
    """Raised when content is restricted in the user's region."""


class MediaRemovedError(ClipSaveError):
    """Raised when the requested media is deleted or unavailable."""


class ExtractionError(ClipSaveError):
    """Raised when media extraction or conversion fails."""


class JobTimeoutError(ClipSaveError):
    """Raised when a media job exceeds the hard wall-clock timeout."""


class RateLimitError(ClipSaveError):
    """Raised when a client exceeds the request rate limit."""


class QueueFullError(ClipSaveError):
    """Raised when the job queue reaches maximum backpressure capacity."""


class JobNotFoundError(ClipSaveError):
    """Raised when a requested job or artifact does not exist or has expired."""


class TakedownError(ClipSaveError):
    """Raised when a URL has been blocked under abuse or DMCA takedown policy."""
