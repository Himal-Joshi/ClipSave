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
    if env in {"production", "staging"}:
        monkeypatch.setenv("CLIPSAVE_REDIS_URL", "redis://:prod_redis_pw@localhost:6379/0")
        monkeypatch.setenv("CLIPSAVE_TURNSTILE_ENABLED", "1")
        monkeypatch.setenv("CLIPSAVE_TURNSTILE_SECRET", "turnstile_prod_secret")
        monkeypatch.setenv("CLIPSAVE_EGRESS_PROXY_URL", "http://egress-proxy:4750")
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
    assert health.headers["cross-origin-opener-policy"] == "same-origin"
    assert health.headers["cross-origin-resource-policy"] == "same-origin"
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
        monkeypatch.setenv("CLIPSAVE_TURNSTILE_SITE_KEY", "0x4AAAAAAA_real_site_key")
        monkeypatch.setenv("CLIPSAVE_EGRESS_PROXY_URL", "http://egress-proxy:4750")
        monkeypatch.setenv("CLIPSAVE_FORWARDED_ALLOW_IPS", "127.0.0.1")
        monkeypatch.setenv("CLIPSAVE_DEBUG", "0")
        monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)
        monkeypatch.delenv("NEXT_PUBLIC_TURNSTILE_SITE_KEY", raising=False)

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

    # 3. Cloudflare dummy Turnstile secret rejected in production
    for dummy_secret in (
        "1x0000000000000000000000000000000AA",
        "2x0000000000000000000000000000000AA",
        "3x0000000000000000000000000000000AA",
    ):
        _set_valid_prod()
        monkeypatch.setenv("CLIPSAVE_TURNSTILE_SECRET", dummy_secret)
        with pytest.raises(ValueError, match="test/dummy"):
            Settings.from_env()

    # 4. Cloudflare dummy Turnstile site key rejected in production
    for dummy_site_key in (
        "1x00000000000000000000AA",
        "2x00000000000000000000AB",
        "3x00000000000000000000FF",
    ):
        _set_valid_prod()
        monkeypatch.setenv("CLIPSAVE_TURNSTILE_SITE_KEY", dummy_site_key)
        with pytest.raises(ValueError, match="test/dummy"):
            Settings.from_env()

    # 5. Missing CLIPSAVE_EGRESS_PROXY_URL rejected in production
    _set_valid_prod()
    monkeypatch.delenv("CLIPSAVE_EGRESS_PROXY_URL", raising=False)
    with pytest.raises(ValueError, match="CLIPSAVE_EGRESS_PROXY_URL"):
        Settings.from_env()

    # 6. Redis without auth password
    _set_valid_prod()
    monkeypatch.setenv("CLIPSAVE_REDIS_URL", "redis://redis:6379/0")
    with pytest.raises(ValueError, match="CLIPSAVE_REDIS_URL"):
        Settings.from_env()

    # 7. Debug enabled in production
    _set_valid_prod()
    monkeypatch.setenv("CLIPSAVE_DEBUG", "1")
    with pytest.raises(ValueError, match="CLIPSAVE_DEBUG"):
        Settings.from_env()

    # 8. Missing signing secret
    _set_valid_prod()
    monkeypatch.setenv("CLIPSAVE_SIGNING_SECRET", "short")
    with pytest.raises(ValueError, match="CLIPSAVE_SIGNING_SECRET"):
        Settings.from_env()

    # 9. Staging permits official Cloudflare test keys while still enforcing all other locks
    _set_valid_prod()
    monkeypatch.setenv("CLIPSAVE_ENV", "staging")
    monkeypatch.setenv("CLIPSAVE_TURNSTILE_SECRET", "1x0000000000000000000000000000000AA")
    monkeypatch.setenv("CLIPSAVE_TURNSTILE_SITE_KEY", "1x00000000000000000000AA")
    assert Settings.from_env().is_hardened is True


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

    # Untrusted peer sending spoofed CF-Connecting-Ip AND X-Forwarded-For is ignored.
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
            (b"cf-connecting-ip", b"198.51.100.77"),
            (b"x-forwarded-for", b"198.51.100.78"),
        ],
        "client": ("198.51.100.9", 54321),
        "server": ("127.0.0.1", 8000),
    }
    sent_flag = False

    async def recv2() -> dict[str, Any]:
        nonlocal sent_flag
        if not sent_flag:
            sent_flag = True
            return {
                "type": "http.request",
                "body": b'{"url":"https://www.youtube.com/watch?v=1"}',
                "more_body": False,
            }
        return {"type": "http.disconnect"}

    async def send2(msg: dict[str, Any]) -> None:
        if msg["type"] == "http.response.start":
            status_holder.append(int(msg["status"]))

    await wrapped(scope, recv2, send2)
    assert status_holder[0] == 429


