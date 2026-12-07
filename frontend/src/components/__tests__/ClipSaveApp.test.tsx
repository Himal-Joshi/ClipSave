import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ClipSaveApp } from "@/components/ClipSaveApp";
import { SiteFooter } from "@/components/SiteFooter";

describe("ClipSaveApp", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
  });

  it("auto-detects platform on input/paste, escapes untrusted metadata, and completes download flow", async () => {
    vi.stubEnv("NEXT_PUBLIC_TURNSTILE_SITE_KEY", "");
    const user = userEvent.setup();

    Object.defineProperty(navigator, "clipboard", {
      value: {
        readText: vi.fn().mockResolvedValue("https://www.youtube.com/watch?v=jNQXAC9IVRw"),
      },
      configurable: true,
    });

    const fetchMock = vi
      .fn()
      // POST /api/info
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          notice: "Only download content you own or have permission to save.",
          source_url: "https://www.youtube.com/watch",
          platform: "YouTube",
          title: '<script>alert("xss")</script> Me at the zoo',
          uploader: "<img src=x onerror=alert(1)>",
          duration: 19,
          thumbnail_url: "/api/thumbnail/thumb-token.sig",
          formats: [{ format_id: "18", resolution: "640x360", ext: "mp4", filesize: 500000 }],
        }),
      })
      // POST /api/jobs
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          job_id: "job_1234567890",
          status: "queued",
          notice: "Only download content you own or have permission to save.",
        }),
      })
      // GET /api/jobs/{job_id}
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          job_id: "job_1234567890",
          status: "done",
          progress: 100,
          platform: "YouTube",
          title: "Me at the zoo",
          download_url: "/api/download/dl-token.sig",
          error: null,
        }),
      });

    vi.stubGlobal("fetch", fetchMock);

    render(
      <>
        <ClipSaveApp />
        <SiteFooter />
      </>
    );

    // Click Paste button
    await user.click(screen.getByRole("button", { name: /paste url/i }));
    expect(screen.getByTestId("platform-badge")).toHaveTextContent("YouTube");

    // Inspect URL
    await user.click(screen.getByRole("button", { name: /inspect/i }));

    // Verify metadata is escaped as plain text (no <script> or injected <img> element)
    const heading = await screen.findByRole("heading", { level: 2 });
    expect(heading).toHaveTextContent('<script>alert("xss")</script> Me at the zoo');
    expect(heading.querySelector("script")).toBeNull();
    expect(document.querySelector('img[src="x"]')).toBeNull();

    // Thumbnail loaded strictly through /api/thumbnail/ proxy
    const thumbImg = screen.getByRole("img");
    expect(thumbImg.getAttribute("src")).toContain("/api/thumbnail/thumb-token.sig");

    // Switch to Audio tab and pick WAV + 320 kbps
    await user.click(screen.getByRole("tab", { name: /audio only/i }));
    await user.selectOptions(screen.getByLabelText(/audio format/i), "wav");
    await user.selectOptions(screen.getByLabelText(/bitrate/i), "320");

    // Verify Turnstile slot is rendered
    expect(screen.getByTestId("turnstile-slot")).toBeInTheDocument();

    // Submit conversion job
    await user.click(screen.getByRole("button", { name: /extract wav \(320 kbps\)/i }));

    await waitFor(() => {
      expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "100");
    });

    const downloadLink = screen.getByRole("link", { name: /download file/i });
    expect(downloadLink).toHaveAttribute("href", expect.stringContaining("/api/download/dl-token.sig"));
    expect(screen.getByTestId("expiry-countdown")).toHaveTextContent("30:00");

    // Legal notice and footer links present
    expect(screen.getAllByText(/only download content you own or have permission to save/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole("link", { name: /terms/i })).toHaveAttribute("href", "/terms");
    expect(screen.getByRole("link", { name: /privacy/i })).toHaveAttribute("href", "/privacy");
    expect(screen.getByRole("link", { name: /dmca/i })).toHaveAttribute("href", "/dmca");
  });

  it("shows clear error alert when URL validation or API fails", async () => {
    const user = userEvent.setup();
    render(<ClipSaveApp />);

    await user.type(screen.getByLabelText(/media url/i), "file:///etc/passwd");
    await user.click(screen.getByRole("button", { name: /inspect/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/valid public http/i);
  });

  it("supports uploading local media files for offline conversion", async () => {
    vi.stubEnv("NEXT_PUBLIC_TURNSTILE_SITE_KEY", "");
    const user = userEvent.setup();

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          job_id: "job_upload_123",
          status: "queued",
          notice: "Only download content you own or have permission to save.",
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          job_id: "job_upload_123",
          status: "done",
          progress: 100,
          platform: "Local File",
          title: "sample",
          download_url: "/api/download/upload-dl.sig",
          error: null,
        }),
      });
    vi.stubGlobal("fetch", fetchMock);

    render(<ClipSaveApp />);
    await user.click(screen.getByRole("tab", { name: /upload file/i }));

    const file = new File([new Uint8Array(64)], "sample.mp4", { type: "video/mp4" });
    await user.upload(screen.getByLabelText(/local media file/i), file);
    await user.selectOptions(screen.getByLabelText(/target output format/i), "webm");
    await user.click(screen.getByRole("button", { name: /convert upload to webm/i }));

    await waitFor(() => {
      expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "100");
    });
    expect(screen.getByRole("link", { name: /download file/i })).toHaveAttribute(
      "href",
      expect.stringContaining("/api/download/upload-dl.sig")
    );
  });
});
