"""Uvicorn entrypoint enforcing --proxy-headers and trusted --forwarded-allow-ips."""

from __future__ import annotations

import uvicorn

from clipsave.config import Settings


def main() -> None:
    """Launch the FastAPI ASGI server with hardened proxy header settings."""
    settings = Settings.from_env()
    uvicorn.run(
        "clipsave.api.app:create_app",
        factory=True,
        host="0.0.0.0",  # noqa: S104  # nosec B104
        port=8000,
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
