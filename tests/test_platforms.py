"""Unit tests for URL platform auto-detection."""

from __future__ import annotations

import pytest

from clipsave.platforms import detect_platform


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "YouTube"),
        ("https://youtu.be/dQw4w9WgXcQ", "YouTube"),
        ("https://music.youtube.com/watch?v=abc", "YouTube"),
        ("https://www.tiktok.com/@user/video/123456", "TikTok"),
        ("https://vm.tiktok.com/ZM12345/", "TikTok"),
        ("https://www.instagram.com/reel/CxYz123/", "Instagram"),
        ("https://www.facebook.com/watch/?v=123456", "Facebook"),
        ("https://fb.watch/abc123/", "Facebook"),
        ("https://x.com/NASA/status/123456789", "X"),
        ("https://twitter.com/NASA/status/123456789", "X"),
        ("https://www.reddit.com/r/python/comments/abc/title/", "Reddit"),
        ("https://v.redd.it/xyz123", "Reddit"),
        ("https://www.linkedin.com/posts/user_activity-12345", "LinkedIn"),
        ("https://www.pinterest.com/pin/123456789/", "Pinterest"),
        ("https://pin.it/abc123", "Pinterest"),
        ("https://vimeo.com/123456789", "Other"),
    ],
)
def test_detect_platform(url: str, expected: str) -> None:
    assert detect_platform(url) == expected
