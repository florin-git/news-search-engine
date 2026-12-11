"""Command-line interface. A thin adapter: it parses arguments and calls the core library."""

from typing import Annotated

import typer

from newsengine import __version__
from newsengine.config import get_settings
from newsengine.ingest.collector import run_periodically
from newsengine.ingest.factory import build_collector, build_http_client
from newsengine.ingest.feeds import load_feed_sources
from newsengine.log import configure_logging
from newsengine.storage import SQLiteArticleStore

app = typer.Typer(help="News search engine.", no_args_is_help=True)


@app.callback()
def main() -> None:
    """Set up logging before any command runs."""
    configure_logging(get_settings().log_level)


@app.command()
def version() -> None:
    """Print the package version."""
    typer.echo(__version__)


@app.command()
def config() -> None:
    """Print the active settings."""
    settings = get_settings()
    for name, value in settings.model_dump().items():
        typer.echo(f"{name}: {value}")
    typer.echo(f"db_path: {settings.db_path}")


@app.command("init-db")
def init_db() -> None:
    """Create the database and its tables (safe to run again)."""
    db_path = get_settings().db_path
    with SQLiteArticleStore(db_path):
        pass
    typer.echo(f"Database ready: {db_path}")


@app.command()
def collect(
    once: Annotated[bool, typer.Option("--once", help="Run one poll and exit.")] = False,
    interval_min: Annotated[
        float | None, typer.Option(help="Minutes between polls (default from settings).")
    ] = None,
    max_cycles: Annotated[int | None, typer.Option(help="Stop after N polls.")] = None,
) -> None:
    """Poll the RSS feeds and store new articles (loops until Ctrl-C unless --once)."""
    settings = get_settings()
    sources = load_feed_sources(settings.feeds_file)
    typer.echo(f"{len(sources)} feeds from {settings.feeds_file} -> {settings.db_path}")

    with SQLiteArticleStore(settings.db_path) as store, build_http_client(settings) as client:
        collector = build_collector(settings, store, client)
        if once:
            typer.echo(collector.poll_once(sources).summary())
            return
        interval_s = (interval_min or settings.poll_interval_min) * 60
        try:
            run_periodically(
                lambda: collector.poll_once(sources), interval_s, max_cycles=max_cycles
            )
        except KeyboardInterrupt:
            typer.echo("Stopped.")


@app.command()
def stats() -> None:
    """Print how many articles are stored, per fetch status."""
    with SQLiteArticleStore(get_settings().db_path) as store:
        typer.echo(f"articles: {store.count()}")
        for status, n in store.count_by_status().items():
            typer.echo(f"  {status.value}: {n}")
