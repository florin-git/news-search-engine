"""Command-line interface. A thin adapter: it parses arguments and calls the core library."""

import typer

from newsengine import __version__
from newsengine.config import get_settings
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
def stats() -> None:
    """Print how many articles are stored, per fetch status."""
    with SQLiteArticleStore(get_settings().db_path) as store:
        typer.echo(f"articles: {store.count()}")
        for status, n in store.count_by_status().items():
            typer.echo(f"  {status.value}: {n}")
