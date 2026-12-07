"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Archive,
  Captions,
  CheckCircle2,
  ClipboardPaste,
  Clock,
  Download,
  FileUp,
  Image as ImageIcon,
  Loader2,
  Minimize2,
  Music,
  Scissors,
  Search,
  Video,
} from "lucide-react";
import {
  createMediaJob,
  fetchJobStatus,
  fetchMediaInfo,
  resolveSafeApiPath,
  uploadLocalMedia,
  type AudioBitrate,
  type AudioFormat,
  type JobStatusResponse,
  type JobType,
  type MediaInfoResponse,
  type SubtitleFormat,
  type ThumbnailFormat,
  type UploadTargetFormat,
  type VideoFormat,
  type VideoQuality,
} from "@/lib/api";
import {
  detectPlatform,
  formatCountdown,
  formatDuration,
  isPlausibleHttpUrl,
} from "@/lib/platform";
import { PlatformBadge } from "@/components/PlatformIcon";
import { TurnstileSlot } from "@/components/TurnstileSlot";

type SourceWorkspace = "url" | "upload" | "batch";

const VIDEO_QUALITIES: ReadonlyArray<{ value: VideoQuality; label: string }> = [
  { value: "best", label: "Best Quality" },
  { value: "1080", label: "1080p" },
  { value: "720", label: "720p" },
  { value: "480", label: "480p" },
];

const VIDEO_FORMATS: ReadonlyArray<{ value: VideoFormat; label: string }> = [
  { value: "mp4", label: "MP4" },
  { value: "webm", label: "WebM" },
  { value: "mkv", label: "MKV" },
  { value: "gif", label: "GIF" },
];

const AUDIO_FORMATS: ReadonlyArray<{ value: AudioFormat; label: string }> = [
  { value: "mp3", label: "MP3" },
  { value: "m4a", label: "M4A" },
  { value: "wav", label: "WAV" },
  { value: "ogg", label: "OGG" },
];

const UPLOAD_TARGET_FORMATS: ReadonlyArray<{ value: UploadTargetFormat; label: string }> = [
  { value: "mp4", label: "Video - MP4" },
  { value: "webm", label: "Video - WebM" },
  { value: "mkv", label: "Video - MKV" },
  { value: "gif", label: "Animation - GIF" },
  { value: "mp3", label: "Audio - MP3" },
  { value: "m4a", label: "Audio - M4A" },
  { value: "wav", label: "Audio - WAV" },
  { value: "ogg", label: "Audio - OGG" },
  { value: "srt", label: "Subtitles - SRT" },
  { value: "vtt", label: "Subtitles - VTT" },
  { value: "jpg", label: "Thumbnail - JPG" },
  { value: "png", label: "Thumbnail - PNG" },
];

const AUDIO_BITRATES: ReadonlyArray<AudioBitrate> = ["128", "192", "320"];
const DOWNLOAD_TTL_SECONDS = 1800;
const MAX_UPLOAD_BYTES = 100 * 1024 * 1024;

function parseOptionalSeconds(raw: string): number | undefined {
  const trimmed = raw.trim();
  if (!trimmed) return undefined;
  const val = Number(trimmed);
  if (!Number.isFinite(val) || val < 0) return NaN;
  return val;
}

