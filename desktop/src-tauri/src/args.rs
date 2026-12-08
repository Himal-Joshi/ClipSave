use std::path::Path;

use serde::{Deserialize, Serialize};
use url::Url;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum BrowserCookieSource {
    None,
    Chrome,
    Chromium,
    Firefox,
    Edge,
    Brave,
    Opera,
    Vivaldi,
    Safari,
}

impl BrowserCookieSource {
    pub fn as_ytdlp_flag_value(self) -> Option<&'static str> {
        match self {
            Self::None => None,
            Self::Chrome => Some("chrome"),
            Self::Chromium => Some("chromium"),
            Self::Firefox => Some("firefox"),
            Self::Edge => Some("edge"),
            Self::Brave => Some("brave"),
            Self::Opera => Some("opera"),
            Self::Vivaldi => Some("vivaldi"),
            Self::Safari => Some("safari"),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum MediaMode {
    Video,
    Audio,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum VideoQuality {
    #[serde(rename = "1080")]
    Q1080,
    #[serde(rename = "720")]
    Q720,
    #[serde(rename = "480")]
    Q480,
    #[serde(rename = "best")]
    Best,
}

impl VideoQuality {
    pub fn format_selector(self) -> &'static str {
        match self {
            Self::Best => "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best",
            Self::Q1080 => "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080][ext=mp4]/best[height<=1080]/best",
            Self::Q720 => "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720][ext=mp4]/best[height<=720]/best",
            Self::Q480 => "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=480]+bestaudio/best[height<=480][ext=mp4]/best[height<=480]/best",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum AudioFormat {
    Mp3,
    M4a,
    Wav,
    Ogg,
}

impl AudioFormat {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Mp3 => "mp3",
            Self::M4a => "m4a",
            Self::Wav => "wav",
            Self::Ogg => "ogg",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum AudioBitrate {
    #[serde(rename = "128")]
    B128,
    #[serde(rename = "192")]
    B192,
    #[serde(rename = "320")]
    B320,
}

impl AudioBitrate {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::B128 => "128",
            Self::B192 => "192",
            Self::B320 => "320",
        }
    }
}

const RESERVED_NAMES: &[&str] = &[
    "con", "prn", "aux", "nul", "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8",
    "com9", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
];

pub fn sanitize_title(raw: &str) -> String {
    let mut cleaned = String::with_capacity(raw.len().min(80));
    for ch in raw.chars() {
        if ch.is_control() || matches!(ch, '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|') {
            cleaned.push('_');
        } else {
            cleaned.push(ch);
        }
    }
    let collapsed = cleaned
        .replace("..", "_")
        .trim_matches(|c: char| c == ' ' || c == '.')
        .to_string();
    let truncated: String = collapsed.chars().take(80).collect();
    if truncated.is_empty() || RESERVED_NAMES.contains(&truncated.to_ascii_lowercase().as_str()) {
        return "clipsave_media".to_string();
    }
    truncated
}

fn verify_safe_url_for_argv(url: &Url) -> Result<String, String> {
    let s = url.as_str();
    if s.starts_with('-') || s.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return Err("Refusing potentially injectable URL argument.".to_string());
    }
    if !(s.starts_with("http://") || s.starts_with("https://")) {
        return Err("Only http(s) URLs may be passed to sidecar.".to_string());
    }
    Ok(s.to_string())
}

fn push_browser_flag(args: &mut Vec<String>, browser: BrowserCookieSource) {
    if let Some(browser_name) = browser.as_ytdlp_flag_value() {
        args.push("--cookies-from-browser".to_string());
        args.push(browser_name.to_string());
    } else {
        args.push("--no-cookies".to_string());
    }
}

pub fn build_ytdlp_inspect_args(
    url: &Url,
    browser: BrowserCookieSource,
    ffmpeg_path: &Path,
) -> Result<Vec<String>, String> {
    let safe_url = verify_safe_url_for_argv(url)?;
    let mut args = vec![
        "--ignore-config".to_string(),
        "--no-playlist".to_string(),
        "--no-exec".to_string(),
        "--no-write-info-json".to_string(),
        "--dump-single-json".to_string(),
        "--skip-download".to_string(),
        "--quiet".to_string(),
        "--no-warnings".to_string(),
        "--socket-timeout".to_string(),
        "20".to_string(),
        "--ffmpeg-location".to_string(),
        ffmpeg_path.to_string_lossy().into_owned(),
    ];
    push_browser_flag(&mut args, browser);
    // Option terminator ensures yt-dlp never treats any URL content as a CLI option.
    args.push("--".to_string());
    args.push(safe_url);
    Ok(args)
}

#[allow(clippy::too_many_arguments)]
pub fn build_ytdlp_download_args(
    url: &Url,
    mode: MediaMode,
    quality: VideoQuality,
    audio_format: AudioFormat,
    bitrate: AudioBitrate,
    browser: BrowserCookieSource,
    ffmpeg_path: &Path,
    output_dir: &Path,
    suggested_title: &str,
) -> Result<Vec<String>, String> {
    let safe_url = verify_safe_url_for_argv(url)?;
    let safe_stem = sanitize_title(suggested_title);
    let out_template = output_dir
        .join(format!("{safe_stem}.%(ext)s"))
        .to_string_lossy()
        .into_owned();

    let mut args = vec![
        "--ignore-config".to_string(),
        "--no-playlist".to_string(),
        "--no-exec".to_string(),
        "--no-write-info-json".to_string(),
        "--no-progress".to_string(),
        "--newline".to_string(),
        "--retries".to_string(),
        "2".to_string(),
        "--socket-timeout".to_string(),
        "30".to_string(),
        "--ffmpeg-location".to_string(),
        ffmpeg_path.to_string_lossy().into_owned(),
    ];

    match mode {
        MediaMode::Video => {
            args.push("-f".to_string());
            args.push(quality.format_selector().to_string());
            args.push("--merge-output-format".to_string());
            args.push("mp4".to_string());
        }
        MediaMode::Audio => {
            args.push("-f".to_string());
            args.push("bestaudio/best".to_string());
            args.push("-x".to_string());
            args.push("--audio-format".to_string());
            args.push(audio_format.as_str().to_string());
            args.push("--audio-quality".to_string());
            args.push(format!("{}K", bitrate.as_str()));
        }
    }

    push_browser_flag(&mut args, browser);
    args.push("-o".to_string());
    args.push(out_template);
    args.push("--".to_string());
    args.push(safe_url);
    Ok(args)
}
