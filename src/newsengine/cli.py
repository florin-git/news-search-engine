"""Command-line interface. A thin adapter: it parses arguments and calls the core library."""

import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from newsengine import __version__
from newsengine.config import Settings, get_settings
from newsengine.eval_cli import eval_app
from newsengine.indexing.stories import StoryConfig, rebuild_stories
from newsengine.ingest.collector import run_periodically
from newsengine.ingest.feeds import load_feed_sources
from newsengine.ingest.service import BackgroundCollection, poll_session
from newsengine.log import configure_logging
from newsengine.querylog import JsonlQueryLog, NullQueryLog, QueryLog, read_records, summarize
from newsengine.search import Query, SearchResponse
from newsengine.search.factory import active_system, build_searcher, load_system
from newsengine.storage import SQLiteArticleStore

logger = logging.getLogger(__name__)
app = typer.Typer(help="News search engine.", no_args_is_help=True)
app.add_typer(eval_app, name="eval")

SystemOption = Annotated[
    Path | None,
    typer.Option(help="System config (configs/systems/*.toml). Default: from settings."),
]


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

    with poll_session(settings, sources, _story_config()) as poll:
        if once:
            typer.echo(poll())
            return
        interval_s = (interval_min or settings.poll_interval_min) * 60
        try:
            run_periodically(poll, interval_s, max_cycles=max_cycles)
        except KeyboardInterrupt:
            typer.echo("Stopped.")


@app.command()
def stories() -> None:
    """Group stored articles into stories (same event, any outlet). Runs after each poll."""
    settings = get_settings()
    started = time.perf_counter()
    with SQLiteArticleStore(settings.db_path) as store:
        summary = rebuild_stories(store, _story_config())
    for key, value in summary.items():
        typer.echo(f"{key}: {value}")
    typer.echo(f"took: {time.perf_counter() - started:.1f}s")


def _story_config() -> StoryConfig:
    settings = get_settings()
    return StoryConfig(threshold=settings.story_threshold, window_h=settings.story_window_h)


@app.command()
def snapshot(
    output: Annotated[Path | None, typer.Option(help="Snapshot file to create.")] = None,
) -> None:
    """Freeze a consistent copy of the database for evaluation (safe while collecting)."""
    settings = get_settings()
    path = output or settings.data_dir / "snapshots" / f"news-{datetime.now(UTC):%Y%m%d-%H%M}.db"
    with SQLiteArticleStore(settings.db_path) as store:
        store.backup(path)
    with SQLiteArticleStore(path, read_only=True) as copy:
        info = copy.info()
    typer.echo(f"snapshot: {path}")
    for key, value in info.items():
        typer.echo(f"  {key}: {value}")


@app.command()
def stats() -> None:
    """Print how many articles are stored, per fetch status."""
    with SQLiteArticleStore(get_settings().db_path) as store:
        typer.echo(f"articles: {store.count()}")
        for status, n in store.count_by_status().items():
            typer.echo(f"  {status.value}: {n}")


def _parse_as_of(value: str | None) -> datetime | None:
    """ISO 8601 date or datetime; without a time zone it is read as UTC."""
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise typer.BadParameter(f"not an ISO date/time: {value!r}") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _print_response(response: SearchResponse) -> None:
    if not response.results:
        typer.echo("No results.")
    for rank, r in enumerate(response.results, start=1):
        when = r.published_at.strftime("%Y-%m-%d %H:%M UTC")
        typer.echo(f"{rank:2d}. {r.title}")
        typer.echo(f"    {r.source} · {when} · score {r.score:.2f}")
        typer.echo(f"    {r.url}")
        typer.echo(f"    {r.snippet}\n")
    stages = " · ".join(f"{name} {ms:.1f} ms" for name, ms in response.timings_ms.items())
    typer.echo(f"{response.candidates} candidates · {stages} · total {response.total_ms:.1f} ms")


