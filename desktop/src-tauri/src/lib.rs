pub mod args;
pub mod audit;
pub mod privacy;
pub mod sidecars;
pub mod url_validator;

use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};

use serde::{Deserialize, Serialize};
use tauri::{Manager, State};

use crate::args::{
    build_ytdlp_download_args, build_ytdlp_inspect_args, sanitize_title, AudioBitrate,
    AudioFormat, BrowserCookieSource, MediaMode, VideoQuality,
};
use crate::privacy::{scrub_sensitive_output, strip_url_query};
use crate::sidecars::resolve_verified_sidecar;
use crate::url_validator::validate_public_media_url;

pub struct AppSecurityState {
    pub consent_accepted: AtomicBool,
}

impl Default for AppSecurityState {
    fn default() -> Self {
        Self {
            consent_accepted: AtomicBool::new(false),
        }
    }
}

#[derive(Debug, Serialize)]
pub struct SidecarStatusResponse {
    pub ytdlp_ready: bool,
    pub ytdlp_version: String,
    pub ytdlp_sha256: String,
    pub ffmpeg_ready: bool,
    pub ffmpeg_version: String,
    pub ffmpeg_sha256: String,
    pub errors: Vec<String>,
}

#[derive(Debug, Serialize)]
pub struct MediaInspectResponse {
    pub title: String,
    pub uploader: String,
    pub duration: Option<f64>,
    pub source_url_redacted: String,
}

#[derive(Debug, Deserialize)]
pub struct DownloadRequest {
    pub url: String,
    pub mode: MediaMode,
    pub quality: VideoQuality,
    pub audio_format: AudioFormat,
    pub bitrate: AudioBitrate,
    pub browser: BrowserCookieSource,
}

#[derive(Debug, Serialize)]
pub struct DownloadOutcomeResponse {
    pub title: String,
    pub output_dir: String,
    pub notice: String,
}

#[tauri::command]
fn accept_legal_consent(accepted: bool, state: State<'_, AppSecurityState>) -> bool {
    state.consent_accepted.store(accepted, Ordering::SeqCst);
    accepted
}

#[tauri::command]
fn get_sidecar_status() -> SidecarStatusResponse {
    let mut errors = Vec::new();
    let (ytdlp_ready, ytdlp_version, ytdlp_sha256) = match resolve_verified_sidecar("yt-dlp") {
        Ok((_, v, sha)) => (true, v, sha),
        Err(err) => {
            errors.push(err);
            (false, String::new(), String::new())
        }
    };
    let (ffmpeg_ready, ffmpeg_version, ffmpeg_sha256) = match resolve_verified_sidecar("ffmpeg") {
        Ok((_, v, sha)) => (true, v, sha),
        Err(err) => {
            errors.push(err);
            (false, String::new(), String::new())
        }
    };
    SidecarStatusResponse {
        ytdlp_ready,
        ytdlp_version,
        ytdlp_sha256,
        ffmpeg_ready,
        ffmpeg_version,
        ffmpeg_sha256,
        errors,
    }
}

fn ensure_consent(state: &AppSecurityState) -> Result<(), String> {
    if !state.consent_accepted.load(Ordering::SeqCst) {
        return Err(
            "You must acknowledge the local-access consent & copyright notice before continuing."
                .to_string(),
        );
    }
    Ok(())
}

fn resolve_local_download_dir(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let base = app
        .path()
        .download_dir()
        .map_err(|_| "Unable to locate system Downloads directory.".to_string())?;
    let dest = base.join("ClipSave");
    std::fs::create_dir_all(&dest)
        .map_err(|_| "Unable to prepare ClipSave directory inside Downloads.".to_string())?;
    Ok(dest)
}

#[tauri::command]
fn inspect_local_media(
    url: String,
    browser: BrowserCookieSource,
    state: State<'_, AppSecurityState>,
) -> Result<MediaInspectResponse, String> {
    ensure_consent(&state)?;
    let validated_url = validate_public_media_url(&url)?;
    let (ytdlp_bin, _, _) = resolve_verified_sidecar("yt-dlp")?;
    let (ffmpeg_bin, _, _) = resolve_verified_sidecar("ffmpeg")?;
    let argv = build_ytdlp_inspect_args(&validated_url, browser, &ffmpeg_bin)?;

    let out = Command::new(&ytdlp_bin)
        .args(&argv)
        .output()
        .map_err(|_| "Failed to launch verified yt-dlp sidecar.".to_string())?;

    if !out.status.success() {
        let raw_err = String::from_utf8_lossy(&out.stderr);
        return Err(format!(
            "Inspection failed: {}",
            scrub_sensitive_output(&raw_err)
        ));
    }

    let raw_json = String::from_utf8_lossy(&out.stdout);
    let parsed: serde_json::Value = serde_json::from_str(&raw_json)
        .map_err(|_| "Sidecar returned unreadable media metadata.".to_string())?;

    Ok(MediaInspectResponse {
        title: sanitize_title(parsed["title"].as_str().unwrap_or("clipsave_media")),
        uploader: parsed["uploader"]
            .as_str()
            .or_else(|| parsed["channel"].as_str())
            .unwrap_or("Unknown")
            .to_string(),
        duration: parsed["duration"].as_f64(),
        source_url_redacted: strip_url_query(validated_url.as_str()),
    })
}

#[tauri::command]
fn start_local_download(
    request: DownloadRequest,
    app: tauri::AppHandle,
    state: State<'_, AppSecurityState>,
) -> Result<DownloadOutcomeResponse, String> {
    ensure_consent(&state)?;
    let validated_url = validate_public_media_url(&request.url)?;
    let (ytdlp_bin, _, _) = resolve_verified_sidecar("yt-dlp")?;
    let (ffmpeg_bin, _, _) = resolve_verified_sidecar("ffmpeg")?;
    let dest_dir = resolve_local_download_dir(&app)?;

    let argv = build_ytdlp_download_args(
        &validated_url,
        request.mode,
        request.quality,
        request.audio_format,
        request.bitrate,
        request.browser,
        &ffmpeg_bin,
        &dest_dir,
        "clipsave_local",
    )?;

    let out = Command::new(&ytdlp_bin)
        .args(&argv)
        .output()
        .map_err(|_| "Failed to launch verified yt-dlp sidecar.".to_string())?;

    if !out.status.success() {
        let raw_err = String::from_utf8_lossy(&out.stderr);
        return Err(format!(
            "Download failed: {}",
            scrub_sensitive_output(&raw_err)
        ));
    }

    Ok(DownloadOutcomeResponse {
        title: "Saved locally to Downloads/ClipSave".to_string(),
        output_dir: dest_dir.to_string_lossy().into_owned(),
        notice: "Only download content you own or have permission to save.".to_string(),
    })
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(AppSecurityState::default())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .invoke_handler(tauri::generate_handler![
            accept_legal_consent,
            get_sidecar_status,
            inspect_local_media,
            start_local_download
        ])
        .run(tauri::generate_context!())
        .expect("error while running ClipSave desktop application");
}
