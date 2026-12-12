import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from newsengine import __version__, cli
from newsengine.cli import app
from newsengine.ingest import service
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
        def poll_once(self, sources: list[FeedSource], fetch_pages: bool = True) -> PollReport:
            polled.append(sources)
            return PollReport(feeds_total=len(sources), feeds_ok=1)

    monkeypatch.setattr(service, "build_collector", lambda *args: FakeCollector())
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


def fake_uvicorn(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    import uvicorn

    started: dict[str, object] = {}

    def fake_run(api: object, **kwargs: object) -> None:
        started.update(kwargs, api=api)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    return started


def test_serve_no_collect_serves_the_existing_index(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    started = fake_uvicorn(monkeypatch)
    seed_db()
    monkeypatch.setattr(cli, "_start_collection", lambda settings: pytest.fail("collected"))
    result = runner.invoke(app, ["serve", "--no-collect", "--port", "9123"])
    assert result.exit_code == 0, result.output
    assert started["host"] == "127.0.0.1" and started["port"] == 9123
    assert "http://127.0.0.1:9123" in result.stdout

    health = TestClient(started["api"]).get("/health").json()  # type: ignore[arg-type]
    assert health["articles"] == 1 and health["system"] == "default"


def test_serve_no_collect_needs_an_index(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_uvicorn(monkeypatch)
    result = runner.invoke(app, ["serve", "--no-collect"])
    assert result.exit_code == 1
    assert "run without --no-collect" in result.output


def test_serve_reads_feeds_first_then_collects_in_the_background(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = fake_uvicorn(monkeypatch)
    monkeypatch.setattr(cli, "load_feed_sources", lambda path: [])
    polls: list[bool] = []

    class FakeCollector:
        def poll_once(self, sources: list[FeedSource], fetch_pages: bool = True) -> PollReport:
            polls.append(fetch_pages)
            return PollReport()

    monkeypatch.setattr(service, "build_collector", lambda *args: FakeCollector())
    background: list[object] = []

    class FakeBackground:
        def __init__(self, open_session: object, interval_s: float) -> None:
            background.append(interval_s)

        def start(self) -> None:
            background.append("started")

        def stop(self) -> None:
            background.append("stopped")

    monkeypatch.setattr(cli, "BackgroundCollection", FakeBackground)
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0, result.output
    assert polls == [False]  # first poll: feeds only, no page fetches
    assert "Fetching the latest news" in result.stdout
    assert background == [15 * 60, "started", "stopped"]  # stopped when the server exits
    assert "api" in started

    # An index updated within the poll interval is served without the first poll.
    with SQLiteArticleStore(Path("data") / "news.db") as store:
        store.upsert(make_article(title="Fresh"))
    polls.clear()
    result = runner.invoke(app, ["serve"])
    assert "Index is up to date." in result.stdout and polls == []


def test_stories_command_groups_articles() -> None:
    seed_db()
    result = runner.invoke(app, ["stories"])
    assert result.exit_code == 0, result.output
    assert "stories: 1" in result.stdout


def test_collect_rebuilds_stories_after_a_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_db()

    class FakeCollector:
        def poll_once(self, sources: list[FeedSource], fetch_pages: bool = True) -> PollReport:
            return PollReport()

    monkeypatch.setattr(service, "build_collector", lambda *args: FakeCollector())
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
