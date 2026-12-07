import { expect, test } from "@playwright/test";

const SAMPLE_PUBLIC_MP4 =
  "https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4";

test("full-stack E2E against live Docker Compose API, worker, Redis, and Turnstile test keys", async ({
  page,
}) => {
  await page.goto("/");

  const urlBox = page.getByLabel("Media URL");
  await urlBox.fill(SAMPLE_PUBLIC_MP4);
  await expect(page.getByTestId("platform-badge")).toHaveText("Public Link");

  // Real POST /api/info against FastAPI backend (with explicit diagnostic if external MDN fixture fails)
  try {
    await page.getByRole("button", { name: "Inspect" }).click();
    await expect(page.getByRole("heading", { name: "flower" })).toBeVisible({ timeout: 25_000 });
  } catch (err) {
    throw new Error(
      `External sample video fixture (${SAMPLE_PUBLIC_MP4}) inspection failed or upstream host was unreachable/rate-limited. Check CI logs to distinguish external MDN flake from backend error. Original error: ${err instanceof Error ? err.message : String(err)}`
    );
  }

  // Wait for Cloudflare Turnstile test widget (1x00000000000000000000AA) to issue token
  const submitBtn = page.getByRole("button", { name: /convert to mp4/i });
  await expect(submitBtn).toBeEnabled({ timeout: 25_000 });

  // Real POST /api/jobs -> Redis/RQ -> Worker -> ffmpeg/yt-dlp -> GET /api/jobs/{id}
  await submitBtn.click();

  await expect(page.getByRole("progressbar")).toBeVisible({ timeout: 10_000 });
  const downloadLink = page.getByRole("link", { name: /download file/i });
  await expect(downloadLink).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("expiry-countdown")).toBeVisible();

  const href = await downloadLink.getAttribute("href");
  expect(href).toBeTruthy();
  expect(href).toContain("/api/download/");

  // Verify real file stream and single-use purge
  const dlResp = await page.request.get(href!);
  expect(dlResp.status()).toBe(200);
  expect(dlResp.headers()["x-content-type-options"]).toBe("nosniff");
  const bytes = await dlResp.body();
  expect(bytes.length).toBeGreaterThan(1000);
  expect(bytes.subarray(0, 32).includes(Buffer.from("ftyp"))).toBe(true);

  const replayResp = await page.request.get(href!);
  expect(replayResp.status()).toBe(410);
});
