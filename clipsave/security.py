"""Input validation, SSRF/redirect/DNS-rebinding protection, signing, and file checks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import re
import socket
import ssl
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx

from clipsave.exceptions import (
    RedirectBlockedError,
    SecurityError,
    TokenExpiredError,
    ValidationError,
)

ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
ALLOWED_VIDEO_QUALITIES: frozenset[str] = frozenset({"1080", "720", "480", "best"})
ALLOWED_VIDEO_FORMATS: frozenset[str] = frozenset({"mp4", "webm", "mkv", "gif"})
ALLOWED_AUDIO_FORMATS: frozenset[str] = frozenset({"mp3", "m4a", "wav", "ogg"})
ALLOWED_AUDIO_BITRATES: frozenset[str] = frozenset({"128", "192", "320"})
ALLOWED_SUBTITLE_FORMATS: frozenset[str] = frozenset({"srt", "vtt"})
ALLOWED_THUMBNAIL_FORMATS: frozenset[str] = frozenset({"jpg", "png"})
ALLOWED_UPLOAD_EXTENSIONS: frozenset[str] = frozenset(
    {"mp4", "mov", "m4v", "mkv", "webm", "mp3", "m4a", "wav", "ogg", "flac", "gif"}
)
ALLOWED_OUTPUT_EXTENSIONS: frozenset[str] = frozenset(
    {"mp4", "webm", "mkv", "gif", "mp3", "m4a", "wav", "ogg", "srt", "vtt", "jpg", "png", "zip"}
)

THUMBNAIL_ALLOWED_DOMAINS: tuple[str, ...] = (
    "i.ytimg.com",
    "i9.ytimg.com",
    "yt3.ggpht.com",
    "yt3.googleusercontent.com",
    "vimeocdn.com",
    "fbcdn.net",
    "cdninstagram.com",
    "twimg.com",
    "redd.it",
    "redditmedia.com",
    "pinimg.com",
    "licdn.com",
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "muscdn.com",
)

ALLOWED_IMAGE_CONTENT_TYPES: frozenset[str] = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/gif"}
)

_BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
    }
)
_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal")

_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_RESERVED_V4_NETS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.0.0.0/24"),
    ipaddress.IPv4Network("192.0.2.0/24"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("198.18.0.0/15"),
    ipaddress.IPv4Network("198.51.100.0/24"),
    ipaddress.IPv4Network("203.0.113.0/24"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
)

_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE_RE = re.compile(r"\s+")
_NUMERIC_LABEL_RE = re.compile(r"^(?:0x[0-9a-f]+|0[0-7]+|\d+)$", re.IGNORECASE)
_REDIRECT_STATUSES: frozenset[int] = frozenset({301, 302, 303, 307, 308})

ResolverFn = Callable[[str, int], Sequence[tuple[Any, ...]]]


@dataclass(frozen=True)
class ValidatedURL:
    """Validated public HTTP(S) URL along with its DNS-verified IP addresses."""

    url: str
    scheme: str
    ascii_host: str
    port: int
    resolved_ips: tuple[str, ...]


def _is_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True only when an IP address is strictly globally routable."""
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            return _is_public_ip(ip_obj.ipv4_mapped)
        if ip_obj.sixtofour is not None and not _is_public_ip(ip_obj.sixtofour):
            return False
        if ip_obj.teredo is not None:
            client, server = ip_obj.teredo
            if not (_is_public_ip(client) and _is_public_ip(server)):
                return False
        return bool(
            ip_obj.is_global
            and not (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            )
        )

    if any(ip_obj in net for net in _RESERVED_V4_NETS):
        return False
    return bool(
        ip_obj.is_global
        and ip_obj not in _CGNAT_NET
        and not (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )
    )


