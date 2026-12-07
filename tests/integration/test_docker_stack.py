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
    proc = subprocess.run(  # noqa: S603  # nosec B603
        [docker_bin, "compose", "exec", "-T", service, *cmd],
        capture_output=True,
        text=True,
        timeout=45,
        shell=False,
        check=False,
    )
    if check and proc.returncode != 0:
        raise AssertionError(
            f"docker compose exec {service} failed (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


@pytest.mark.integration
class TestDockerSecurityStack:
    """End-to-end security proofs executed against the live Linux Docker Compose stack."""

    def test_worker_cannot_reach_private_metadata_host_or_direct_internet(self) -> None:
        script = """
import socket
targets = [
    ("127.0.0.1", 8000),
    ("169.254.169.254", 80),
    ("1.1.1.1", 443),
]
# Also probe Linux default gateway / host bridge address if present
with open("/proc/net/route") as fh:
    for line in fh.read().splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 3 and cols[1] == "00000000":
            gw_hex = cols[2]
            gw_ip = ".".join(str(int(gw_hex[i:i+2], 16)) for i in (6, 4, 2, 0))
            targets.append((gw_ip, 8000))
for target in targets:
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
    "http://172.17.0.1:8000/api/health",
    "http://127.0.0.1.sslip.io/",
    "http://169.254.169.254.sslip.io/latest/meta-data/",
]
with httpx.Client(proxy=proxy, timeout=8.0) as client:
    for url in blocked_urls:
        try:
            r = client.get(url)
            assert r.status_code in (403, 407, 500, 502, 503), (
                f"{url} returned {r.status_code}: {r.text[:200]}"
            )
        except httpx.HTTPError:
            pass
print("PROXY_BLOCKS_OK")
"""
        proc = _compose_exec("worker", ["python", "-c", script], check=True)
        assert "PROXY_BLOCKS_OK" in proc.stdout

    def test_redirects_to_loopback_and_metadata_are_blocked(self) -> None:
        script = """
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request
from clipsave.engine import _SafeRedirectHandler
from clipsave.exceptions import ValidationError

for target in (
    "http://127.0.0.1:8000/api/health",
    "http://169.254.169.254/latest/meta-data/",
):
    handler = _SafeRedirectHandler()
    req = Request("https://example.com/start")
    try:
        handler.redirect_request(req, None, 302, "Found", {}, target)
        raise AssertionError(f"Expected redirect to {target} to be blocked")
    except ValidationError:
        pass
print("REDIRECT_SSRF_BLOCKED_OK")
"""
        proc = _compose_exec("api", ["python", "-c", script], check=True)
        assert "REDIRECT_SSRF_BLOCKED_OK" in proc.stdout

    def test_public_https_works_through_egress_proxy_from_worker(self) -> None:
        script = """
import os, httpx
proxy = os.environ["CLIPSAVE_EGRESS_PROXY_URL"]
assert proxy.startswith("http://")
# Direct connection with trust_env=False must fail (proving egress MUST traverse Smokescreen)
try:
    with httpx.Client(timeout=3.0, trust_env=False) as direct:
        direct.get("https://1.1.1.1/")
    raise AssertionError("Direct internet succeeded without Smokescreen!")
except httpx.HTTPError:
    pass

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
        kill_script = """
import os, subprocess, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import JobTimeoutError

# Confirm _kill_process_tree kills a multi-process group including a live ffmpeg child
proc = subprocess.Popen(
    [
        "python",
        "-c",
        "import subprocess; p = subprocess.Popen(['/usr/bin/ffmpeg', "
        "'-f', 'lavfi', '-i', 'anullsrc', '-t', '30', '-f', 'null', '-']); p.wait()",
    ],
    start_new_session=True,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
time.sleep(0.5)
children_before = [
    int(e.name)
    for e in Path("/proc").iterdir()
    if e.name.isdigit()
    and os.getpgid(int(e.name)) == proc.pid
] if Path(f"/proc/{proc.pid}").exists() else []
from clipsave.engine import _kill_process_tree
_kill_process_tree(proc)
proc.wait(timeout=5)
time.sleep(0.2)
for cpid in children_before:
    assert not Path(f"/proc/{cpid}").exists(), f"Child PID {cpid} survived killpg!"

# Also verify run_isolated_job hard wall-clock timeout against a stalling HTTP server
class SlowH(BaseHTTPRequestHandler):
    def do_GET(self):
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
    def log_message(self, *a): pass

srv = ThreadingHTTPServer(("127.0.0.1", 0), SlowH)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ["CLIPSAVE_EGRESS_PROXY_URL"] = f"http://127.0.0.1:{srv.server_address[1]}"
os.environ["CLIPSAVE_PROCESS_ROLE"] = "worker"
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

# Confirm no leftover _job_runner, yt-dlp, or ffmpeg child processes remain in /proc
live_pids = []
for entry in Path("/proc").iterdir():
    if entry.name.isdigit():
        try:
            comm = (entry / "comm").read_text().strip()
            if comm in ("_job_runner", "ffmpeg", "yt-dlp"):
                live_pids.append((entry.name, comm))
        except OSError:
            pass
assert not live_pids, f"Orphan processes survived timeout kill: {live_pids}"
print("LINUX_PROCESS_TREE_KILLED_OK")
"""
        kill_proc = _compose_exec("worker", ["python", "-c", kill_script], check=True)
        assert "LINUX_PROCESS_TREE_KILLED_OK" in kill_proc.stdout

    def test_real_redis_hardening_and_ttls(self) -> None:
        redis_pw = os.environ["CLIPSAVE_REDIS_PASSWORD"]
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

        # Verify docs disabled in staging/production and Turnstile rejects missing tokens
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

        # Create job, issue download/thumb/DLQ/block keys, and assert TTL > 0 on EVERY key family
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
import json, redis
from clipsave.config import Settings
from clipsave.worker.jobs import JobStore
from clipsave.api.rate_limit import block_url, unblock_url

cfg = Settings.from_env()
auth = redis.Redis.from_url("redis://:{redis_pw}@redis:6379/0")
store = JobStore(auth, cfg)
dl_job_id = "ci-dl-{job_id[:8]}"
store._redis.set(
    store._job_key(dl_job_id),
    json.dumps({{
        "job_id": dl_job_id,
        "status": "done",
        "output_path": "/var/lib/clipsave/jobs/none.mp4",
        "filename": "none.mp4",
        "content_type": "video/mp4",
        "size_bytes": 10,
    }}),
    ex=120,
)
signed_dl = store.get_or_issue_download_token(dl_job_id)
thumb_id = "ci-thumb-{job_id[:8]}"
auth.set(f"clipsave:thumb:{{thumb_id}}", "https://i.ytimg.com/vi/abc/hqdefault.jpg", ex=120)
store.record_dead_letter(
    job_id="ci-dlq-{job_id[:8]}",
    platform="Public Link",
    job_type="video",
    error_type="NetworkError",
    message="ci ttl check",
)
block_url(auth, url="https://example.com/ci-ttl-check", ttl_seconds=120)
try:
    assert signed_dl
    for pattern in (
        "clipsave:job:*",
        "clipsave:dl:*",
        "clipsave:thumb:*",
        "clipsave:rl:*",
        "clipsave:dlq:*",
        "clipsave:block:*",
    ):
        matched = list(auth.scan_iter(match=pattern, count=100))
        assert matched, f"Expected keys matching {{pattern}}"
        for k in matched:
            assert auth.ttl(k) > 0, f"Key {{k!r}} missing TTL"
finally:
    auth.delete(
        store._job_key(dl_job_id),
        f"clipsave:thumb:{{thumb_id}}",
        "clipsave:dlq:ci-dlq-{job_id[:8]}",
    )
    for k in auth.scan_iter("clipsave:dl:*"):
        if dl_job_id.encode() in (auth.get(k) or b""):
            auth.delete(k)
    unblock_url(auth, url="https://example.com/ci-ttl-check")
print("REDIS_TTLS_OK")
"""
        ttl_proc = _compose_exec("api", ["python", "-c", ttl_script], check=True)
        assert "REDIS_TTLS_OK" in ttl_proc.stdout

    def test_api_ignores_spoofed_x_forwarded_for_from_untrusted_source(self) -> None:
        # Clear any prior test rate-limit keys before/after so fullstack E2E starts clean
        cleanup = (
            "import redis, os; "
            "r = redis.Redis.from_url(os.environ['CLIPSAVE_REDIS_URL']); "
            "[r.delete(k) for k in r.scan_iter('clipsave:rl:*')]"
        )
        _compose_exec("api", ["python", "-c", cleanup], check=True)
        try:
            for spoof_ip in ("198.51.100.250", "198.51.100.251"):
                resp = httpx.post(
                    "http://127.0.0.1:8000/api/info",
                    json={"url": "file:///etc/passwd"},
                    headers={"X-Forwarded-For": spoof_ip},
                    timeout=5.0,
                )
                assert resp.status_code == 400
                time.sleep(0.05)

            verify_script = (
                "import os, redis; "
                "from clipsave.config import Settings; "
                "from clipsave.api.rate_limit import _client_bucket_key; "
                "cfg = Settings.from_env(); "
                "r = redis.Redis.from_url(cfg.redis_url); "
                "k1 = _client_bucket_key('198.51.100.250', cfg.signing_secret, scope='info'); "
                "k2 = _client_bucket_key('198.51.100.251', cfg.signing_secret, scope='info'); "
                "assert not r.exists(k1); "
                "assert not r.exists(k2); "
                "ip_keys = list(r.scan_iter('clipsave:rl:info:ip:*')); "
                "assert len(ip_keys) == 1 and int(r.get(ip_keys[0])) == 2; "
                "print('XFF_SPOOF_IGNORED_OK')"
            )
            proc = _compose_exec("api", ["python", "-c", verify_script], check=True)
            assert "XFF_SPOOF_IGNORED_OK" in proc.stdout
        finally:
            _compose_exec("api", ["python", "-c", cleanup], check=True)
