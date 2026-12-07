"""Unit tests for filename sanitization, path safety, file checks, and log redaction."""

from __future__ import annotations

from pathlib import Path

import pytest

from clipsave.exceptions import SecurityError, ValidationError
from clipsave.logging_utils import redact_url
from clipsave.security import resolve_safe_output_path, sanitize_filename, verify_output_file


@pytest.mark.parametrize(
    ("raw", "expected_not_contains"),
    [
        ("../../etc/passwd", ["/", "\\", ".."]),
        ("..\\..\\Windows\\System32\\cmd.exe", ["\\", "..", ":"]),
        ("video\x00title\n\r\tname", ["\x00", "\n", "\r", "\t"]),
        ('bad<>:"/\\|?*chars', ["<", ">", ":", '"', "/", "\\", "|", "?", "*"]),
        ("title\u202eevil", ["\u202e"]),
    ],
)
def test_sanitize_filename_strips_unsafe_characters(
    raw: str, expected_not_contains: list[str]
) -> None:
    cleaned = sanitize_filename(raw)
    assert cleaned
    for token in expected_not_contains:
        assert token not in cleaned


def test_sanitize_filename_handles_windows_reserved_names() -> None:
    for reserved in ("CON", "prn", "AUX", "NUL", "COM1", "LPT9"):
        cleaned = sanitize_filename(reserved)
        assert cleaned.upper() != reserved.upper()


def test_sanitize_filename_truncates_and_falls_back() -> None:
    long_title = "a" * 250
    cleaned = sanitize_filename(long_title, max_length=80)
    assert len(cleaned) <= 80
    assert sanitize_filename("...///...") == "clipsave_media"


def test_resolve_safe_output_path_enforces_downloads_dir(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    safe_path = resolve_safe_output_path(downloads, "My Cool Video", "mp4")
    assert safe_path.parent == downloads.resolve()
    assert safe_path.name == "My Cool Video.mp4"

    with pytest.raises(ValidationError):
        resolve_safe_output_path(downloads, "video", "exe")


def test_resolve_safe_output_path_rejects_traversal_escape(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    # Even if given path-traversal characters, sanitization traps it inside downloads_dir
    safe_path = resolve_safe_output_path(downloads, "../../../outside", "mp4")
    assert safe_path.resolve().is_relative_to(downloads.resolve())


def test_verify_output_file_validates_existence_size_and_ext(tmp_path: Path) -> None:
    missing = tmp_path / "missing.mp4"
    with pytest.raises(SecurityError):
        verify_output_file(missing, expected_extensions={"mp4"}, max_bytes=1024)

    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(SecurityError, match="empty"):
        verify_output_file(empty, expected_extensions={"mp4"}, max_bytes=1024)

    too_big = tmp_path / "big.mp4"
    too_big.write_bytes(b"x" * 200)
    with pytest.raises(SecurityError, match="exceeds"):
        verify_output_file(too_big, expected_extensions={"mp4"}, max_bytes=100)

    wrong_ext = tmp_path / "bad.exe"
    wrong_ext.write_bytes(b"MZ")
    with pytest.raises(SecurityError, match="extension"):
        verify_output_file(wrong_ext, expected_extensions={"mp4"}, max_bytes=1024)

    valid = tmp_path / "ok.mp4"
    valid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    verified = verify_output_file(valid, expected_extensions={"mp4"}, max_bytes=1024)
    assert verified == valid


def test_redact_url_strips_query_fragment_and_credentials() -> None:
    raw = "https://user:secret@example.com/watch?v=123&token=supersecret#frag"
    redacted = redact_url(raw)
    assert "supersecret" not in redacted
    assert "secret" not in redacted
    assert "user" not in redacted
    assert "frag" not in redacted
    assert redacted == "https://example.com/watch?[redacted]"

    clean = "https://example.com/video/123"
    assert redact_url(clean) == "https://example.com/video/123"
