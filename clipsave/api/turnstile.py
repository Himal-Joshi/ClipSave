"""Server-side Cloudflare Turnstile verification for job creation."""

from __future__ import annotations

import ssl
from typing import Any

import httpx

from clipsave.exceptions import NetworkError, SecurityError, ValidationError

TURNSTILE_SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def verify_turnstile_token(
    token: str | None,
    *,
    secret: str,
    remote_ip: str,
    proxy_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Verify a Cloudflare Turnstile token against Cloudflare's siteverify endpoint."""
    cleaned = (token or "").strip()
    if not cleaned:
        raise ValidationError("CAPTCHA verification token is required.")

    client_kwargs: dict[str, Any] = {
        "follow_redirects": False,
        "timeout": 5.0,
        "verify": ssl.create_default_context(),
    }
    if proxy_url:
        client_kwargs["proxy"] = proxy_url
    if transport is not None:
        client_kwargs["transport"] = transport

    try:
        with httpx.Client(**client_kwargs) as client:
            resp = client.post(
                TURNSTILE_SITEVERIFY_URL,
                data={
                    "secret": secret,
                    "response": cleaned,
                    "remoteip": remote_ip,
                },
            )
    except httpx.HTTPError as exc:
        raise NetworkError("Unable to verify CAPTCHA challenge.") from exc

    if resp.status_code != 200:
        raise SecurityError("CAPTCHA verification failed.")

    data = resp.json()
    if not isinstance(data, dict) or data.get("success") is not True:
        raise SecurityError("CAPTCHA verification failed.")
