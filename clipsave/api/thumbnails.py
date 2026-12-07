"""Domain-allowlisted, SSRF-safe, size-capped thumbnail proxy."""

from __future__ import annotations

import json
import secrets
from typing import Any

import httpx
from redis import Redis

from clipsave.config import Settings
from clipsave.exceptions import TokenExpiredError, ValidationError
from clipsave.security import (
    ALLOWED_IMAGE_CONTENT_TYPES,
    THUMBNAIL_ALLOWED_DOMAINS,
    ResolverFn,
    is_allowed_thumbnail_host,
    safe_http_get,
    sign_token,
    validate_url,
    verify_signed_token,
)


def _thumb_key(thumb_id: str) -> str:
    return f"clipsave:thumb:{thumb_id}"


def register_thumbnail_token(
    thumbnail_url: str | None,
    *,
    redis_client: Redis,
    settings: Settings,
    resolver: ResolverFn | None = None,
) -> str | None:
    """Validate an upstream thumbnail URL and return an opaque signed proxy path.

    Returns None when the thumbnail URL is missing, fails SSRF validation, or is
    not hosted on an allowlisted CDN domain. Query strings are never returned to
    clients.
    """
    if not thumbnail_url:
        return None
    try:
        validated = validate_url(
            thumbnail_url, max_length=settings.max_url_length, resolver=resolver
        )
    except ValidationError:
        return None

    if not is_allowed_thumbnail_host(
        validated.ascii_host, allowed_domains=THUMBNAIL_ALLOWED_DOMAINS
    ):
        return None

    thumb_id = secrets.token_urlsafe(32)
    signed = sign_token(thumb_id, settings.signing_secret)
    payload: dict[str, Any] = {"url": validated.url}
    redis_client.set(
        _thumb_key(thumb_id),
        json.dumps(payload),
        ex=settings.thumbnail_ttl_seconds,
    )
    return f"/api/thumbnail/{signed}"


def fetch_proxied_thumbnail(
    signed_token: str,
    *,
    redis_client: Redis,
    settings: Settings,
    resolver: ResolverFn | None = None,
    transport: httpx.BaseTransport | None = None,
) -> tuple[bytes, str]:
    """Verify a signed thumbnail token and fetch the image safely through SSRF guards."""
    thumb_id = verify_signed_token(signed_token, settings.signing_secret)
    raw = redis_client.get(_thumb_key(thumb_id))
    if not raw:
        raise TokenExpiredError("Thumbnail link has expired or does not exist.")
    data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
    upstream_url = str(data.get("url", ""))
    if not upstream_url:
        raise TokenExpiredError("Thumbnail link is invalid.")

    return safe_http_get(
        upstream_url,
        max_redirects=3,
        max_bytes=settings.thumbnail_max_bytes,
        timeout_seconds=10.0,
        max_url_length=settings.max_url_length,
        allowed_domains=THUMBNAIL_ALLOWED_DOMAINS,
        allowed_content_types=ALLOWED_IMAGE_CONTENT_TYPES,
        proxy_url=settings.egress_proxy_url,
        resolver=resolver,
        transport=transport,
    )
