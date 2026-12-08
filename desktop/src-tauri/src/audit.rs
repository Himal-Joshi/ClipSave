use serde_json::Value;

const FORBIDDEN_CAPABILITY_PREFIXES: &[&str] = &[
    "shell:allow-execute",
    "shell:allow-open",
    "shell:allow-spawn",
    "http:",
    "fs:allow-write",
    "fs:scope",
];

pub fn audit_tauri_security(conf_json: &str, capability_json: &str) -> Result<(), Vec<String>> {
    let mut errors = Vec::new();
    let conf: Value = serde_json::from_str(conf_json)
        .map_err(|e| vec![format!("Failed to parse tauri.conf.json: {e}")])?;
    let cap: Value = serde_json::from_str(capability_json)
        .map_err(|e| vec![format!("Failed to parse capabilities/default.json: {e}")])?;

    if conf["app"]["withGlobalTauri"].as_bool() != Some(false) {
        errors.push("app.withGlobalTauri must be false.".to_string());
    }

    let csp = conf["app"]["security"]["csp"].as_str().unwrap_or_default();
    for required in [
        "default-src 'self'",
        "script-src 'self'",
        "connect-src 'none'",
        "object-src 'none'",
        "frame-src 'none'",
    ] {
        if !csp.contains(required) {
            errors.push(format!("CSP missing required directive '{required}'."));
        }
    }
    for forbidden in ["unsafe-eval", "unsafe-inline", "http:", "https:", "ws:", "wss:", "*"] {
        if csp.contains(forbidden) {
            errors.push(format!("CSP must not contain '{forbidden}'."));
        }
    }

    let pubkey = conf["plugins"]["updater"]["pubkey"]
        .as_str()
        .unwrap_or_default()
        .trim();
    if pubkey.len() < 40 {
        errors.push("plugins.updater.pubkey must be a configured Ed25519 public key.".to_string());
    }
    let endpoints = conf["plugins"]["updater"]["endpoints"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    if endpoints.is_empty()
        || !endpoints
            .iter()
            .all(|v| v.as_str().unwrap_or_default().starts_with("https://"))
    {
        errors.push("Updater endpoints must use https:// strictly.".to_string());
    }
    if conf["bundle"]["createUpdaterArtifacts"].as_bool() != Some(true) {
        errors.push("bundle.createUpdaterArtifacts must be true for signed releases.".to_string());
    }

    let bins: Vec<&str> = conf["bundle"]["externalBin"]
        .as_array()
        .map(|arr| arr.iter().filter_map(|v| v.as_str()).collect())
        .unwrap_or_default();
    if !bins.contains(&"binaries/yt-dlp") || !bins.contains(&"binaries/ffmpeg") {
        errors.push("bundle.externalBin must declare yt-dlp and ffmpeg sidecars.".to_string());
    }

    let perms = cap["permissions"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    for perm in perms {
        let perm_str = perm
            .as_str()
            .or_else(|| perm.get("identifier").and_then(|v| v.as_str()))
            .unwrap_or_default();
        for bad in FORBIDDEN_CAPABILITY_PREFIXES {
            if perm_str.starts_with(bad) {
                errors.push(format!("Disallowed broad capability permission '{perm_str}'."));
            }
        }
    }

    if errors.is_empty() {
        Ok(())
    } else {
        Err(errors)
    }
}
