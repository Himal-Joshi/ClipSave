# Legal Disclaimer & Acceptable Use Policy

## Intended Purpose

ClipSave is an open-source, educational, and portfolio software engineering project built on `yt-dlp` and `ffmpeg`. It is intended solely for saving and converting media that you own, created, have explicit permission to download, or that is licensed for download (such as Creative Commons or public domain material).

## User Responsibility

You are solely responsible for ensuring that your use of ClipSave complies with applicable copyright laws, intellectual property rights, and the terms of service of any third-party platform you interact with.

## No Bypass of Access Controls

ClipSave does **not** bypass, circumvent, or defeat:

- Digital Rights Management (DRM)
- Paywalls or subscription gates
- Login-gated or private content

The optional `--cookies-from-browser` flag in the local CLI and the local browser session selector in the desktop client run strictly on your own machine using your own already-authenticated local browser session. Cookies are never accepted by the web API (`clipsave/api`), never processed by server workers (`clipsave/worker`), and never stored or transmitted by ClipSave.

## No Platform Affiliation

ClipSave is not affiliated with, endorsed by, or sponsored by YouTube, Instagram, LinkedIn, Pinterest, TikTok, Facebook, Meta, X (Twitter), Reddit, Cloudflare, or any other third-party platform or service. All product names and trademarks belong to their respective owners.

## Stateless Operation & DMCA / Takedown Contact

In web/server deployments, ClipSave does not host, index, or archive media files. Artifacts are stored transiently in isolated per-job directories and deleted immediately upon the first completed download or when the configured TTL expires (default 30 minutes / 1800 seconds).

Operators deploying a public instance can immediately block offending URLs (returning `HTTP 451 Unavailable For Legal Reasons`) via `python -m clipsave.ops block-url "<URL>" --reason "<REF>"`.

To submit a DMCA or abuse takedown inquiry for an instance, contact: `<DMCA_CONTACT_EMAIL>`.
