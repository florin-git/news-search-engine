import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from newsengine.models import FeedState, FetchStatus
from newsengine.storage import ArticleRepository, CollectorStore, SQLiteArticleStore
from newsengine.storage.sqlite import SCHEMA_VERSION
from tests.factories import DEFAULT_TIME, make_article

NOW = datetime(2026, 12, 11, 8, 30, tzinfo=UTC)


@pytest.fixture
def store() -> Iterator[SQLiteArticleStore]:
    with SQLiteArticleStore(":memory:", clock=lambda: NOW) as s:
        yield s


def fts_ids(store: SQLiteArticleStore, query: str) -> list[int]:
    rows = store.connection.execute(
        "SELECT rowid FROM articles_fts WHERE articles_fts MATCH ? ORDER BY rowid", (query,)
    )
    return [row[0] for row in rows]


# ---------- schema and lifecycle ----------


def test_store_satisfies_the_repository_interface(store: SQLiteArticleStore) -> None:
    repo: ArticleRepository = store  # checked by mypy
    assert repo.count() == 0


def test_file_database_persists_and_uses_wal(tmp_path: Path) -> None:
    db = tmp_path / "nested" / "news.db"
    with SQLiteArticleStore(db) as store:
        store.upsert(make_article())
        mode = store.connection.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"
    with SQLiteArticleStore(db) as reopened:  # schema init is idempotent
        assert reopened.count() == 1


def test_schema_version_is_recorded(store: SQLiteArticleStore) -> None:
    assert store.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "news.db"
    with SQLiteArticleStore(db) as store:
        store.connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    with pytest.raises(RuntimeError, match="newer"):
        SQLiteArticleStore(db)


# ---------- upsert and reads ----------


def test_upsert_then_read_back(store: SQLiteArticleStore) -> None:
    article = make_article(body="Full text.", fetch_status=FetchStatus.OK, language="en")
    article_id = store.upsert(article)

    loaded = store.get(article_id)
    assert loaded is not None
    assert loaded.id == article_id
    assert loaded.url == article.url
    assert loaded.body == "Full text."
    assert loaded.fetch_status is FetchStatus.OK
    assert loaded.published_at == DEFAULT_TIME
    assert loaded.published_at.tzinfo is not None
    assert loaded.indexed_at == NOW
    assert store.get_by_url(article.url) == loaded
    assert store.exists(article.url)


def test_missing_rows_return_none(store: SQLiteArticleStore) -> None:
    assert store.get(42) is None
    assert store.get_by_url("https://nowhere.example.com") is None
    assert not store.exists("https://nowhere.example.com")


def test_upsert_same_url_updates_in_place(store: SQLiteArticleStore) -> None:
    first_id = store.upsert(make_article(title="Old title"))
    second_id = store.upsert(make_article(title="New title"))
    assert first_id == second_id
    assert store.count() == 1
    loaded = store.get(first_id)
    assert loaded is not None and loaded.title == "New title"


def test_reseeing_feed_item_keeps_fetched_body(store: SQLiteArticleStore) -> None:
    store.upsert(make_article(body="Full text.", fetch_status=FetchStatus.OK))
    # Next poll: the same item arrives from the feed again, without a body.
    store.upsert(make_article(body="", fetch_status=FetchStatus.PENDING, description=""))
    loaded = store.get_by_url(make_article().url)
    assert loaded is not None
    assert loaded.body == "Full text."
    assert loaded.fetch_status is FetchStatus.OK
    assert loaded.description == "Heavy rain caused floods along the coast."


def test_first_indexed_at_and_published_at_win(tmp_path: Path) -> None:
    times = iter([NOW, NOW + timedelta(hours=1)])
    with SQLiteArticleStore(tmp_path / "news.db", clock=lambda: next(times)) as store:
        store.upsert(make_article())
        store.upsert(make_article(published_at=DEFAULT_TIME + timedelta(days=1)))
        loaded = store.get_by_url(make_article().url)
    assert loaded is not None
    assert loaded.indexed_at == NOW
    assert loaded.published_at == DEFAULT_TIME


