export type JobType = "video" | "audio";
export type VideoQuality = "best" | "1080" | "720" | "480";
export type AudioFormat = "mp3" | "m4a" | "wav";
export type AudioBitrate = "128" | "192" | "320";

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

export async function fetchJobStatus(jobId: string): Promise<JobStatusResponse> {
  const res = await fetch(`${getApiBaseUrl()}/api/jobs/${encodeURIComponent(jobId)}`, {
    method: "GET",
  });
  if (!res.ok) {
    throw new Error(await parseErrorDetail(res));
  }
  return (await res.json()) as JobStatusResponse;
}
