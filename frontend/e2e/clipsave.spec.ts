import { expect, test } from "@playwright/test";

test("paste link, pick format, see progress and download link", async ({ page }) => {
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });
  page.on("pageerror", (err) => {
    pageErrors.push(err.message);
  });

  let pollCount = 0;

  await page.route("**/api/info", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        notice: "Only download content you own or have permission to save.",
        source_url: "https://www.youtube.com/watch",
        platform: "YouTube",
        title: "Me at the zoo",
        uploader: "jawed",
        duration: 19,
        thumbnail_url: "/api/thumbnail/e2e-thumb.sig",
        formats: [
          { format_id: "18", resolution: "640x360", ext: "mp4", filesize: 500000 },
          { format_id: "22", resolution: "1280x720", ext: "mp4", filesize: 1200000 },
        ],
      }),
    });
  });

  await page.route("**/api/thumbnail/**", async (route) => {
    // 1x1 transparent PNG
    const pngBase64 =
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=";
    await route.fulfill({
      status: 200,
      contentType: "image/png",
      body: Buffer.from(pngBase64, "base64"),
    });
  });

  await page.route("**/api/jobs", async (route) => {
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({
        job_id: "e2e-job-id-123456",
        status: "queued",
        notice: "Only download content you own or have permission to save.",
      }),
    });
  });

  await page.route("**/api/jobs/e2e-job-id-123456", async (route) => {
    pollCount += 1;
    if (pollCount === 1) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          job_id: "e2e-job-id-123456",
          status: "processing",
          progress: 55,
          platform: "YouTube",
          title: "Me at the zoo",
          download_url: null,
          error: null,
        }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        job_id: "e2e-job-id-123456",
        status: "done",
        progress: 100,
        platform: "YouTube",
        title: "Me at the zoo",
        download_url: "/api/download/e2e-dl-token.sig",
        error: null,
      }),
    });
  });

  await page.goto("/");

  // Verify security headers on initial document response (via API request check)
  const docResp = await page.request.get("/");
  expect(docResp.headers()["x-frame-options"]).toBe("DENY");
  expect(docResp.headers()["x-content-type-options"]).toBe("nosniff");
  expect(docResp.headers()["content-security-policy"]).toContain("object-src 'none'");

  // Enter URL and verify auto-detected YouTube badge
  const urlBox = page.getByLabel("Media URL");
  await urlBox.fill("https://www.youtube.com/watch?v=jNQXAC9IVRw");
  await expect(page.getByTestId("platform-badge")).toHaveText("YouTube");

  // Inspect metadata
  await page.getByRole("button", { name: "Inspect" }).click();
  await expect(page.getByRole("heading", { name: "Me at the zoo" })).toBeVisible();

  // Pick 720p MP4 quality and start conversion
  await page.getByLabel("Target Resolution").selectOption("720");
  await page.getByRole("button", { name: /convert to mp4 \(720p\)/i }).click();

  // Observe progress bar then completed download link + countdown
  await expect(page.getByRole("progressbar")).toBeVisible();
  await expect(page.getByRole("link", { name: /download file/i })).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("expiry-countdown")).toBeVisible();

  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