@app.command()
def search(
    query: Annotated[str, typer.Argument(help="What to search for.")],
    k: Annotated[int, typer.Option("-k", min=1, max=100, help="Number of results.")] = 10,
    as_of: Annotated[
        str | None, typer.Option(help="Only articles published up to this ISO date/time.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
    system: SystemOption = None,
) -> None:
    """Search the stored articles."""
    settings = get_settings()
    config = load_system(system) if system else active_system(settings)
    with SQLiteArticleStore(settings.db_path) as store:
        response = build_searcher(config, store).search(
            Query(text=query, k=k, as_of=_parse_as_of(as_of))
        )
    if as_json:
        typer.echo(json.dumps(response.to_dict(), indent=2, ensure_ascii=False))
    else:
        _print_response(response)


@app.command()
def serve(
    host: Annotated[str | None, typer.Option(help="Default: NEWSENGINE_API_HOST.")] = None,
    port: Annotated[int | None, typer.Option(help="Default: NEWSENGINE_API_PORT.")] = None,
    system: SystemOption = None,
    collect: Annotated[
        bool,
        typer.Option(
            "--collect/--no-collect",
            help="Fetch the latest news first and keep collecting while running.",
        ),
    ] = True,
) -> None:
    """Run the search page and HTTP API (docs at /docs).

    By default it first reads all feeds (about 30 s; skipped if the index is already up to
    date), then serves while polling every NEWSENGINE_POLL_INTERVAL_MIN minutes in the
    background. --no-collect serves the existing index only.
    """
    # Imported here: only this command needs the web stack (keeps other commands fast).
    import uvicorn

    from newsengine.api import create_app

    settings = get_settings()
    config = load_system(system) if system else active_system(settings)
    db_path = settings.db_path
    if not collect and not db_path.exists():
        typer.echo(f"No index at {db_path}: run without --no-collect to fetch news.", err=True)
        raise typer.Exit(1)
    background = _start_collection(settings) if collect else None

    query_log: QueryLog = (
        JsonlQueryLog(settings.query_log_path) if settings.query_log else NullQueryLog()
    )
    api = create_app(config, lambda: SQLiteArticleStore(db_path, read_only=True), query_log)
    host, port = host or settings.api_host, port or settings.api_port
    typer.echo(f"Search page: http://{host}:{port}  (Ctrl-C to stop)")
    try:
        uvicorn.run(api, host=host, port=port, log_level=settings.log_level.lower())
    finally:
        if background is not None:
            background.stop()


def _start_collection(settings: Settings) -> BackgroundCollection:
    """Make the index current (feeds only, fast), then keep polling on a thread."""
    sources = load_feed_sources(settings.feeds_file)
    story_config = _story_config()
    if _index_is_current(settings):
        typer.echo("Index is up to date.")
    else:
        typer.echo(f"Fetching the latest news from {len(sources)} feeds (about 30 s)...")
        with poll_session(settings, sources, story_config, fetch_pages=False) as poll:
            poll()
        with SQLiteArticleStore(settings.db_path) as store:
            typer.echo(
                f"{store.count()} articles ready; full texts keep loading in the background."
            )
    background = BackgroundCollection(
        lambda: poll_session(settings, sources, story_config), settings.poll_interval_min * 60
    )
    background.start()
    return background


def _index_is_current(settings: Settings) -> bool:
    """True if an article was stored within the last poll interval."""
    if not settings.db_path.exists():
        return False
    with SQLiteArticleStore(settings.db_path, read_only=True) as store:
        last = store.last_indexed_at()
    age_min = (datetime.now(UTC) - last).total_seconds() / 60 if last else None
    return age_min is not None and age_min < settings.poll_interval_min


@app.command()
def queries(
    top: Annotated[int, typer.Option(min=1, help="How many empty queries to list.")] = 20,
) -> None:
    """Report searches served by the API: how many found nothing, and which ones."""
    path = get_settings().query_log_path
    report = summarize(read_records(path), top=top)
    if not report.total:
        typer.echo(f"No searches logged yet ({path}).")
        return
    typer.echo(f"searches: {report.total} · no results: {report.empty} ({report.empty_rate:.0%})")
    if report.top_empty:
        typer.echo("\nMost frequent queries with no results:")
    for item in report.top_empty:
        when = item.last_at.strftime("%Y-%m-%d %H:%M")
        typer.echo(f"  {item.count:4d}  {item.example}  (last {when}; terms: {item.key})")
