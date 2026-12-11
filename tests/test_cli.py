import pytest
from typer.testing import CliRunner

from newsengine import __version__
from newsengine.cli import app

runner = CliRunner()


def test_version_prints_package_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_config_prints_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEWSENGINE_DATA_DIR", "somewhere")
    result = runner.invoke(app, ["config"])
    assert result.exit_code == 0
    assert "data_dir: somewhere" in result.stdout
    assert "db_path: somewhere/news.db" in result.stdout


def test_init_db_then_stats() -> None:
    result = runner.invoke(app, ["init-db"])
    assert result.exit_code == 0
    assert "Database ready: data/news.db" in result.stdout

    result = runner.invoke(app, ["stats"])
    assert result.exit_code == 0
    assert "articles: 0" in result.stdout
    assert "pending: 0" in result.stdout


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert "Usage" in result.output
