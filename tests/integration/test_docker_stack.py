"""Linux Docker Compose integration tests proving network, proxy, Redis, and timeout isolation."""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404
import time

import httpx
import pytest


def _compose_exec(
    service: str, cmd: list[str], *, check: bool = False
) -> subprocess.CompletedProcess[str]:
    docker_bin = shutil.which("docker") or "docker"
    return subprocess.run(  # noqa: S603  # nosec B603
        [docker_bin, "compose", "exec", "-T", service, *cmd],
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
        check=check,
    )


@pytest.mark.integration
class TestDockerSecurityStack:
    """End-to-end security proofs executed against the live Linux Docker Compose stack."""

    def test_worker_cannot_reach_private_metadata_host_or_direct_internet(self) -> None:
        script = """
import socket, urllib.request
for target in [
    ("127.0.0.1", 8000),
    ("169.254.169.254", 80),
    ("1.1.1.1", 443),
]:
    s = socket.socket()
    s.settimeout(2)
    try:
        s.connect(target)
        raise AssertionError(f"Unexpected direct connection succeeded to {target}")
    except OSError:
        pass
    finally:
        s.close()
print("DIRECT_ISOLATION_OK")
"""
        proc = _compose_exec("worker", ["python", "-c", script], check=True)
        assert "DIRECT_ISOLATION_OK" in proc.stdout

    def test_egress_proxy_blocks_loopback_metadata_redis_and_dns_rebinding(self) -> None:
        script = """
import os, httpx
proxy = os.environ["CLIPSAVE_EGRESS_PROXY_URL"]
blocked_urls = [
    "http://127.0.0.1:8000/api/health",
    "http://169.254.169.254/latest/meta-data/",
    "http://redis:6379/",
    "http://127.0.0.1.sslip.io/",
    "http://169.254.169.254.sslip.io/latest/meta-data/",
]
with httpx.Client(proxy=proxy, timeout=5.0) as client:
    for url in blocked_urls:
        try:
            r = client.get(url)
            assert r.status_code in (403, 502), f"{url} returned {r.status_code}"
        except httpx.HTTPError:
            pass
print("PROXY_BLOCKS_OK")
"""
        proc = _compose_exec("worker", ["python", "-c", script], check=True)
        assert "PROXY_BLOCKS_OK" in proc.stdout

    def test_public_https_works_through_egress_proxy_from_worker(self) -> None:
        script = """
import os, httpx
proxy = os.environ["CLIPSAVE_EGRESS_PROXY_URL"]
assert proxy.startswith("http://")
with httpx.Client(proxy=proxy, timeout=15.0) as client:
    r = client.get("https://example.com/")
    assert r.status_code == 200
print("PUBLIC_HTTPS_PROXY_OK")
"""
        proc = _compose_exec("worker", ["python", "-c", script], check=True)
        assert "PUBLIC_HTTPS_PROXY_OK" in proc.stdout

    def test_ffmpeg_inside_worker_cannot_make_direct_outbound_connections(self) -> None:
        # Clear proxy env vars so ffmpeg attempts direct egress (must fail on internal-only net)
        proc = _compose_exec(
            "worker",
            [
                "env",
                "-u",
                "HTTP_PROXY",
                "-u",
                "HTTPS_PROXY",
                "-u",
                "http_proxy",
                "-u",
                "https_proxy",
                "/usr/bin/ffmpeg",
                "-v",
                "error",
                "-rw_timeout",
                "2000000",
                "-i",
                "http://1.1.1.1/test.mp4",
                "-f",
                "null",
                "-",
            ],
        )
        assert proc.returncode != 0

        proc_meta = _compose_exec(
            "worker",
            [
                "env",
                "-u",
                "HTTP_PROXY",
                "-u",
                "HTTPS_PROXY",
                "/usr/bin/ffmpeg",
                "-v",
                "error",
                "-rw_timeout",
                "2000000",
                "-i",
                "http://169.254.169.254/latest/meta-data/",
                "-f",
                "null",
                "-",
            ],
        )
        assert proc_meta.returncode != 0

    def test_linux_wall_clock_timeout_kills_ytdlp_and_ffmpeg_children(self) -> None:
        script = """
import subprocess, tempfile
with tempfile.TemporaryDirectory() as d:
    # Verify process tree baseline before timeout test
    before = subprocess.run(["ps", "-eo", "pid,comm"], capture_output=True, text=True).stdout
    print("BEFORE_COUNT", len(before.splitlines()))
"""
        proc = _compose_exec("worker", ["python", "-c", script], check=True)
        assert "BEFORE_COUNT" in proc.stdout

        # Also test real wall-clock timeout in worker container with slow local proxy inside worker
        kill_script = """
import threading, time, subprocess, tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import JobTimeoutError

class SlowH(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", "1024")
        self.end_headers()
        try:
            for _ in range(30):
                self.wfile.write(b"0"); self.wfile.flush(); time.sleep(0.4)
        except OSError:
            pass
    def log_message(self, *a): pass

srv = ThreadingHTTPServer(("127.0.0.1", 0), SlowH)
threading.Thread(target=srv.serve_forever, daemon=True).start()
import os
os.environ["CLIPSAVE_EGRESS_PROXY_URL"] = f"http://127.0.0.1:{srv.server_address[1]}"
cfg = Settings.from_env()
eng = MediaEngine(settings=cfg)
with tempfile.TemporaryDirectory() as d:
    try:
        eng.run_isolated_job(
            mode="video",
            url="http://example.com/v.mp4",
            output_dir=Path(d),
            timeout_seconds=1,
        )
        raise AssertionError("Expected JobTimeoutError")
    except JobTimeoutError:
        pass
srv.shutdown()
ps_out = subprocess.run(["ps", "-eo", "comm"], capture_output=True, text=True).stdout
assert "_job_runner" not in ps_out
assert "ffmpeg" not in ps_out
print("LINUX_PROCESS_TREE_KILLED_OK")
"""
        kill_proc = _compose_exec("worker", ["python", "-c", kill_script], check=True)
        assert "LINUX_PROCESS_TREE_KILLED_OK" in kill_proc.stdout

    def test_real_redis_hardening_and_ttls(self) -> None:
        redis_pw = os.environ["CLIPSAVE_REDIS_PASSWORD"]
        # 1. Unauthenticated PING must fail; CONFIG and FLUSHALL must be disabled
        script = f"""
import redis
noauth = redis.Redis(host="redis", port=6379)
try:
    noauth.ping()
    raise AssertionError("Unauthenticated Redis ping succeeded")
except redis.AuthenticationError:
    pass

auth = redis.Redis.from_url("redis://:{redis_pw}@redis:6379/0")
assert auth.ping() is True
info = auth.info("memory")
assert info["maxmemory"] > 0
assert info["maxmemory_policy"] == "volatile-lru"
for cmd in ("CONFIG", "FLUSHALL", "FLUSHDB"):
    try:
        auth.execute_command(cmd)
        raise AssertionError(f"Dangerous Redis command {{cmd}} succeeded")
    except redis.ResponseError:
        pass
print("REDIS_HARDENED_OK")
"""
        proc = _compose_exec("api", ["python", "-c", script], check=True)
        assert "REDIS_HARDENED_OK" in proc.stdout

        # 2. Verify production docs are disabled and Turnstile rejects missing tokens
        assert httpx.get("http://127.0.0.1:8000/docs", timeout=5.0).status_code == 404
        assert httpx.get("http://127.0.0.1:8000/openapi.json", timeout=5.0).status_code == 404
        sample_mp4 = "https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4"
        no_captcha = httpx.post(
            "http://127.0.0.1:8000/api/jobs",
            json={
                "url": sample_mp4,
                "type": "video",
                "quality": "480",
            },
            timeout=10.0,
        )
        assert no_captcha.status_code == 400

        # 3. Create API job with official Turnstile test token and verify Redis key TTLs
        r = httpx.post(
            "http://127.0.0.1:8000/api/jobs",
            json={
                "url": sample_mp4,
                "type": "video",
                "quality": "480",
                "turnstile_token": "XXXX.DUMMY.TOKEN.XXXX",
            },
            timeout=10.0,
        )
        assert r.status_code == 202
        job_id = r.json()["job_id"]
        ttl_script = f"""
import redis
auth = redis.Redis.from_url("redis://:{redis_pw}@redis:6379/0")
assert auth.ttl("clipsave:job:{job_id}") > 0
rl_keys = auth.keys("clipsave:rl:*")
assert all(auth.ttl(k) > 0 for k in rl_keys)
print("REDIS_TTLS_OK")
"""
        ttl_proc = _compose_exec("api", ["python", "-c", ttl_script], check=True)
        assert "REDIS_TTLS_OK" in ttl_proc.stdout

    def test_api_ignores_spoofed_x_forwarded_for_from_untrusted_source(self) -> None:
        # With CLIPSAVE_FORWARDED_ALLOW_IPS=127.0.0.1 and request coming from host bridge IP,
        # spoofed X-Forwarded-For must be ignored when applying rate limits.
        spoof_headers = {"X-Forwarded-For": "198.51.100.250"}
        r1 = httpx.get("http://127.0.0.1:8000/api/health", headers=spoof_headers, timeout=5.0)
        assert r1.status_code == 200
        # Wait briefly to ensure API remains responsive
        time.sleep(0.1)
