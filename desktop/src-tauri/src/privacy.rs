use std::fs;
use std::path::Path;

use url::Url;

const SAFE_MEDIA_EXTENSIONS: &[&str] = &["mp4", "mp3", "m4a", "wav", "ogg", "webm", "mkv"];

pub fn strip_url_query(raw: &str) -> String {
    match Url::parse(raw.trim()) {
        Ok(parsed) => {
            let scheme = parsed.scheme();
            match parsed.host_str() {
                Some(host) => {
                    let port_part = parsed
                        .port()
                        .map(|p| format!(":{p}"))
                        .unwrap_or_default();
                    format!("{scheme}://{host}{port_part}{}", parsed.path())
                }
                None => "<redacted-url>".to_string(),
            }
        }
        Err(_) => "<redacted-url>".to_string(),
    }
}

pub fn scrub_sensitive_output(text: &str) -> String {
    let mut out_tokens: Vec<String> = Vec::new();
    let mut redact_next = false;

    for token in text.split_whitespace() {
        if redact_next {
            out_tokens.push("[redacted]".to_string());
            redact_next = false;
            continue;
        }
        let lower = token.to_ascii_lowercase();
        if lower == "--cookies-from-browser" || lower == "--cookies" {
            out_tokens.push(token.to_string());
            redact_next = true;
            continue;
        }
        if lower.starts_with("cookie:")
            || lower.starts_with("set-cookie:")
            || lower.starts_with("authorization:")
            || lower.contains("sessionid=")
            || lower.contains("sid=")
        {
            out_tokens.push("[redacted-credential]".to_string());
            continue;
        }
        if lower.starts_with("http://") || lower.starts_with("https://") {
            let stripped = strip_url_query(token);
            if token.contains('?') {
                out_tokens.push(format!("{stripped}?[redacted]"));
            } else {
                out_tokens.push(stripped);
            }
            continue;
        }
        out_tokens.push(token.to_string());
    }

    out_tokens.join(" ")
}

/// Inspect a directory (such as app state or temp dir) to confirm zero cookie files or leaked URLs exist on disk.
pub fn audit_no_persisted_cookies_or_urls(dir: &Path) -> Result<(), Vec<String>> {
    let mut findings = Vec::new();
    if !dir.exists() {
        return Ok(());
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return Ok(());
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            if let Err(sub) = audit_no_persisted_cookies_or_urls(&path) {
                findings.extend(sub);
            }
            continue;
        }
        let fname = path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        if fname.contains("cookie") || fname.ends_with(".info.json") || fname.ends_with(".ytdl") {
            findings.push(format!("Forbidden cookie/metadata artifact on disk: {}", path.display()));
            continue;
        }
        let ext = path
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        if SAFE_MEDIA_EXTENSIONS.contains(&ext.as_str()) {
            continue;
        }
        if let Ok(content) = fs::read_to_string(&path) {
            let low = content.to_ascii_lowercase();
            if low.contains("cookie")
                || low.contains("sessionid")
                || low.contains(".youtube.com\ttrue")
                || low.contains("?token=")
            {
                findings.push(format!(
                    "Sensitive cookie or query-token trace persisted in {}",
                    path.display()
                ));
            }
        }
    }
    if findings.is_empty() {
        Ok(())
    } else {
        Err(findings)
    }
}
