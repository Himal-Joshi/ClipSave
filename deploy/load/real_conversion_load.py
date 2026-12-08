"""Real-job CI load test pushing concurrent ffmpeg conversions through Compose."""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx


def _docker_bin() -> str:
    return shutil.which("docker") or "docker"


def _compose_exec(
    service: str, cmd: list[str], *, check: bool = True
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603  # nosec B603
        [_docker_bin(), "compose", "exec", "-T", service, *cmd],
        capture_output=True,
        text=True,
        timeout=60,
        shell=False,
        check=False,
    )
    if check and proc.returncode != 0:
        raise AssertionError(
            f"docker compose exec {service} failed: {proc.stdout}\n{proc.stderr}"
        )
    return proc


def _generate_sample_mp4() -> bytes:
    proc = subprocess.run(  # noqa: S603  # nosec B603
        [
            _docker_bin(),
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
    if len(proc.stdout) < 1000:
        raise AssertionError("Failed to generate valid MP4 sample fixture")
    return proc.stdout


def main() -> int:
    api_base = os.environ.get("CLIPSAVE_LOAD_API_URL", "http://127.0.0.1:8000").rstrip("/")
    total_jobs = int(os.environ.get("CLIPSAVE_LOAD_TOTAL_JOBS", "30"))
    formats = ("mp3", "gif", "ogg")
    sample_mp4 = _generate_sample_mp4()

    # Clear rate limits & saturate offline queue slightly to guarantee 503 backpressure triggers
    _compose_exec(
        "api",
        [
            "python",
            "-c",
            "import os, redis; r=redis.Redis.from_url(os.environ['CLIPSAVE_REDIS_URL']); "
            "[r.delete(k) for k in r.scan_iter('clipsave:rl:*')]",
        ],
    )

    stats = {
        "accepted_202": 0,
        "backpressure_503": 0,
        "unexpected_errors": 0,
    }
    job_ids: list[str] = []

    def _submit_with_retry(idx: int) -> tuple[str, int]:
        fmt = formats[idx % len(formats)]
        local_503 = 0
        with httpx.Client(base_url=api_base, timeout=20.0) as client:
            for attempt in range(40):
                resp = client.post(
                    "/api/uploads",
                    files={"file": (f"load_{idx}.mp4", sample_mp4, "video/mp4")},
                    data={
                        "target_format": fmt,
                        "bitrate": "128",
                        "turnstile_token": "XXXX.DUMMY.TOKEN.XXXX",
                    },
                )
                if resp.status_code == 202:
                    return str(resp.json()["job_id"]), local_503
                if resp.status_code == 503:
                    local_503 += 1
                    time.sleep(0.15 + (attempt % 4) * 0.05)
                    continue
                raise AssertionError(
                    f"Unexpected status {resp.status_code} on upload #{idx}: {resp.text[:200]}"
                )
        raise AssertionError(f"Upload #{idx} never left backpressure after retries")

    # Burst 24 concurrent threads at once so > max_queued_jobs (5) triggers 503 backpressure
    with ThreadPoolExecutor(max_workers=24) as pool:
        futures = [pool.submit(_submit_with_retry, i) for i in range(total_jobs)]
        for fut in as_completed(futures):
            try:
                jid, bp_hits = fut.result()
                job_ids.append(jid)
                stats["accepted_202"] += 1
                stats["backpressure_503"] += bp_hits
            except Exception as exc:
                stats["unexpected_errors"] += 1
                print(f"LOAD_ERROR: {exc}", file=sys.stderr)

    assert stats["unexpected_errors"] == 0, f"Load test saw unexpected errors: {stats}"
    assert stats["accepted_202"] == total_jobs, f"Expected {total_jobs} jobs, got {stats}"
    assert stats["backpressure_503"] >= 1, (
        "Expected queue backpressure (503) to trigger under burst load!"
    )

    # Drain and download all converted artifacts
    downloaded = 0
    with httpx.Client(base_url=api_base, timeout=20.0) as client:
        deadline = time.monotonic() + 120.0
        pending = list(job_ids)
        while pending and time.monotonic() < deadline:
            next_pending: list[str] = []
            for jid in pending:
                st = client.get(f"/api/jobs/{jid}").json()
                if st["status"] == "done":
                    dl = client.get(st["download_url"])
                    assert dl.status_code == 200 and len(dl.content) > 100
                    downloaded += 1
                elif st["status"] == "failed":
                    raise AssertionError(f"Conversion job {jid} failed: {st}")
                else:
                    next_pending.append(jid)
            pending = next_pending
            if pending:
                time.sleep(0.3)
        assert not pending, f"Timed out waiting for {len(pending)} jobs: {pending[:5]}"

    # Check container memory limits via docker stats
    stats_out = subprocess.check_output(  # noqa: S603  # nosec B603
        [
            _docker_bin(),
            "stats",
            "--no-stream",
            "--format",
            "{{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}",
        ],
        text=True,
        shell=False,
    )
    print("DOCKER_STATS:\n" + stats_out.strip())
    for line in stats_out.strip().splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[2].endswith("%"):
            pct = float(parts[2].rstrip("%"))
            assert pct < 90.0, f"Container {parts[0]} exceeded safe memory bound: {line}"

    # Verify zero leftover child processes and zero leftover temp/job files in both workers
    # Allow brief grace window for FastAPI StreamingResponse finally cleanup to unlink the final job
    leftover_script = """
import time
from pathlib import Path

for _ in range(10):
    leftover_procs = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                comm = (entry / "comm").read_text().strip()
                if comm in ("ffmpeg", "ffprobe", "_job_runner", "yt-dlp"):
                    leftover_procs.append((entry.name, comm))
            except OSError:
                pass
    job_root = Path("/var/lib/clipsave/jobs")
    leftover_files = [str(p) for p in job_root.iterdir()] if job_root.exists() else []
    if not leftover_procs and not leftover_files:
        break
    time.sleep(0.5)

print("PROCS=" + repr(leftover_procs) + " FILES=" + repr(leftover_files))
assert not leftover_procs, f"Leftover child processes found: {leftover_procs}"
assert not leftover_files, f"Leftover temp job files found: {leftover_files}"
"""
    _compose_exec("worker-offline", ["python", "-c", leftover_script], check=True)
    _compose_exec("worker", ["python", "-c", leftover_script], check=True)

    print(
        json.dumps(
            {
                "real_conversions_completed": downloaded,
                "backpressure_503_triggers": stats["backpressure_503"],
                "leftover_processes": 0,
                "leftover_job_files": 0,
            }
        )
    )
    print("REAL_CONVERSION_LOAD_TEST_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
