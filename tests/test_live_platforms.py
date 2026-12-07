"""Live external platform integration checks (excluded from default CI pytest runs)."""

from __future__ import annotations

import contextlib
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from clipsave.config import Settings
from clipsave.engine import MediaEngine


@pytest.mark.live
@pytest.mark.integration
@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=jNQXAC9IVRw",
        "https://www.instagram.com/reel/Chunk8-jurw/",
        "https://www.linkedin.com/posts/the-mathworks_2_what-is-mathworks-cloud-center-activity-7151241570371948544-4Gu7",
        "https://www.pinterest.com/pin/1084663891475263837/",
    ],
)
def test_live_platform_info(url: str) -> None:
    engine = MediaEngine(settings=Settings.from_env())
    info = engine.fetch_info(url)
    assert info.title
    assert len(info.formats) > 0


@pytest.mark.live
@pytest.mark.integration
def test_live_https_download_through_http_proxy(tmp_path: Path, monkeypatch) -> None:
    """End-to-end live HTTPS download via an http:// CONNECT proxy and ffmpeg."""
    upstream_proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    seen_connects: list[str] = []

    class TunnelProxy(BaseHTTPRequestHandler):
        def do_CONNECT(self) -> None:
            seen_connects.append(self.path)
            host, _, port_str = self.path.partition(":")
            port_num = int(port_str or 443)
            if upstream_proxy:
                up = urlsplit(upstream_proxy)
                remote = socket.create_connection(
                    (up.hostname or "127.0.0.1", up.port or 80), timeout=10
                )
                connect_req = (
                    f"CONNECT {self.path} HTTP/1.1\r\nHost: {self.path}\r\n\r\n"
                ).encode("ascii")
                remote.sendall(connect_req)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    chunk = remote.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                if b"200" not in buf.split(b"\r\n", 1)[0]:
                    self.send_error(502, "Upstream proxy failed")
                    remote.close()
                    return
            else:
                remote = socket.create_connection((host, port_num), timeout=10)

            self.send_response(200, "Connection Established")
            self.end_headers()
            self.connection.setblocking(True)
            remote.setblocking(True)

            def _pipe(src: socket.socket, dst: socket.socket) -> None:
                try:
                    while data := src.recv(4096):
                        dst.sendall(data)
                except OSError:
                    pass
                finally:
                    with contextlib.suppress(OSError):
                        dst.shutdown(socket.SHUT_WR)

            t1 = threading.Thread(target=_pipe, args=(self.connection, remote), daemon=True)
            t2 = threading.Thread(target=_pipe, args=(remote, self.connection), daemon=True)
            t1.start()
            t2.start()
            t1.join(timeout=20)
            t2.join(timeout=20)
            remote.close()

        def log_message(self, format: str, *args: object) -> None:
            return

    proxy_srv = ThreadingHTTPServer(("127.0.0.1", 0), TunnelProxy)
    threading.Thread(target=proxy_srv.serve_forever, daemon=True).start()

    try:
        monkeypatch.setenv("CLIPSAVE_EGRESS_PROXY_URL", f"http://127.0.0.1:{proxy_srv.server_address[1]}")
        monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
        monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
        ffmpeg_exe = Path(__file__).resolve().parent.parent / ".venv" / "Scripts" / "ffmpeg.exe"
        if ffmpeg_exe.is_file():
            monkeypatch.setenv("CLIPSAVE_FFMPEG_PATH", str(ffmpeg_exe))

        settings = Settings.from_env()
        engine = MediaEngine(settings=settings)
        res = engine.download_video("https://www.youtube.com/watch?v=jNQXAC9IVRw", quality="480")
        assert res.output_path.exists()
        assert res.size_bytes > 0
        assert any("youtube.com:443" in c for c in seen_connects)
    finally:
        proxy_srv.shutdown()
        proxy_srv.server_close()