def _check_unicode_safety(raw_url: str) -> None:
    """Reject control characters, hidden format characters, whitespace, and backslashes."""
    for ch in raw_url:
        cat = unicodedata.category(ch)
        if cat in {"Cc", "Cf", "Cs"}:
            raise ValidationError(
                "URL contains disallowed control or invisible Unicode characters."
            )
        if ch.isspace():
            raise ValidationError("URL must not contain whitespace.")
    if "\\" in raw_url:
        raise ValidationError("URL must not contain backslashes.")


def _validate_netloc_and_extract_host(netloc: str) -> tuple[str, str]:
    """Validate authority/netloc and return (ascii_host, raw_host)."""
    if not netloc:
        raise ValidationError("URL must include a hostname.")
    if "@" in netloc or "%40" in netloc.lower():
        raise ValidationError("Credentials and '@' in URL authority are not allowed.")

    for ch in netloc:
        if ord(ch) > 127 and unicodedata.normalize("NFKC", ch) != ch:
            raise ValidationError(
                "URL authority contains disallowed Unicode normalization characters."
            )

    parsed_host = urlsplit(f"http://{netloc}").hostname
    if not parsed_host:
        raise ValidationError("URL must include a valid hostname.")

    host = parsed_host.rstrip(".").lower()
    if not host:
        raise ValidationError("URL hostname cannot be empty.")

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if not _is_public_ip(ip_literal):
            raise ValidationError("URL points to a non-public IP address.")
        return host, host

    labels = host.split(".")
    if labels and all(_NUMERIC_LABEL_RE.match(lbl) for lbl in labels):
        raise ValidationError("Obfuscated or non-canonical numeric IP hosts are not allowed.")

    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise ValidationError("URL points to a local or internal hostname.")

    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValidationError("URL hostname failed IDNA validation.") from exc

    if ascii_host in _BLOCKED_HOSTNAMES or ascii_host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise ValidationError("URL points to a local or internal hostname.")

    return ascii_host, host


def _resolve_and_verify_ips(
    ascii_host: str, port: int, resolver: ResolverFn | None
) -> tuple[str, ...]:
    """Resolve hostname via DNS and verify every returned IP is publicly routable."""
    try:
        ip_literal = ipaddress.ip_address(ascii_host)
        if not _is_public_ip(ip_literal):
            raise ValidationError("URL points to a non-public IP address.")
        return (str(ip_literal),)
    except ValueError:
        pass

    resolve_fn: ResolverFn = resolver or (
        lambda h, p: socket.getaddrinfo(h, p, type=socket.SOCK_STREAM)
    )
    try:
        addr_info = resolve_fn(ascii_host, port)
    except OSError as exc:
        raise ValidationError(f"Could not resolve hostname: {ascii_host}") from exc

    if not addr_info:
        raise ValidationError(f"Hostname resolved to no addresses: {ascii_host}")

    verified_ips: list[str] = []
    for entry in addr_info:
        sockaddr = entry[4]
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ValidationError("Hostname resolved to an invalid IP address.") from exc
        if not _is_public_ip(ip_obj):
            raise ValidationError("Hostname resolved to a non-public IP address.")
        if str(ip_obj) not in verified_ips:
            verified_ips.append(str(ip_obj))

    return tuple(verified_ips)


def validate_url(
    raw_url: str,
    *,
    max_length: int = 2048,
    resolver: ResolverFn | None = None,
    skip_dns: bool = False,
) -> ValidatedURL:
    """Validate an untrusted URL against scheme, length, credential, Unicode, and SSRF rules."""
    if not isinstance(raw_url, str):
        raise ValidationError("URL must be a string.")
    url = raw_url.strip()
    if not url:
        raise ValidationError("URL cannot be empty.")
    if len(url) > max_length:
        raise ValidationError(f"URL exceeds maximum length of {max_length} characters.")

    _check_unicode_safety(url)

    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ValidationError("Malformed URL.") from exc

    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise ValidationError("Only http and https URLs are allowed.")
    if parts.username is not None or parts.password is not None:
        raise ValidationError("URLs containing embedded credentials are not allowed.")

    ascii_host, _ = _validate_netloc_and_extract_host(parts.netloc)

    try:
        port = parts.port
    except ValueError as exc:
        raise ValidationError("URL contains an invalid port.") from exc
    effective_port = port if port is not None else (443 if scheme == "https" else 80)

    resolved_ips = (
        () if skip_dns else _resolve_and_verify_ips(ascii_host, effective_port, resolver)
    )
    return ValidatedURL(
        url=url,
        scheme=scheme,
        ascii_host=ascii_host,
        port=effective_port,
        resolved_ips=resolved_ips,
    )