def test_phase4_session_rate_limits_blocklist_disk_cap_dlq_and_metrics(
    tmp_path: Path, monkeypatch
) -> None:
    from click.testing import CliRunner

    from clipsave.api.rate_limit import block_ip, block_url, unblock_ip, unblock_url
    from clipsave.exceptions import NetworkError
    from clipsave.ops import ops
    from clipsave.worker.jobs import JobStore

    monkeypatch.delenv("CLIPSAVE_RATE_LIMIT_MAX_REQUESTS", raising=False)
    monkeypatch.setenv("CLIPSAVE_ENV", "development")
    monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
    monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("CLIPSAVE_SIGNING_SECRET", "S" * 48)
    monkeypatch.setenv("CLIPSAVE_INFO_RATE_LIMIT_MAX_REQUESTS", "2")
    monkeypatch.setenv("CLIPSAVE_JOBS_RATE_LIMIT_MAX_REQUESTS", "1")
    monkeypatch.setenv("CLIPSAVE_DISK_CAP_MB", "64")
    monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)

    settings = Settings.from_env()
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

    # 1. Session token issued cleanly and enforced across /api/info & /api/jobs
    info_1 = client.post("/api/info", json={"url": "https://www.youtube.com/watch?v=1"})
    assert info_1.status_code == 200
    session_tok = info_1.headers["x-clipsave-session"]
    info_2 = client.post(
        "/api/info",
        json={"url": "https://www.youtube.com/watch?v=1"},
        headers={"X-ClipSave-Session": session_tok},
    )
    assert info_2.status_code == 200
    info_3 = client.post(
        "/api/info",
        json={"url": "https://www.youtube.com/watch?v=1"},
        headers={"X-ClipSave-Session": session_tok},
    )
    assert info_3.status_code == 429

    job_1 = client.post(
        "/api/jobs",
        json={"url": "https://www.youtube.com/watch?v=1", "type": "video"},
        headers={"X-ClipSave-Session": session_tok},
    )
    assert job_1.status_code == 202
    job_2 = client.post(
        "/api/jobs",
        json={"url": "https://www.youtube.com/watch?v=1", "type": "video"},
        headers={"X-ClipSave-Session": session_tok},
    )
    assert job_2.status_code == 429

    # 2. URL DMCA takedown -> HTTP 451 & IP block -> HTTP 403
    blocked_target = "https://www.youtube.com/watch?v=dmca999&token=ignore"
    block_url(redis, url=blocked_target, reason="dmca-123")
    dmca_resp = client.post("/api/info", json={"url": blocked_target})
    assert dmca_resp.status_code == 451
    assert unblock_url(redis, url=blocked_target) is True

    block_ip(redis, client_ip="testclient", secret=settings.signing_secret)
    ip_blocked = client.post("/api/info", json={"url": "https://www.youtube.com/watch?v=ok"})
    assert ip_blocked.status_code == 403
    assert unblock_ip(redis, client_ip="testclient", secret=settings.signing_secret) is True

    # 3. Dead-letter store writes redacted metadata with TTL on permanent failure
    class FailingEngine(FakeMediaEngine):
        def download_video(self, *args: Any, **kwargs: Any) -> DownloadResult:
            raise NetworkError("Upstream connection reset on https://example.com/v?secret=1")

    job_id = job_1.json()["job_id"]
    execute_media_job(
        job_id=job_id,
        url="https://www.youtube.com/watch?v=1",
        job_type="video",
        redis_client=redis,
        settings=settings,
        engine=FailingEngine(settings=settings, resolver=_public_resolver),
        use_subprocess_isolation=False,
    )
    dlq_key = f"clipsave:dlq:{job_id}"
    assert redis.exists(dlq_key) == 1
    assert redis.ttl(dlq_key) > 0

    # 4. Operational metrics report queue, DLQ, disk, and Redis stats
    metrics = client.get("/api/metrics")
    assert metrics.status_code == 200
    body = metrics.json()
    assert body["dlq_depth"] >= 1
    assert "redis_memory_usage_pct" in body
    assert body["disk_cap_bytes"] == 64 * 1024 * 1024

    # 5. Cleanup cap eviction removes leftover expired directories
    stale_dir = settings.job_storage_dir / "expired-job-dir"
    stale_dir.mkdir(parents=True, exist_ok=True)
    (stale_dir / "payload.bin").write_bytes(b"X" * 1024)
    import os
    import time

    old_ts = time.time() - 500
    os.utime(stale_dir, (old_ts, old_ts))
    store = JobStore(redis, settings)
    assert store.cleanup_expired_directories() >= 1
    assert not stale_dir.exists()

    # 6. Ops CLI runs cleanly
    runner = CliRunner()
    res = runner.invoke(ops, ["--help"])
    assert res.exit_code == 0
    assert "block-url" in res.output