export function ClipSaveApp() {
  const [workspace, setWorkspace] = useState<SourceWorkspace>("url");
  const [urlInput, setUrlInput] = useState("");
  const [infoLoading, setInfoLoading] = useState(false);
  const [mediaInfo, setMediaInfo] = useState<MediaInfoResponse | null>(null);

  const [jobType, setJobType] = useState<JobType>("video");
  const [videoFormat, setVideoFormat] = useState<VideoFormat>("mp4");
  const [quality, setQuality] = useState<VideoQuality>("best");
  const [audioFormat, setAudioFormat] = useState<AudioFormat>("mp3");
  const [bitrate, setBitrate] = useState<AudioBitrate>("192");
  const [subtitleFormat, setSubtitleFormat] = useState<SubtitleFormat>("srt");
  const [thumbnailFormat, setThumbnailFormat] = useState<ThumbnailFormat>("jpg");
  const [thumbTimeInput, setThumbTimeInput] = useState("1");

  const [trimStartInput, setTrimStartInput] = useState("");
  const [trimEndInput, setTrimEndInput] = useState("");
  const [targetSizeInput, setTargetSizeInput] = useState("25");

  // Local upload state
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [uploadTargetFormat, setUploadTargetFormat] = useState<UploadTargetFormat>("mp4");

  // Batch ZIP state
  const [batchUrlsText, setBatchUrlsText] = useState("");
  const [batchFormat, setBatchFormat] = useState<VideoFormat | AudioFormat>("mp4");

  const [turnstileToken, setTurnstileToken] = useState<string | null>(null);
  const [submittingJob, setSubmittingJob] = useState(false);
  const [jobStatus, setJobStatus] = useState<JobStatusResponse | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [expiryRemaining, setExpiryRemaining] = useState<number>(0);

  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const turnstileConfigured = Boolean(process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY?.trim());

  const detectedPlatform = useMemo(() => detectPlatform(urlInput), [urlInput]);
  const safeThumbSrc = useMemo(
    () => resolveSafeApiPath(mediaInfo?.thumbnail_url ?? null),
    [mediaInfo]
  );
  const safeDownloadHref = useMemo(
    () => resolveSafeApiPath(jobStatus?.download_url ?? null),
    [jobStatus]
  );

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    return () => stopPolling();
  }, [stopPolling]);

  useEffect(() => {
    if (jobStatus?.status !== "done" || expiryRemaining <= 0) return;
    const timer = setInterval(() => {
      setExpiryRemaining((prev) => (prev > 0 ? prev - 1 : 0));
    }, 1000);
    return () => clearInterval(timer);
  }, [jobStatus?.status, expiryRemaining]);

  const startPolling = useCallback(
    async (jobId: string, platformLabel: string, titleLabel: string) => {
      setJobStatus({
        job_id: jobId,
        status: "queued",
        progress: 0,
        platform: platformLabel,
        title: titleLabel,
        download_url: null,
        error: null,
      });

      const pollOnce = async () => {
        try {
          const latest = await fetchJobStatus(jobId);
          setJobStatus(latest);
          if (latest.status === "done") {
            stopPolling();
            setExpiryRemaining(DOWNLOAD_TTL_SECONDS);
          } else if (latest.status === "failed") {
            stopPolling();
            setErrorMessage(latest.error || "Media processing failed.");
          }
        } catch (err) {
          stopPolling();
          setErrorMessage(err instanceof Error ? err.message : "Lost connection while polling job.");
        }
      };

      await pollOnce();
      pollTimerRef.current = setInterval(() => {
        void pollOnce();
      }, 1000);
    },
    [stopPolling]
  );

  const handlePaste = async () => {
    setErrorMessage(null);
    if (!navigator.clipboard?.readText) {
      setErrorMessage("Clipboard access is unavailable in this browser. Please paste manually.");
      return;
    }
    try {
      const text = await navigator.clipboard.readText();
      if (text.trim()) {
        setUrlInput(text.trim());
      }
    } catch {
      setErrorMessage("Clipboard permission denied. Please paste the URL manually.");
    }
  };

  const handleInspect = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    stopPolling();
    setJobStatus(null);
    setExpiryRemaining(0);

    if (!isPlausibleHttpUrl(urlInput)) {
      setErrorMessage("Please enter a valid public http:// or https:// media URL.");
      return;
    }

    setInfoLoading(true);
    try {
      const info = await fetchMediaInfo(urlInput.trim());
      setMediaInfo(info);
    } catch (err) {
      setMediaInfo(null);
      setErrorMessage(err instanceof Error ? err.message : "Could not inspect URL.");
    } finally {
      setInfoLoading(false);
    }
  };

  const resolveTrimBounds = (): { start?: number; end?: number } | null => {
    const start = parseOptionalSeconds(trimStartInput);
    const end = parseOptionalSeconds(trimEndInput);
    if (Number.isNaN(start) || Number.isNaN(end)) {
      setErrorMessage("Trim start/end times must be valid non-negative numbers in seconds.");
      return null;
    }
    if (start !== undefined && end !== undefined && end <= start) {
      setErrorMessage("Trim end time must be greater than start time.");
      return null;
    }
    return { start, end };
  };

  const handleStartUrlJob = async () => {
    if (!mediaInfo) return;
    setErrorMessage(null);
    stopPolling();

    const trim = resolveTrimBounds();
    if (!trim) return;

    let targetSizeMb: number | undefined;
    if (jobType === "compress") {
      const parsedSize = Number(targetSizeInput);
      if (!Number.isInteger(parsedSize) || parsedSize < 1 || parsedSize > 500) {
        setErrorMessage("Target size must be an integer between 1 and 500 MB.");
        return;
      }
      targetSizeMb = parsedSize;
    }

    if (turnstileConfigured && !turnstileToken) {
      setErrorMessage("Please complete the verification check before starting.");
      return;
    }

    const resolvedTargetFormat: UploadTargetFormat =
      jobType === "video"
        ? videoFormat
        : jobType === "audio"
          ? audioFormat
          : jobType === "compress"
            ? videoFormat === "gif"
              ? "mp4"
              : videoFormat
            : jobType === "subtitle"
              ? subtitleFormat
              : thumbnailFormat;

    setSubmittingJob(true);
    try {
      const created = await createMediaJob({
        url: urlInput.trim(),
        type: jobType,
        quality,
        format: audioFormat,
        bitrate,
        target_format: resolvedTargetFormat,
        start_seconds: trim.start,
        end_seconds: trim.end,
        target_size_mb: targetSizeMb,
        thumbnail_time_seconds: Math.max(0, Number(thumbTimeInput) || 1),
        turnstile_token: turnstileToken,
      });
      await startPolling(created.job_id, mediaInfo.platform, mediaInfo.title);
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : "Could not create job.");
    } finally {
      setSubmittingJob(false);
    }
  };

  const handleStartUploadJob = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    stopPolling();
    setJobStatus(null);

    if (!selectedFile) {
      setErrorMessage("Please select a local media file to convert.");
      return;
    }
    if (selectedFile.size <= 0 || selectedFile.size > MAX_UPLOAD_BYTES) {
      setErrorMessage("Uploaded file must be between 1 byte and 100 MB.");
      return;
    }

    const trim = resolveTrimBounds();
    if (!trim) return;

    if (turnstileConfigured && !turnstileToken) {
      setErrorMessage("Please complete the verification check before uploading.");
      return;
    }

    setSubmittingJob(true);
    try {
      const created = await uploadLocalMedia({
        file: selectedFile,
        target_format: uploadTargetFormat,
        bitrate,
        start_seconds: trim.start,
        end_seconds: trim.end,
        thumbnail_time_seconds: Math.max(0, Number(thumbTimeInput) || 1),
        turnstile_token: turnstileToken,
      });
      await startPolling(created.job_id, "Local File", selectedFile.name);
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : "Upload conversion failed.");
    } finally {
      setSubmittingJob(false);
    }
  };

  const handleStartBatchJob = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    stopPolling();
    setJobStatus(null);

    const lines = batchUrlsText
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (lines.length === 0 || lines.length > 10) {
      setErrorMessage("Enter between 1 and 10 public URLs (one per line) for Batch ZIP.");
      return;
    }
    if (lines.some((u) => !isPlausibleHttpUrl(u))) {
      setErrorMessage("Every batch line must be a valid public http:// or https:// URL.");
      return;
    }
    if (turnstileConfigured && !turnstileToken) {
      setErrorMessage("Please complete the verification check before starting batch ZIP.");
      return;
    }

    setSubmittingJob(true);
    try {
      const targetFmt: UploadTargetFormat =
        batchFormat === "gif" ? "mp4" : (batchFormat as UploadTargetFormat);
      const created = await createMediaJob({
        url: lines[0],
        type: "batch",
        quality,
        format: (["mp3", "m4a", "wav", "ogg"].includes(targetFmt)
          ? targetFmt
          : "mp3") as AudioFormat,
        bitrate,
        target_format: targetFmt,
        batch_urls: lines,
        turnstile_token: turnstileToken,
      });
      await startPolling(created.job_id, "Batch Archive", `${lines.length} items`);
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : "Could not start batch job.");
    } finally {
      setSubmittingJob(false);
    }
  };

  const resolutionSummary = useMemo(() => {
    if (!mediaInfo?.formats?.length) return [];
    const seen = new Set<string>();
    const list: string[] = [];
    for (const fmt of mediaInfo.formats) {
      if (fmt.resolution && fmt.resolution !== "unknown" && !seen.has(fmt.resolution)) {
        seen.add(fmt.resolution);
        list.push(fmt.resolution);
      }
      if (list.length >= 6) break;
    }
    return list;
  }, [mediaInfo]);

  const submitLabel = useMemo(() => {
    if (submittingJob) return "Submitting Job...";
    if (jobType === "video") {
      return `Convert to ${videoFormat.toUpperCase()} (${
        quality === "best" ? "Best" : `${quality}p`
      })`;
    }
    if (jobType === "audio") {
      return `Extract ${audioFormat.toUpperCase()} (${bitrate} kbps)`;
    }
    if (jobType === "compress") {
      return `Compress Video to ${targetSizeInput || "25"} MB`;
    }
    if (jobType === "subtitle") {
      return `Extract Subtitles (${subtitleFormat.toUpperCase()})`;
    }
    return `Extract Thumbnail (${thumbnailFormat.toUpperCase()})`;
  }, [
    submittingJob,
    jobType,
    videoFormat,
    quality,
    audioFormat,
    bitrate,
    targetSizeInput,
    subtitleFormat,
    thumbnailFormat,
  ]);

  return (
    <main className="mx-auto flex w-full max-w-4xl flex-1 flex-col gap-8 px-4 py-10 sm:py-14">
      {/* Hero & Workspace Selector */}
      <section aria-labelledby="hero-heading" className="flex flex-col gap-5 text-center">
        <div className="mx-auto inline-flex items-center gap-2 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-1 text-xs font-medium text-emerald-300">
          Open-Source Media Downloader &amp; Hardened Converter
        </div>
        <h1
          id="hero-heading"
          className="text-3xl font-bold tracking-tight text-zinc-50 sm:text-5xl"
        >
          Save and convert public media cleanly.
        </h1>
        <p className="mx-auto max-w-2xl text-sm text-zinc-400 sm:text-base">
          Inspect URLs, trim, compress, extract subtitles/thumbnails, batch-ZIP playlists, or
          convert uploaded local files offline. Zero stored cookies, single-use expiring links.
        </p>

        {/* Source Mode Switcher */}
        <div
          role="tablist"
          aria-label="Media source mode"
          className="mx-auto grid w-full max-w-2xl grid-cols-3 gap-2"
        >
          <button
            type="button"
            role="tab"
            aria-selected={workspace === "url"}
            onClick={() => {
              setWorkspace("url");
              setErrorMessage(null);
            }}
            className={`rounded-xl border px-3 py-2 text-xs font-semibold transition sm:text-sm ${
              workspace === "url"
                ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                : "border-zinc-800 bg-zinc-900/70 text-zinc-400 hover:text-zinc-200"
            }`}
          >
            From URL
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={workspace === "upload"}
            onClick={() => {
              setWorkspace("upload");
              setErrorMessage(null);
            }}
            className={`rounded-xl border px-3 py-2 text-xs font-semibold transition sm:text-sm ${
              workspace === "upload"
                ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                : "border-zinc-800 bg-zinc-900/70 text-zinc-400 hover:text-zinc-200"
            }`}
          >
            Upload File
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={workspace === "batch"}
            onClick={() => {
              setWorkspace("batch");
              setErrorMessage(null);
            }}
            className={`rounded-xl border px-3 py-2 text-xs font-semibold transition sm:text-sm ${
              workspace === "batch"
                ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                : "border-zinc-800 bg-zinc-900/70 text-zinc-400 hover:text-zinc-200"
            }`}
          >
            Batch ZIP
          </button>
        </div>

        {workspace === "url" && (
          <form
            onSubmit={handleInspect}
            noValidate
            className="mx-auto mt-1 flex w-full max-w-2xl flex-col gap-3 rounded-2xl border border-zinc-800 bg-zinc-900/80 p-3 shadow-xl shadow-black/40 sm:p-4"
          >
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              <label htmlFor="media-url-input" className="sr-only">
                Media URL
              </label>
              <input
                id="media-url-input"
                type="url"
                inputMode="url"
                autoComplete="off"
                spellCheck={false}
                value={urlInput}
                onChange={(e) => setUrlInput(e.target.value)}
                placeholder="https://www.youtube.com/watch?v=..."
                className="w-full flex-1 rounded-xl border border-zinc-700/80 bg-zinc-950 px-4 py-3 text-sm text-zinc-100 placeholder-zinc-500 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/30"
              />
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={handlePaste}
                  aria-label="Paste URL from clipboard"
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-zinc-700 bg-zinc-800 px-3.5 py-3 text-xs font-medium text-zinc-200 transition hover:bg-zinc-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400"
                >
                  <ClipboardPaste className="h-4 w-4" aria-hidden="true" />
                  <span>Paste</span>
                </button>
                <button
                  type="submit"
                  disabled={infoLoading}
                  className="inline-flex flex-1 items-center justify-center gap-2 rounded-xl bg-emerald-500 px-5 py-3 text-sm font-semibold text-zinc-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-300 sm:flex-none"
                >
                  {infoLoading ? (
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  ) : (
                    <Search className="h-4 w-4" aria-hidden="true" />
                  )}
                  <span>{infoLoading ? "Inspecting..." : "Inspect"}</span>
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-zinc-400">
              <div className="flex items-center gap-2">
                <span>Platform:</span>
                {detectedPlatform ? (
                  <PlatformBadge platform={detectedPlatform} />
                ) : (
                  <span className="text-zinc-500">Waiting for URL</span>
                )}
              </div>
              <span>Only download content you own or have permission to save.</span>
            </div>
          </form>
        )}

        {workspace === "upload" && (
          <form
            onSubmit={handleStartUploadJob}
            noValidate
            className="mx-auto mt-1 flex w-full max-w-2xl flex-col gap-4 rounded-2xl border border-zinc-800 bg-zinc-900/80 p-5 text-left shadow-xl shadow-black/40"
          >
            <div className="flex flex-col gap-2">
              <label htmlFor="local-file-input" className="text-xs font-medium text-zinc-300">
                Local Media File (max 100 MB, processed offline)
              </label>
              <input
                id="local-file-input"
                type="file"
                accept=".mp4,.mov,.m4v,.mkv,.webm,.mp3,.m4a,.wav,.ogg,.flac,.gif"
                onChange={(e) => setSelectedFile(e.target.files?.[0] ?? null)}
                className="block w-full rounded-xl border border-zinc-700 bg-zinc-950 px-3 py-2.5 text-xs text-zinc-200 file:mr-3 file:rounded-lg file:border-0 file:bg-zinc-800 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-zinc-100"
              />
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="upload-format-select" className="text-xs font-medium text-zinc-300">
                  Target Output Format
                </label>
                <select
                  id="upload-format-select"
                  value={uploadTargetFormat}
                  onChange={(e) => setUploadTargetFormat(e.target.value as UploadTargetFormat)}
                  className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                >
                  {UPLOAD_TARGET_FORMATS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex flex-col gap-1.5">
                <label htmlFor="upload-bitrate-select" className="text-xs font-medium text-zinc-300">
                  Audio Bitrate
                </label>
                <select
                  id="upload-bitrate-select"
                  value={bitrate}
                  onChange={(e) => setBitrate(e.target.value as AudioBitrate)}
                  className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                >
                  {AUDIO_BITRATES.map((br) => (
                    <option key={br} value={br}>
                      {br} kbps
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="upload-trim-start" className="text-xs font-medium text-zinc-400">
                  Trim Start (seconds, optional)
                </label>
                <input
                  id="upload-trim-start"
                  type="number"
                  min={0}
                  step="0.5"
                  value={trimStartInput}
                  onChange={(e) => setTrimStartInput(e.target.value)}
                  placeholder="0"
                  className="rounded-xl border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <label htmlFor="upload-trim-end" className="text-xs font-medium text-zinc-400">
                  Trim End (seconds, optional)
                </label>
                <input
                  id="upload-trim-end"
                  type="number"
                  min={0}
                  step="0.5"
                  value={trimEndInput}
                  onChange={(e) => setTrimEndInput(e.target.value)}
                  placeholder="e.g. 30"
                  className="rounded-xl border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
                />
              </div>
            </div>

            <TurnstileSlot onTokenChange={setTurnstileToken} />

            <button
              type="submit"
              disabled={submittingJob || (turnstileConfigured && !turnstileToken)}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-500 px-5 py-3 text-sm font-semibold text-zinc-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-60"
            >
              <FileUp className="h-4 w-4" aria-hidden="true" />
              <span>
                {submittingJob
                  ? "Uploading & Validating..."
                  : `Convert Upload to ${uploadTargetFormat.toUpperCase()}`}
              </span>
            </button>
          </form>
        )}

        {workspace === "batch" && (
          <form
            onSubmit={handleStartBatchJob}
            noValidate
            className="mx-auto mt-1 flex w-full max-w-2xl flex-col gap-4 rounded-2xl border border-zinc-800 bg-zinc-900/80 p-5 text-left shadow-xl shadow-black/40"
          >
            <div className="flex flex-col gap-1.5">
              <label htmlFor="batch-urls-input" className="text-xs font-medium text-zinc-300">
                Public Media URLs (one per line, max 10 items, capped 500 MB total ZIP)
              </label>
              <textarea
                id="batch-urls-input"
                rows={4}
                value={batchUrlsText}
                onChange={(e) => setBatchUrlsText(e.target.value)}
                placeholder={"https://www.youtube.com/watch?v=...\nhttps://vimeo.com/..."}
                className="w-full rounded-xl border border-zinc-700 bg-zinc-950 p-3 text-xs text-zinc-100 placeholder-zinc-500"
              />
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="batch-format-select" className="text-xs font-medium text-zinc-300">
                  Archive Item Format
                </label>
                <select
                  id="batch-format-select"
                  value={batchFormat}
                  onChange={(e) => setBatchFormat(e.target.value as VideoFormat | AudioFormat)}
                  className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                >
                  <option value="mp4">MP4 Video</option>
                  <option value="mkv">MKV Video</option>
                  <option value="mp3">MP3 Audio</option>
                  <option value="m4a">M4A Audio</option>
                  <option value="ogg">OGG Audio</option>
                </select>
              </div>
              <div className="flex flex-col gap-1.5">
                <label htmlFor="batch-quality-select" className="text-xs font-medium text-zinc-300">
                  Quality / Resolution
                </label>
                <select
                  id="batch-quality-select"
                  value={quality}
                  onChange={(e) => setQuality(e.target.value as VideoQuality)}
                  className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                >
                  {VIDEO_QUALITIES.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <TurnstileSlot onTokenChange={setTurnstileToken} />

            <button
              type="submit"
              disabled={submittingJob || (turnstileConfigured && !turnstileToken)}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-500 px-5 py-3 text-sm font-semibold text-zinc-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-60"
            >
              <Archive className="h-4 w-4" aria-hidden="true" />
              <span>{submittingJob ? "Creating Archive..." : "Build Safe Batch ZIP"}</span>
            </button>
          </form>
        )}
      </section>

      {/* Error Alert */}
      {errorMessage && (
        <div
          role="alert"
          className="flex items-start gap-3 rounded-2xl border border-rose-500/40 bg-rose-950/50 p-4 text-sm text-rose-200"
        >
          <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" aria-hidden="true" />
          <p>{errorMessage}</p>
        </div>
      )}

      {/* URL Media Info & Conversion Options */}
      {workspace === "url" && mediaInfo && (
        <section
          aria-label="Media details and conversion options"
          className="flex flex-col gap-6 rounded-2xl border border-zinc-800 bg-zinc-900/75 p-5 shadow-lg shadow-black/30"
        >
          <div className="flex flex-col gap-4 sm:flex-row">
            {safeThumbSrc ? (
              // Proxied binary endpoint served by ClipSave backend; avoid Next image optimizer SSRF surface
              // eslint-disable-next-line @next/next/no-img-element
              <img
                src={safeThumbSrc}
                alt={`Thumbnail for ${mediaInfo.title}`}
                className="aspect-video w-full rounded-xl border border-zinc-800 object-cover sm:w-56"
              />
            ) : (
              <div className="flex aspect-video w-full items-center justify-center rounded-xl border border-zinc-800 bg-zinc-950 text-xs text-zinc-500 sm:w-56">
                No thumbnail available
              </div>
            )}

            <div className="flex flex-1 flex-col justify-between gap-2 text-left">
              <div className="flex flex-col gap-1.5">
                <div className="flex flex-wrap items-center gap-2 text-xs text-zinc-400">
                  <span className="rounded-md border border-zinc-700 bg-zinc-800 px-2 py-0.5 font-medium text-zinc-200">
                    {mediaInfo.platform}
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <Clock className="h-3.5 w-3.5" aria-hidden="true" />
                    {formatDuration(mediaInfo.duration)}
                  </span>
                </div>
                <h2 className="text-lg font-semibold text-zinc-100">{mediaInfo.title}</h2>
                <p className="text-xs text-zinc-400">Uploader: {mediaInfo.uploader}</p>
              </div>

              {resolutionSummary.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-1">
                  {resolutionSummary.map((res) => (
                    <span
                      key={res}
                      className="rounded-md border border-zinc-800 bg-zinc-950 px-2 py-0.5 text-[11px] text-zinc-400"
                    >
                      {res}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Conversion Mode Tabs */}
          <div className="flex flex-col gap-4 border-t border-zinc-800 pt-5">
            <div
              role="tablist"
              aria-label="Output media type"
              className="grid grid-cols-2 gap-2 sm:grid-cols-5"
            >
              <button
                type="button"
                role="tab"
                aria-selected={jobType === "video"}
                onClick={() => setJobType("video")}
                className={`inline-flex items-center justify-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-medium transition sm:text-sm ${
                  jobType === "video"
                    ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                    : "border-zinc-800 bg-zinc-950/60 text-zinc-400 hover:text-zinc-200"
                }`}
              >
                <Video className="h-4 w-4" aria-hidden="true" />
                <span>Video</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={jobType === "audio"}
                onClick={() => setJobType("audio")}
                className={`inline-flex items-center justify-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-medium transition sm:text-sm ${
                  jobType === "audio"
                    ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                    : "border-zinc-800 bg-zinc-950/60 text-zinc-400 hover:text-zinc-200"
                }`}
              >
                <Music className="h-4 w-4" aria-hidden="true" />
                <span>Audio Only</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={jobType === "compress"}
                onClick={() => setJobType("compress")}
                className={`inline-flex items-center justify-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-medium transition sm:text-sm ${
                  jobType === "compress"
                    ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                    : "border-zinc-800 bg-zinc-950/60 text-zinc-400 hover:text-zinc-200"
                }`}
              >
                <Minimize2 className="h-4 w-4" aria-hidden="true" />
                <span>Compress</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={jobType === "subtitle"}
                onClick={() => setJobType("subtitle")}
                className={`inline-flex items-center justify-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-medium transition sm:text-sm ${
                  jobType === "subtitle"
                    ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                    : "border-zinc-800 bg-zinc-950/60 text-zinc-400 hover:text-zinc-200"
                }`}
              >
                <Captions className="h-4 w-4" aria-hidden="true" />
                <span>Subtitles</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={jobType === "thumbnail"}
                onClick={() => setJobType("thumbnail")}
                className={`inline-flex items-center justify-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-medium transition sm:text-sm ${
                  jobType === "thumbnail"
                    ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                    : "border-zinc-800 bg-zinc-950/60 text-zinc-400 hover:text-zinc-200"
                }`}
              >
                <ImageIcon className="h-4 w-4" aria-hidden="true" />
                <span>Thumbnail</span>
              </button>
            </div>

            {jobType === "video" && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="flex flex-col gap-2">
                  <label htmlFor="video-format-select" className="text-xs font-medium text-zinc-300">
                    Container Format
                  </label>
                  <select
                    id="video-format-select"
                    value={videoFormat}
                    onChange={(e) => setVideoFormat(e.target.value as VideoFormat)}
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                  >
                    {VIDEO_FORMATS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="flex flex-col gap-2">
                  <label htmlFor="video-quality-select" className="text-xs font-medium text-zinc-300">
                    Target Resolution
                  </label>
                  <select
                    id="video-quality-select"
                    value={quality}
                    onChange={(e) => setQuality(e.target.value as VideoQuality)}
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                  >
                    {VIDEO_QUALITIES.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            )}

            {jobType === "audio" && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="flex flex-col gap-2">
                  <label htmlFor="audio-format-select" className="text-xs font-medium text-zinc-300">
                    Audio Format
                  </label>
                  <select
                    id="audio-format-select"
                    value={audioFormat}
                    onChange={(e) => setAudioFormat(e.target.value as AudioFormat)}
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                  >
                    {AUDIO_FORMATS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="flex flex-col gap-2">
                  <label htmlFor="audio-bitrate-select" className="text-xs font-medium text-zinc-300">
                    Bitrate
                  </label>
                  <select
                    id="audio-bitrate-select"
                    value={bitrate}
                    onChange={(e) => setBitrate(e.target.value as AudioBitrate)}
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                  >
                    {AUDIO_BITRATES.map((br) => (
                      <option key={br} value={br}>
                        {br} kbps
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            )}

            {jobType === "compress" && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="flex flex-col gap-2">
                  <label htmlFor="target-size-input" className="text-xs font-medium text-zinc-300">
                    Target Size (MB)
                  </label>
                  <input
                    id="target-size-input"
                    type="number"
                    min={1}
                    max={500}
                    value={targetSizeInput}
                    onChange={(e) => setTargetSizeInput(e.target.value)}
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                  />
                </div>
                <div className="flex flex-col gap-2">
                  <label htmlFor="compress-format-select" className="text-xs font-medium text-zinc-300">
                    Container Format
                  </label>
                  <select
                    id="compress-format-select"
                    value={videoFormat === "gif" ? "mp4" : videoFormat}
                    onChange={(e) => setVideoFormat(e.target.value as VideoFormat)}
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                  >
                    <option value="mp4">MP4</option>
                    <option value="webm">WebM</option>
                    <option value="mkv">MKV</option>
                  </select>
                </div>
              </div>
            )}

            {jobType === "subtitle" && (
              <div className="flex flex-col gap-2">
                <label htmlFor="subtitle-format-select" className="text-xs font-medium text-zinc-300">
                  Subtitle Format
                </label>
                <select
                  id="subtitle-format-select"
                  value={subtitleFormat}
                  onChange={(e) => setSubtitleFormat(e.target.value as SubtitleFormat)}
                  className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                >
                  <option value="srt">SRT (.srt)</option>
                  <option value="vtt">WebVTT (.vtt)</option>
                </select>
              </div>
            )}

            {jobType === "thumbnail" && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="flex flex-col gap-2">
                  <label htmlFor="thumbnail-format-select" className="text-xs font-medium text-zinc-300">
                    Image Format
                  </label>
                  <select
                    id="thumbnail-format-select"
                    value={thumbnailFormat}
                    onChange={(e) => setThumbnailFormat(e.target.value as ThumbnailFormat)}
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                  >
                    <option value="jpg">JPEG (.jpg)</option>
                    <option value="png">PNG (.png)</option>
                  </select>
                </div>
                <div className="flex flex-col gap-2">
                  <label htmlFor="thumbnail-time-input" className="text-xs font-medium text-zinc-300">
                    Timestamp (seconds)
                  </label>
                  <input
                    id="thumbnail-time-input"
                    type="number"
                    min={0}
                    step="0.5"
                    value={thumbTimeInput}
                    onChange={(e) => setThumbTimeInput(e.target.value)}
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100"
                  />
                </div>
              </div>
            )}

            {(jobType === "video" || jobType === "audio" || jobType === "compress") && (
              <div className="grid grid-cols-2 gap-3 rounded-xl border border-zinc-800/80 bg-zinc-950/50 p-3">
                <div className="flex flex-col gap-1">
                  <label
                    htmlFor="trim-start-input"
                    className="inline-flex items-center gap-1 text-xs font-medium text-zinc-400"
                  >
                    <Scissors className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>Trim Start (sec)</span>
                  </label>
                  <input
                    id="trim-start-input"
                    type="number"
                    min={0}
                    step="0.5"
                    value={trimStartInput}
                    onChange={(e) => setTrimStartInput(e.target.value)}
                    placeholder="Optional"
                    className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100"
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <label htmlFor="trim-end-input" className="text-xs font-medium text-zinc-400">
                    Trim End (sec)
                  </label>
                  <input
                    id="trim-end-input"
                    type="number"
                    min={0}
                    step="0.5"
                    value={trimEndInput}
                    onChange={(e) => setTrimEndInput(e.target.value)}
                    placeholder="Optional"
                    className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100"
                  />
                </div>
              </div>
            )}

            <TurnstileSlot onTokenChange={setTurnstileToken} />

            <button
              type="button"
              disabled={submittingJob || (turnstileConfigured && !turnstileToken)}
              onClick={handleStartUrlJob}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-500 px-5 py-3 text-sm font-semibold text-zinc-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-300"
            >
              {submittingJob ? (
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              ) : (
                <Download className="h-4 w-4" aria-hidden="true" />
              )}
              <span>{submitLabel}</span>
            </button>
          </div>
        </section>
      )}

      {/* Job Progress & Download */}
      {jobStatus && (
        <section
          aria-label="Job progress and download"
          aria-live="polite"
          className="flex flex-col gap-4 rounded-2xl border border-zinc-800 bg-zinc-900/75 p-5"
        >
          <div className="flex items-center justify-between text-sm">
            <span className="font-medium capitalize text-zinc-200">
              Status: {jobStatus.status}
            </span>
            <span className="tabular-nums text-zinc-400">{jobStatus.progress}%</span>
          </div>

          <div className="h-2.5 w-full overflow-hidden rounded-full bg-zinc-800">
            <div
              role="progressbar"
              aria-label="Conversion progress"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={jobStatus.progress}
              style={{ width: `${Math.min(100, Math.max(0, jobStatus.progress))}%` }}
              className="h-full rounded-full bg-emerald-500 transition-all duration-300"
            />
          </div>

          {jobStatus.status === "done" && safeDownloadHref && (
            <div className="flex flex-col gap-3 rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-4 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex items-center gap-2.5 text-sm text-emerald-200">
                <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-400" aria-hidden="true" />
                <div>
                  <p className="font-medium">Ready to download</p>
                  <p className="text-xs text-emerald-300/80">
                    Single-use link expires in{" "}
                    <span data-testid="expiry-countdown" className="font-mono font-semibold">
                      {formatCountdown(expiryRemaining)}
                    </span>
                  </p>
                </div>
              </div>

              <a
                href={safeDownloadHref}
                download
                className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-400 px-5 py-2.5 text-sm font-semibold text-zinc-950 transition hover:bg-emerald-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-200"
              >
                <Download className="h-4 w-4" aria-hidden="true" />
                <span>Download File</span>
              </a>
            </div>
          )}
        </section>
      )}
    </main>
  );
}
