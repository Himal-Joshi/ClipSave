export type JobType = "video" | "audio" | "compress" | "subtitle" | "thumbnail" | "batch";
export type VideoQuality = "best" | "1080" | "720" | "480";
export type VideoFormat = "mp4" | "webm" | "mkv" | "gif";
export type AudioFormat = "mp3" | "m4a" | "wav" | "ogg";
export type AudioBitrate = "128" | "192" | "320";
export type SubtitleFormat = "srt" | "vtt";
export type ThumbnailFormat = "jpg" | "png";
export type UploadTargetFormat =
  | "mp4"
  | "webm"
  | "mkv"
  | "gif"
  | "mp3"
  | "m4a"
  | "wav"
  | "ogg"
  | "srt"
  | "vtt"
  | "jpg"
  | "png";

export interface MediaFormatItem {
  format_id: string;
  resolution: string;
  ext: string;
  filesize: number | null;
}

export interface MediaInfoResponse {
  notice: string;
  source_url: string;
  platform: string;
  title: string;
  uploader: string;
  duration: number | null;
  thumbnail_url: string | null;
  formats: MediaFormatItem[];
}

export interface JobCreatePayload {
  url: string;
  type: JobType;
  quality: VideoQuality;
  format: AudioFormat;
  bitrate: AudioBitrate;
  target_format?: UploadTargetFormat;
  start_seconds?: number;
  end_seconds?: number;
  target_size_mb?: number;
  thumbnail_time_seconds?: number;
  batch_urls?: string[];
  turnstile_token?: string | null;
}

export interface UploadConvertPayload {
  file: File;
  target_format: UploadTargetFormat;
  bitrate: AudioBitrate;
  start_seconds?: number;
  end_seconds?: number;
  target_size_mb?: number;
  thumbnail_time_seconds?: number;
  turnstile_token?: string | null;
}

export interface JobCreateResponse {
  job_id: string;
  status: string;
  notice: string;
}

export interface JobStatusResponse {
  job_id: string;
  status: "queued" | "processing" | "done" | "failed" | string;
  progress: number;
  platform: string | null;
  title: string | null;
  download_url: string | null;
  error: string | null;
}

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
  if (!configured) return "http://127.0.0.1:8000";
  return configured.replace(/\/+$/, "");
}

/**
 * Resolve only safe relative `/api/...` paths returned by our backend.
 * Prevents arbitrary external URLs, `javascript:`, or `data:` payloads from being rendered.
 */
export function resolveSafeApiPath(path: string | null): string | null {
  if (!path) return null;
  const trimmed = path.trim();
  if (!trimmed.startsWith("/api/") || trimmed.includes("..")) {
    return null;
  }
  return `${getApiBaseUrl()}${trimmed}`;
}

async function parseErrorDetail(res: Response): Promise<string> {
  try {
    const data = (await res.json()) as { detail?: unknown };
    if (typeof data.detail === "string" && data.detail.trim()) {
      return data.detail;
    }
  } catch {
    // Ignore non-JSON error body
  }
  return `Request failed (${res.status}).`;
}

let activeSessionToken: string | null = null;

function captureSessionHeader(res: Response): void {
  const tok = res.headers?.get?.("X-ClipSave-Session");
  if (tok && tok.trim()) {
    activeSessionToken = tok.trim();
  }
}

function buildJsonHeaders(): Record<string, string> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (activeSessionToken) {
    headers["X-ClipSave-Session"] = activeSessionToken;
  }
  return headers;
}

export async function fetchMediaInfo(url: string): Promise<MediaInfoResponse> {
  const res = await fetch(`${getApiBaseUrl()}/api/info`, {
    method: "POST",
    headers: buildJsonHeaders(),
    body: JSON.stringify({ url }),
  });
  captureSessionHeader(res);
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res));
  }
  return (await res.json()) as MediaInfoResponse;
}

export async function createMediaJob(payload: JobCreatePayload): Promise<JobCreateResponse> {
  const res = await fetch(`${getApiBaseUrl()}/api/jobs`, {
    method: "POST",
    headers: buildJsonHeaders(),
    body: JSON.stringify(payload),
  });
  captureSessionHeader(res);
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res));
  }
  return (await res.json()) as JobCreateResponse;
}

export async function uploadLocalMedia(payload: UploadConvertPayload): Promise<JobCreateResponse> {
  const form = new FormData();
  form.append("file", payload.file);
  form.append("target_format", payload.target_format);
  form.append("bitrate", payload.bitrate);
  if (payload.start_seconds !== undefined) {
    form.append("start_seconds", String(payload.start_seconds));
  }
  if (payload.end_seconds !== undefined) {
    form.append("end_seconds", String(payload.end_seconds));
  }
  if (payload.target_size_mb !== undefined) {
    form.append("target_size_mb", String(payload.target_size_mb));
  }
  if (payload.thumbnail_time_seconds !== undefined) {
    form.append("thumbnail_time_seconds", String(payload.thumbnail_time_seconds));
  }
  if (payload.turnstile_token) {
    form.append("turnstile_token", payload.turnstile_token);
  }
  const headers: Record<string, string> = {};
  if (activeSessionToken) {
    headers["X-ClipSave-Session"] = activeSessionToken;
  }
  const res = await fetch(`${getApiBaseUrl()}/api/uploads`, {
    method: "POST",
    headers,
    body: form,
  });
  captureSessionHeader(res);
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res));
  }
  return (await res.json()) as JobCreateResponse;
}

export async function fetchJobStatus(jobId: string): Promise<JobStatusResponse> {
  const res = await fetch(`${getApiBaseUrl()}/api/jobs/${encodeURIComponent(jobId)}`, {
    method: "GET",
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res));
  }
  return (await res.json()) as JobStatusResponse;
}
