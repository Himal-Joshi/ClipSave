"""Unit tests for the yt-dlp / ffmpeg media engine."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import (
    GeoBlockedError,
    LoginRequiredError,
    MediaRemovedError,
    NetworkError,
    UnsupportedSiteError,
    ValidationError,
)


def _public_resolver(host: str, port: int, *args: object, **kwargs: object):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _make_settings(tmp_path: Path, monkeypatch) -> Settings:
    downloads = tmp_path / "downloads"
    downloads.mkdir(exist_ok=True)
    monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(downloads))
    monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("CLIPSAVE_MAX_FILESIZE_MB", "50")
    monkeypatch.setenv("CLIPSAVE_MAX_DURATION_SECONDS", "600")
    monkeypatch.setenv("CLIPSAVE_JOB_TIMEOUT_SECONDS", "60")
    monkeypatch.setenv("CLIPSAVE_SKIP_UPDATE_CHECK", "1")
    monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)
    return Settings.from_env()


class FakeYoutubeDL:
    """Deterministic test double for yt_dlp.YoutubeDL."""

    def __init__(
        self,
        opts: dict[str, object],
        info: dict[str, object] | None = None,
        error: Exception | None = None,
        create_ext: str = "mp4",
    ) -> None:
        self.opts = opts
        self._info = info or {}
        self._error = error
        self._create_ext = create_ext

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def extract_info(self, url: str, download: bool = True):
        if self._error is not None:
            raise self._error
        if download:
            outtmpl = str(self.opts.get("outtmpl", ""))
            # Support yt-dlp outtmpl directory creation
            base = outtmpl.replace("%(id)s", str(self._info.get("id", "vid1"))).replace(
                "%(ext)s", self._create_ext
            )
            out_path = Path(base)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(b"FAKE_MEDIA_DATA_BYTES")
        return self._info


def test_fetch_info_returns_structured_metadata(tmp_path: Path, monkeypatch) -> None:
    sample_info = {
        "id": "abc123",
        "title": "Sample Video Title",
        "uploader": "Creator",
        "duration": 125,
        "thumbnail": "https://img.example.com/thumb.jpg",
        "formats": [
            {"format_id": "18", "height": 360, "width": 640, "ext": "mp4", "filesize": 1_048_576},
            {
                "format_id": "22",
                "height": 720,
                "width": 1280,
                "ext": "mp4",
                "filesize_approx": 5_242_880,
            },
            {
                "format_id": "140",
                "vcodec": "none",
                "acodec": "mp4a.40.2",
                "ext": "m4a",
                "filesize": 512_000,
            },
        ],
    }

    def factory(opts):
        return FakeYoutubeDL(opts, info=sample_info)

    engine = MediaEngine(
        settings=_make_settings(tmp_path, monkeypatch),
        ydl_factory=factory,
        resolver=_public_resolver,
    )
    info = engine.fetch_info("https://www.youtube.com/watch?v=abc123")
    assert info.platform == "YouTube"
    assert info.title == "Sample Video Title"
    assert info.uploader == "Creator"
    assert info.duration == 125
    assert len(info.formats) == 3


@pytest.mark.parametrize(
    ("ydl_message", "expected_exc"),
    [
        ("ERROR: Unsupported URL: https://example.com/nope", UnsupportedSiteError),
        ("ERROR: Unable to download webpage: <urlopen error timed out>", NetworkError),
        (
            "ERROR: Unable to download JSON metadata: [SSL: CERTIFICATE_VERIFY_FAILED]",
            NetworkError,
        ),
        ("ERROR: Sign in to confirm your age or login required", LoginRequiredError),
        ("ERROR: This video is not available in your country (geo-restricted)", GeoBlockedError),
        (
            "ERROR: [TikTok] 123: Your IP address is blocked from accessing this post",
            GeoBlockedError,
        ),
        (
            "ERROR: Video unavailable. This video has been removed by the uploader",
            MediaRemovedError,
        ),
        ("ERROR: [twitter] 123: No video could be found in this tweet", MediaRemovedError),
    ],
)
def test_engine_maps_ytdlp_errors_to_clear_exceptions(
    tmp_path: Path, monkeypatch, ydl_message: str, expected_exc: type[Exception]
) -> None:
    def factory(opts):
        return FakeYoutubeDL(opts, error=RuntimeError(ydl_message))

    engine = MediaEngine(
        settings=_make_settings(tmp_path, monkeypatch),
        ydl_factory=factory,
        resolver=_public_resolver,
    )
    with pytest.raises(expected_exc):
        engine.fetch_info("https://www.youtube.com/watch?v=abc123")


def test_engine_uses_system_ca_when_ssl_cert_file_set(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", "C:/certs/custom.pem")
    captured_opts: list[dict[str, object]] = []

    def factory(opts):
        captured_opts.append(opts)
        return FakeYoutubeDL(opts, info={"id": "x", "title": "T", "formats": []})

    engine = MediaEngine(
        settings=_make_settings(tmp_path, monkeypatch),
        ydl_factory=factory,
        resolver=_public_resolver,
    )
    engine.fetch_info("https://www.youtube.com/watch?v=abc123")
    assert "no-certifi" in captured_opts[0].get("compat_opts", [])
    assert "logger" in captured_opts[0]


def test_download_video_validates_quality_and_saves_to_downloads_dir(
    tmp_path: Path, monkeypatch
) -> None:
    settings = _make_settings(tmp_path, monkeypatch)
    sample_info = {"id": "vid1", "title": "../../Evil:Title?", "duration": 60}

    def factory(opts):
        return FakeYoutubeDL(opts, info=sample_info, create_ext="mp4")

    engine = MediaEngine(settings=settings, ydl_factory=factory, resolver=_public_resolver)
    with pytest.raises(ValidationError):
        engine.download_video("https://www.youtube.com/watch?v=vid1", quality="8k")

    result = engine.download_video("https://www.youtube.com/watch?v=vid1", quality="720")
    assert result.output_path.exists()
    assert result.output_path.parent == settings.download_dir.resolve()
    assert result.output_path.suffix == ".mp4"
    assert ".." not in result.output_path.name


def test_extract_audio_validates_format_and_bitrate(tmp_path: Path, monkeypatch) -> None:
    settings = _make_settings(tmp_path, monkeypatch)
    sample_info = {"id": "aud1", "title": "Cool Track", "duration": 90}
    captured_opts: list[dict[str, object]] = []

    def factory(opts):
        captured_opts.append(opts)
        return FakeYoutubeDL(opts, info=sample_info, create_ext="mp3")

    engine = MediaEngine(settings=settings, ydl_factory=factory, resolver=_public_resolver)
    with pytest.raises(ValidationError):
        engine.extract_audio(
            "https://www.youtube.com/watch?v=aud1", audio_format="flac", bitrate="192"
        )
    with pytest.raises(ValidationError):
        engine.extract_audio(
            "https://www.youtube.com/watch?v=aud1", audio_format="mp3", bitrate="999"
        )

    result = engine.extract_audio(
        "https://www.youtube.com/watch?v=aud1", audio_format="mp3", bitrate="192"
    )
    assert result.output_path.exists()
    assert result.output_path.suffix == ".mp3"
    assert captured_opts[-1]["postprocessors"][0]["preferredcodec"] == "mp3"
    assert captured_opts[-1]["postprocessors"][0]["preferredquality"] == "192"


def test_media_engine_has_no_cookie_support(tmp_path: Path, monkeypatch) -> None:
    settings = _make_settings(tmp_path, monkeypatch)
    engine = MediaEngine(settings=settings, resolver=_public_resolver)
    with pytest.raises(TypeError):
        engine.fetch_info("https://www.youtube.com/watch?v=vid2", cookies_from_browser="chrome")  # type: ignore[call-arg]


def test_skip_dns_activates_only_in_worker_role_never_api(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLIPSAVE_ENV", "development")
    monkeypatch.setenv("CLIPSAVE_DOWNLOAD_DIR", str(tmp_path / "dl"))
    monkeypatch.setenv("CLIPSAVE_JOB_STORAGE_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("CLIPSAVE_EGRESS_PROXY_URL", "http://egress-proxy:4750")
    monkeypatch.delenv("CLIPSAVE_FFMPEG_PATH", raising=False)

    # API role with egress proxy must NEVER skip local DNS
    monkeypatch.setenv("CLIPSAVE_SERVER_MODE", "1")
    monkeypatch.setenv("CLIPSAVE_PROCESS_ROLE", "api")
    api_settings = Settings.from_env()
    api_engine = MediaEngine(settings=api_settings)
    assert api_engine._should_skip_local_dns() is False
    with pytest.raises(ValidationError, match="resolve hostname"):
        api_engine._validate_and_reverify("https://nonexistent.invalid/video.mp4")

    # Worker role with egress proxy skips local DNS while still blocking literal/encoded SSRF
    monkeypatch.setenv("CLIPSAVE_PROCESS_ROLE", "worker")
    worker_settings = Settings.from_env()
    worker_engine = MediaEngine(settings=worker_settings)
    assert worker_engine._should_skip_local_dns() is True
    assert (
        worker_engine._validate_and_reverify("https://nonexistent.invalid/video.mp4")
        == "https://nonexistent.invalid/video.mp4"
    )
    for bad in ("http://2130706433/", "http://[::ffff:127.0.0.1]/", "http://169.254.169.254/"):
        with pytest.raises(ValidationError):
            worker_engine._validate_and_reverify(bad)
