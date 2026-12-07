"""Logging helpers with strict URL credential, token, and query-string redaction."""

from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit

_URL_IN_TEXT_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)


def redact_url(url: str) -> str:
    """Strip credentials, query strings, and fragments from a URL before logging or returning.

    Returns ``scheme://host/path`` (plus ``?[redacted]`` if a query was present) so
    signed tokens, session parameters, or credentials never enter logs.
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return "<invalid-url>"

    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    path = parts.path or ""
    base = f"{scheme}://{host}{path}" if scheme and host else "<redacted-url>"
    if parts.query:
        return f"{base}?[redacted]"
    return base


def strip_url_query(url: str) -> str:
    """Return a URL with credentials, query string, and fragment completely removed."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    if not scheme or not host:
        return ""
    return f"{scheme}://{host}{parts.path or ''}"


def scrub_sensitive_text(text: str) -> str:
    """Redact any embedded HTTP(S) URL query strings or credentials inside log messages."""
    return _URL_IN_TEXT_RE.sub(lambda m: redact_url(m.group(0)), text)


def get_logger(name: str, level: str = "INFO") -> logging.Logger:
    """Create or retrieve a logger configured for safe terminal/server output."""
    logger = logging.getLogger(name)
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)
    return logger
