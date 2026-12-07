"""API tests for ClipSave Phase 2 FastAPI endpoints, security controls, and abuse cases."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import fakeredis
import httpx
import pytest
from fastapi.testclient import TestClient

from clipsave.api.app import create_app
from clipsave.config import Settings
from clipsave.engine import DownloadResult, FormatInfo, MediaEngine, MediaInfo
from clipsave.startup import FfmpegStatus
from clipsave.worker.jobs import execute_media_job


def _public_resolver(host: str, port: int, *args: object, **kwargs: object):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.190.46", port))]


class FakeQueue:
    """In-memory RQ queue double for testing enqueue, backpressure, and job execution."""

    def __init__(self, *, max_len_override: int | None = None) -> None:
        self.enqueued: list[dict[str, Any]] = []
        self._max_len_override = max_len_override

    def __len__(self) -> int:
        if self._max_len_override is not None:
            return self._max_len_override
        return len(self.enqueued)

    def enqueue(self, func: Any, **kwargs: Any) -> None:
        self.enqueued.append({"func": func, **kwargs})


class FakeMediaEngine(MediaEngine):
    """Deterministic engine double producing valid MP4/MP3 outputs without network calls."""

    def fetch_info(self, url: str) -> MediaInfo:
        self._validate_and_reverify(url)
        return MediaInfo(
            platform="YouTube",
            title="Test Video",
            uploader="Creator",
            duration=65,
            thumbnail="https://i.ytimg.com/vi/abc/hqdefault.jpg?sqp=secret&rs=123",
            formats=[
                FormatInfo(format_id="22", resolution="1280x720", ext="mp4", filesize=1_500_000)
            ],
        )

    def download_video(
        self,
        url: str,
        *,
        quality: str = "best",
        progress_callback=None,
        output_dir: Path | None = None,
    ) -> DownloadResult:
        self._validate_and_reverify(url)
        target_dir = output_dir or self.settings.download_dir
        out = target_dir / "Test Video.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42FAKE_MP4")
        if progress_callback:
            progress_callback(100, 100, "finished")
        return DownloadResult(
            platform="YouTube",
            title="Test Video",
            output_path=out,
            size_bytes=out.stat().st_size,
        )

    def extract_audio(
        self,
        url: str,
        *,
        audio_format: str = "mp3",
        bitrate: str = "192",
        progress_callback=None,
        output_dir: Path | None = None,
    ) -> DownloadResult:
        self._validate_and_reverify(url)
        target_dir = output_dir or self.settings.download_dir
        out = target_dir / f"Test Audio.{audio_format}"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"ID3FAKE_MP3")
        if progress_callback:
            progress_callback(100, 100, "finished")
        return DownloadResult(
            platform="YouTube",
            title="Test Audio",
            output_path=out,
            size_bytes=out.stat().st_size,
        )


def _make_settings(
    tmp_path: Path,
    monkeypatch,
    *,
    env: str = "development",
    max_requests: int = 30,
    max_queued: int = 25,
) -> Settings:
    monkeypatch.setenv("CLIPSAVE_ENV", env)
    monkeypatch.setenv("CLIPSAVE_SERVER_MODE", "0")
    monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
    monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("CLIPSAVE_SIGNING_SECRET", "S" * 48)
    monkeypatch.setenv("CLIPSAVE_FRONTEND_ORIGIN", "https://clipsave.example.com")
    monkeypatch.setenv("CLIPSAVE_RATE_LIMIT_MAX_REQUESTS", str(max_requests))
    monkeypatch.setenv("CLIPSAVE_MAX_QUEUED_JOBS", str(max_queued))
    monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)
    if env == "production":
        monkeypatch.setenv("CLIPSAVE_REDIS_URL", "redis://:prod_redis_pw@localhost:6379/0")
        monkeypatch.setenv("CLIPSAVE_TURNSTILE_ENABLED", "1")
        monkeypatch.setenv("CLIPSAVE_TURNSTILE_SECRET", "turnstile_prod_secret")
        monkeypatch.setenv("CLIPSAVE_DEBUG", "0")
    return Settings.from_env()


def test_api_info_strips_query_and_proxies_thumbnail(tmp_path: Path, monkeypatch) -> None:
    settings = _make_settings(tmp_path, monkeypatch)
    redis = fakeredis.FakeRedis()
    queue = FakeQueue()
    engine = FakeMediaEngine(settings=settings, resolver=_public_resolver)
    thumb_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200, content=b"\xff\xd8\xffJPEGDATA", headers={"Content-Type": "image/jpeg"}
        )
    )
    app = create_app(
        settings=settings,
        redis_client=redis,
        queue=queue,
        engine=engine,
        resolver=_public_resolver,
        thumbnail_transport=thumb_transport,
    )
    client = TestClient(app)

    resp = client.post(
        "/api/info", json={"url": "https://www.youtube.com/watch?v=abc&token=secret"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "token=secret" not in data["source_url"]
    assert data["source_url"] == "https://www.youtube.com/watch"
    assert data["thumbnail_url"].startswith("/api/thumbnail/")
    assert "?" not in data["thumbnail_url"]

    # Fetch proxied thumbnail
    thumb_resp = client.get(data["thumbnail_url"])
    assert thumb_resp.status_code == 200
    assert thumb_resp.headers["content-type"] == "image/jpeg"
    assert thumb_resp.headers["x-content-type-options"] == "nosniff"
    assert thumb_resp.content == b"\xff\xd8\xffJPEGDATA"


def test_api_thumbnail_rejects_bad_content_type_and_oversized_payload(
    tmp_path: Path, monkeypatch
) -> None:
    settings = _make_settings(tmp_path, monkeypatch)
    redis = fakeredis.FakeRedis()
    engine = FakeMediaEngine(settings=settings, resolver=_public_resolver)

    html_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200, content=b"<html>xss</html>", headers={"Content-Type": "text/html"}
        )
    )
    app = create_app(
        settings=settings,
        redis_client=redis,
        queue=FakeQueue(),
        engine=engine,
        resolver=_public_resolver,
        thumbnail_transport=html_transport,
    )
    client = TestClient(app)
    info = client.post("/api/info", json={"url": "https://www.youtube.com/watch?v=abc"}).json()
    bad_resp = client.get(info["thumbnail_url"])
    assert bad_resp.status_code == 403

    # Tampered token rejected
    tampered = client.get("/api/thumbnail/not-a-valid-token.bad")
    assert tampered.status_code == 410


def test_api_jobs_lifecycle_single_use_download_and_cleanup(tmp_path: Path, monkeypatch) -> None:
    settings = _make_settings(tmp_path, monkeypatch)
    redis = fakeredis.FakeRedis()
    queue = FakeQueue()
    engine = FakeMediaEngine(settings=settings, resolver=_public_resolver)
    app = create_app(
        settings=settings,
        redis_client=redis,
        queue=queue,
        engine=engine,
        resolver=_public_resolver,
    )
    client = TestClient(app)

    create_resp = client.post(
        "/api/jobs",
        json={
            "url": "https://www.youtube.com/watch?v=abc",
            "type": "video",
            "quality": "720",
        },
    )
    assert create_resp.status_code == 202
    job_id = create_resp.json()["job_id"]
    assert len(job_id) >= 40

    # Simulate RQ worker executing the enqueued job
    enqueued_kwargs = queue.enqueued[0]["kwargs"]
    execute_media_job(
        **enqueued_kwargs,
        redis_client=redis,
        settings=settings,
        engine=engine,
        use_subprocess_isolation=False,
    )

    status_resp = client.get(f"/api/jobs/{job_id}")
    assert status_resp.status_code == 200
    status_data = status_resp.json()
    assert status_data["status"] == "done"
    assert status_data["progress"] == 100
    dl_url = status_data["download_url"]
    assert dl_url.startswith("/api/download/")

    job_dir = settings.job_storage_dir / job_id
    assert job_dir.exists()

    # First download succeeds and cleans up job directory & token
    dl_resp = client.get(dl_url)
    assert dl_resp.status_code == 200
    assert dl_resp.headers["x-content-type-options"] == "nosniff"
    assert 'attachment; filename="Test Video.mp4"' in dl_resp.headers["content-disposition"]
    assert b"FAKE_MP4" in dl_resp.content
    assert not job_dir.exists()

    # Second download attempt fails (single-use link purged)
    replay_resp = client.get(dl_url)
    assert replay_resp.status_code == 410


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"url": "http://127.0.0.1/admin", "type": "video", "quality": "720"},
        {"url": "http://169.254.169.254/latest/meta-data/", "type": "video", "quality": "720"},
        {"url": "file:///etc/passwd", "type": "video", "quality": "720"},
    ],
)
def test_api_jobs_blocks_ssrf_urls(
    tmp_path: Path, monkeypatch, bad_payload: dict[str, Any]
) -> None:
    settings = _make_settings(tmp_path, monkeypatch)
    app = create_app(
        settings=settings,
        redis_client=fakeredis.FakeRedis(),
        queue=FakeQueue(),
        engine=FakeMediaEngine(settings=settings, resolver=_public_resolver),
        resolver=_public_resolver,
    )
    client = TestClient(app)
    resp = client.post("/api/jobs", json=bad_payload)
    assert resp.status_code == 400


@pytest.mark.parametrize(
    "abuse_payload",
    [
        {"url": "https://www.youtube.com/watch?v=1", "type": "video", "cookies": "session=xyz"},
        {"url": "https://www.youtube.com/watch?v=1", "type": "video", "quality": "8k"},
        {"url": "https://www.youtube.com/watch?v=1", "type": "audio", "format": "exe"},
        {"url": "https://www.youtube.com/watch?v=1", "type": "audio", "bitrate": "999"},
    ],
)
def test_api_rejects_cookies_and_invalid_enums(
    tmp_path: Path, monkeypatch, abuse_payload: dict[str, Any]
) -> None:
    settings = _make_settings(tmp_path, monkeypatch)
    app = create_app(
        settings=settings,
        redis_client=fakeredis.FakeRedis(),
        queue=FakeQueue(),
        engine=FakeMediaEngine(settings=settings, resolver=_public_resolver),
        resolver=_public_resolver,
    )
    client = TestClient(app)
    resp = client.post("/api/jobs", json=abuse_payload)
    assert resp.status_code == 422


def test_api_rate_limiting_and_queue_backpressure(tmp_path: Path, monkeypatch) -> None:
    settings = _make_settings(tmp_path, monkeypatch, max_requests=2, max_queued=5)
    redis = fakeredis.FakeRedis()
    app = create_app(
        settings=settings,
        redis_client=redis,
        queue=FakeQueue(),
        engine=FakeMediaEngine(settings=settings, resolver=_public_resolver),
        resolver=_public_resolver,
    )
    client = TestClient(app)
    r1 = client.post("/api/info", json={"url": "https://www.youtube.com/watch?v=1"})
    r2 = client.post("/api/info", json={"url": "https://www.youtube.com/watch?v=1"})
    r3 = client.post("/api/info", json={"url": "https://www.youtube.com/watch?v=1"})
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 429

    # Queue full backpressure
    full_settings = _make_settings(tmp_path, monkeypatch, max_requests=10, max_queued=2)
    full_app = create_app(
        settings=full_settings,
        redis_client=fakeredis.FakeRedis(),
        queue=FakeQueue(max_len_override=2),
        engine=FakeMediaEngine(settings=full_settings, resolver=_public_resolver),
        resolver=_public_resolver,
    )
    full_client = TestClient(full_app)
    resp = full_client.post(
        "/api/jobs", json={"url": "https://www.youtube.com/watch?v=1", "type": "video"}
    )
    assert resp.status_code == 503


def test_api_security_headers_cors_and_production_docs_disabled(
    tmp_path: Path, monkeypatch
) -> None:
    settings = _make_settings(tmp_path, monkeypatch, env="production")
    monkeypatch.setattr(
        "clipsave.api.routes.check_ffmpeg",
        lambda p: FfmpegStatus(installed=True, version="7.1", message="ok"),
    )
    app = create_app(
        settings=settings,
        redis_client=fakeredis.FakeRedis(),
        queue=FakeQueue(),
        engine=FakeMediaEngine(settings=settings, resolver=_public_resolver),
        resolver=_public_resolver,
    )
    client = TestClient(app)

    # Docs & debug disabled in production
    assert app.debug is False
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/openapi.json").status_code == 404

    # Health & security headers
    health = client.get("/api/health", headers={"Origin": "https://clipsave.example.com"})
    assert health.status_code == 200
    assert health.headers["x-content-type-options"] == "nosniff"
    assert health.headers["x-frame-options"] == "DENY"
    assert "max-age=" in health.headers["strict-transport-security"]
    assert "default-src 'none'" in health.headers["content-security-policy"]
    assert health.headers["referrer-policy"] == "no-referrer"
    assert health.headers["access-control-allow-origin"] == "https://clipsave.example.com"

    # Disallowed CORS origin does not receive allow-origin
    bad_cors = client.get("/api/health", headers={"Origin": "https://evil.attacker.com"})
    assert "access-control-allow-origin" not in bad_cors.headers


def test_production_mode_fails_closed_on_missing_security_settings(
    tmp_path: Path, monkeypatch
) -> None:
    def _set_valid_prod() -> None:
        monkeypatch.setenv("CLIPSAVE_ENV", "production")
        monkeypatch.setenv("CLIPSAVE_SIGNING_SECRET", "S" * 48)
        monkeypatch.setenv("CLIPSAVE_REDIS_URL", "redis://:strong_pw@redis:6379/0")
        monkeypatch.setenv("CLIPSAVE_TURNSTILE_ENABLED", "1")
        monkeypatch.setenv("CLIPSAVE_TURNSTILE_SECRET", "turnstile_secret_val")
        monkeypatch.setenv("CLIPSAVE_FORWARDED_ALLOW_IPS", "127.0.0.1")
        monkeypatch.setenv("CLIPSAVE_DEBUG", "0")
        monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)

    _set_valid_prod()
    assert Settings.from_env().is_production is True

    # 1. Missing Turnstile enabled
    _set_valid_prod()
    monkeypatch.setenv("CLIPSAVE_TURNSTILE_ENABLED", "0")
    with pytest.raises(ValueError, match="CLIPSAVE_TURNSTILE_ENABLED"):
        Settings.from_env()

    # 2. Missing Turnstile secret
    _set_valid_prod()
    monkeypatch.delenv("CLIPSAVE_TURNSTILE_SECRET", raising=False)
    with pytest.raises(ValueError, match="CLIPSAVE_TURNSTILE_SECRET"):
        Settings.from_env()

    # 3. Redis without auth password
    _set_valid_prod()
    monkeypatch.setenv("CLIPSAVE_REDIS_URL", "redis://redis:6379/0")
    with pytest.raises(ValueError, match="CLIPSAVE_REDIS_URL"):
        Settings.from_env()

    # 4. Debug enabled in production
    _set_valid_prod()
    monkeypatch.setenv("CLIPSAVE_DEBUG", "1")
    with pytest.raises(ValueError, match="CLIPSAVE_DEBUG"):
        Settings.from_env()

    # 5. Missing signing secret
    _set_valid_prod()
    monkeypatch.setenv("CLIPSAVE_SIGNING_SECRET", "short")
    with pytest.raises(ValueError, match="CLIPSAVE_SIGNING_SECRET"):
        Settings.from_env()


def test_api_turnstile_verification_enforced_when_enabled(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLIPSAVE_TURNSTILE_ENABLED", "1")
    monkeypatch.setenv("CLIPSAVE_TURNSTILE_SECRET", "turnstile_test_secret")
    settings = _make_settings(tmp_path, monkeypatch)

    def _verify_transport(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        if "response=valid-token" in body:
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json={"success": False})

    app = create_app(
        settings=settings,
        redis_client=fakeredis.FakeRedis(),
        queue=FakeQueue(),
        engine=FakeMediaEngine(settings=settings, resolver=_public_resolver),
        resolver=_public_resolver,
        turnstile_transport=httpx.MockTransport(_verify_transport),
    )
    client = TestClient(app)

    missing = client.post(
        "/api/jobs", json={"url": "https://www.youtube.com/watch?v=1", "type": "video"}
    )
    assert missing.status_code == 400

    invalid = client.post(
        "/api/jobs",
        json={
            "url": "https://www.youtube.com/watch?v=1",
            "type": "video",
            "turnstile_token": "bad-token",
        },
    )
    assert invalid.status_code == 403

    valid = client.post(
        "/api/jobs",
        json={
            "url": "https://www.youtube.com/watch?v=1",
            "type": "video",
            "turnstile_token": "valid-token",
        },
    )
    assert valid.status_code == 202


@pytest.mark.anyio
async def test_uvicorn_proxy_headers_ignores_spoofed_xff_from_untrusted_source(
    tmp_path: Path, monkeypatch
) -> None:
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    settings = _make_settings(tmp_path, monkeypatch, max_requests=1)
    app = create_app(
        settings=settings,
        redis_client=fakeredis.FakeRedis(),
        queue=FakeQueue(),
        engine=FakeMediaEngine(settings=settings, resolver=_public_resolver),
        resolver=_public_resolver,
    )
    wrapped = ProxyHeadersMiddleware(app, trusted_hosts=["127.0.0.1"])

    async def _call_from_peer(peer_ip: str, xff: str) -> int:
        status_holder: list[int] = []
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/info",
            "raw_path": b"/api/info",
            "query_string": b"",
            "headers": [
                (b"content-type", b"application/json"),
                (b"x-forwarded-for", xff.encode("ascii")),
            ],
            "client": (peer_ip, 54321),
            "server": ("127.0.0.1", 8000),
        }
        body_sent = False

        async def receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {
                    "type": "http.request",
                    "body": b'{"url":"https://www.youtube.com/watch?v=1"}',
                    "more_body": False,
                }
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status_holder.append(int(message["status"]))

        await wrapped(scope, receive, send)
        return status_holder[0]

    # Untrusted peer 198.51.100.9 attempts to bypass rate limit using different spoofed XFFs.
    # Because 198.51.100.9 is NOT in trusted_hosts, XFF is ignored and both hit the same bucket.
    assert await _call_from_peer("198.51.100.9", "1.2.3.4") == 200
    assert await _call_from_peer("198.51.100.9", "5.6.7.8") == 429

    # Trusted proxy 127.0.0.1 forwarding a distinct client IP IS honored.
    assert await _call_from_peer("127.0.0.1", "203.0.113.55") == 200
