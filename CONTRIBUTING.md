# Contributing to ClipSave

Thank you for your interest in contributing to ClipSave. Please read [DISCLAIMER.md](DISCLAIMER.md) and [docs/SECURITY.md](docs/SECURITY.md) before making changes. Changes that add DRM, paywall, or private-content bypasses will not be accepted.

## Prerequisites

- **Python** 3.11 or newer (CI uses Python 3.12)
- **ffmpeg** and **ffprobe** (required for media merging, audio extraction, and local conversion tests)
- **Node.js** 22+ and **npm** (for `frontend/` and `desktop/`)
- **Rust** stable toolchain (optional, for `desktop/src-tauri/` tests and `cargo clippy`)
- **Docker** with Compose v2 (optional, for Linux container integration tests)

## Development Setup

### Windows PowerShell

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pip install -e .
copy .env.example .env
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pip install -e .
cp .env.example .env
```

## Verification Checks

Run all relevant checks locally before opening a pull request.

### Backend (Python)

```bash
pytest -v
ruff check .
mypy clipsave
bandit -r clipsave -c pyproject.toml
pip-audit -r requirements.txt
```

### Frontend (Next.js)

```bash
cd frontend
npm ci
npm run lint
npm run typecheck
npm test
npm run build
npx playwright test
```

### Desktop (Tauri + React)

```bash
cd desktop
npm ci
npm run typecheck
npm test
npm run build
cd src-tauri
cargo test --locked
cargo clippy --all-targets -- -D warnings
```

## Pull Request & Commit Expectations

- Keep commits focused and descriptive (e.g., `fix(api): validate upload size before probe`, `docs: document CLI error exit codes`).
- Do not commit `.env`, real tokens, secrets, downloaded media, or personal URLs. CI runs `gitleaks` on every push and pull request.
- Maintain strict security boundaries:
  - Never import `clipsave.cli` or `clipsave.cli_cookies` from `clipsave/api` or `clipsave/worker` (enforced by `tests/test_isolation.py`).
  - Never bypass SSRF, filename sanitization, forced-demuxer, or subprocess environment-scrubbing controls.
  - Add or update unit/security tests alongside any code change.
- For security vulnerabilities, see [docs/SECURITY.md](docs/SECURITY.md#responsible-disclosure).
