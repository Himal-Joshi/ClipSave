"""Unit tests for URL validation, SSRF protection, and DNS rebinding checks."""

from __future__ import annotations

import socket

import pytest

from clipsave.exceptions import ValidationError
from clipsave.security import reverify_url_dns, validate_url


def _fake_resolver(mapping: dict[str, list[str]]):
    """Build a deterministic DNS resolver replacement for unit tests."""

    def _resolve(host: str, port: int, *args: object, **kwargs: object):
        if host not in mapping:
            raise socket.gaierror(f"Name or service not known: {host}")
        results = []
        for ip in mapping[host]:
            family = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
            results.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
        return results

    return _resolve


PUBLIC_RESOLVER = _fake_resolver(
    {
        "www.youtube.com": ["142.250.190.46"],
        "youtu.be": ["142.250.190.46"],
        "vimeo.com": ["162.159.136.60"],
        "x.com": ["104.244.42.1"],
        "xn--mnchen-3ya.de": ["85.214.132.117"],
    }
)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "http://vimeo.com/123456",
        "https://youtu.be/dQw4w9WgXcQ?t=10",
        "https://x.com/user/status/12345",
        "https://münchen.de/clip",
    ],
)
def test_validate_url_accepts_public_http_urls(url: str) -> None:
    result = validate_url(url, resolver=PUBLIC_RESOLVER)
    assert result.scheme in {"http", "https"}
    assert result.resolved_ips


@pytest.mark.parametrize(
    "malicious_url",
    [
        "",
        "   ",
        "youtube.com/watch?v=123",
        "file:///etc/passwd",
        "file://C:/Windows/System32/cmd.exe",
        "javascript:alert(1)",
        "JAVASCRIPT:alert(document.cookie)",
        "data:text/html,<script>alert(1)</script>",
        "ftp://example.com/file.mp4",
        "gopher://127.0.0.1:6379/_INFO",
        "vbscript:msgbox(1)",
    ],
)
def test_validate_url_rejects_disallowed_schemes(malicious_url: str) -> None:
    with pytest.raises(ValidationError):
        validate_url(malicious_url, resolver=PUBLIC_RESOLVER)


@pytest.mark.parametrize(
    "malicious_url",
    [
        "http://localhost/video",
        "http://localhost:8080/watch",
        "https://sub.localhost/video",
        "http://printer.local/stream",
        "http://metadata.internal/token",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://metadata.goog/computeMetadata/v1/",
        "http://127.0.0.1/admin",
        "http://127.0.1.1:8000/",
        "http://10.0.0.1/internal",
        "http://172.16.0.1/internal",
        "http://172.31.255.254/internal",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://0.0.0.0:8000/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://[fc00::1]/",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://127.1/",
    ],
)
def test_validate_url_rejects_non_public_hosts_and_metadata(malicious_url: str) -> None:
    with pytest.raises(ValidationError):
        validate_url(malicious_url, resolver=PUBLIC_RESOLVER)


@pytest.mark.parametrize(
    "credential_url",
    [
        "https://user:pass@www.youtube.com/watch?v=1",
        "https://admin@www.youtube.com/watch?v=1",
        "https://evil.com\\@www.youtube.com/watch?v=1",
        "https://www.youtube.com%40127.0.0.1/",
    ],
)
def test_validate_url_rejects_credentials_and_authority_tricks(credential_url: str) -> None:
    with pytest.raises(ValidationError):
        validate_url(credential_url, resolver=PUBLIC_RESOLVER)


def test_validate_url_rejects_very_long_url() -> None:
    long_url = "https://www.youtube.com/watch?v=" + ("a" * 3000)
    with pytest.raises(ValidationError, match="maximum length"):
        validate_url(long_url, max_length=2048, resolver=PUBLIC_RESOLVER)


@pytest.mark.parametrize(
    "unicode_trick_url",
    [
        "http://\uff11\uff12\uff17.\uff10.\uff10.\uff11/",
        "https://www.youtube.com/watch?v=1\x00",
        "https://www.youtube.com/watch?v=1\nHost: evil",
        "https://www.youtube\u200b.com/watch?v=1",
        "https://www.youtube\u202e.com/watch?v=1",
        "https://www.youtube\ufeff.com/watch?v=1",
        "https://user\uff20www.youtube.com/watch?v=1",
        "https://www.youtube.com\uff0f@127.0.0.1/",
    ],
)
def test_validate_url_rejects_unicode_and_control_tricks(unicode_trick_url: str) -> None:
    with pytest.raises(ValidationError):
        validate_url(unicode_trick_url, resolver=PUBLIC_RESOLVER)


def test_validate_url_rejects_private_dns_resolution() -> None:
    rebind_resolver = _fake_resolver(
        {
            "rebind.example": ["127.0.0.1"],
            "mixed.example": ["93.184.216.34", "169.254.169.254"],
        }
    )
    with pytest.raises(ValidationError, match="non-public"):
        validate_url("https://rebind.example/video", resolver=rebind_resolver)
    with pytest.raises(ValidationError, match="non-public"):
        validate_url("https://mixed.example/video", resolver=rebind_resolver)


def test_reverify_url_dns_catches_dns_rebinding() -> None:
    calls = {"count": 0}

    def flipping_resolver(host: str, port: int, *args: object, **kwargs: object):
        calls["count"] += 1
        ip = "93.184.216.34" if calls["count"] == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    validated = validate_url("https://flip.example/clip", resolver=flipping_resolver)
    assert validated.resolved_ips == ("93.184.216.34",)

    with pytest.raises(ValidationError, match="non-public"):
        reverify_url_dns(validated, resolver=flipping_resolver)


def test_validate_url_with_skip_dns_still_blocks_ssrf_literals_and_hosts() -> None:
    for bad in (
        "http://localhost/admin",
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://[::ffff:7f00:1]/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0x7f.0.0.1/",
        "http://0177.0.0.1/",
        "http://017700000001/",
        "http://127.1/",
        "http://10.1/",
        "file:///etc/passwd",
    ):
        with pytest.raises(ValidationError):
            validate_url(bad, skip_dns=True)
        with pytest.raises(ValidationError):
            validate_url(bad, skip_dns=False, resolver=PUBLIC_RESOLVER)
    ok = validate_url("https://www.youtube.com/watch?v=jNQXAC9IVRw", skip_dns=True)
    assert ok.ascii_host == "www.youtube.com"