def reverify_url_dns(
    validated: ValidatedURL,
    *,
    resolver: ResolverFn | None = None,
) -> ValidatedURL:
    """Re-resolve DNS immediately before network access to mitigate DNS rebinding."""
    fresh_ips = _resolve_and_verify_ips(validated.ascii_host, validated.port, resolver)
    return ValidatedURL(
        url=validated.url,
        scheme=validated.scheme,
        ascii_host=validated.ascii_host,
        port=validated.port,
        resolved_ips=fresh_ips,
    )


def is_allowed_thumbnail_host(
    host: str,
    *,
    allowed_domains: Sequence[str] = THUMBNAIL_ALLOWED_DOMAINS,
) -> bool:
    """Return True if a thumbnail host matches an explicit CDN domain allowlist."""
    normalized = host.lower().rstrip(".")
    for domain in allowed_domains:
        d = domain.lower().rstrip(".")
        if normalized == d or normalized.endswith(f".{d}"):
            return True
    return False


def safe_http_get(
    url: str,
    *,
    max_redirects: int = 5,
    max_bytes: int = 5_242_880,
    timeout_seconds: float = 10.0,
    max_url_length: int = 2048,
    allowed_domains: Sequence[str] | None = None,
    allowed_content_types: frozenset[str] | None = None,
    proxy_url: str | None = None,
    resolver: ResolverFn | None = None,
    transport: httpx.BaseTransport | None = None,
) -> tuple[bytes, str]:
    """Perform an HTTP GET that validates initial and redirect targets against SSRF.

    Every hop is resolved and checked against non-public IP ranges and optional
    host allowlists before following redirects.
    """
    current_url = url
    client_kwargs: dict[str, Any] = {
        "follow_redirects": False,
        "timeout": timeout_seconds,
        "verify": ssl.create_default_context(),
    }
    if proxy_url:
        client_kwargs["proxy"] = proxy_url
    if transport is not None:
        client_kwargs["transport"] = transport

    with httpx.Client(**client_kwargs) as client:
        for hop in range(max_redirects + 1):
            try:
                validated = validate_url(
                    current_url, max_length=max_url_length, resolver=resolver
                )
                reverify_url_dns(validated, resolver=resolver)
            except ValidationError as exc:
                if hop > 0:
                    raise RedirectBlockedError(
                        f"Redirect target blocked by SSRF policy: {exc}"
                    ) from exc
                raise

            if allowed_domains is not None and not is_allowed_thumbnail_host(
                validated.ascii_host, allowed_domains=allowed_domains
            ):
                if hop > 0:
                    raise RedirectBlockedError("Redirect target host is not in domain allowlist.")
                raise ValidationError("Target host is not in allowed thumbnail domains.")

            with client.stream("GET", current_url) as resp:
                if resp.status_code in _REDIRECT_STATUSES:
                    location = resp.headers.get("location")
                    if not location:
                        raise RedirectBlockedError("Redirect response missing Location header.")
                    if hop >= max_redirects:
                        raise RedirectBlockedError("Maximum redirect count exceeded.")
                    current_url = urljoin(current_url, location)
                    continue

                if resp.status_code != 200:
                    raise SecurityError(f"Upstream returned HTTP {resp.status_code}.")

                raw_ct = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if allowed_content_types is not None and raw_ct not in allowed_content_types:
                    raise SecurityError(f"Disallowed Content-Type: {raw_ct or 'missing'}")

                raw_len = resp.headers.get("content-length")
                if raw_len:
                    try:
                        if int(raw_len) > max_bytes:
                            raise SecurityError("Upstream content exceeds size limit.")
                    except ValueError:
                        pass

                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise SecurityError("Response body exceeds maximum allowed size.")
                    chunks.append(chunk)

                return b"".join(chunks), raw_ct

    raise RedirectBlockedError("Maximum redirect count exceeded.")


