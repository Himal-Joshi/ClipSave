"""Unit tests for the ClipSave CLI."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from clipsave.cli import LEGAL_NOTICE, create_cli
from clipsave.engine import DownloadResult, FormatInfo, MediaInfo
from clipsave.startup import FfmpegStatus, StartupReport, YtdlpStatus


class StubEngine:
    """Stub engine for deterministic CLI testing."""

    def __init__(self, download_dir: Path) -> None:
        self.download_dir = download_dir

    def fetch_info(self, url: str) -> MediaInfo:
        return MediaInfo(
            platform="YouTube",
            title="Test Clip",
            uploader="Test Channel",
            duration=42,
            thumbnail="https://img.example.com/t.jpg",
            formats=[
                FormatInfo(format_id="22", resolution="1280x720", ext="mp4", filesize=2_000_000),
            ],
        )

    def download_video(
        self,
        url: str,
        quality: str = "best",
        progress_callback=None,
    ) -> DownloadResult:
        out = self.download_dir / "Test Clip.mp4"
        out.write_bytes(b"mp4data")
        return DownloadResult(platform="YouTube", title="Test Clip", output_path=out, size_bytes=7)

    def extract_audio(
        self,
        url: str,
        audio_format: str = "mp3",
        bitrate: str = "192",
        progress_callback=None,
    ) -> DownloadResult:
        out = self.download_dir / f"Test Clip.{audio_format}"
        out.write_bytes(b"audiodata")
        return DownloadResult(platform="YouTube", title="Test Clip", output_path=out, size_bytes=9)


def _ok_startup() -> StartupReport:
    return StartupReport(
        ffmpeg=FfmpegStatus(installed=True, version="7.1", message="ffmpeg 7.1 found"),
        ytdlp=YtdlpStatus(
            installed_version="2026.12.06", is_current=True, message="yt-dlp is current"
        ),
    )


def _missing_ffmpeg_startup() -> StartupReport:
    return StartupReport(
        ffmpeg=FfmpegStatus(installed=False, version=None, message="ffmpeg not found on PATH"),
        ytdlp=YtdlpStatus(
            installed_version="2026.12.06", is_current=True, message="yt-dlp is current"
        ),
    )


def test_cli_info_displays_legal_notice_and_table(tmp_path: Path) -> None:
    cli = create_cli(engine_factory=lambda s: StubEngine(tmp_path), startup_checker=_ok_startup)
    runner = CliRunner()
    result = runner.invoke(cli, ["info", "https://www.youtube.com/watch?v=abc"])
    assert result.exit_code == 0
    assert LEGAL_NOTICE in result.output
    assert "YouTube" in result.output
    assert "Test Clip" in result.output
    assert "1280x720" in result.output


def test_cli_video_requires_ffmpeg(tmp_path: Path) -> None:
    cli = create_cli(
        engine_factory=lambda s: StubEngine(tmp_path),
        startup_checker=_missing_ffmpeg_startup,
    )
    runner = CliRunner()
    result = runner.invoke(
        cli, ["video", "https://www.youtube.com/watch?v=abc", "--quality", "720"]
    )
    assert result.exit_code != 0
    assert "ffmpeg" in result.output.lower()


def test_cli_video_and_audio_succeed_with_ffmpeg(tmp_path: Path) -> None:
    cli = create_cli(engine_factory=lambda s: StubEngine(tmp_path), startup_checker=_ok_startup)
    runner = CliRunner()

    vid_res = runner.invoke(
        cli, ["video", "https://www.youtube.com/watch?v=abc", "--quality", "1080"]
    )
    assert vid_res.exit_code == 0
    assert "Test Clip.mp4" in vid_res.output

    aud_res = runner.invoke(
        cli,
        [
            "audio",
            "https://www.youtube.com/watch?v=abc",
            "--format",
            "mp3",
            "--bitrate",
            "320",
            "--cookies-from-browser",
            "chrome",
        ],
    )
    assert aud_res.exit_code == 0
    assert "local use only" in aud_res.output.lower()
    assert "Test Clip.mp3" in aud_res.output


def test_cli_surfaces_clipsave_errors_cleanly(tmp_path: Path) -> None:
    from clipsave.exceptions import ValidationError

    class FailingEngine(StubEngine):
        def fetch_info(self, url: str) -> MediaInfo:
            raise ValidationError("Only http and https URLs are allowed.")

    cli = create_cli(engine_factory=lambda s: FailingEngine(tmp_path), startup_checker=_ok_startup)
    runner = CliRunner()
    res = runner.invoke(cli, ["info", "file:///etc/passwd"])
    assert res.exit_code != 0
    assert "only http and https" in res.output.lower()
    assert "traceback" not in res.output.lower()


def test_cli_version_flag(tmp_path: Path) -> None:
    from clipsave import __version__

    cli = create_cli(engine_factory=lambda s: StubEngine(tmp_path), startup_checker=_ok_startup)
    runner = CliRunner()
    res = runner.invoke(cli, ["--version"])
    assert res.exit_code == 0
    assert __version__ in res.output
