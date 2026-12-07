"""Tests for redirect SSRF blocking, DNS rebinding, and hard wall-clock timeouts."""

from __future__ import annotations

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request

import httpx
import pytest

from clipsave.config import Settings, validate_egress_proxy_url
from clipsave.engine import MediaEngine, _SafeRedirectHandler
from clipsave.exceptions import (
    ClipSaveError,
    JobTimeoutError,
    RedirectBlockedError,
    ValidationError,
)
from clipsave.security import safe_http_get


def _resolver_for(mapping: dict[str, list[str]]):
    def _resolve(host: str, port: int, *args: object, **kwargs: object):
        if host not in mapping:
            raise socket.gaierror(f"Unknown host: {host}")
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in mapping[host]
        ]

    return _resolve


@pytest.mark.parametrize(
    "target_location",
    [
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
    ],
)
def test_safe_http_get_blocks_redirects_to_loopback_and_metadata(target_location: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "i.ytimg.com":
            return httpx.Response(302, headers={"Location": target_location})
        return httpx.Response(200, content=b"should-never-be-fetched")

    transport = httpx.MockTransport(handler)
    resolver = _resolver_for({"i.ytimg.com": ["142.250.190.46"]})

    with pytest.raises(RedirectBlockedError):
        safe_http_get(
            "https://i.ytimg.com/vi/abc/hqdefault.jpg",
            resolver=resolver,
            transport=transport,
        )


@pytest.mark.parametrize(
    "redirect_url",
    [
        "http://127.0.0.1:8080/internal",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_ytdlp_safe_redirect_handler_blocks_ssrf_redirects(redirect_url: str) -> None:
    resolver = _resolver_for({"www.youtube.com": ["142.250.190.46"]})
    handler = _SafeRedirectHandler(resolver=resolver)
    req = Request("https://www.youtube.com/watch?v=abc")
    with pytest.raises(ValidationError):
        handler.redirect_request(req, None, 302, "Found", {}, redirect_url)


def test_safe_http_get_blocks_dns_rebinding() -> None:
    attempts = {"count": 0}

    def rebinding_resolver(host: str, port: int, *args: object, **kwargs: object):
        attempts["count"] += 1
        ip = "142.250.190.46" if attempts["count"] == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, content=b"img", headers={"Content-Type": "image/jpeg"})
    )

    with pytest.raises(ValidationError, match="non-public"):
        safe_http_get(
            "https://i.ytimg.com/vi/abc/hqdefault.jpg",
            resolver=rebinding_resolver,
            transport=transport,
        )


def test_hard_wall_clock_timeout_kills_stalled_subprocess_against_slow_server(
    tmp_path: Path, monkeypatch
) -> None:
    """Prove run_isolated_job kills a stalled yt-dlp/network process on wall-clock timeout."""

    class SlowProxyHandler(BaseHTTPRequestHandler):
        def do_CONNECT(self) -> None:
            time.sleep(8.0)

        def do_GET(self) -> None:
            # Trickle bytes slowly so per-read socket_timeout never fires, only wall-clock timeout
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", "1024")
            self.end_headers()
            try:
                for _ in range(30):
                    self.wfile.write(b"0")
                    self.wfile.flush()
                    time.sleep(0.4)
            except OSError:
                pass

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowProxyHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        out_dir = tmp_path / "job_out"
        out_dir.mkdir()
        monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
        monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
        monkeypatch.setenv("CLIPSAVE_EGRESS_PROXY_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("CLIPSAVE_JOB_TIMEOUT_SECONDS", "1")
        monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)

        settings = Settings.from_env()
        resolver = _resolver_for({"example.com": ["93.184.216.34"]})
        engine = MediaEngine(settings=settings, resolver=resolver)

        started = time.monotonic()
        with pytest.raises(JobTimeoutError, match="wall-clock timeout"):
            engine.run_isolated_job(
                mode="video",
                url="http://example.com/video.mp4",
                output_dir=out_dir,
                quality="480",
                timeout_seconds=1,
            )
        elapsed = time.monotonic() - started
        # Ensure the process was killed near the 1s wall-clock cap, not waiting 8s
        assert elapsed < 4.5
    finally:
        server.shutdown()
        server.server_close()


def test_egress_proxy_url_requires_http_scheme(monkeypatch) -> None:
    assert validate_egress_proxy_url("http://egress-proxy:4750") == "http://egress-proxy:4750"
    with pytest.raises(ValueError, match="http://"):
        validate_egress_proxy_url("https://egress-proxy:4750")


def test_ytdlp_sends_https_traffic_through_http_connect_proxy(tmp_path: Path, monkeypatch) -> None:
    """Prove MediaEngine routes HTTPS requests via CONNECT to an http:// proxy URL."""
    received_connect: list[str] = []

    class ConnectRecorderHandler(BaseHTTPRequestHandler):
        def do_CONNECT(self) -> None:
            received_connect.append(self.path)
            self.send_error(502, "Proxy tunnel test sentinel")

        def log_message(self, format: str, *args: object) -> None:
            return

    proxy_server = ThreadingHTTPServer(("127.0.0.1", 0), ConnectRecorderHandler)
    proxy_port = proxy_server.server_address[1]
    threading.Thread(target=proxy_server.serve_forever, daemon=True).start()

    try:
        monkeypatch.setenv("CLIPSAVE_EGRESS_PROXY_URL", f"http://127.0.0.1:{proxy_port}")
        monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
        monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
        monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)
        settings = Settings.from_env()
        resolver = _resolver_for({"www.youtube.com": ["142.250.190.46"]})
        engine = MediaEngine(settings=settings, resolver=resolver)

        with pytest.raises(ClipSaveError):
            engine.fetch_info("https://www.youtube.com/watch?v=jNQXAC9IVRw")

        assert any("youtube.com:443" in target for target in received_connect)
    finally:
        proxy_server.shutdown()
        proxy_server.server_close()
