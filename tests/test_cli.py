import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from newsengine import __version__, cli
from newsengine.cli import app
from newsengine.ingest.collector import PollReport
from newsengine.ingest.feeds import FeedSource
from newsengine.models import FetchStatus
from newsengine.storage import SQLiteArticleStore
from tests.factories import make_article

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


def seed_db() -> None:
    with SQLiteArticleStore(Path("data") / "news.db") as store:
        store.upsert(
            make_article(
                title="Floods hit the northern coast",
                body="Heavy rain caused floods. Thousands moved to shelters.",
                fetch_status=FetchStatus.OK,
            )
        )


def test_search_prints_ranked_results() -> None:
    seed_db()
    result = runner.invoke(app, ["search", "floods", "-k", "5"])
    assert result.exit_code == 0, result.output
    assert " 1. Floods hit the northern coast" in result.stdout
    assert "https://news.example.com/world/story-1" in result.stdout
    assert "1 candidates" in result.stdout


def test_search_json_and_as_of() -> None:
    seed_db()
    result = runner.invoke(app, ["search", "floods", "--json", "--as-of", "2026-12-01"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["as_of"] == "2026-12-01T00:00:00+00:00"
    assert data["results"] == []  # the article is from 2026-12-10


def test_search_rejects_bad_as_of() -> None:
    result = runner.invoke(app, ["search", "floods", "--as-of", "yesterday"])
    assert result.exit_code != 0


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert "Usage" in result.output


def test_search_uses_a_system_file(tmp_path: Path) -> None:
    seed_db()
    system = tmp_path / "s.toml"
    system.write_text('name = "custom"\ntitle_weight = 1.0\n')
    result = runner.invoke(app, ["search", "floods", "--json", "--system", str(system)])
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)["results"]) == 1


def test_serve_builds_the_api_and_starts_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn
    from fastapi.testclient import TestClient

    seed_db()
    started: dict[str, object] = {}

    def fake_run(api: object, **kwargs: object) -> None:
        started.update(kwargs, api=api)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    result = runner.invoke(app, ["serve", "--port", "9123"])
    assert result.exit_code == 0, result.output
    assert started["host"] == "127.0.0.1" and started["port"] == 9123

    health = TestClient(started["api"]).get("/health").json()  # type: ignore[arg-type]
    assert health["articles"] == 1 and health["system"] == "default"


def test_stories_command_groups_articles() -> None:
    seed_db()
    result = runner.invoke(app, ["stories"])
    assert result.exit_code == 0, result.output
    assert "stories: 1" in result.stdout


def test_collect_rebuilds_stories_after_a_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_db()

    class FakeCollector:
        def poll_once(self, sources: list[FeedSource]) -> PollReport:
            return PollReport()

    monkeypatch.setattr(cli, "build_collector", lambda *args: FakeCollector())
    monkeypatch.setattr(cli, "load_feed_sources", lambda path: [])
    assert runner.invoke(app, ["collect", "--once"]).exit_code == 0
    with SQLiteArticleStore(Path("data") / "news.db") as store:
        rows = store.connection.execute("SELECT COUNT(*) FROM stories").fetchone()[0]
    assert rows == 1


def test_queries_reports_empty_searches() -> None:
    result = runner.invoke(app, ["queries"])
    assert result.exit_code == 0 and "No searches logged yet" in result.stdout

    from newsengine.config import get_settings
    from newsengine.querylog import JsonlQueryLog
    from tests.test_querylog import record

    log = JsonlQueryLog(get_settings().query_log_path)
    for query, results in [("cricket scores", 0), ("floods", 2), ("Cricket score", 0)]:
        log.record(record(query, results))
    result = runner.invoke(app, ["queries"])
    assert result.exit_code == 0
    assert "searches: 3 · no results: 2 (67%)" in result.stdout
    assert "2  Cricket score" in result.stdout
