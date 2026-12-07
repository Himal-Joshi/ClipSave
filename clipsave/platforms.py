"""Platform auto-detection from media URLs."""

from __future__ import annotations

from urllib.parse import urlsplit

_PLATFORM_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("youtube.com", "YouTube"),
    ("youtu.be", "YouTube"),
    ("tiktok.com", "TikTok"),
    ("instagram.com", "Instagram"),
    ("facebook.com", "Facebook"),
    ("fb.watch", "Facebook"),
    ("x.com", "X"),
    ("twitter.com", "X"),
    ("reddit.com", "Reddit"),
    ("redd.it", "Reddit"),
    ("linkedin.com", "LinkedIn"),
    ("pinterest.com", "Pinterest"),
    ("pin.it", "Pinterest"),
)


def detect_platform(url: str) -> str:
    """Infer the media platform name from a URL's hostname."""
    try:
        host = (urlsplit(url.strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return "Other"

    if not host:
        return "Other"

    for suffix, label in _PLATFORM_SUFFIXES:
        if host == suffix or host.endswith(f".{suffix}"):
            return label
    return "Other"
