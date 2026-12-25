"""Click + Rich CLI entrypoint for ClipSave Phase 1."""

from __future__ import annotations

from collections.abc import Callable

import click
from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TransferSpeedColumn,
)
from rich.table import Table

from clipsave import __version__
from clipsave.cli_cookies import ALLOWED_BROWSERS, COOKIES_WARNING, build_cli_ydl_factory
from clipsave.config import Settings
from clipsave.engine import MediaEngine
from clipsave.exceptions import ClipSaveError
from clipsave.security import (
    ALLOWED_AUDIO_BITRATES,
    ALLOWED_AUDIO_FORMATS,
    ALLOWED_VIDEO_QUALITIES,
)
from clipsave.startup import StartupReport, run_startup_checks

LEGAL_NOTICE = "Only download content you own or have permission to save."


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "unknown"
    mins, secs = divmod(seconds, 60)
    hours, mins = divmod(mins, 60)
    return f"{hours:02d}:{mins:02d}:{secs:02d}" if hours else f"{mins:02d}:{secs:02d}"


def _format_size(num_bytes: int | None) -> str:
    if num_bytes is None or num_bytes <= 0:
        return "-"
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0:
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def create_cli(
    *,
    engine_factory: Callable[[Settings], MediaEngine] | None = None,
    startup_checker: Callable[[], StartupReport] | None = None,
) -> click.Group:
    """Create the ClipSave Click CLI group (with dependency injection for testing)."""
    console = Console()

    def _get_settings() -> Settings:
        try:
            return Settings.from_env()
        except ValueError as exc:
            console.print(f"[red]Configuration error:[/red] {exc}", soft_wrap=True)
            raise click.exceptions.Exit(1) from exc

    def _run_checks(settings: Settings, *, require_ffmpeg: bool) -> None:
        checker = startup_checker or (
            lambda: run_startup_checks(
                ffmpeg_path=settings.ffmpeg_path,
                skip_online_check=settings.skip_update_check,
                max_age_days=settings.ytdlp_max_age_days,
            )
        )
        report = checker()
        if not report.ytdlp.is_current:
            console.print(
                f"[yellow]Startup notice:[/yellow] {report.ytdlp.message}", soft_wrap=True
            )
        if not report.ffmpeg.installed:
            if require_ffmpeg:
                console.print(
                    f"[red]Startup check failed:[/red] {report.ffmpeg.message}", soft_wrap=True
                )
                raise click.exceptions.Exit(1)
            console.print(
                f"[yellow]Startup warning:[/yellow] {report.ffmpeg.message}", soft_wrap=True
            )

    def _make_engine(settings: Settings, cookies_from_browser: str | None) -> MediaEngine:
        if engine_factory is not None:
            return engine_factory(settings)
        ydl_factory = build_cli_ydl_factory(cookies_from_browser)
        return MediaEngine(settings, ydl_factory=ydl_factory)

    def _warn_cookies_if_set(browser: str | None) -> None:
        if browser:
            console.print(f"[yellow]{COOKIES_WARNING}[/yellow]", soft_wrap=True)

    @click.group(help="ClipSave: open-source media downloader and converter (CLI).")
    @click.version_option(version=__version__, prog_name="clipsave")
    def cli() -> None:
        pass

    @cli.command(help="Inspect media metadata and available formats for a URL.")
    @click.argument("url")
    @click.option(
        "--cookies-from-browser",
        type=click.Choice(sorted(ALLOWED_BROWSERS), case_sensitive=False),
        default=None,
        help="Optional local browser profile for your own session (local use only).",
    )
    def info(url: str, cookies_from_browser: str | None) -> None:
        console.print(f"[dim]{LEGAL_NOTICE}[/dim]")
        settings = _get_settings()
        _run_checks(settings, require_ffmpeg=False)
        _warn_cookies_if_set(cookies_from_browser)

        try:
            engine = _make_engine(settings, cookies_from_browser)
            media = engine.fetch_info(url)
        except ClipSaveError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise click.exceptions.Exit(1) from exc

        console.print(f"[bold]Platform:[/bold] {media.platform}")
        console.print(f"[bold]Title:[/bold] {media.title}")
        console.print(f"[bold]Uploader:[/bold] {media.uploader}")
        console.print(f"[bold]Duration:[/bold] {_format_duration(media.duration)}")
        console.print(f"[bold]Thumbnail:[/bold] {media.thumbnail or 'N/A'}")

        table = Table(title="Available Formats")
        table.add_column("ID", style="cyan", no_wrap=True)
        table.add_column("Resolution", style="magenta")
        table.add_column("Ext", style="green")
        table.add_column("Filesize", justify="right")

        for fmt in media.formats:
            table.add_row(fmt.format_id, fmt.resolution, fmt.ext, _format_size(fmt.filesize))
        console.print(table)

    @cli.command(help="Download and merge video to MP4.")
    @click.argument("url")
    @click.option(
        "--quality",
        type=click.Choice(sorted(ALLOWED_VIDEO_QUALITIES)),
        default="best",
        show_default=True,
        help="Target maximum video resolution.",
    )
    @click.option(
        "--cookies-from-browser",
        type=click.Choice(sorted(ALLOWED_BROWSERS), case_sensitive=False),
        default=None,
        help="Optional local browser profile for your own session (local use only).",
    )
    def video(url: str, quality: str, cookies_from_browser: str | None) -> None:
        console.print(f"[dim]{LEGAL_NOTICE}[/dim]")
        settings = _get_settings()
        _run_checks(settings, require_ffmpeg=True)
        _warn_cookies_if_set(cookies_from_browser)

        try:
            engine = _make_engine(settings, cookies_from_browser)
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                DownloadColumn(),
                TransferSpeedColumn(),
                console=console,
            ) as progress:
                task_id = progress.add_task(f"Downloading video ({quality})...", total=None)

                def _on_progress(
                    downloaded: int | None, total: int | None, status: str
                ) -> None:
                    if total is not None and total > 0:
                        progress.update(task_id, total=total, completed=downloaded or 0)
                    elif status == "finished":
                        progress.update(task_id, description="Merging to MP4...")

                result = engine.download_video(
                    url,
                    quality=quality,
                    progress_callback=_on_progress,
                )
        except ClipSaveError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise click.exceptions.Exit(1) from exc

        console.print(
            f"[green]Saved ({result.platform}):[/green] {result.output_path} "
            f"({_format_size(result.size_bytes)})",
            soft_wrap=True,
        )

    @cli.command(help="Download and extract audio.")
    @click.argument("url")
    @click.option(
        "--format",
        "audio_format",
        type=click.Choice(sorted(ALLOWED_AUDIO_FORMATS)),
        default="mp3",
        show_default=True,
        help="Output audio format.",
    )
    @click.option(
        "--bitrate",
        type=click.Choice(sorted(ALLOWED_AUDIO_BITRATES)),
        default="192",
        show_default=True,
        help="Target audio bitrate in kbps.",
    )
    @click.option(
        "--cookies-from-browser",
        type=click.Choice(sorted(ALLOWED_BROWSERS), case_sensitive=False),
        default=None,
        help="Optional local browser profile for your own session (local use only).",
    )
    def audio(
        url: str, audio_format: str, bitrate: str, cookies_from_browser: str | None
    ) -> None:
        console.print(f"[dim]{LEGAL_NOTICE}[/dim]")
        settings = _get_settings()
        _run_checks(settings, require_ffmpeg=True)
        _warn_cookies_if_set(cookies_from_browser)

        try:
            engine = _make_engine(settings, cookies_from_browser)
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                DownloadColumn(),
                TransferSpeedColumn(),
                console=console,
            ) as progress:
                task_id = progress.add_task(
                    f"Extracting audio ({audio_format} @ {bitrate}k)...", total=None
                )

                def _on_progress(
                    downloaded: int | None, total: int | None, status: str
                ) -> None:
                    if total is not None and total > 0:
                        progress.update(task_id, total=total, completed=downloaded or 0)
                    elif status == "finished":
                        progress.update(task_id, description=f"Converting to {audio_format}...")

                result = engine.extract_audio(
                    url,
                    audio_format=audio_format,
                    bitrate=bitrate,
                    progress_callback=_on_progress,
                )
        except ClipSaveError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise click.exceptions.Exit(1) from exc

        console.print(
            f"[green]Saved ({result.platform}):[/green] {result.output_path} "
            f"({_format_size(result.size_bytes)})",
            soft_wrap=True,
        )

    return cli


def main() -> None:
    """Invoke the ClipSave CLI."""
    cli = create_cli()
    cli()
