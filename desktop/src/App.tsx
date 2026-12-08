import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";

export type BrowserSource =
  | "none"
  | "chrome"
  | "chromium"
  | "firefox"
  | "edge"
  | "brave"
  | "opera"
  | "vivaldi"
  | "safari";

export type MediaMode = "video" | "audio";
export type VideoQuality = "1080" | "720" | "480" | "best";
export type AudioFormat = "mp3" | "m4a" | "wav" | "ogg";
export type AudioBitrate = "128" | "192" | "320";

export interface SidecarStatus {
  ytdlp_ready: boolean;
  ytdlp_version: string;
  ytdlp_sha256: string;
  ffmpeg_ready: boolean;
  ffmpeg_version: string;
  ffmpeg_sha256: string;
  errors: string[];
}

export interface MediaInspectResult {
  title: string;
  uploader: string;
  duration: number | null;
  source_url_redacted: string;
}

export interface DownloadOutcome {
  title: string;
  output_dir: string;
  notice: string;
}

const BROWSER_OPTIONS: Array<{ value: BrowserSource; label: string }> = [
  { value: "none", label: "No browser cookies (public link)" },
  { value: "firefox", label: "Mozilla Firefox (local session)" },
  { value: "chrome", label: "Google Chrome (local session)" },
  { value: "edge", label: "Microsoft Edge (local session)" },
  { value: "brave", label: "Brave Browser (local session)" },
  { value: "chromium", label: "Chromium (local session)" },
  { value: "opera", label: "Opera (local session)" },
  { value: "vivaldi", label: "Vivaldi (local session)" },
  { value: "safari", label: "Safari (macOS local session)" },
];

