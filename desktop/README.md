# ClipSave Desktop (Phase 6 — Local-Only Tauri Client)

A local-first desktop app built with **Tauri v2**, **React**, and checksum-verified `yt-dlp` and `ffmpeg` sidecars for content you already have access to via your own local browser session.

## Security Guarantees
- **100% Local**: Downloads run strictly on your device using your own IP and optional in-memory `--cookies-from-browser` selection. No ClipSave server is contacted (`connect-src 'none'`).
- **Zero Persistence**: Cookies, tokens, and URLs are never saved to disk, history databases, logs, or analytics. Query parameters and tokens are scrubbed from error messages.
- **Least-Privilege Tauri Config**: `withGlobalTauri: false`, zero shell execution wildcard scopes, zero arbitrary filesystem permissions, strict CSP, SSRF URL validator before invoking `yt-dlp`, `--` option terminator, and allowlisted argv templates only.
- **Supply-Chain Integrity**: `yt-dlp` and `ffmpeg` are downloaded against pinned SHA-256 hashes ([checksums.json](src-tauri/sidecars/checksums.json)) and re-verified on every execution ([sidecars.rs](src-tauri/src/sidecars.rs)).

## Quick Setup
```bash
# 1. Fetch & SHA-256 verify bundled yt-dlp + ffmpeg sidecars
python scripts/prepare_sidecars.py

# 2. Install & verify frontend UI
npm ci
npm audit
npm test
npm run build

# 3. Verify Rust backend security tests, clippy, and build
cd src-tauri
cargo test
cargo clippy --all-targets -- -D warnings
```

See [CODE_SIGNING.md](docs/CODE_SIGNING.md) for Windows Authenticode / macOS notarization / Ed25519 signed updates, and [PRIVACY.md](PRIVACY.md) for the privacy policy.
