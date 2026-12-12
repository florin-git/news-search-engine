from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from newsengine.api import create_app
from newsengine.models import FetchStatus
from newsengine.querylog import JsonlQueryLog, read_records
from newsengine.search.factory import SystemConfig
from newsengine.storage import SQLiteArticleStore
from tests.factories import DEFAULT_TIME, make_article

INDEXED_AT = datetime(2026, 12, 10, 13, 0, tzinfo=UTC)


def seed(path: Path) -> None:
    with SQLiteArticleStore(path, clock=lambda: INDEXED_AT) as store:
        store.upsert(
            make_article(
                url="https://a.example.com/floods",
                title="Floods hit the northern coast",
                body="Heavy rain caused floods. Thousands moved to shelters overnight.",
                fetch_status=FetchStatus.OK,
            )
        )
        store.upsert(
            make_article(
                url="https://b.example.com/floods-later",
                title="Floods recede after a week",
                body="Water levels fell and families returned home after the floods.",
                fetch_status=FetchStatus.OK,
                published_at=datetime(2026, 12, 17, tzinfo=UTC),
            )
        )


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    db = tmp_path / "news.db"
    seed(db)
    app = create_app(SystemConfig(name="bm25"), lambda: SQLiteArticleStore(db, read_only=True))
    return TestClient(app)


def test_health_reports_index_size_and_freshness(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "system": "bm25",
        "articles": 2,
        "last_indexed_at": "2026-12-10T13:00:00Z",
    }


def test_search_returns_ranked_results_with_snippets_and_timings(client: TestClient) -> None:
    response = client.get("/search", params={"q": "floods shelters", "k": 5})
    assert response.status_code == 200
    data = response.json()
    assert data["query"] == "floods shelters" and data["system"] == "bm25"
    assert [r["rank"] for r in data["results"]] == [1, 2]
    first = data["results"][0]
    assert first["url"] == "https://a.example.com/floods"
    assert "shelters" in first["snippet"]
    assert "body" not in first  # full text is never returned
    assert set(data["timings_ms"]) >= {"retrieve:bm25", "hydrate", "snippets"}
    assert data["total_ms"] >= 0


def test_search_as_of_hides_later_articles(client: TestClient) -> None:
    # A naive time is read as UTC, like in the CLI.
    response = client.get("/search", params={"q": "floods", "as_of": "2026-12-11T00:00:00"})
    data = response.json()
    assert data["as_of"] == "2026-12-11T00:00:00Z"
    assert [r["published_at"] for r in data["results"]] == [
        DEFAULT_TIME.isoformat().replace("+00:00", "Z")
    ]


def test_search_with_no_match_is_empty_not_an_error(client: TestClient) -> None:
    response = client.get("/search", params={"q": "volcano"})
    assert response.status_code == 200
    assert response.json()["results"] == []


@pytest.mark.parametrize(
    "params",
    [{}, {"q": ""}, {"q": "x" * 501}, {"q": "floods", "k": 0}, {"q": "floods", "k": 101}],
)
def test_search_rejects_invalid_input(client: TestClient, params: dict[str, str | int]) -> None:
    assert client.get("/search", params=params).status_code == 422


def test_missing_database_is_503(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    app = create_app(SystemConfig(name="bm25"), lambda: SQLiteArticleStore(missing, read_only=True))
    response = TestClient(app).get("/search", params={"q": "floods"})
    assert response.status_code == 503
    assert response.json() == {"detail": "search index not available"}


def test_every_search_is_logged_without_user_data(tmp_path: Path) -> None:
    db, log_path = tmp_path / "news.db", tmp_path / "queries.jsonl"
    seed(db)
    now = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    app = create_app(
        SystemConfig(name="m", stages=("min_match",)),
        lambda: SQLiteArticleStore(db, read_only=True),
        JsonlQueryLog(log_path),
        clock=lambda: now,
    )
    client = TestClient(app)
    client.get("/search", params={"q": "latest floods"})
    client.get("/search", params={"q": "floods volcano"})  # "floods" alone is not enough

    found, empty = read_records(log_path)
    assert (found.query, found.intent, found.results, found.matched) == (
        "latest floods",
        "recent",
        2,
        2,
    )
    assert found.at == now and found.last_indexed_at == INDEXED_AT
    assert (empty.results, empty.candidates, empty.matched) == (0, 2, 0)
    assert "ip" not in log_path.read_text()


def test_search_page_is_served_and_calls_the_api(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    page = response.text
    assert 'role="search"' in page and "fetch(`/search?" in page
    assert "innerHTML" not in page  # results are inserted as text, never as markup
    assert "http://" not in page and "https://" not in page  # no external resources