export function DesktopApp() {
  const [consentChecked, setConsentChecked] = useState(false);
  const [consentAccepted, setConsentAccepted] = useState(false);
  const [sidecars, setSidecars] = useState<SidecarStatus | null>(null);

  const [url, setUrl] = useState("");
  const [browser, setBrowser] = useState<BrowserSource>("none");
  const [mode, setMode] = useState<MediaMode>("video");
  const [quality, setQuality] = useState<VideoQuality>("1080");
  const [audioFormat, setAudioFormat] = useState<AudioFormat>("mp3");
  const [bitrate, setBitrate] = useState<AudioBitrate>("192");

  const [busy, setBusy] = useState(false);
  const [inspectInfo, setInspectInfo] = useState<MediaInspectResult | null>(null);
  const [outcome, setOutcome] = useState<DownloadOutcome | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    invoke<SidecarStatus>("get_sidecar_status")
      .then((res) => setSidecars(res))
      .catch(() => setSidecars(null));
  }, []);

  async function handleAcceptConsent() {
    if (!consentChecked) {
      return;
    }
    setErrorMsg(null);
    const ok = await invoke<boolean>("accept_legal_consent", { accepted: true });
    setConsentAccepted(Boolean(ok));
  }

  async function handleInspect() {
    setBusy(true);
    setErrorMsg(null);
    setOutcome(null);
    try {
      const info = await invoke<MediaInspectResult>("inspect_local_media", {
        url,
        browser,
      });
      setInspectInfo(info);
    } catch (err) {
      setErrorMsg(typeof err === "string" ? err : "Failed to inspect media locally.");
    } finally {
      setBusy(false);
    }
  }

  async function handleDownload() {
    setBusy(true);
    setErrorMsg(null);
    setOutcome(null);
    try {
      const res = await invoke<DownloadOutcome>("start_local_download", {
        request: {
          url,
          mode,
          quality,
          audio_format: audioFormat,
          bitrate,
          browser,
        },
      });
      setOutcome(res);
    } catch (err) {
      setErrorMsg(typeof err === "string" ? err : "Local download failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="app-shell">
      <section className="card">
        <div className="header-bar">
          <h1>ClipSave Desktop (Local-Only)</h1>
          <span className="badge">Zero Server Transfer</span>
        </div>
        <div className="notice-banner">
          Only download content you own or have permission to save. ClipSave does not bypass
          DRM, login gates, or paywalled content.
        </div>
        {sidecars && (
          <div className="meta-table" data-testid="sidecar-status">
            <span>
              yt-dlp: {sidecars.ytdlp_ready ? `verified (${sidecars.ytdlp_version})` : "missing"}
            </span>
            <span>
              ffmpeg: {sidecars.ffmpeg_ready ? `verified (${sidecars.ffmpeg_version})` : "missing"}
            </span>
          </div>
        )}
      </section>

      {!consentAccepted ? (
        <section className="card" data-testid="consent-screen">
          <h2>Local Session Access &amp; Privacy Consent</h2>
          <p>
            Before downloading media that requires your own signed-in session, please review what
            ClipSave accesses:
          </p>
          <ul className="consent-list">
            <li>
              <strong>What is accessed:</strong> Only when you select a browser below, the bundled{" "}
              <code>yt-dlp</code> binary reads that browser profile locally on your machine to fetch
              media you already have permission to view.
            </li>
            <li>
              <strong>Zero server exposure:</strong> Your cookies, tokens, and media URLs are{" "}
              <strong>never</strong> sent to any ClipSave server and are never written to ClipSave
              disk logs or analytics.
            </li>
            <li>
              <strong>Checksum-verified binaries:</strong> Sidecar binaries are SHA-256 verified
              before every execution, and updates require signed release artifacts.
            </li>
          </ul>
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={consentChecked}
              onChange={(e) => setConsentChecked(e.target.checked)}
            />
            <span>
              I understand that downloads run strictly on my own device, no ClipSave servers are
              used, and I will only download content I own or have permission to save.
            </span>
          </label>
          <button
            type="button"
            className="btn-primary"
            disabled={!consentChecked}
            onClick={handleAcceptConsent}
          >
            Accept &amp; Continue
          </button>
        </section>
      ) : (
        <section className="card" data-testid="downloader-workspace">
          <h2>Local Media Fetch &amp; Convert</h2>
          <label className="field">
            Media URL (http:// or https://, validated locally)
            <input
              type="url"
              placeholder="https://example.com/watch?v=..."
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </label>

          <div className="field-grid">
            <label className="field">
              Local Browser Session (In-Memory Only)
              <select
                value={browser}
                onChange={(e) => setBrowser(e.target.value as BrowserSource)}
              >
                {BROWSER_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>

            <label className="field">
              Output Mode
              <select value={mode} onChange={(e) => setMode(e.target.value as MediaMode)}>
                <option value="video">Video (MP4)</option>
                <option value="audio">Audio Extraction</option>
              </select>
            </label>

            {mode === "video" ? (
              <label className="field">
                Video Quality
                <select
                  value={quality}
                  onChange={(e) => setQuality(e.target.value as VideoQuality)}
                >
                  <option value="1080">1080p MP4</option>
                  <option value="720">720p MP4</option>
                  <option value="480">480p MP4</option>
                  <option value="best">Best MP4</option>
                </select>
              </label>
            ) : (
              <>
                <label className="field">
                  Audio Format
                  <select
                    value={audioFormat}
                    onChange={(e) => setAudioFormat(e.target.value as AudioFormat)}
                  >
                    <option value="mp3">MP3</option>
                    <option value="m4a">M4A</option>
                    <option value="wav">WAV</option>
                    <option value="ogg">OGG</option>
                  </select>
                </label>
                <label className="field">
                  Audio Bitrate
                  <select
                    value={bitrate}
                    onChange={(e) => setBitrate(e.target.value as AudioBitrate)}
                  >
                    <option value="128">128 kbps</option>
                    <option value="192">192 kbps</option>
                    <option value="320">320 kbps</option>
                  </select>
                </label>
              </>
            )}
          </div>

          <div className="actions-row">
            <button
              type="button"
              className="btn-secondary"
              disabled={busy || !url.trim()}
              onClick={handleInspect}
            >
              Inspect Locally
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={busy || !url.trim()}
              onClick={handleDownload}
            >
              Save to Downloads
            </button>
          </div>

          {inspectInfo && (
            <div className="status-ok" data-testid="inspect-result">
              <strong>{inspectInfo.title}</strong> — {inspectInfo.uploader} (
              {inspectInfo.source_url_redacted})
            </div>
          )}

          {outcome && (
            <div className="status-ok" data-testid="download-result">
              <strong>{outcome.title}</strong> in <code>{outcome.output_dir}</code>
            </div>
          )}

          {errorMsg && (
            <div className="status-err" role="alert">
              {errorMsg}
            </div>
          )}
        </section>
      )}
    </main>
  );
}
