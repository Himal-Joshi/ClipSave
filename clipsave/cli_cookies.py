"""CLI-ONLY local browser cookie support.

SECURITY BOUNDARY: This module MUST ONLY be imported by `clipsave.cli`.
`clipsave.api` and `clipsave.worker` must never import this module or read
browser cookies.
"""

from __future__ import annotations

from typing import Any

import yt_dlp

from clipsave.exceptions import ValidationError

ALLOWED_BROWSERS: frozenset[str] = frozenset(
    {
        "brave",
        "chrome",
        "chromium",
        "edge",
        "firefox",
        "opera",
        "safari",
        "vivaldi",
        "whale",
    }
)

COOKIES_WARNING = (
    "Warning: --cookies-from-browser uses your own local browser session for local use only. "
    "ClipSave does not store or transmit cookies, and does not bypass DRM, paywalls, "
    "or private content."
)


def validate_browser_name(browser: str | None) -> str | None:
    """Validate optional --cookies-from-browser argument against an explicit allowlist."""
    if browser is None:
        return None
    normalized = browser.strip().lower()
    if normalized not in ALLOWED_BROWSERS:
        allowed_list = ", ".join(sorted(ALLOWED_BROWSERS))
        raise ValidationError(
            f"Unsupported browser '{browser}'. Allowed browsers: {allowed_list}."
        )
    return normalized


def build_cli_ydl_factory(browser: str | None) -> Any:
    """Return a yt-dlp factory that injects local browser cookies only when requested."""
    safe_browser = validate_browser_name(browser)
    if safe_browser is None:
        return None

    def _factory(opts: dict[str, Any]) -> Any:
        merged = dict(opts)
        merged["cookiesfrombrowser"] = (safe_browser,)
        return yt_dlp.YoutubeDL(merged)

    return _factory
