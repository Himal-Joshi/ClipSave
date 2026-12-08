"""Download and SHA-256 verify yt-dlp and ffmpeg Tauri sidecar binaries."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import platform
import stat
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "src-tauri" / "sidecars" / "checksums.json"
BINARIES_DIR = ROOT / "src-tauri" / "binaries"


def _detect_target_triple() -> str:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == "windows":
        return "x86_64-pc-windows-msvc"
    if sys_name == "linux":
        if machine in {"aarch64", "arm64"}:
            return "aarch64-unknown-linux-gnu"
        return "x86_64-unknown-linux-gnu"
    if sys_name == "darwin":
        if machine in {"aarch64", "arm64"}:
            return "aarch64-apple-darwin"
        return "x86_64-apple-darwin"
    raise RuntimeError(f"Unsupported desktop platform: {sys_name}/{machine}")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def _download_checked(url: str, expected_sha256: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError("Sidecar download URL must use https://")
    req = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": "ClipSave-Sidecar-Verifier/0.6"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:  # noqa: S310
        data = resp.read()
    actual = _sha256_bytes(data)
    if expected_sha256 and actual != expected_sha256.lower():
        raise ValueError(
            f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual}"
        )
    return data


def _extract_member(archive_bytes: bytes, archive_type: str, suffix: str) -> bytes:
    if archive_type == "raw":
        return archive_bytes
    if archive_type == "zip":
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            for member in zf.namelist():
                if member.replace("\\", "/").endswith(suffix):
                    return zf.read(member)
        raise FileNotFoundError(f"Member ending with {suffix} not found in zip archive")
    if archive_type == "tar.xz":
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:xz") as tf:
            for member_info in tf.getmembers():
                if member_info.isfile() and member_info.name.replace("\\", "/").endswith(suffix):
                    extracted = tf.extractfile(member_info)
                    if extracted is None:
                        continue
                    return extracted.read()
        raise FileNotFoundError(f"Member ending with {suffix} not found in tar.xz archive")
    raise ValueError(f"Unsupported archive_type: {archive_type}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch and SHA-256 verify Tauri sidecars.")
    parser.add_argument("--target", default=_detect_target_triple(), help="Rust target triple")
    parser.add_argument(
        "--update-manifest",
        action="store_true",
        help="Populate missing binary_sha256 values after verified archive extraction",
    )
    args = parser.parse_args()

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    BINARIES_DIR.mkdir(parents=True, exist_ok=True)
    updated = False

    for tool_name in ("yt-dlp", "ffmpeg"):
        entry = manifest[tool_name]["targets"].get(args.target)
        if not entry:
            raise RuntimeError(f"No checksum manifest entry for {tool_name} ({args.target})")
        dest = BINARIES_DIR / entry["binary_name"]
        expected_bin_sha = (entry.get("binary_sha256") or "").strip().lower()

        if dest.is_file() and expected_bin_sha:
            current_sha = _sha256_bytes(dest.read_bytes())
            if current_sha == expected_bin_sha:
                print(f"[ok] {dest.name} matches pinned SHA-256 {current_sha}")
                continue

        print(f"[fetch] downloading {tool_name} for {args.target}...")
        raw_archive = _download_checked(entry["download_url"], entry["archive_sha256"])
        binary_bytes = _extract_member(
            raw_archive,
            entry["archive_type"],
            entry.get("archive_member_suffix", ""),
        )
        bin_sha = _sha256_bytes(binary_bytes)
        if expected_bin_sha and bin_sha != expected_bin_sha:
            raise ValueError(
                f"Extracted {tool_name} SHA-256 mismatch: "
                f"expected {expected_bin_sha}, got {bin_sha}"
            )
        if not expected_bin_sha:
            if not args.update_manifest:
                raise RuntimeError(
                    f"binary_sha256 for {tool_name}/{args.target} is unset; pass --update-manifest"
                )
            entry["binary_sha256"] = bin_sha
            updated = True

        dest.write_bytes(binary_bytes)
        if platform.system().lower() != "windows":
            dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        print(f"[verified] wrote {dest.name} (sha256={bin_sha})")

    if updated:
        MANIFEST_PATH.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"[updated] {MANIFEST_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
