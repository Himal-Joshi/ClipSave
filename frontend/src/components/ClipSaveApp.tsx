"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  ClipboardPaste,
  Clock,
  Download,
  Loader2,
  Music,
  Search,
  Video,
} from "lucide-react";
import {
  createMediaJob,
  fetchJobStatus,
  fetchMediaInfo,
  resolveSafeApiPath,
  type AudioBitrate,
  type AudioFormat,
  type JobStatusResponse,
  type JobType,
  type MediaInfoResponse,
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

const VIDEO_QUALITIES: ReadonlyArray<{ value: VideoQuality; label: string }> = [
  { value: "best", label: "Best MP4" },
  { value: "1080", label: "1080p" },
  { value: "720", label: "720p" },
  { value: "480", label: "480p" },
];

const AUDIO_FORMATS: ReadonlyArray<{ value: AudioFormat; label: string }> = [
  { value: "mp3", label: "MP3" },
  { value: "m4a", label: "M4A" },
  { value: "wav", label: "WAV" },
];

const AUDIO_BITRATES: ReadonlyArray<AudioBitrate> = ["128", "192", "320"];
const DOWNLOAD_TTL_SECONDS = 1800;

export function ClipSaveApp() {
  const [urlInput, setUrlInput] = useState("");
  const [infoLoading, setInfoLoading] = useState(false);
  const [mediaInfo, setMediaInfo] = useState<MediaInfoResponse | null>(null);

  const [jobType, setJobType] = useState<JobType>("video");
  const [quality, setQuality] = useState<VideoQuality>("best");
  const [audioFormat, setAudioFormat] = useState<AudioFormat>("mp3");
  const [bitrate, setBitrate] = useState<AudioBitrate>("192");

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

  const handleStartJob = async () => {
    if (!mediaInfo) return;
    setErrorMessage(null);
    stopPolling();

    if (turnstileConfigured && !turnstileToken) {
      setErrorMessage("Please complete the verification check before starting.");
      return;
    }

    setSubmittingJob(true);
    try {
      const created = await createMediaJob({
        url: urlInput.trim(),
        type: jobType,
        quality,
        format: audioFormat,
        bitrate,
        turnstile_token: turnstileToken,
      });

      setJobStatus({
        job_id: created.job_id,
        status: created.status,
        progress: 0,
        platform: mediaInfo.platform,
        title: mediaInfo.title,
        download_url: null,
        error: null,
      });

      const pollOnce = async () => {
        try {
          const latest = await fetchJobStatus(created.job_id);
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
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : "Could not create job.");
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

  return (
    <main className="mx-auto flex w-full max-w-4xl flex-1 flex-col gap-8 px-4 py-10 sm:py-14">
      {/* Hero */}
      <section aria-labelledby="hero-heading" className="flex flex-col gap-5 text-center">
        <div className="mx-auto inline-flex items-center gap-2 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-1 text-xs font-medium text-emerald-300">
          Open-Source Media Downloader &amp; Converter
        </div>
        <h1
          id="hero-heading"
          className="text-3xl font-bold tracking-tight text-zinc-50 sm:text-5xl"
        >
          Save and convert public media cleanly.
        </h1>
        <p className="mx-auto max-w-2xl text-sm text-zinc-400 sm:text-base">
          Paste a link to inspect formats and download MP4 video or MP3, M4A, and WAV audio.
          No accounts, no stored cookies, and expiring single-use download links.
        </p>

        <form
          onSubmit={handleInspect}
          noValidate
          className="mx-auto mt-2 flex w-full max-w-2xl flex-col gap-3 rounded-2xl border border-zinc-800 bg-zinc-900/80 p-3 shadow-xl shadow-black/40 sm:p-4"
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

      {/* Media Info & Format Picker */}
      {mediaInfo && (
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
                      className="rounded-md bg-zinc-950 px-2 py-0.5 text-[11px] text-zinc-400 border border-zinc-800"
                    >
                      {res}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Mode Tabs */}
          <div className="flex flex-col gap-4 border-t border-zinc-800 pt-5">
            <div role="tablist" aria-label="Output media type" className="grid grid-cols-2 gap-2">
              <button
                type="button"
                role="tab"
                aria-selected={jobType === "video"}
                onClick={() => setJobType("video")}
                className={`inline-flex items-center justify-center gap-2 rounded-xl border px-4 py-2.5 text-sm font-medium transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400 ${
                  jobType === "video"
                    ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                    : "border-zinc-800 bg-zinc-950/60 text-zinc-400 hover:text-zinc-200"
                }`}
              >
                <Video className="h-4 w-4" aria-hidden="true" />
                <span>Video (MP4)</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={jobType === "audio"}
                onClick={() => setJobType("audio")}
                className={`inline-flex items-center justify-center gap-2 rounded-xl border px-4 py-2.5 text-sm font-medium transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400 ${
                  jobType === "audio"
                    ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-300"
                    : "border-zinc-800 bg-zinc-950/60 text-zinc-400 hover:text-zinc-200"
                }`}
              >
                <Music className="h-4 w-4" aria-hidden="true" />
                <span>Audio Only</span>
              </button>
            </div>

            {jobType === "video" ? (
              <div className="flex flex-col gap-2">
                <label htmlFor="video-quality-select" className="text-xs font-medium text-zinc-300">
                  Target Resolution
                </label>
                <select
                  id="video-quality-select"
                  value={quality}
                  onChange={(e) => setQuality(e.target.value as VideoQuality)}
                  className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/30"
                >
                  {VIDEO_QUALITIES.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="flex flex-col gap-2">
                  <label htmlFor="audio-format-select" className="text-xs font-medium text-zinc-300">
                    Audio Format
                  </label>
                  <select
                    id="audio-format-select"
                    value={audioFormat}
                    onChange={(e) => setAudioFormat(e.target.value as AudioFormat)}
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/30"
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
                    className="rounded-xl border border-zinc-700 bg-zinc-950 px-3.5 py-2.5 text-sm text-zinc-100 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-400/30"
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

            <TurnstileSlot onTokenChange={setTurnstileToken} />

            <button
              type="button"
              disabled={submittingJob || (turnstileConfigured && !turnstileToken)}
              onClick={handleStartJob}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-500 px-5 py-3 text-sm font-semibold text-zinc-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-300"
            >
              {submittingJob ? (
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              ) : (
                <Download className="h-4 w-4" aria-hidden="true" />
              )}
              <span>
                {submittingJob
                  ? "Submitting Job..."
                  : jobType === "video"
                    ? `Convert to MP4 (${quality === "best" ? "Best" : `${quality}p`})`
                    : `Extract ${audioFormat.toUpperCase()} (${bitrate} kbps)`}
              </span>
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
