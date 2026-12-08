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
        store._job_key("{job_id}"),
        f"clipsave:thumb:{{thumb_id}}",
        "clipsave:dlq:ci-dlq-{job_id[:8]}",
    )
    store.finalize_download_cleanup("{job_id}", "unused", str(store._job_dir("{job_id}")))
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

    def test_egress_proxy_restricts_ports_to_80_and_443_only(self) -> None:
        script = """
import os, httpx
proxy = os.environ["CLIPSAVE_EGRESS_PROXY_URL"]
with httpx.Client(proxy=proxy, timeout=8.0) as client:
    for blocked in (
        "http://example.com:8080/",
        "https://example.com:8443/",
        "http://example.com:22/",
        "https://example.com:25/",
    ):
        try:
            r = client.get(blocked)
            assert r.status_code in (403, 502), f"{blocked} unexpectedly allowed: {r.status_code}"
        except httpx.HTTPError:
            pass
print("PORT_ALLOWLIST_80_443_OK")
"""
        proc = _compose_exec("worker", ["python", "-c", script], check=True)
        assert "PORT_ALLOWLIST_80_443_OK" in proc.stdout

    def test_offline_worker_has_no_network_and_processes_upload(self) -> None:
        # 1. Prove worker-offline cannot reach egress-proxy, external internet, metadata, or API
        iso_script = """
import socket
for target in (
    ("egress-proxy", 4750),
    ("1.1.1.1", 443),
    ("169.254.169.254", 80),
    ("127.0.0.1", 8000),
):
    s = socket.socket()
    s.settimeout(2)
    try:
        s.connect(target)
        raise AssertionError(f"worker-offline reached disallowed target {target}")
    except OSError:
        pass
    finally:
        s.close()
print("OFFLINE_WORKER_ISOLATED_OK")
"""
        proc = _compose_exec("worker-offline", ["python", "-c", iso_script], check=True)
        assert "OFFLINE_WORKER_ISOLATED_OK" in proc.stdout

        # 2. Prove live /usr/bin/ffprobe + magic validation in worker-offline rejects bad files
        mal_script = """
import tempfile
from pathlib import Path
from clipsave.exceptions import ValidationError
from clipsave.media_safety import probe_media_safely, validate_magic_and_scan_polyglot

with tempfile.TemporaryDirectory() as d:
    p = Path(d)
    f1 = p / "evil.mp4"
    f1.write_text("#EXTM3U\\nfile:///etc/passwd\\n")
    for fn in (
        lambda: validate_magic_and_scan_polyglot(f1, expected_ext="mp4", max_bytes=10_000_000),
        lambda: probe_media_safely(
            f1,
            forced_format="mov,mp4,m4a,3gp,3g2,mj2",
            ffprobe_bin="/usr/bin/ffprobe",
            max_duration_seconds=300,
            max_width=3840,
            max_height=2160,
            max_filesize_bytes=10_000_000,
        ),
    ):
        try:
            fn()
            raise AssertionError("Expected ValidationError for m3u8")
        except ValidationError:
            pass
print("MALICIOUS_PROBE_OK")
"""
        mal_proc = _compose_exec("worker-offline", ["python", "-c", mal_script], check=True)
        assert "MALICIOUS_PROBE_OK" in mal_proc.stdout

        # 3. E2E POST /api/uploads -> worker-offline MP3 extraction -> download & cleanup
        docker_bin = shutil.which("docker") or "docker"
        gen = subprocess.run(  # noqa: S603  # nosec B603
            [
                docker_bin,
                "compose",
                "exec",
                "-T",
                "worker-offline",
                "/usr/bin/ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=1:size=160x120:rate=10",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-movflags",
                "frag_keyframe+empty_moov",
                "-f",
                "mp4",
                "pipe:1",
            ],
            capture_output=True,
            timeout=30,
            shell=False,
            check=True,
        )
        mp4_bytes = gen.stdout
        assert len(mp4_bytes) > 1000

        cleanup = (
            "import redis, os; "
            "r = redis.Redis.from_url(os.environ['CLIPSAVE_REDIS_URL']); "
            "[r.delete(k) for k in r.scan_iter('clipsave:rl:*')]"
        )
        _compose_exec("api", ["python", "-c", cleanup], check=True)
        try:
            up_resp = httpx.post(
                "http://127.0.0.1:8000/api/uploads",
                files={"file": ("sample.mp4", mp4_bytes, "video/mp4")},
                data={
                    "target_format": "mp3",
                    "bitrate": "128",
                    "turnstile_token": "XXXX.DUMMY.TOKEN.XXXX",
                },
                timeout=20.0,
            )
            assert up_resp.status_code == 202, up_resp.text
            job_id = up_resp.json()["job_id"]

            dl_url = None
            for _ in range(30):
                st = httpx.get(f"http://127.0.0.1:8000/api/jobs/{job_id}", timeout=5.0).json()
                if st["status"] == "done":
                    dl_url = st["download_url"]
                    break
                assert st["status"] != "failed", f"Upload job failed: {st}"
                time.sleep(0.5)
            assert dl_url, "Upload conversion job did not complete in time"

            dl_resp = httpx.get(f"http://127.0.0.1:8000{dl_url}", timeout=10.0)
            assert dl_resp.status_code == 200
            assert dl_resp.content.startswith(b"ID3") or len(dl_resp.content) > 500
        finally:
            _compose_exec("api", ["python", "-c", cleanup], check=True)

    def test_online_worker_never_runs_ffmpeg_and_routes_conversions_offline(self) -> None:
        # Prove online worker container rejects convert_local_file / extract_audio locally
        guard_script = """
import tempfile
from pathlib import Path
from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import SecurityError

cfg = Settings.from_env()
assert cfg.process_role == "worker"
eng = MediaEngine(settings=cfg)
with tempfile.TemporaryDirectory() as d:
    p = Path(d) / "in.mp4"
    p.write_bytes(b"\\x00\\x00\\x00\\x18ftypmp42" + b"\\x00" * 64)
    try:
        eng.convert_local_file(
            input_path=p, input_ext="mp4", target_format="gif", output_dir=Path(d)
        )
        raise AssertionError("Online worker unexpectedly permitted convert_local_file!")
    except SecurityError:
        pass
print("ONLINE_CONVERSION_GUARD_OK")
"""
        proc = _compose_exec("worker", ["python", "-c", guard_script], check=True)
        assert "ONLINE_CONVERSION_GUARD_OK" in proc.stdout

        # Stage raw MP4 into a shared job directory via online worker, enqueue to clipsave-convert,
        # and verify offline worker produces the GIF and removes intermediate staged files.
        redis_pw = os.environ["CLIPSAVE_REDIS_PASSWORD"]
        stage_script = f"""
import json, redis
from pathlib import Path
from rq import Queue
from clipsave.config import Settings
from clipsave.worker.jobs import JobStore, execute_offline_conversion_job

cfg = Settings.from_env()
conn = redis.Redis.from_url("redis://:{redis_pw}@redis:6379/0")
store = JobStore(conn, cfg)
job_id = store.create_job(platform="Public Link", job_type="video")
stage_dir = cfg.job_storage_dir / job_id / "staged"
stage_dir.mkdir(parents=True, exist_ok=True)
import subprocess
raw_mp4 = stage_dir / "staged_raw.mp4"
# Generate valid test MP4 stream bytes to simulate online fetch result
subprocess.run([
    "/usr/bin/ffmpeg", "-v", "error", "-y",
    "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=10",
    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(raw_mp4)
], check=True)
q = Queue(cfg.rq_convert_queue_name, connection=conn)
q.enqueue(
    execute_offline_conversion_job,
    kwargs={{
        "job_id": job_id,
        "job_type": "video",
        "mode": "offline_convert",
        "target_format": "gif",
        "start_seconds": 0.0,
        "end_seconds": 0.5,
        "input_path": str(raw_mp4),
        "input_ext": "mp4",
        "title": "split_arch_gif",
        "platform": "Public Link",
    }},
    job_id=f"{{job_id}}_convert",
)
print(job_id)
"""
        # Stage producer from API container (proving worker-offline converts it)
        st_proc = _compose_exec("api", ["python", "-c", stage_script], check=True)
        job_id = st_proc.stdout.strip().splitlines()[-1]

        dl_url = None
        for _ in range(30):
            st = httpx.get(f"http://127.0.0.1:8000/api/jobs/{job_id}", timeout=5.0).json()
            if st["status"] == "done":
                dl_url = st["download_url"]
                break
            assert st["status"] != "failed", f"Offline conversion job failed: {st}"
            time.sleep(0.3)
        assert dl_url, "Offline GIF conversion did not finish"

        dl_resp = httpx.get(f"http://127.0.0.1:8000{dl_url}", timeout=10.0)
        assert dl_resp.status_code == 200 and dl_resp.content.startswith(b"GIF89a")

    def test_offline_worker_minimal_env_mount_and_seccomp_hardening(self) -> None:
        script = """
import json, os, pathlib, tempfile
from pathlib import Path
from clipsave.media_safety import build_minimal_media_subprocess_env, probe_media_safely

# 1. Container isolation invariants: CapEff == 0, NoNewPrivs == 1, no proxy/signing secrets
status_txt = Path("/proc/self/status").read_text()
assert "NoNewPrivs:\\t1" in status_txt, status_txt
assert "CapEff:\\t0000000000000000" in status_txt, status_txt
for forbidden_env in (
    "CLIPSAVE_SIGNING_SECRET",
    "CLIPSAVE_TURNSTILE_SECRET",
    "CLIPSAVE_EGRESS_PROXY_URL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
):
    assert forbidden_env not in os.environ, f"Forbidden env in worker-offline: {forbidden_env}"
assert "/app/downloads" not in Path("/proc/mounts").read_text(), (
    "Unexpected /app/downloads mount on worker-offline"
)
assert not os.access("/app/downloads", os.W_OK), "/app/downloads unexpectedly writable!"

# Root filesystem is read-only
try:
    Path("/etc/clipsave_rw_probe").write_text("fail")
    raise AssertionError("worker-offline rootfs unexpectedly writable!")
except OSError:
    pass

# 2. Subprocess env passed to real ffprobe & real /usr/bin/env contains ZERO secrets
import subprocess as sp
with tempfile.TemporaryDirectory() as d:
    p = Path(d)
    sample = p / "in.mp4"
    sp.run(
        [
            "/usr/bin/ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=10",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(sample),
        ],
        check=True,
    )
    captured_envs = []
    real_run = sp.run
    def _spy_run(*args, **kwargs):
        if "env" in kwargs and kwargs["env"] is not None:
            captured_envs.append(dict(kwargs["env"]))
        return real_run(*args, **kwargs)
    sp.run = _spy_run
    try:
        probed = probe_media_safely(
            sample,
            forced_format="mov,mp4,m4a,3gp,3g2,mj2",
            ffprobe_bin="/usr/bin/ffprobe",
            max_duration_seconds=300,
            max_width=3840,
            max_height=2160,
            max_filesize_bytes=10_000_000,
        )
        assert probed.has_video
    finally:
        sp.run = real_run
    assert len(captured_envs) == 1
    env_out = real_run(
        ["/usr/bin/env"],
        env=build_minimal_media_subprocess_env(work_dir=p, ffmpeg_bin="/usr/bin/ffprobe"),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    dumped = dict(line.split("=", 1) for line in env_out.splitlines() if "=" in line)
    for child_env in (captured_envs[0], dumped):
        for k, v in child_env.items():
            assert not k.startswith("CLIPSAVE_"), f"Leaked {k} into ffprobe subprocess!"
            assert (
                "REDIS" not in k.upper()
                and "SECRET" not in k.upper()
                and "PROXY" not in k.upper()
            )
            pw = os.environ.get("CLIPSAVE_REDIS_PASSWORD", "")
            assert not pw or pw not in v
print("OFFLINE_SUBPROCESS_ENV_ISOLATION_OK")
"""
        proc = _compose_exec("worker-offline", ["python", "-c", script], check=True)
        assert "OFFLINE_SUBPROCESS_ENV_ISOLATION_OK" in proc.stdout
