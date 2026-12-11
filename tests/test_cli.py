from pathlib import Path

import pytest
from typer.testing import CliRunner

from newsengine import __version__, cli
from newsengine.cli import app
from newsengine.ingest.collector import PollReport
from newsengine.ingest.feeds import FeedSource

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


def test_collect_once_runs_one_poll(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    feeds = tmp_path / "feeds.toml"
    feeds.write_text('[[feeds]]\nurl = "https://a.example.com/rss"\nname = "A"\n')
    monkeypatch.setenv("NEWSENGINE_FEEDS_FILE", str(feeds))

    polled: list[list[FeedSource]] = []

    class FakeCollector:
        def poll_once(self, sources: list[FeedSource]) -> PollReport:
            polled.append(sources)
            return PollReport(feeds_total=len(sources), feeds_ok=1)

    monkeypatch.setattr(cli, "build_collector", lambda *args: FakeCollector())
    result = runner.invoke(app, ["collect", "--once"])

    assert result.exit_code == 0, result.output
    assert polled == [[FeedSource("https://a.example.com/rss", "A")]]
    assert "1 feeds from" in result.stdout
    assert "feeds ok=1" in result.stdout


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert "Usage" in result.output
