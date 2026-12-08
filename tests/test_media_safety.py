"""Unit, conversion, architecture-split, env-isolation, and malicious-input tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404
import sys
import zipfile
from pathlib import Path

import fakeredis
import pytest

from clipsave.config import Settings
from clipsave.engine import DownloadResult, MediaEngine
from clipsave.exceptions import SecurityError, ValidationError
from clipsave.media_safety import (
    build_minimal_media_subprocess_env,
    build_safe_ffmpeg_command,
    inspect_probe_payload,
    package_safe_zip,
    probe_media_safely,
    validate_magic_and_scan_polyglot,
)
from clipsave.worker.jobs import JobStore, execute_media_job, execute_offline_conversion_job

_TINY_MP4_FTYP = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + (b"\x00" * 64)


def test_malicious_m3u8_file_etc_passwd_rejected(tmp_path: Path) -> None:
    m3u8_local = tmp_path / "evil_local.mp4"
    m3u8_local.write_text("#EXTM3U\n#EXTINF:5,\nfile:///etc/passwd\n", encoding="utf-8")
    with pytest.raises(ValidationError, match=r"playlist|magic|text"):
        validate_magic_and_scan_polyglot(m3u8_local, expected_ext="mp4", max_bytes=10_000_000)


def test_malicious_m3u8_metadata_ip_rejected(tmp_path: Path) -> None:
    m3u8_meta = tmp_path / "evil_meta.mkv"
    m3u8_meta.write_text(
        '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="http://169.254.169.254/latest/meta-data/"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        validate_magic_and_scan_polyglot(m3u8_meta, expected_ext="mkv", max_bytes=10_000_000)


def test_malicious_ffmpeg_concat_list_rejected(tmp_path: Path) -> None:
    concat_file = tmp_path / "concat.mp4"
    concat_file.write_text("ffconcat version 1.0\nfile /etc/passwd\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        validate_magic_and_scan_polyglot(concat_file, expected_ext="mp4", max_bytes=10_000_000)


def test_malicious_fake_extension_rejected(tmp_path: Path) -> None:
    fake_png = tmp_path / "fake.mp4"
    fake_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    with pytest.raises(ValidationError):
        validate_magic_and_scan_polyglot(fake_png, expected_ext="mp4", max_bytes=10_000_000)

    fake_zip = tmp_path / "archive.mp3"
    fake_zip.write_bytes(b"PK\x03\x04" + b"\x00" * 64)
    with pytest.raises(ValidationError):
        validate_magic_and_scan_polyglot(fake_zip, expected_ext="mp3", max_bytes=10_000_000)


def test_malicious_polyglot_payload_rejected(tmp_path: Path) -> None:
    polyglot = tmp_path / "polyglot.mp4"
    polyglot.write_bytes(
        _TINY_MP4_FTYP
        + (b"\x00" * 2048)
        + b"\n#EXTM3U\nfile:///etc/passwd\nPK\x05\x06"
        + b"\x00" * 18
    )
    with pytest.raises(ValidationError, match="polyglot"):
        validate_magic_and_scan_polyglot(polyglot, expected_ext="mp4", max_bytes=10_000_000)


def test_malicious_oversized_upload_rejected(tmp_path: Path) -> None:
    oversized = tmp_path / "huge.mp4"
    oversized.write_bytes(_TINY_MP4_FTYP + b"\x00" * 2048)
    with pytest.raises(ValidationError, match="exceeds"):
        validate_magic_and_scan_polyglot(oversized, expected_ext="mp4", max_bytes=1024)


def test_malicious_decompression_bomb_rejected() -> None:
    base_ok = {
        "format": {
            "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
            "duration": "12.0",
            "size": "1024",
            "bit_rate": "500000",
        },
        "streams": [
            {"codec_type": "video", "width": 1280, "height": 720, "r_frame_rate": "30/1"},
            {"codec_type": "audio"},
        ],
    }
    probed = inspect_probe_payload(
        base_ok,
        forced_format="mov,mp4,m4a,3gp,3g2,mj2",
        max_duration_seconds=3600,
        max_width=3840,
        max_height=2160,
        max_filesize_bytes=100_000_000,
    )
    assert probed.has_video and probed.has_audio

    bomb_res = {
        "format": {"format_name": "matroska,webm", "duration": "2.0"},
        "streams": [
            {"codec_type": "video", "width": 16384, "height": 16384, "r_frame_rate": "30/1"}
        ],
    }
    with pytest.raises(ValidationError, match="resolution"):
        inspect_probe_payload(
            bomb_res,
            forced_format="matroska,webm",
            max_duration_seconds=3600,
            max_width=3840,
            max_height=2160,
            max_filesize_bytes=100_000_000,
        )

    bomb_fps = {
        "format": {"format_name": "gif", "duration": "1.0"},
        "streams": [
            {"codec_type": "video", "width": 320, "height": 240, "r_frame_rate": "10000/1"}
        ],
    }
    with pytest.raises(ValidationError, match="frame rate"):
        inspect_probe_payload(
            bomb_fps,
            forced_format="gif",
            max_duration_seconds=3600,
            max_width=3840,
            max_height=2160,
            max_filesize_bytes=100_000_000,
        )

    data_stream = {
        "format": {"format_name": "matroska,webm", "duration": "5.0"},
        "streams": [
            {"codec_type": "video", "width": 640, "height": 480, "r_frame_rate": "24/1"},
            {"codec_type": "attachment"},
        ],
    }
    with pytest.raises(ValidationError, match="attachment"):
        inspect_probe_payload(
            data_stream,
            forced_format="matroska,webm",
            max_duration_seconds=3600,
            max_width=3840,
            max_height=2160,
            max_filesize_bytes=100_000_000,
        )

    hls_demuxer = {
        "format": {"format_name": "hls,applehttp", "duration": "5.0"},
        "streams": [{"codec_type": "video", "width": 640, "height": 480, "r_frame_rate": "24/1"}],
    }
    with pytest.raises(ValidationError, match="Playlist"):
        inspect_probe_payload(
            hls_demuxer,
            forced_format="mov,mp4,m4a,3gp,3g2,mj2",
            max_duration_seconds=3600,
            max_width=3840,
            max_height=2160,
            max_filesize_bytes=100_000_000,
        )


def test_build_safe_ffmpeg_command_enforces_whitelist_and_no_interpolation(tmp_path: Path) -> None:
    cmd = build_safe_ffmpeg_command(
        ffmpeg_bin="/usr/bin/ffmpeg",
        input_path=tmp_path / "in.mp4",
        forced_input_format="mov,mp4,m4a,3gp,3g2,mj2",
        output_path=tmp_path / "out.webm",
        target_format="webm",
        max_filesize_bytes=50_000_000,
        max_duration_seconds=1800,
        start_seconds=1.5,
        end_seconds=5.5,
        target_size_mb=10,
        probed_duration=4.0,
    )
    assert cmd[0] == "/usr/bin/ffmpeg"
    pw_idx = cmd.index("-protocol_whitelist")
    assert cmd[pw_idx + 1] == "file,pipe"
    assert cmd[cmd.index("-map_metadata") + 1] == "-1"
    assert "-fs" in cmd and "50000000" in cmd
    assert cmd[cmd.index("-f") + 1] == "mov,mp4,m4a,3gp,3g2,mj2"

    with pytest.raises(ValidationError, match="exceeds"):
        build_safe_ffmpeg_command(
            ffmpeg_bin="/usr/bin/ffmpeg",
            input_path=tmp_path / "in.mp4",
            forced_input_format="mov,mp4,m4a,3gp,3g2,mj2",
            output_path=tmp_path / "out.mp4",
            target_format="mp4",
            max_filesize_bytes=50_000_000,
            max_duration_seconds=60,
            start_seconds=0.0,
            end_seconds=120.0,
        )


def test_malicious_path_traversal_filename_rejected(tmp_path: Path) -> None:
    src1 = tmp_path / "a.mp4"
    src2 = tmp_path / "b.mp3"
    src1.write_bytes(b"MP4DATA" * 10)
    src2.write_bytes(b"MP3DATA" * 10)

    out_zip = tmp_path / "bundle.zip"
    package_safe_zip(
        [
            ("../../etc/passwd", src1),
            ("..\\..\\Windows\\System32\\cmd.exe", src2),
        ],
        out_zip,
        max_items=5,
        max_total_bytes=100_000,
    )
    with zipfile.ZipFile(out_zip, "r") as zf:
        names = zf.namelist()
        assert len(names) == 2
        for name in names:
            assert "/" not in name and "\\" not in name and ".." not in name
        assert names == ["passwd.mp4", "cmd.mp3"]

    with pytest.raises(ValidationError, match="count"):
        package_safe_zip(
            [("a", src1), ("b", src2)],
            tmp_path / "too_many.zip",
            max_items=1,
            max_total_bytes=100_000,
        )

    with pytest.raises(SecurityError, match="size"):
        package_safe_zip(
            [("a", src1)],
            tmp_path / "too_big.zip",
            max_items=5,
            max_total_bytes=10,
        )


def test_online_worker_never_runs_ffmpeg_and_routes_conversions_offline(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("CLIPSAVE_ENV", "development")
    monkeypatch.setenv("CLIPSAVE_SERVER_MODE", "0")
    monkeypatch.setenv("CLIPSAVE_PROCESS_ROLE", "worker")
    monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
    monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("CLIPSAVE_EGRESS_PROXY_URL", "http://egress-proxy:4750")
    monkeypatch.setenv("CLIPSAVE_SIGNING_SECRET", "S" * 48)
    monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)

    online_cfg = Settings.from_env()
    online_engine = MediaEngine(settings=online_cfg)
    sample = tmp_path / "in.mp4"
    sample.write_bytes(_TINY_MP4_FTYP)

    # Attempting to call conversion on online worker must fail closed.
    with pytest.raises(SecurityError, match="Online worker"):
        online_engine.convert_local_file(
            input_path=sample,
            input_ext="mp4",
            target_format="mp3",
            output_dir=tmp_path / "out",
        )
    with pytest.raises(SecurityError, match="Online worker"):
        online_engine.extract_audio("https://example.com/a.mp4")

    # End-to-end 2-stage pipeline proof: fetch runs on online worker (NO ffmpeg call),
    # then offline conversion executes on clipsave-convert queue.
    redis = fakeredis.FakeRedis()
    store = JobStore(redis, online_cfg)
    ffmpeg_calls: list[list[str]] = []

    class FetchOnlyOnlineEngine(MediaEngine):
        def fetch_stage_source(self, *, url: str, stage_dir: Path, **kwargs: object):
            stage_dir.mkdir(parents=True, exist_ok=True)
            staged = stage_dir / "staged_raw.mp4"
            staged.write_bytes(_TINY_MP4_FTYP)
            return {
                "platform": "Public Link",
                "title": "clip",
                "staged_path": str(staged),
                "staged_ext": "mp4",
            }

        def convert_local_file(self, *args: object, **kwargs: object) -> DownloadResult:
            ffmpeg_calls.append(["online-convert-should-never-run"])
            raise AssertionError("Online worker attempted ffmpeg conversion!")

    class FakeConvertQueue:
        def __init__(self) -> None:
            self.items: list[dict[str, object]] = []

        def enqueue(self, func: object, **kw: object) -> None:
            self.items.append({"func": func, **kw})

    convert_q = FakeConvertQueue()
    job_id = store.create_job(platform="Public Link", job_type="video")
    execute_media_job(
        job_id=job_id,
        url="https://example.com/clip.mp4",
        job_type="video",
        target_format="gif",
        start_seconds=0.0,
        end_seconds=2.0,
        redis_client=redis,
        settings=online_cfg,
        engine=FetchOnlyOnlineEngine(settings=online_cfg),
        offline_queue=convert_q,
        use_subprocess_isolation=False,
    )
    assert ffmpeg_calls == []
    assert len(convert_q.items) == 1
    assert convert_q.items[0]["func"] is execute_offline_conversion_job
    rec = store.get_job(job_id)
    assert rec["status"] == "processing" and rec["progress"] == 50

    # Verify offline stage consumes staged artifact, runs conversion, and deletes staged raw file
    monkeypatch.setenv("CLIPSAVE_PROCESS_ROLE", "worker-offline")
    monkeypatch.delenv("CLIPSAVE_EGRESS_PROXY_URL", raising=False)
    off_cfg = Settings.from_env()

    class OfflineEngine(MediaEngine):
        def convert_local_file(
            self, *, input_path: Path, output_dir: Path, target_format: str, **kw: object
        ) -> DownloadResult:
            assert input_path.exists()
            out = output_dir / f"clip.{target_format}"
            out.write_bytes(b"GIF89aFAKEGIF")
            return DownloadResult(
                platform="Public Link", title="clip", output_path=out, size_bytes=out.stat().st_size
            )

    off_kwargs = dict(convert_q.items[0]["kwargs"])  # type: ignore[arg-type]
    execute_offline_conversion_job(
        **off_kwargs,  # type: ignore[arg-type]
        redis_client=redis,
        settings=off_cfg,
        engine=OfflineEngine(settings=off_cfg),
        use_subprocess_isolation=False,
    )
    done_rec = store.get_job(job_id)
    assert done_rec["status"] == "done"
    assert not (online_cfg.job_storage_dir / job_id / "staged").exists()


def test_ffmpeg_and_ffprobe_subprocess_env_contains_zero_secrets(
    tmp_path: Path, monkeypatch
) -> None:
    secret_env = {
        "CLIPSAVE_REDIS_PASSWORD": "super-secret-redis-password",
        "CLIPSAVE_REDIS_URL": "redis://:super-secret-redis-password@redis:6379/0",
        "CLIPSAVE_SIGNING_SECRET": "super-secret-hmac-signing-key-value",
        "CLIPSAVE_TURNSTILE_SECRET": "super-secret-turnstile-value",
        "CLIPSAVE_EGRESS_PROXY_URL": "http://proxyuser:proxypass@egress-proxy:4750",
        "HTTP_PROXY": "http://proxyuser:proxypass@egress-proxy:4750",
        "HTTPS_PROXY": "http://proxyuser:proxypass@egress-proxy:4750",
        "AWS_SECRET_ACCESS_KEY": "aws-secret-should-not-leak",
    }
    for k, v in secret_env.items():
        monkeypatch.setenv(k, v)

    work_dir = tmp_path / "job123"
    work_dir.mkdir()
    dumped = build_minimal_media_subprocess_env(work_dir=work_dir)
    for forbidden_key in secret_env:
        assert forbidden_key not in dumped
    assert dumped["HOME"] == str(work_dir.resolve())
    assert dumped["TMP"] == str(work_dir.resolve())

    # Also prove real child Python process invoked through probe_media_safely sees zero secrets
    env_dump_file = tmp_path / "child_env.json"
    spy_script = tmp_path / "spy_ffprobe.py"
    spy_script.write_text(
        f"""import json, os, sys
