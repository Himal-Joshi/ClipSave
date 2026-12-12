# ClipSave Desktop App (`desktop/`)

ClipSave Desktop (`com.clipsave.desktop`, v0.6.0) is a **100% local-only** Tauri v2 + React 19 application designed for saving media you have access to on your own machine—including content accessible via your own local browser session—without sending cookies, tokens, or URLs to any remote ClipSave server.

## 1. Architecture & Local Execution Model

```mermaid
flowchart LR
    UI["React 19 WebView UI<br/>(connect-src 'none', withGlobalTauri: false)"]
    IPC["Tauri v2 Commands<br/>(desktop/src-tauri/src/lib.rs)"]
    VAL["url_validator.rs<br/>(SSRF + DNS check)"]
    ARGS["args.rs<br/>(Allowlisted argv + '--' terminator)"]
    CHK["sidecars.rs<br/>(SHA-256 verification vs checksums.json)"]
    BIN["Local yt-dlp + ffmpeg sidecars<br/>(Residential IP + optional in-memory browser session)"]

    UI -->|"invoke()"| IPC
    IPC --> VAL --> ARGS --> CHK --> BIN
```

- **Consent Gate (`AppSecurityState`)**: `inspect_local_media` and `start_local_download` refuse execution until `accept_legal_consent(true)` is confirmed in-session.
- **No Server Contact**: `tauri.conf.json` enforces `connect-src 'none'`; all inspection and downloading happens directly from the user's device.
- **Output Destination**: Files are written under the OS Downloads folder (`Downloads/ClipSave/`) with titles sanitized by `sanitize_title` (strips path separators, `..`, control chars, and Windows reserved names).

## 2. Security Controls

### Allowlisted Sidecar Arguments (`desktop/src-tauri/src/args.rs`)
- `build_ytdlp_inspect_args` and `build_ytdlp_download_args` build fixed `Vec<String>` argument lists with `Command::new(&ytdlp_bin).args(&argv)` (no shell interpolation).
- Always includes `--ignore-config`, `--no-playlist`, `--no-exec`, `--no-write-info-json`, `--ffmpeg-location <verified_ffmpeg_path>`, and `--` (option terminator) before the URL.
- `verify_safe_url_for_argv` rejects URLs starting with `-`, containing whitespace/control chars, or using schemes other than `http://` / `https://`.
- Enum parameters (`MediaMode`, `VideoQuality`, `AudioFormat`, `AudioBitrate`, `BrowserCookieSource`) deserialize strictly via Serde enums.

### Sidecar Checksum Verification (`desktop/src-tauri/src/sidecars.rs`)
- `desktop/src-tauri/sidecars/checksums.json` pins exact `yt-dlp` (`2026.12.06`) and `ffmpeg` (`N-129410-g7deb6639f9`) release URLs, archive SHA-256 digests, and extracted binary SHA-256 digests per target triple (`x86_64-pc-windows-msvc`, `x86_64-unknown-linux-gnu`, `aarch64-apple-darwin`).
- `desktop/scripts/prepare_sidecars.py` verifies archive and binary SHA-256 hashes when downloading sidecars.
- At runtime, `resolve_verified_sidecar` rejects symlinks and re-computes `SHA-256` (`verify_binary_sha256`) on every invocation before launching `yt-dlp` or `ffmpeg`.

### Least-Privilege Tauri Permissions & CSP
- **`capabilities/default.json`**: Grants only `core:default`, `core:event:default`, and `core:window:default`. Zero `shell:allow-*`, `http:*`, or `fs:allow-*` permissions are granted to the WebView.
- **`tauri.conf.json`**: Sets `withGlobalTauri: false` and strict CSP:
  `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'`
- **`audit.rs`**: Verified in `cargo test` (`test_tauri_config_and_capabilities_permission_audit`) to fail if broad capabilities, `'unsafe-inline'`, `'unsafe-eval'`, or outbound `connect-src` are introduced.

### Cookie & Privacy Handling (`desktop/src-tauri/src/privacy.rs`, `desktop/PRIVACY.md`)
- Supported `BrowserCookieSource` options: `none`, `chrome`, `chromium`, `firefox`, `edge`, `brave`, `opera`, `vivaldi`, `safari`.
- When selected, `--cookies-from-browser <browser>` is passed directly to `yt-dlp` in memory for that invocation; otherwise `--no-cookies` is passed.
- `scrub_sensitive_output` strips browser names, `Cookie:` / `Set-Cookie:` / `Authorization:` headers, session tokens, and URL query strings from any surfaced error text.
- Zero history database, zero analytics, and zero persisted cookie files (`audit_no_persisted_cookies_or_urls` tested in `security_tests.rs`).

## 3. Build & Verification Commands

### Prepare Verified Sidecars
```bash
cd desktop
python scripts/prepare_sidecars.py
```

### Frontend UI Checks (Verified locally & in CI)
```bash
cd desktop
npm ci
npm audit
npm run typecheck
npm test
npm run build
```

### Rust Security Tests & Lint (Verified locally on Windows & in CI on Linux)
```bash
cd desktop/src-tauri
cargo test --locked
cargo clippy --all-targets -- -D warnings
```

### Full Tauri Bundle Build
```bash
cd desktop
npx tauri build
```

## 4. Verification Status & Code Signing

| Check / Target | Status | Notes |
| --- | --- | --- |
| Desktop UI (`tsc`, Vitest, `npm audit`, `vite build`) | Verified locally (Windows) & in CI (Linux) | 1/1 Vitest passed; 0 npm vulnerabilities |
| Rust security tests (`security_tests.rs`) & `cargo clippy` | Verified locally (Windows) & in CI (Linux) | 4/4 tests passed; `clippy -D warnings` passed |
| `cargo audit` & Linux `prepare_sidecars.py` | Verified in CI (Linux) | Runs in `desktop-tauri-security-and-audit` job |
| Signed Windows (`.msi`/`.exe`) & macOS (`.app`/`.dmg`) release builds | Implemented (config/docs) but not run | Requires Windows Authenticode cert, Apple Developer ID + notarization, and Ed25519 updater keypair |

See [desktop/docs/CODE_SIGNING.md](../desktop/docs/CODE_SIGNING.md) for Authenticode, Apple Notarization, and `tauri-plugin-updater` Ed25519 signing procedures, and [desktop/PRIVACY.md](../desktop/PRIVACY.md) for the desktop privacy policy.
