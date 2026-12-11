# Visual Assets (Pending Capture)

The files listed below are referenced as placeholder slots in [README.md](../../README.md) and have not yet been captured on disk.

| Target File | Purpose | Capture Method / Commands |
| --- | --- | --- |
| `docs/assets/cli-demo.gif` | Terminal recording of `clipsave info`, `clipsave video`, and `clipsave audio` on the public sample clip | Record a clean terminal session (e.g. with `vhs`, `asciinema` + `agg`, or ScreenToGif) running:<br>`clipsave info https://www.youtube.com/watch?v=jNQXAC9IVRw`<br>`clipsave video --quality 480 https://www.youtube.com/watch?v=jNQXAC9IVRw`<br>`clipsave audio --format mp3 --bitrate 192 https://www.youtube.com/watch?v=jNQXAC9IVRw` |
| `docs/assets/web-ui.png` | Screenshot of the Next.js web UI showing inspected metadata, format picker, and download state | 1. Start local Redis + API (`python -m clipsave.api.server`) + worker (`python -m clipsave.worker.main`).<br>2. In `frontend/`, run `npm run dev` and open `http://localhost:3000`.<br>3. Inspect `https://www.youtube.com/watch?v=jNQXAC9IVRw` and capture at 1280x800. |
| `docs/assets/architecture.png` | High-resolution exported diagram of the system & network isolation architecture | Export from Mermaid in [docs/ARCHITECTURE.md](../ARCHITECTURE.md) using `mmdc -i architecture.mmd -o docs/assets/architecture.png -w 1600`. |