def sign_token(payload: str, secret: str) -> str:
    """Create an HMAC-SHA256 signed opaque token."""
    if not secret:
        raise SecurityError("Signing secret must not be empty.")
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{payload}.{sig_b64}"


def verify_signed_token(signed_token: str, secret: str) -> str:
    """Verify an HMAC-SHA256 signed token using constant-time comparison."""
    if not secret or "." not in signed_token:
        raise TokenExpiredError("Invalid or malformed token.")
    payload, sig_b64 = signed_token.rsplit(".", 1)
    if not payload or not sig_b64:
        raise TokenExpiredError("Invalid or malformed token.")
    expected = sign_token(payload, secret).rsplit(".", 1)[1]
    if not hmac.compare_digest(sig_b64, expected):
        raise TokenExpiredError("Invalid token signature.")
    return payload


def sanitize_filename(name: str, *, max_length: int = 120) -> str:
    """Sanitize an untrusted media title into a safe single-segment filename stem."""
    normalized = unicodedata.normalize("NFKC", name or "")
    filtered_chars = [
        ch for ch in normalized if unicodedata.category(ch) not in {"Cc", "Cf", "Cs"}
    ]
    cleaned = "".join(filtered_chars)
    cleaned = _UNSAFE_FILENAME_RE.sub("_", cleaned)
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" ._")

    if not cleaned:
        cleaned = "clipsave_media"

    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" ._") or "clipsave_media"

    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    return cleaned


def safe_content_disposition(filename: str) -> str:
    """Format a safe attachment Content-Disposition header value."""
    path_obj = Path(filename)
    stem = sanitize_filename(path_obj.stem)
    ext = path_obj.suffix.lower().lstrip(".")
    safe_ext = ext if ext in ALLOWED_OUTPUT_EXTENSIONS else "bin"
    clean_name = f"{stem}.{safe_ext}"
    ascii_name = (
        clean_name.encode("ascii", "ignore").decode("ascii") or f"clipsave_media.{safe_ext}"
    )
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(clean_name)}'


def resolve_safe_output_path(download_dir: Path, title: str, ext: str) -> Path:
    """Resolve an output file path strictly inside the dedicated directory."""
    clean_ext = ext.lower().lstrip(".")
    if clean_ext not in ALLOWED_OUTPUT_EXTENSIONS:
        raise ValidationError(f"Unsupported output file extension: {ext}")

    safe_dir = download_dir.resolve()
    safe_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = sanitize_filename(title)
    candidate = (safe_dir / f"{safe_stem}.{clean_ext}").resolve()

    if not candidate.is_relative_to(safe_dir):
        raise SecurityError("Resolved output path escapes the output directory.")
    return candidate


def verify_output_file(
    path: Path,
    *,
    expected_extensions: set[str] | frozenset[str],
    max_bytes: int,
) -> Path:
    """Verify output exists, is a regular file, has an allowed ext, and is within size caps."""
    if not path.exists() or not path.is_file():
        raise SecurityError("Expected output file was not created.")
    if path.is_symlink():
        raise SecurityError("Output file must not be a symbolic link.")

    ext = path.suffix.lower().lstrip(".")
    allowed = {e.lower().lstrip(".") for e in expected_extensions}
    if ext not in allowed:
        raise SecurityError(f"Unexpected output file extension: .{ext}")

    size = path.stat().st_size
    if size <= 0:
        raise SecurityError("Output file is empty.")
    if size > max_bytes:
        raise SecurityError(f"Output file size ({size} bytes) exceeds limit ({max_bytes} bytes).")

    return path
