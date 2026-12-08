"""FastAPI application factory with strict CORS, security headers, and error handling."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis import Redis
from rq import Queue
from starlette.middleware.base import BaseHTTPMiddleware

from clipsave.api.routes import create_router
from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.logging_utils import get_logger
from clipsave.security import ResolverFn


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach strict security headers to every HTTP response."""

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response


def create_app(
    *,
    settings: Settings | None = None,
    redis_client: Redis | None = None,
    queue: Any = None,
    offline_queue: Any = None,
    engine: MediaEngine | None = None,
    resolver: ResolverFn | None = None,
    thumbnail_transport: httpx.BaseTransport | None = None,
    turnstile_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    """Create and configure the ClipSave FastAPI application."""
    cfg = settings or Settings.from_env()
    logger = get_logger("clipsave.api.app", cfg.log_level, cfg.log_format)

    docs_url = None if cfg.is_hardened else "/docs"
    redoc_url = None if cfg.is_hardened else "/redoc"
    openapi_url = None if cfg.is_hardened else "/openapi.json"

    app = FastAPI(
        title="ClipSave API",
        version="0.4.0",
        debug=False if cfg.is_hardened else cfg.debug_mode,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
    )

    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[cfg.frontend_origin],
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-ClipSave-Session"],
        expose_headers=["X-ClipSave-Session"],
    )

    conn = redis_client or Redis.from_url(cfg.redis_url)
    rq_queue = queue if queue is not None else Queue(cfg.rq_queue_name, connection=conn)
    convert_queue = (
        offline_queue
        if offline_queue is not None
        else (
            Queue(cfg.rq_convert_queue_name, connection=conn)
            if isinstance(rq_queue, Queue)
            else rq_queue
        )
    )
    media_engine = engine or MediaEngine(settings=cfg, resolver=resolver)

    router = create_router(
        settings=cfg,
        redis_client=conn,
        queue=rq_queue,
        offline_queue=convert_queue,
        engine=media_engine,
        resolver=resolver,
        thumbnail_transport=thumbnail_transport,
        turnstile_transport=turnstile_transport,
    )
    app.include_router(router)

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled error on %s: %s", request.url.path, type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error."},
        )

    return app
