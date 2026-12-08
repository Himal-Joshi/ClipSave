import "@testing-library/jest-dom/vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { DesktopApp } from "./App";

const invokeMock = vi.fn();

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (cmd: string, args?: unknown) => invokeMock(cmd, args),
}));

describe("ClipSave Desktop Consent & Local-Only UI", () => {
  it("requires consent acknowledgment and legal notice before enabling downloads", async () => {
    invokeMock.mockImplementation(async (cmd: string) => {
      if (cmd === "get_sidecar_status") {
        return {
          ytdlp_ready: true,
          ytdlp_version: "2026.12.06",
          ytdlp_sha256: "abc",
          ffmpeg_ready: true,
          ffmpeg_version: "7.1-static",
          ffmpeg_sha256: "def",
          errors: [],
        };
      }
      if (cmd === "accept_legal_consent") {
        return true;
      }
      if (cmd === "inspect_local_media") {
        return {
          title: "My Own Clip",
          uploader: "Self",
          duration: 15,
          source_url_redacted: "https://example.com/watch",
        };
      }
      return null;
    });

    const user = userEvent.setup();
    render(<DesktopApp />);

    expect(
      screen.getByText(/Only download content you own or have permission to save\./i)
    ).toBeInTheDocument();
    expect(screen.getByTestId("consent-screen")).toBeInTheDocument();
    expect(screen.queryByTestId("downloader-workspace")).not.toBeInTheDocument();

    const continueBtn = screen.getByRole("button", { name: /Accept & Continue/i });
    expect(continueBtn).toBeDisabled();

    await user.click(screen.getByRole("checkbox"));
    expect(continueBtn).toBeEnabled();
    await user.click(continueBtn);

    await waitFor(() => {
      expect(screen.getByTestId("downloader-workspace")).toBeInTheDocument();
    });

    await user.type(screen.getByLabelText(/Media URL/i), "https://example.com/watch?v=1&token=secret");
    await user.selectOptions(screen.getByLabelText(/Local Browser Session/i), "firefox");
    await user.click(screen.getByRole("button", { name: /Inspect Locally/i }));

    await waitFor(() => {
      expect(screen.getByTestId("inspect-result")).toHaveTextContent("My Own Clip");
    });
    expect(invokeMock).toHaveBeenCalledWith("inspect_local_media", {
      url: "https://example.com/watch?v=1&token=secret",
      browser: "firefox",
    });
  });
});
