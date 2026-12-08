use std::fs;
use std::net::{IpAddr, Ipv4Addr};
use std::path::Path;

use clipsave_desktop_lib::args::{
    build_ytdlp_download_args, build_ytdlp_inspect_args, sanitize_title, AudioBitrate,
    AudioFormat, BrowserCookieSource, MediaMode, VideoQuality,
};
use clipsave_desktop_lib::audit::audit_tauri_security;
use clipsave_desktop_lib::privacy::{audit_no_persisted_cookies_or_urls, scrub_sensitive_output};
use clipsave_desktop_lib::sidecars::{compute_file_sha256, load_manifest, verify_binary_sha256};
use clipsave_desktop_lib::url_validator::validate_with_resolver;

fn public_dns(_host: &str, _port: u16) -> Result<Vec<IpAddr>, String> {
    Ok(vec![IpAddr::V4(Ipv4Addr::new(93, 184, 216, 34))])
}

#[test]
fn test_sidecar_argument_injection_and_ssrf_blocked() {
    // 1. Flag/shell/credential/SSRF injection attempts rejected before reaching sidecar wrapper
    let bad_urls = [
        "--exec=calc.exe",
        "-o /etc/passwd",
        "https://example.com/v?a=1 --exec=sh",
        "https://example.com/v\n--exec=rm",
        "file:///etc/passwd",
        "http://127.0.0.1:8000/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/admin",
        "http://2130706433/",
        "http://0x7f000001/",
        "https://user:secretpass@example.com/watch",
        "https://metadata.google.internal/",
    ];
    for raw in bad_urls {
        assert!(
            validate_with_resolver(raw, public_dns).is_err(),
            "Expected validation failure for malicious URL: {raw}"
        );
    }

    // 2. DNS rebinding / internal resolution rejected cleanly
    let private_dns = |_h: &str, _p: u16| Ok(vec![IpAddr::V4(Ipv4Addr::new(10, 0, 0, 5))]);
    assert!(validate_with_resolver("https://rebind.example.com/v", private_dns).is_err());

    // 3. Valid public URL generates strict allowlisted argv with '--' option terminator
    let ok_url = validate_with_resolver("https://www.youtube.com/watch?v=abc", public_dns).unwrap();
    let ffmpeg = Path::new("/app/binaries/ffmpeg");
    let inspect_argv = build_ytdlp_inspect_args(&ok_url, BrowserCookieSource::Firefox, ffmpeg).unwrap();
    assert!(inspect_argv.contains(&"--ignore-config".to_string()));
    assert!(inspect_argv.contains(&"--no-exec".to_string()));
    assert!(inspect_argv.contains(&"--no-playlist".to_string()));
    assert!(inspect_argv.contains(&"--no-write-info-json".to_string()));
    assert!(!inspect_argv.contains(&"--cookies".to_string()));
    let term_idx = inspect_argv.iter().position(|a| a == "--").unwrap();
    assert_eq!(inspect_argv[term_idx + 1], ok_url.as_str());

    let out_dir = Path::new("/tmp/clipsave_dl");
    let dl_argv = build_ytdlp_download_args(
        &ok_url,
        MediaMode::Audio,
        VideoQuality::Q720,
        AudioFormat::Mp3,
        AudioBitrate::B192,
        BrowserCookieSource::None,
        ffmpeg,
        out_dir,
        "../../Evil:Title?.mp4",
    )
    .unwrap();
    assert!(dl_argv.contains(&"--no-cookies".to_string()));
    assert!(dl_argv.contains(&"--audio-format".to_string()));
    assert!(dl_argv.contains(&"mp3".to_string()));
    let sanitized = sanitize_title("../../Evil:Title?");
    assert!(!sanitized.contains("..") && !sanitized.contains('/') && !sanitized.contains(':'));
}

#[test]
fn test_no_cookie_data_or_query_tokens_logged_or_persisted() {
    let raw_log = "ERROR --cookies-from-browser chrome failed with Cookie: sessionid=supersecret99 on https://example.com/watch?v=1&token=mysecretjwt";
    let scrubbed = scrub_sensitive_output(raw_log);
    assert!(!scrubbed.contains("chrome"), "Browser name leaked: {scrubbed}");
    assert!(!scrubbed.contains("supersecret99"), "Cookie leaked: {scrubbed}");
    assert!(!scrubbed.contains("mysecretjwt"), "URL token leaked: {scrubbed}");
    assert!(scrubbed.contains("https://example.com/watch?[redacted]"));

    let dir = tempfile::tempdir().unwrap();
    // Clean output media files pass audit
    fs::write(dir.path().join("my_clip.mp4"), b"\x00\x00\x00\x18ftypmp42").unwrap();
    assert!(audit_no_persisted_cookies_or_urls(dir.path()).is_ok());

    // Any leaked cookie file or info.json on disk is caught immediately
    fs::write(dir.path().join("cookies.txt"), ".youtube.com\tTRUE\t/\tSID=abc").unwrap();
    assert!(audit_no_persisted_cookies_or_urls(dir.path()).is_err());
}

#[test]
fn test_tauri_config_and_capabilities_permission_audit() {
    let conf = include_str!("../tauri.conf.json");
    let cap = include_str!("../capabilities/default.json");
    assert_eq!(audit_tauri_security(conf, cap), Ok(()));

    // Confirm negative tampering fails audit
    let bad_cap = r#"{"permissions": ["core:default", "shell:allow-execute"]}"#;
    assert!(audit_tauri_security(conf, bad_cap).is_err());

    let bad_conf = conf.replace("connect-src 'none'", "connect-src https://evil.example");
    assert!(audit_tauri_security(&bad_conf, cap).is_err());

    let no_updater = conf.replace("\"createUpdaterArtifacts\": true", "\"createUpdaterArtifacts\": false");
    assert!(audit_tauri_security(&no_updater, cap).is_err());
}

#[test]
fn test_sidecar_checksum_verification_and_manifest_completeness() {
    let manifest = load_manifest().expect("checksums.json must parse");
    for tool in ["yt-dlp", "ffmpeg"] {
        let m = manifest.get(tool).expect("missing tool in manifest");
        for triple in ["x86_64-pc-windows-msvc", "x86_64-unknown-linux-gnu"] {
            let entry = m.targets.get(triple).expect("missing target triple");
            assert_eq!(entry.binary_sha256.len(), 64, "missing sha256 for {tool}/{triple}");
        }
    }

    let tmp = tempfile::tempdir().unwrap();
    let bin = tmp.path().join("sidecar.bin");
    fs::write(&bin, b"verified-binary-bytes-v1").unwrap();
    let real_sha = compute_file_sha256(&bin).unwrap();
    assert_eq!(verify_binary_sha256(&bin, &real_sha), Ok(real_sha.clone()));

    // Tampered binary fails verification
    fs::write(&bin, b"tampered-binary-bytes-v1").unwrap();
    assert!(verify_binary_sha256(&bin, &real_sha).is_err());

    // Malformed / missing hash fails closed
    assert!(verify_binary_sha256(&bin, "not-a-sha").is_err());
}
