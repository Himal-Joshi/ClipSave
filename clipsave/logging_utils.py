"""Logging helpers with strict URL credential, token, and query-string redaction."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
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


class _JsonLogFormatter(logging.Formatter):
    """Structured JSON formatter that scrubs sensitive URL tokens/queries from messages."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_sensitive_text(record.getMessage()),
        }
        return json.dumps(payload, ensure_ascii=True)


class _SafeTextFormatter(logging.Formatter):
    """Text formatter that scrubs sensitive URL tokens/queries from messages."""

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, self.datefmt)
        return f"{ts} {record.levelname} {record.name}: {scrub_sensitive_text(record.getMessage())}"


def get_logger(name: str, level: str = "INFO", log_format: str = "text") -> logging.Logger:
    """Create or retrieve a logger configured for safe structured JSON or terminal output."""
    logger = logging.getLogger(name)
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    logger.propagate = False
    desired_cls = _JsonLogFormatter if log_format == "json" else _SafeTextFormatter
    if not logger.handlers or not isinstance(logger.handlers[0].formatter, desired_cls):
        logger.handlers.clear()
        handler = logging.StreamHandler()
        handler.setFormatter(desired_cls())
        logger.addHandler(handler)
    return logger