def test_iter_articles_newest_first_and_since_filter(store: SQLiteArticleStore) -> None:
    for days_ago in (3, 1, 2):
        store.upsert(
            make_article(
                url=f"https://news.example.com/{days_ago}",
                published_at=DEFAULT_TIME - timedelta(days=days_ago),
            )
        )
    urls = [a.url for a in store.iter_articles()]
    assert urls == [f"https://news.example.com/{d}" for d in (1, 2, 3)]

    recent = [a.url for a in store.iter_articles(since=DEFAULT_TIME - timedelta(days=2))]
    assert recent == ["https://news.example.com/1", "https://news.example.com/2"]


def test_count_by_status_includes_every_status(store: SQLiteArticleStore) -> None:
    store.upsert(make_article(url="https://a.example.com/1"))
    store.upsert(make_article(url="https://a.example.com/2", fetch_status=FetchStatus.OK))
    counts = store.count_by_status()
    assert counts[FetchStatus.PENDING] == 1
    assert counts[FetchStatus.OK] == 1
    assert counts[FetchStatus.BLOCKED] == 0
    assert set(counts) == set(FetchStatus)


# ---------- full-text index sync ----------


def test_fts_indexes_description_until_body_arrives(store: SQLiteArticleStore) -> None:
    article_id = store.upsert(make_article(description="Rain caused floods."))
    assert fts_ids(store, "rain") == [article_id]

    store.upsert(
        make_article(
            description="Rain caused floods.",
            body="Bridges collapsed overnight.",
            fetch_status=FetchStatus.OK,
        )
    )
    assert fts_ids(store, "bridges") == [article_id]
    assert fts_ids(store, "rain") == []  # body replaced the description in the index


def test_fts_title_update_and_stemming(store: SQLiteArticleStore) -> None:
    article_id = store.upsert(make_article(title="Elections postponed"))
    assert fts_ids(store, "election") == [article_id]  # porter stemming
    store.upsert(make_article(title="Markets rally"))
    assert fts_ids(store, "election") == []
    assert fts_ids(store, "title:market") == [article_id]


def test_fts_follows_deletes(store: SQLiteArticleStore) -> None:
    article_id = store.upsert(make_article())
    with store.connection:
        store.connection.execute("DELETE FROM articles WHERE id = ?", (article_id,))
    assert fts_ids(store, "floods") == []


# ---------- feed state ----------


def test_feed_state_roundtrip_and_replace(store: SQLiteArticleStore) -> None:
    assert store.get_feed_state("https://a.example.com/rss") is None

    state = FeedState(url="https://a.example.com/rss", last_polled_at=NOW, etag='"v1"')
    store.save_feed_state(state)
    assert store.get_feed_state(state.url) == state

    updated = FeedState(url=state.url, last_polled_at=NOW, error_count=2)
    store.save_feed_state(updated)
    assert store.get_feed_state(state.url) == updated


def test_store_satisfies_the_collector_interface(store: SQLiteArticleStore) -> None:
    collector_store: CollectorStore = store  # checked by mypy
    assert collector_store.get_feed_state("x") is None


def test_list_by_status_newest_first_with_limit(store: SQLiteArticleStore) -> None:
    for hours in (1, 3, 2):
        store.upsert(
            make_article(
                url=f"https://a.example.com/{hours}",
                published_at=DEFAULT_TIME - timedelta(hours=hours),
            )
        )
    store.upsert(make_article(url="https://a.example.com/ok", fetch_status=FetchStatus.OK))

    pending = store.list_by_status(FetchStatus.PENDING, limit=2)
    assert [a.url for a in pending] == ["https://a.example.com/1", "https://a.example.com/2"]
    assert [a.url for a in store.list_by_status(FetchStatus.OK, limit=10)] == [
        "https://a.example.com/ok"
    ]