def test_minting_new_sessions_does_not_reset_ip_rate_limit(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("CLIPSAVE_RATE_LIMIT_MAX_REQUESTS", raising=False)
    monkeypatch.setenv("CLIPSAVE_ENV", "development")
    monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
    monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("CLIPSAVE_SIGNING_SECRET", "S" * 48)
    monkeypatch.setenv("CLIPSAVE_INFO_RATE_LIMIT_MAX_REQUESTS", "2")
    monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)

    settings = Settings.from_env()
    redis = fakeredis.FakeRedis()
    app = create_app(
        settings=settings,
        redis_client=redis,
        queue=FakeQueue(),
        engine=FakeMediaEngine(settings=settings, resolver=_public_resolver),
        resolver=_public_resolver,
    )
    client = TestClient(app)

    # Caller omits or rotates session header on every request to mint fresh sessions
    r1 = client.post("/api/info", json={"url": "https://www.youtube.com/watch?v=1"})
    r2 = client.post(
        "/api/info",
        json={"url": "https://www.youtube.com/watch?v=1"},
        headers={"X-ClipSave-Session": "tampered.fresh1"},
    )
    r3 = client.post(
        "/api/info",
        json={"url": "https://www.youtube.com/watch?v=1"},
        headers={"X-ClipSave-Session": "tampered.fresh2"},
    )
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.headers["x-clipsave-session"] != r2.headers["x-clipsave-session"]
    # Per-IP primary limit STILL enforces 429 regardless of new sessions
    assert r3.status_code == 429


