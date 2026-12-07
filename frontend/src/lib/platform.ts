export type PlatformId =
  | "youtube"
  | "tiktok"
  | "instagram"
  | "facebook"
  | "x"
  | "reddit"
  | "linkedin"
  | "pinterest"
  | "other";

export interface PlatformMatch {
  id: PlatformId;
  label: string;
  accentClass: string;
}

const PLATFORM_RULES: ReadonlyArray<{ suffixes: readonly string[]; match: PlatformMatch }> = [
  {
    suffixes: ["youtube.com", "youtu.be"],
    match: {
      id: "youtube",
      label: "YouTube",
      accentClass: "bg-rose-500/15 text-rose-300 border-rose-500/30",
    },
  },
  {
    suffixes: ["tiktok.com"],
    match: {
      id: "tiktok",
      label: "TikTok",
      accentClass: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
    },
  },
  {
    suffixes: ["instagram.com"],
    match: {
      id: "instagram",
      label: "Instagram",
      accentClass: "bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/30",
    },
  },
  {
    suffixes: ["facebook.com", "fb.watch"],
    match: {
      id: "facebook",
      label: "Facebook",
      accentClass: "bg-blue-500/15 text-blue-300 border-blue-500/30",
    },
  },
  {
    suffixes: ["x.com", "twitter.com"],
    match: {
      id: "x",
      label: "X",
      accentClass: "bg-zinc-500/20 text-zinc-200 border-zinc-500/40",
    },
  },
  {
    suffixes: ["reddit.com", "redd.it"],
    match: {
      id: "reddit",
      label: "Reddit",
      accentClass: "bg-orange-500/15 text-orange-300 border-orange-500/30",
    },
  },
  {
    suffixes: ["linkedin.com"],
    match: {
      id: "linkedin",
      label: "LinkedIn",
      accentClass: "bg-sky-500/15 text-sky-300 border-sky-500/30",
    },
  },
  {
    suffixes: ["pinterest.com", "pin.it"],
    match: {
      id: "pinterest",
      label: "Pinterest",
      accentClass: "bg-red-500/15 text-red-300 border-red-500/30",
    },
  },
];

export function detectPlatform(rawUrl: string): PlatformMatch | null {
  const trimmed = rawUrl.trim();
  if (!trimmed) return null;
  let host = "";
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return null;
    }
    host = parsed.hostname.toLowerCase().replace(/\.$/, "");
  } catch {
    return null;
  }

  for (const rule of PLATFORM_RULES) {
    if (rule.suffixes.some((s) => host === s || host.endsWith(`.${s}`))) {
      return rule.match;
    }
  }
  return {
    id: "other",
    label: "Public Link",
    accentClass: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  };
}

export function isPlausibleHttpUrl(rawUrl: string): boolean {
  const trimmed = rawUrl.trim();
  if (!trimmed || trimmed.length > 2048) return false;
  try {
    const parsed = new URL(trimmed);
    return (
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      Boolean(parsed.hostname) &&
      !parsed.username &&
      !parsed.password
    );
  } catch {
    return false;
  }
}

export function formatDuration(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) {
    return "Unknown";
  }
  const total = Math.floor(seconds);
  const hrs = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return hrs > 0 ? `${pad(hrs)}:${pad(mins)}:${pad(secs)}` : `${pad(mins)}:${pad(secs)}`;
}

export function formatCountdown(remainingSeconds: number): string {
  const clamped = Math.max(0, Math.floor(remainingSeconds));
  const mins = Math.floor(clamped / 60);
  const secs = clamped % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}
