import { describe, expect, it } from "vitest";
import { detectPlatform, formatCountdown, formatDuration, isPlausibleHttpUrl } from "@/lib/platform";
import { resolveSafeApiPath } from "@/lib/api";

describe("platform helpers", () => {
  it("detects supported platforms from public URLs", () => {
    expect(detectPlatform("https://www.youtube.com/watch?v=jNQXAC9IVRw")?.label).toBe("YouTube");
    expect(detectPlatform("https://www.tiktok.com/@user/video/123")?.label).toBe("TikTok");
    expect(detectPlatform("https://www.instagram.com/reel/abc/")?.label).toBe("Instagram");
    expect(detectPlatform("https://x.com/user/status/123")?.label).toBe("X");
    expect(detectPlatform("https://www.reddit.com/r/python/comments/1/a/")?.label).toBe("Reddit");
    expect(detectPlatform("https://www.linkedin.com/posts/abc")?.label).toBe("LinkedIn");
    expect(detectPlatform("https://www.pinterest.com/pin/123/")?.label).toBe("Pinterest");
  });

  it("rejects non-http URLs in UX helper and formats duration/countdown", () => {
    expect(isPlausibleHttpUrl("javascript:alert(1)")).toBe(false);
    expect(isPlausibleHttpUrl("https://user:pass@youtube.com/watch?v=1")).toBe(false);
    expect(isPlausibleHttpUrl("https://www.youtube.com/watch?v=1")).toBe(true);
    expect(formatDuration(75)).toBe("01:15");
    expect(formatCountdown(1800)).toBe("30:00");
  });

  it("only resolves safe relative /api/ paths", () => {
    expect(resolveSafeApiPath("/api/thumbnail/abc.sig")).toMatch(/\/api\/thumbnail\/abc\.sig$/);
    expect(resolveSafeApiPath("https://evil.example.com/x.png")).toBeNull();
    expect(resolveSafeApiPath("javascript:alert(1)")).toBeNull();
    expect(resolveSafeApiPath("/api/../secret")).toBeNull();
  });
});