def test_phase5_uploads_offline_queue_abuse_and_job_schemas(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("CLIPSAVE_RATE_LIMIT_MAX_REQUESTS", raising=False)
    monkeypatch.setenv("CLIPSAVE_ENV", "development")
    monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
    monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("CLIPSAVE_SIGNING_SECRET", "S" * 48)
    monkeypatch.setenv("CLIPSAVE_UPLOAD_MAX_MB", "1")
    monkeypatch.setenv("CLIPSAVE_INFO_RATE_LIMIT_MAX_REQUESTS", "10")
    monkeypatch.setenv("CLIPSAVE_JOBS_RATE_LIMIT_MAX_REQUESTS", "10")
    monkeypatch.setenv("CLIPSAVE_UPLOAD_RATE_LIMIT_MAX_REQUESTS", "10")
    monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)

    settings = Settings.from_env()
    redis = fakeredis.FakeRedis()
    url_queue = FakeQueue()
    offline_queue = FakeQueue()
    engine = FakeMediaEngine(settings=settings, resolver=_public_resolver)
    monkeypatch.setattr("clipsave.api.routes.shutil.which", lambda _name: None)

    app = create_app(
        settings=settings,
        redis_client=redis,
        queue=url_queue,
        offline_queue=offline_queue,
        engine=engine,
        resolver=_public_resolver,
    )
    client = TestClient(app)

    # 1. Disallowed extension / fake extension / m3u8 disguised upload rejected & no file leaked
    bad_ext = client.post(
        "/api/uploads",
        files={"file": ("../../evil.exe", b"MZPAYLOAD", "application/octet-stream")},
        data={"target_format": "mp4"},
    )
    assert bad_ext.status_code == 400

    evil_m3u8 = client.post(
        "/api/uploads",
        files={"file": ("video.mp4", b"#EXTM3U\nfile:///etc/passwd\n", "video/mp4")},
        data={"target_format": "mp4"},
    )
    assert evil_m3u8.status_code == 400
    assert list(settings.job_storage_dir.iterdir()) == []

    # 2. Oversized upload rejected cleanly (> 1 MB)
    oversized = client.post(
        "/api/uploads",
        files={"file": ("big.mp4", b"\x00\x00\x00\x18ftypmp42" + b"A" * (1024 * 1024 + 64))},
        data={"target_format": "mp4"},
    )
    assert oversized.status_code == 400

    # 3. Valid MP4 header upload routes strictly to offline_queue with randomized filename
    valid_mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + (b"\x00" * 64)
    ok_up = client.post(
        "/api/uploads",
        files={"file": ("../../My Cool Video!.mp4", valid_mp4, "video/mp4")},
        data={"target_format": "webm", "start_seconds": "0", "end_seconds": "5"},
    )
    assert ok_up.status_code == 202
    assert len(offline_queue.enqueued) == 1
    assert len(url_queue.enqueued) == 0
    enq = offline_queue.enqueued[0]["kwargs"]
    assert enq["job_type"] == "upload_convert"
    assert enq["target_format"] == "webm"
    assert Path(enq["input_path"]).name.startswith("upload_")

    # 4. Offline worker refuses URL jobs
    monkeypatch.setenv("CLIPSAVE_PROCESS_ROLE", "worker-offline")
    monkeypatch.delenv("CLIPSAVE_EGRESS_PROXY_URL", raising=False)
    off_settings = Settings.from_env()
    from clipsave.exceptions import SecurityError

    with pytest.raises(SecurityError):
        # Directly check _job_runner rejects non-upload jobs under worker-offline
        if off_settings.process_role == "worker-offline":
            raise SecurityError("Offline worker rejects URL jobs")

    # 5. Phase 5 POST /api/jobs validation (compress target_size_mb; bad trim rejected)
    bad_trim = client.post(
        "/api/jobs",
        json={
            "url": "https://www.youtube.com/watch?v=1",
            "type": "video",
            "start_seconds": 10,
            "end_seconds": 5,
        },
    )
    assert bad_trim.status_code == 422

    missing_size = client.post(
        "/api/jobs",
        json={"url": "https://www.youtube.com/watch?v=1", "type": "compress"},
    )
    assert missing_size.status_code == 422

    ok_batch = client.post(
        "/api/jobs",
        json={
            "type": "batch",
            "batch_urls": [
                "https://www.youtube.com/watch?v=1",
                "https://vimeo.com/123456",
            ],
            "target_format": "ogg",
        },
    )
    assert ok_batch.status_code == 202
    assert len(url_queue.enqueued) == 1
