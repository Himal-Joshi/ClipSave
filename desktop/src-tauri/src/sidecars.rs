use std::collections::HashMap;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};

use serde::Deserialize;
use sha2::{Digest, Sha256};

const CHECKSUMS_MANIFEST: &str = include_str!("../sidecars/checksums.json");

#[derive(Debug, Deserialize)]
pub struct TargetEntry {
    pub binary_name: String,
    pub binary_sha256: String,
}

#[derive(Debug, Deserialize)]
pub struct ToolManifest {
    pub version: String,
    pub targets: HashMap<String, TargetEntry>,
}

pub fn load_manifest() -> Result<HashMap<String, ToolManifest>, String> {
    serde_json::from_str::<HashMap<String, ToolManifest>>(CHECKSUMS_MANIFEST)
        .map_err(|e| format!("Invalid sidecar checksum manifest: {e}"))
}

pub fn current_target_triple() -> &'static str {
    if cfg!(all(target_os = "windows", target_arch = "x86_64")) {
        "x86_64-pc-windows-msvc"
    } else if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
        "x86_64-unknown-linux-gnu"
    } else if cfg!(all(target_os = "macos", target_arch = "aarch64")) {
        "aarch64-apple-darwin"
    } else if cfg!(all(target_os = "macos", target_arch = "x86_64")) {
        "x86_64-apple-darwin"
    } else {
        "unknown"
    }
}

pub fn compute_file_sha256(path: &Path) -> Result<String, String> {
    let meta = fs::symlink_metadata(path)
        .map_err(|_| format!("Sidecar binary not found at {}", path.display()))?;
    if meta.file_type().is_symlink() || !meta.is_file() {
        return Err(format!("Sidecar path must be a regular non-symlink file: {}", path.display()));
    }

    let mut file = File::open(path)
        .map_err(|_| format!("Unable to open sidecar binary {}", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    loop {
        let n = file
            .read(&mut buf)
            .map_err(|_| "Failed to read sidecar binary for checksum check.".to_string())?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex::encode(hasher.finalize()))
}

pub fn verify_binary_sha256(path: &Path, expected_hex: &str) -> Result<String, String> {
    let expected = expected_hex.trim().to_ascii_lowercase();
    if expected.len() != 64 || !expected.chars().all(|c| c.is_ascii_hexdigit()) {
        return Err("Refusing sidecar without valid pinned SHA-256 digest.".to_string());
    }
    let actual = compute_file_sha256(path)?;
    if actual != expected {
        return Err(format!(
            "Sidecar SHA-256 integrity verification failed for {}: expected {expected}, got {actual}",
            path.display()
        ));
    }
    Ok(actual)
}

pub fn resolve_verified_sidecar(tool_name: &str) -> Result<(PathBuf, String, String), String> {
    let manifest = load_manifest()?;
    let tool = manifest
        .get(tool_name)
        .ok_or_else(|| format!("Unknown sidecar tool '{tool_name}'."))?;
    let triple = current_target_triple();
    let entry = tool
        .targets
        .get(triple)
        .ok_or_else(|| format!("No checksum entry for '{tool_name}' on target '{triple}'."))?;

    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(exe_path) = std::env::current_exe() {
        if let Some(exe_dir) = exe_path.parent() {
            let short_name = if cfg!(windows) {
                format!("{tool_name}.exe")
            } else {
                tool_name.to_string()
            };
            candidates.push(exe_dir.join(&short_name));
            candidates.push(exe_dir.join(&entry.binary_name));
            candidates.push(exe_dir.join("binaries").join(&entry.binary_name));
        }
    }
    // Development fallback relative to src-tauri/binaries
    let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    candidates.push(manifest_dir.join("binaries").join(&entry.binary_name));

    for path in candidates {
        if path.exists() {
            let digest = verify_binary_sha256(&path, &entry.binary_sha256)?;
            return Ok((path, tool.version.clone(), digest));
        }
    }

    Err(format!(
        "Bundled sidecar '{tool_name}' ({}) missing; run desktop/scripts/prepare_sidecars.py.",
        entry.binary_name
    ))
}
