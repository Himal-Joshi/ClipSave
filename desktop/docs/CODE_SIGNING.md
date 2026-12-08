# ClipSave Desktop — Code Signing, Notarization & Release Integrity

ClipSave Desktop (`com.clipsave.desktop`) bundles `yt-dlp` and `ffmpeg` as Tauri sidecars and uses Tauri's signed updater (`tauri-plugin-updater`). Production installers and auto-updates **must** be cryptographically signed before distribution.

## 1. Sidecar Supply-Chain Verification
- Pinned release versions and upstream SHA-256 digests live in [checksums.json](../src-tauri/sidecars/checksums.json).
- Before bundling or launching in Rust, [prepare_sidecars.py](../scripts/prepare_sidecars.py) and runtime `verify_binary_sha256` ([sidecars.rs](../src-tauri/src/sidecars.rs)) verify the exact SHA-256 hash of `yt-dlp` and `ffmpeg`. Modified or unpinned binaries are refused.

## 2. Windows Code Signing (Authenticode + Trusted Signing)
- Required for `.msi` and NSIS `.exe` installers so Windows SmartScreen and endpoint protection can verify publisher identity.
- **Certificate**: Organization Validation (OV) or Extended Validation (EV) Authenticode certificate stored on an HSM/YubiKey or cloud KMS (**Azure Trusted Signing** / DigiCert KeyLocker), never committed to git.
- **Tauri Configuration / CI Env**:
  - `TAURI_SIGNING_PRIVATE_KEY` + `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`: Ed25519 key pair matching `plugins.updater.pubkey` in [tauri.conf.json](../src-tauri/tauri.conf.json) to sign `.sig` update artifacts (`createUpdaterArtifacts: true`).
  - Timestamp server: RFC 3161 (`http://timestamp.digicert.com` or `http://timestamp.acs.microsoft.com`).
  - Verify after signing: `signtool verify /pa /all ClipSave_*.msi`.

## 3. macOS Code Signing & Notarization
- **Identity**: `Developer ID Application: <Org Name> (<TEAM_ID>)` certificate in macOS Keychain (exported via `APPLE_CERTIFICATE` + `APPLE_CERTIFICATE_PASSWORD` base64 secrets in CI).
- **Hardened Runtime & Entitlements**: required by Apple Notarization (`codesign --options runtime`), allowing only JIT-free execution and signed child process execution (`com.apple.security.cs.allow-unsigned-executable-memory` must NOT be granted).
- **Notarization & Stapling**:
  - Authenticate via App Store Connect API Key (`APPLE_API_KEY`, `APPLE_API_ISSUER`, `APPLE_API_KEY_PATH`) or `APPLE_ID` / `APPLE_PASSWORD` with `xcrun notarytool submit --wait`.
  - Staple the notarization ticket (`xcrun stapler staple ClipSave.app` / `.dmg`) and verify locally with `spctl --assess -vv ClipSave.app`.

## 4. Signed Auto-Updates (`tauri-plugin-updater`)
- `plugins.updater.endpoints` strictly requires `https://` URLs.
- Every update archive generates a detached Ed25519 `.sig` validated client-side against `plugins.updater.pubkey`; unsigned or HTTP updates fail closed.