json.dump(dict(os.environ), open({str(env_dump_file)!r}, "w"))
print(json.dumps({{
    "format": {{
        "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
        "duration": "2.0",
        "size": "128",
        "bit_rate": "64000",
    }},
    "streams": [{{"codec_type": "video", "width": 320, "height": 240, "r_frame_rate": "15/1"}}]
}}))
""",
        encoding="utf-8",
    )
    if os.name == "nt":
        wrapper = tmp_path / "ffprobe.bat"
        wrapper.write_text(f'@"{sys.executable}" "{spy_script}" %*\r\n', encoding="utf-8")
    else:
        wrapper = tmp_path / "ffprobe"
        wrapper.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{spy_script}" "$@"\n', encoding="utf-8"
        )
        wrapper.chmod(0o755)

    sample = work_dir / "sample.mp4"
    sample.write_bytes(_TINY_MP4_FTYP)
    probe_media_safely(
        sample,
        forced_format="mov,mp4,m4a,3gp,3g2,mj2",
        ffprobe_bin=str(wrapper),
        max_duration_seconds=300,
        max_width=3840,
        max_height=2160,
        max_filesize_bytes=10_000_000,
    )
    child_env = json.loads(env_dump_file.read_text(encoding="utf-8"))
    for bad_key, bad_val in secret_env.items():
        assert bad_key not in child_env, f"Secret env key {bad_key} leaked into child subprocess!"
        assert all(bad_val not in str(v) for v in child_env.values())


def _find_local_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    candidate = Path(sys.executable).parent / (
        "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    )
    return str(candidate) if candidate.is_file() else None


@pytest.mark.skipif(_find_local_ffmpeg() is None, reason="Requires ffmpeg binary")
def test_real_ffmpeg_valid_conversions_and_malicious_probe_rejections(
    tmp_path: Path, monkeypatch
) -> None:
    ffmpeg_bin = _find_local_ffmpeg()
    assert ffmpeg_bin is not None
    src_mp4 = tmp_path / "fixture.mp4"
    proc = subprocess.run(  # noqa: S603  # nosec B603
        [
            ffmpeg_bin,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=2:size=320x240:rate=15",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(src_mp4),
        ],
        capture_output=True,
        timeout=20,
        shell=False,
        check=False,
    )
    assert proc.returncode == 0 and src_mp4.exists()

    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        probed = probe_media_safely(
            src_mp4,
            forced_format="mov,mp4,m4a,3gp,3g2,mj2",
            ffprobe_bin=ffprobe_bin,
            max_duration_seconds=3600,
            max_width=3840,
            max_height=2160,
            max_filesize_bytes=100_000_000,
        )
        assert probed.has_video and probed.has_audio

        evil = tmp_path / "evil.mp4"
        evil.write_text("#EXTM3U\nfile:///etc/passwd\n", encoding="utf-8")
        with pytest.raises(ValidationError):
            probe_media_safely(
                evil,
                forced_format="mov,mp4,m4a,3gp,3g2,mj2",
                ffprobe_bin=ffprobe_bin,
                max_duration_seconds=3600,
                max_width=3840,
                max_height=2160,
                max_filesize_bytes=100_000_000,
            )

    monkeypatch.setenv("CLIPSAVE_ENV", "development")
    monkeypatch.setenv("CLIPSAVE_SERVER_MODE", "0")
    monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
    monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("CLIPSAVE_FFMPEG_PATH", str(Path(ffmpeg_bin).resolve()))
    cfg = Settings.from_env()
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    if not ffprobe_bin:
        from clipsave.media_safety import ProbedMedia

        monkeypatch.setattr(
            "clipsave.engine.resolve_ffmpeg_binaries", lambda _p: (ffmpeg_bin, "ffprobe")
        )
        monkeypatch.setattr(
            "clipsave.engine.probe_media_safely",
            lambda *a, **kw: ProbedMedia(
                forced_format="mov,mp4,m4a,3gp,3g2,mj2",
                duration=2.0,
                width=320,
                height=240,
                has_video=True,
                has_audio=True,
                subtitle_count=0,
            ),
        )

    engine = MediaEngine(settings=cfg)
    for fmt in ("mkv", "gif", "mp3", "ogg", "jpg"):
        res = engine.convert_local_file(
            input_path=src_mp4,
            input_ext="mp4",
            target_format=fmt,
            output_dir=out_dir,
            title=f"conv_{fmt}",
            start_seconds=0.0,
            end_seconds=1.0,
        )
        assert res.output_path.exists()
        assert res.output_path.suffix == f".{fmt}"
        assert res.size_bytes > 0

    compressed = engine.convert_local_file(
        input_path=src_mp4,
        input_ext="mp4",
        target_format="mp4",
        output_dir=out_dir,
        title="compressed",
        target_size_mb=1,
    )
    assert compressed.output_path.exists()
    assert compressed.size_bytes <= 1024 * 1024
