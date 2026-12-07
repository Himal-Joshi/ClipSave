"""Unit, conversion, and malicious-input tests for Phase 5 ffmpeg hardening and ZIP safety."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
import zipfile
from pathlib import Path

import pytest

from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import SecurityError, ValidationError
from clipsave.media_safety import (
    build_safe_ffmpeg_command,
    inspect_probe_payload,
    package_safe_zip,
    probe_media_safely,
    validate_magic_and_scan_polyglot,
)

_TINY_MP4_FTYP = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + (b"\x00" * 64)


def test_rejects_m3u8_concat_polyglot_and_fake_extension(tmp_path: Path) -> None:
    # 1. M3U8 referencing file:///etc/passwd disguised as .mp4
    m3u8_local = tmp_path / "evil_local.mp4"
    m3u8_local.write_text("#EXTM3U\n#EXTINF:5,\nfile:///etc/passwd\n", encoding="utf-8")
    with pytest.raises(ValidationError, match=r"playlist|magic|text"):
        validate_magic_and_scan_polyglot(m3u8_local, expected_ext="mp4", max_bytes=10_000_000)

    # 2. M3U8 referencing metadata IP disguised as .mkv
    m3u8_meta = tmp_path / "evil_meta.mkv"
    m3u8_meta.write_text(
        "#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"http://169.254.169.254/latest/meta-data/\"\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        validate_magic_and_scan_polyglot(m3u8_meta, expected_ext="mkv", max_bytes=10_000_000)

    # 3. FFmpeg concat list
    concat_file = tmp_path / "concat.mp4"
    concat_file.write_text("ffconcat version 1.0\nfile /etc/passwd\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        validate_magic_and_scan_polyglot(concat_file, expected_ext="mp4", max_bytes=10_000_000)

    # 4. Polyglot: valid MP4 header + embedded M3U8 / script / trailing ZIP payload
    polyglot = tmp_path / "polyglot.mp4"
    polyglot.write_bytes(
        _TINY_MP4_FTYP
        + (b"\x00" * 2048)
        + b"\n#EXTM3U\nfile:///etc/passwd\nPK\x05\x06"
        + b"\x00" * 18
    )
    with pytest.raises(ValidationError, match="polyglot"):
        validate_magic_and_scan_polyglot(polyglot, expected_ext="mp4", max_bytes=10_000_000)

    # 5. Fake extension: PNG image / ELF / shebang renamed to .mp4 / .mp3
    fake_png = tmp_path / "fake.mp4"
    fake_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    with pytest.raises(ValidationError):
        validate_magic_and_scan_polyglot(fake_png, expected_ext="mp4", max_bytes=10_000_000)

    fake_zip = tmp_path / "archive.mp3"
    fake_zip.write_bytes(b"PK\x03\x04" + b"\x00" * 64)
    with pytest.raises(ValidationError):
        validate_magic_and_scan_polyglot(fake_zip, expected_ext="mp3", max_bytes=10_000_000)


def test_inspect_probe_payload_rejects_decompression_bomb_and_surprises() -> None:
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

    # Decompression-bomb style absurd resolution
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

    # Frame-rate bomb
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

    # Disallowed attachment/data stream surprise & multi-stream flood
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

    # Blocked playlist demuxer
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

    # Huge trim range exceeding cap fails cleanly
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


def test_package_safe_zip_prevents_zip_slip_and_enforces_caps(tmp_path: Path) -> None:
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


def _find_local_ffmpeg() -> str | None:
    import sys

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
    # Generate a real 2s MP4 media fixture (with video + audio) using ffmpeg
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

    # Check ffprobe if available (CI/Docker always has ffprobe; Windows local dev may not)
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

        # Malicious playlists must fail against real ffprobe cleanly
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

    # Run real conversions (MKV, GIF, MP3, OGG, JPG, target-MB MP4 + trim)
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
