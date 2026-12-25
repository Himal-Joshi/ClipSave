# ClipSave CLI Reference

The ClipSave CLI wraps the shared `clipsave` core engine (`clipsave/cli.py`, `clipsave/engine.py`) with Click and Rich.

- `clipsave ...` works after installing from PyPI (`pipx install clipsave` or `pip install clipsave`), or editable local install (`pip install -e .`).
- `uvx clipsave ...` runs the CLI without a permanent install.
- `python -m clipsave ...` works in any environment where dependencies are installed.

> **Legal Notice:** Every CLI command prints `Only download content you own or have permission to save.` ClipSave does not bypass private, login-gated, DRM-protected, or paywalled content.

## Commands & Flags

### Top-Level Command (`clipsave --help`)

```text
Usage: clipsave [OPTIONS] COMMAND [ARGS]...

  ClipSave: open-source media downloader and converter (CLI).

Options:
  --version  Show the version and exit.
  --help     Show this message and exit.

Commands:
  audio  Download and extract audio.
  info   Inspect media metadata and available formats for a URL.
  video  Download and merge video to MP4.
```

### `clipsave info`

```text
Usage: clipsave info [OPTIONS] URL

  Inspect media metadata and available formats for a URL.

Options:
  --cookies-from-browser [brave|chrome|chromium|edge|firefox|opera|safari|vivaldi|whale]
                                  Optional local browser profile for your own
                                  session (local use only).
  --help                          Show this message and exit.
```

`info` runs `check_ffmpeg` as a warning only (exit continues if `ffmpeg` is missing) and fetches platform, title, uploader, duration, thumbnail URL, and format table.

### `clipsave video`

```text
Usage: clipsave video [OPTIONS] URL

  Download and merge video to MP4.

Options:
  --quality [1080|480|720|best]   Target maximum video resolution.  [default:
                                  best]
  --cookies-from-browser [brave|chrome|chromium|edge|firefox|opera|safari|vivaldi|whale]
                                  Optional local browser profile for your own
                                  session (local use only).
  --help                          Show this message and exit.
```

Requires `ffmpeg`. Downloads best matching video + audio streams up to the chosen resolution and merges them into `.mp4`.

### `clipsave audio`

```text
Usage: clipsave audio [OPTIONS] URL

  Download and extract audio.

Options:
  --format [m4a|mp3|ogg|wav]      Output audio format.  [default: mp3]
  --bitrate [128|192|320]         Target audio bitrate in kbps.  [default:
                                  192]
  --cookies-from-browser [brave|chrome|chromium|edge|firefox|opera|safari|vivaldi|whale]
                                  Optional local browser profile for your own
                                  session (local use only).
  --help                          Show this message and exit.
```

Requires `ffmpeg`. Downloads best available audio stream and converts it to the target codec and bitrate (for `wav`, uncompressed PCM is written).

## Examples

### Inspect Formats

```bash
clipsave info https://www.youtube.com/watch?v=jNQXAC9IVRw
```

### Download Video by Quality

```bash
# Best available quality (default)
clipsave video https://www.youtube.com/watch?v=jNQXAC9IVRw

# Capped at 720p
clipsave video --quality 720 https://www.youtube.com/watch?v=jNQXAC9IVRw

# Capped at 480p
clipsave video --quality 480 https://www.youtube.com/watch?v=jNQXAC9IVRw
```

### Extract Audio by Format & Bitrate

```bash
# Default: mp3 at 192 kbps
clipsave audio https://www.youtube.com/watch?v=jNQXAC9IVRw

# High-bitrate MP3 (320 kbps)
clipsave audio --format mp3 --bitrate 320 https://www.youtube.com/watch?v=jNQXAC9IVRw

# M4A at 128 kbps or lossless WAV container
clipsave audio --format m4a --bitrate 128 https://www.youtube.com/watch?v=jNQXAC9IVRw
clipsave audio --format wav https://www.youtube.com/watch?v=jNQXAC9IVRw
```

### Local Browser Session (`--cookies-from-browser`)

For content on your own machine that you are already signed in to and authorized to save (for example, age-checked or account-scoped clips you have access to), the CLI supports reading cookies directly in memory from a local browser profile via `clipsave/cli_cookies.py`:

```bash
clipsave info --cookies-from-browser firefox https://www.youtube.com/watch?v=jNQXAC9IVRw
```

Allowed browser values: `brave`, `chrome`, `chromium`, `edge`, `firefox`, `opera`, `safari`, `vivaldi`, `whale`.

When `--cookies-from-browser` is passed, the CLI prints:

> Warning: --cookies-from-browser uses your own local browser session for local use only. ClipSave does not store or transmit cookies, and does not bypass DRM, paywalls, or private content.

`clipsave/cli_cookies.py` is strictly isolated to the CLI (`tests/test_isolation.py` enforces that `clipsave/api` and `clipsave/worker` never import it).

## Output Location & Filenames

