# ClipSave Desktop Privacy Policy

**Effective Date:** December 2026  
**Scope:** ClipSave Desktop (`com.clipsave.desktop`)

1. **100% Local Execution**: All media inspection, URL validation, downloading, and `ffmpeg` processing run directly on your own computer using your own network connection. No ClipSave server is contacted.
2. **Cookies & Credentials**: When you optionally select a browser under *Local Browser Session*, the locally bundled `yt-dlp` binary reads your browser's local session directly in memory for that single invocation. ClipSave never copies, stores, logs, exports, or transmits your cookies, passwords, or authentication tokens.
3. **Media URLs & History**: ClipSave maintains zero download history database, zero analytics, and zero telemetry containing media URLs. Query strings and tokens are redacted from in-app error messages.
4. **Authorized Content Only**: ClipSave provides no DRM, login, or paywall bypasses. You must only download content you own or have permission to save.
5. **Updates**: Update checks (when enabled) contact only the signed HTTPS release feed declared in `tauri.conf.json` and verify Ed25519 signatures before installing.
