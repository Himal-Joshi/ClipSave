"""Unit tests for startup checks (ffmpeg availability and yt-dlp freshness)."""

from __future__ import annotations

import subprocess
from datetime import date

from clipsave.startup import check_ffmpeg, check_ytdlp_version, run_startup_checks


def test_check_ffmpeg_found(monkeypatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/ffmpeg")

    def fake_run(cmd, **kwargs):
        assert kwargs.get("shell") is False
        assert cmd == ["/usr/bin/ffmpeg", "-version"]
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout="ffmpeg version 7.1 Copyright (c) 2000-2024\n",
            stderr="",
        )

    monkeypatch.setattr("subprocess.run", fake_run)
    status = check_ffmpeg()
    assert status.installed is True
    assert "7.1" in status.version


def test_check_ffmpeg_missing(monkeypatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    status = check_ffmpeg()
    assert status.installed is False
    assert "ffmpeg" in status.message.lower()


def test_check_ytdlp_version_current_via_date() -> None:
    status = check_ytdlp_version(
        installed_version="2026.12.06",
        today=date(2026, 12, 7),
        max_age_days=30,
        skip_online_check=True,
    )
    assert status.is_current is True
    assert status.installed_version == "2026.12.06"


def test_check_ytdlp_version_outdated_via_date() -> None:
    status = check_ytdlp_version(
        installed_version="2025.01.01",
        today=date(2026, 12, 7),
        max_age_days=30,
        skip_online_check=True,
    )
    assert status.is_current is False
    assert "outdated" in status.message.lower()


def test_run_startup_checks_combines_results(monkeypatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    report = run_startup_checks(skip_online_check=True)
    assert report.ffmpeg.installed is False
    assert report.ytdlp.installed_version