- **Directory:** `CLIPSAVE_DOWNLOAD_DIR` (defaults to `./downloads`). Created automatically if missing.
- **Filename:** The media title is NFKC-normalized, stripped of control/path characters and Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`), and truncated to 120 characters (`sanitize_filename` in `clipsave/security.py`).
- **Collisions:** If `<title>.<ext>` already exists, ClipSave writes `<title> (1).<ext>`, `<title> (2).<ext>`, up to `(999)`.
- **Path safety:** Output paths are resolved and verified with `is_relative_to(download_dir)` before moving files out of the temporary working directory.

## Exit Codes & Error Reference

| Exit Code | Meaning |
| --- | --- |
| `0` | Command completed successfully. |
| `1` | Runtime error (`ClipSaveError`), invalid configuration (`Settings.from_env()`), or missing `ffmpeg` for `video`/`audio`. |
| `2` | Invalid CLI syntax, unknown flag, or value outside a Click `Choice` allowlist. |

### Error Messages, Causes, and Actions

| CLI Output | Cause | What to Do |
| --- | --- | --- |
| `Configuration error: ...` | Invalid environment variable (e.g., relative `CLIPSAVE_FFMPEG_PATH`, non-integer cap, or invalid `CLIPSAVE_EGRESS_PROXY_URL`). | Fix `.env` or shell environment variables and retry. |
| `Startup check failed: ffmpeg is not installed or not on PATH. Video merging and audio extraction require ffmpeg.` | `video` or `audio` ran without a usable `ffmpeg` binary. | Install `ffmpeg` on `PATH` or set `CLIPSAVE_FFMPEG_PATH` to an absolute regular file path. |
| `Startup notice: yt-dlp <ver> is outdated (...). Consider upgrading.` | Installed `yt-dlp` is older than `CLIPSAVE_YTDLP_MAX_AGE_DAYS` (default `30`). Warning only; execution continues. | Update `yt-dlp` (`pip install -U yt-dlp`) if extractors fail. |
| `Error: Only http and https URLs are allowed.` / `URL points to a non-public IP address.` / `URL points to a local or internal hostname.` | Invalid scheme (`file://`, `ftp://`), malformed URL, embedded credentials (`user:pass@`), obfuscated IP, or private/loopback/metadata target. | Pass a valid public `http://` or `https://` URL without embedded credentials. |
| `Error: Unsupported site or URL format.` | `yt-dlp` has no extractor matching the URL (`UnsupportedSiteError`). | Check the URL for typos or verify whether `yt-dlp` supports the site. |
| `Error: Authentication or permission is required to access this media. ClipSave does not bypass login, DRM, or paywalled content.` | Upstream returned HTTP 401/403 or requested login/age confirmation (`LoginRequiredError`). | If you are legitimately signed in locally, retry on your own machine with `--cookies-from-browser <browser>`. Private/DRM media is not supported. |
| `Error: This media is geo-blocked or IP-restricted in your region.` | Upstream blocked the request by country or IP range (`GeoBlockedError`). | Some platforms block datacenter/VPN IPs; check whether the link opens in a normal browser on your connection. |
| `Error: This media has been removed or contains no downloadable video.` | Post was deleted, private/404, or contains only text/images (`MediaRemovedError`). | Confirm the URL resolves to a public video/audio post in your browser. |
| `Error: Network error while reaching the media source. Please try again.` | Timeout, DNS failure, TLS error, HTTP 429, or HTTP 5xx from upstream (`NetworkError`). | Check network connectivity, proxy settings, or wait before retrying. |
| `Error: Redirect target blocked by SSRF policy.` | An HTTP redirect pointed to a loopback, private, or metadata address (`RedirectBlockedError`). | Do not use untrusted redirecting URLs. |
| `Error: Could not extract media from the provided URL.` | Upstream extractor markup changed or returned no usable stream (`ExtractionError`). | Upgrade `yt-dlp` and retry. |
| `Error: Job exceeded hard wall-clock timeout (<N>s) and was killed.` | Subprocess exceeded `CLIPSAVE_JOB_TIMEOUT_SECONDS` (default `300`). | Increase `CLIPSAVE_JOB_TIMEOUT_SECONDS` if downloading a large allowed file over a slow link. |

## Operator Subcommands (`clipsave.ops`)

Server operators run maintenance commands directly inside the `api` container via `python -m clipsave.ops` (`clipsave/ops.py`):

- `block-ip <ip>` / `unblock-ip <ip>`
- `block-url <url> [--reason ...]` / `unblock-url <url>`
- `cleanup` (immediate expired-directory and disk-cap sweep)
- `dlq-list` (list redacted dead-letter job entries from Redis)

## Troubleshooting

- **`ffmpeg` not found on PATH:** Install `ffmpeg` (`winget install Gyan.FFmpeg` on Windows, `sudo apt install ffmpeg` on Debian/Ubuntu, `brew install ffmpeg` on macOS) or set `CLIPSAVE_FFMPEG_PATH` to an absolute path to the regular `ffmpeg` binary (not a symlink).
- **`CLIPSAVE_FFMPEG_PATH` rejected:** In CLI mode, `validate_ffmpeg_override` requires an **absolute** path to an **existing regular file** (not a directory or symlink). In server mode (`CLIPSAVE_SERVER_MODE=1`), `CLIPSAVE_FFMPEG_PATH` is intentionally ignored and `/usr/bin/ffmpeg` is used.
- **Outdated `yt-dlp`:** Extractors break when platforms change page layouts. Run `pip install --upgrade yt-dlp` (or set `CLIPSAVE_SKIP_UPDATE_CHECK=1` to silence offline startup checks).
- **PowerShell script activation blocked:** If `.venv\Scripts\Activate.ps1` fails with `running scripts is disabled on this system`, either run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` or invoke executables directly without activating: `.\.venv\Scripts\clipsave.exe --help` or `.\.venv\Scripts\python.exe -m clipsave --help`.
- **`clipsave` command not found:** Ensure you ran `pip install -e .` inside the active virtual environment, or use `python -m clipsave` directly.
