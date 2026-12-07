"""Tests verifying CLI/API/Worker isolation and hardened ffmpeg path validation."""

from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path

import pytest

from clipsave.cli_cookies import validate_browser_name
from clipsave.config import DOCKER_FFMPEG_PATH, validate_ffmpeg_override
from clipsave.exceptions import ValidationError


def test_api_and_worker_never_import_cli_or_cookie_modules() -> None:
    package_root = Path(__file__).resolve().parent.parent / "clipsave"
    checked_dirs = [package_root / "api", package_root / "worker"]
    checked_files = [package_root / "engine.py", package_root / "_job_runner.py"]
    for folder in checked_dirs:
        checked_files.extend(folder.rglob("*.py"))

    forbidden_modules = {"clipsave.cli", "clipsave.cli_cookies"}
    forbidden_tokens = ("cookiesfrombrowser", "cookies_from_browser", "cli_cookies")

    for py_file in checked_files:
        source = py_file.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in source, f"Forbidden cookie token '{token}' found in {py_file}"

        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden_modules, (
                        f"{py_file} must not import {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module not in forbidden_modules, (
                    f"{py_file} must not import from {node.module}"
                )


def test_importing_api_and_worker_does_not_load_cli_cookies() -> None:
    sys.modules.pop("clipsave.cli", None)
    sys.modules.pop("clipsave.cli_cookies", None)
    importlib.import_module("clipsave.api.app")
    importlib.import_module("clipsave.worker.jobs")
    assert "clipsave.cli" not in sys.modules
    assert "clipsave.cli_cookies" not in sys.modules


def test_cli_cookies_allowlist() -> None:
    assert validate_browser_name("Chrome") == "chrome"
    with pytest.raises(ValidationError, match="Unsupported browser"):
        validate_browser_name("evilbrowser")


def test_ffmpeg_override_validation_in_cli_and_server_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="absolute"):
        validate_ffmpeg_override("bin/ffmpeg", server_mode=False)

    with pytest.raises(ValueError, match="regular file"):
        validate_ffmpeg_override(str(tmp_path / "missing_ffmpeg"), server_mode=False)

    with pytest.raises(ValueError, match="regular file"):
        validate_ffmpeg_override(str(tmp_path), server_mode=False)

    fake_bin = tmp_path / "ffmpeg"
    fake_bin.write_bytes(b"binary")
    assert validate_ffmpeg_override(str(fake_bin), server_mode=False) == str(fake_bin)

    # Server mode ignores CLIPSAVE_FFMPEG_PATH and uses the fixed Docker path
    assert validate_ffmpeg_override("relative/bad", server_mode=True) == DOCKER_FFMPEG_PATH
    assert validate_ffmpeg_override(str(fake_bin), server_mode=True) == DOCKER_FFMPEG_PATH