def test_get_many(store: SQLiteArticleStore) -> None:
    first = store.upsert(make_article(url="https://a.example.com/1"))
    second = store.upsert(make_article(url="https://a.example.com/2"))
    found = store.get_many([second, 999, first])
    assert set(found) == {first, second}
    assert found[second].url == "https://a.example.com/2"
    assert store.get_many([]) == {}


# ---------- snapshots ----------


def test_backup_creates_a_read_only_consistent_copy(tmp_path: Path) -> None:
    with SQLiteArticleStore(tmp_path / "live.db") as live:
        live.upsert(make_article())
        live.backup(tmp_path / "snap.db")
        live.upsert(make_article(url="https://a.example.com/after"))  # not in the snapshot
        live_fingerprint = live.fingerprint()

    with SQLiteArticleStore(tmp_path / "snap.db", read_only=True) as snap:
        assert snap.count() == 1
        info = snap.info()
        assert info["articles"] == 1
        assert info["fingerprint"] != live_fingerprint
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            snap.upsert(make_article(url="https://a.example.com/x"))


def test_backup_refuses_to_overwrite(tmp_path: Path) -> None:
    (tmp_path / "snap.db").write_text("")
    with SQLiteArticleStore(tmp_path / "live.db") as live, pytest.raises(FileExistsError):
        live.backup(tmp_path / "snap.db")


def test_read_only_requires_an_existing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        SQLiteArticleStore(tmp_path / "missing.db", read_only=True)


def test_fingerprint_changes_with_content(store: SQLiteArticleStore) -> None:
    empty = store.fingerprint()
    store.upsert(make_article())
    one = store.fingerprint()
    assert empty != one
    store.upsert(make_article(body="Now with a body.", fetch_status=FetchStatus.OK))
    assert store.fingerprint() != one


def test_last_indexed_at(store: SQLiteArticleStore) -> None:
    assert store.last_indexed_at() is None
    store.upsert(make_article())
    assert store.last_indexed_at() == NOW


def test_old_database_upgrades_to_stories_schema(tmp_path: Path) -> None:
    path = tmp_path / "v1.db"
    with SQLiteArticleStore(path) as store:
        store.upsert(make_article())
        store.connection.execute("DROP TABLE stories")
        store.connection.execute("PRAGMA user_version = 1")
    with SQLiteArticleStore(path, read_only=True) as old:
        assert not old.has_stories()  # e.g. a snapshot taken before stories existed
    with SQLiteArticleStore(path) as store:
        assert store.has_stories()
        assert store.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_story_assignments(store: SQLiteArticleStore) -> None:
    a, b, c = (store.upsert(make_article(url=f"https://x.example.com/{i}")) for i in range(3))
    assert store.stories_of([a, b]) == {a: a, b: b}  # unassigned: own story
    store.replace_stories({a: a, b: a, c: c})
    assert store.stories_of([a, b, c]) == {a: a, b: a, c: c}
    assert store.story_sizes([a, c]) == {a: 2, c: 1}
    assert store.stories_by_url(["https://x.example.com/1", "https://missing.example.com"]) == {
        "https://x.example.com/1": a
    }
    store.replace_stories({a: a})  # replaces everything
    assert store.stories_of([b]) == {b: b}


def test_id_lists_longer_than_one_query_chunk(store: SQLiteArticleStore) -> None:
    ids = [store.upsert(make_article(url=f"https://x.example.com/{i}")) for i in range(1200)]
    assert len(store.get_many(ids)) == 1200
    assert len(store.stories_of(ids)) == 1200


def test_published_times(store: SQLiteArticleStore) -> None:
    a = store.upsert(make_article(url="https://x.example.com/a"))
    assert store.published_times([a, 999]) == {a: DEFAULT_TIME}
