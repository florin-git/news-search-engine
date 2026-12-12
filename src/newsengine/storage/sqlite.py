"""SQLite implementation of `ArticleRepository`, with an FTS5 full-text index."""

import hashlib
import logging
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from types import TracebackType
from typing import Self

from newsengine.models import Article, FeedState, FetchStatus, iso_utc

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2
MEMORY = ":memory:"
_MAX_PARAMS = 500  # ids per IN (...) query

# On a URL conflict, keep what we already know unless the new row brings something better:
# - body / description / fetch_status: keep the old value if the new one is empty or pending
#   (re-seeing an item in a feed must not erase a fetched body);
# - published_at / indexed_at: first value wins (indexed_at measures ingestion lag).
_UPSERT_SQL = """
INSERT INTO articles (url, title, description, body, source, feed_url, language,
                      fetch_status, published_at, indexed_at)
VALUES (:url, :title, :description, :body, :source, :feed_url, :language,
        :fetch_status, :published_at, :indexed_at)
ON CONFLICT (url) DO UPDATE SET
    title        = excluded.title,
    source       = excluded.source,
    feed_url     = COALESCE(excluded.feed_url, articles.feed_url),
    language     = COALESCE(excluded.language, articles.language),
    description  = CASE WHEN excluded.description != '' THEN excluded.description
                        ELSE articles.description END,
    body         = CASE WHEN excluded.body != '' THEN excluded.body ELSE articles.body END,
    fetch_status = CASE WHEN excluded.fetch_status != 'pending' THEN excluded.fetch_status
                        ELSE articles.fetch_status END
RETURNING id
"""


def _utc_now() -> datetime:
    return datetime.now(UTC)


_to_db = iso_utc  # storage format for every datetime column


def _from_db(value: str) -> datetime:
    return datetime.fromisoformat(value)


class SQLiteArticleStore:
    """Article storage in a single SQLite file (or in memory for tests).

    Use as a context manager, or call `close()` when done.
    `read_only=True` opens an existing file without changing it (used for snapshots).
    """

    def __init__(
        self,
        path: Path | str,
        clock: Callable[[], datetime] = _utc_now,
        *,
        read_only: bool = False,
    ) -> None:
        self._path = str(path)
        self._clock = clock
        if read_only:
            if not Path(self._path).is_file():
                raise FileNotFoundError(self._path)
            self._conn = sqlite3.connect(f"file:{self._path}?mode=ro", uri=True)
            self._conn.row_factory = sqlite3.Row
            self._check_version()
            return
        if self._path != MEMORY:
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path)
        self._conn.row_factory = sqlite3.Row
        self._configure()
        self._init_schema()

    # ---------- lifecycle ----------

    def _configure(self) -> None:
        # WAL lets readers (API) work while a writer (collector) is inserting.
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")

    def _check_version(self) -> None:
        current = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if current > SCHEMA_VERSION:
            raise RuntimeError(
                f"database schema v{current} is newer than this code (v{SCHEMA_VERSION})"
            )

    def _init_schema(self) -> None:
        self._check_version()
        schema = files("newsengine.storage").joinpath("schema.sql").read_text()
        self._conn.executescript(schema)
        self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        logger.debug("schema v%d ready at %s", SCHEMA_VERSION, self._path)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def connection(self) -> sqlite3.Connection:
        """Raw connection, for components that query SQLite directly (e.g. the FTS retriever)."""
        return self._conn

    # ---------- ArticleRepository ----------

    def upsert(self, article: Article) -> int:
        params = {
            "url": article.url,
            "title": article.title,
            "description": article.description,
            "body": article.body,
            "source": article.source,
            "feed_url": article.feed_url,
            "language": article.language,
            "fetch_status": article.fetch_status.value,
            "published_at": _to_db(article.published_at),
            "indexed_at": _to_db(article.indexed_at or self._clock()),
        }
        with self._conn:
            row = self._conn.execute(_UPSERT_SQL, params).fetchone()
        return int(row["id"])

    def get(self, article_id: int) -> Article | None:
        row = self._conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
        return _row_to_article(row) if row else None

    def get_many(self, article_ids: Sequence[int]) -> dict[int, Article]:
        rows = self._query_in("SELECT * FROM articles WHERE id IN ({})", article_ids)
        return {row["id"]: _row_to_article(row) for row in rows}

    def published_times(self, article_ids: Sequence[int]) -> dict[int, datetime]:
        """Publication time per article id (cheap: no text loaded)."""
        rows = self._query_in("SELECT id, published_at FROM articles WHERE id IN ({})", article_ids)
        return {row["id"]: _from_db(row["published_at"]) for row in rows}

    def get_by_url(self, url: str) -> Article | None:
        row = self._conn.execute("SELECT * FROM articles WHERE url = ?", (url,)).fetchone()
        return _row_to_article(row) if row else None

    def exists(self, url: str) -> bool:
        row = self._conn.execute("SELECT 1 FROM articles WHERE url = ?", (url,)).fetchone()
        return row is not None

    def count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0])

    def iter_articles(self, since: datetime | None = None) -> Iterator[Article]:
        if since is None:
            cursor = self._conn.execute(
                "SELECT * FROM articles ORDER BY published_at DESC, id DESC"
            )
        else:
            cursor = self._conn.execute(
                "SELECT * FROM articles WHERE published_at >= ? "
                "ORDER BY published_at DESC, id DESC",
                (_to_db(since),),
            )
        for row in cursor:
            yield _row_to_article(row)

    def list_by_status(self, status: FetchStatus, limit: int) -> list[Article]:
        rows = self._conn.execute(
            "SELECT * FROM articles WHERE fetch_status = ? "
            "ORDER BY published_at DESC, id DESC LIMIT ?",
            (status.value, limit),
        )
        return [_row_to_article(row) for row in rows]

    # ---------- FeedStateStore ----------

    def get_feed_state(self, url: str) -> FeedState | None:
        row = self._conn.execute("SELECT * FROM feeds WHERE url = ?", (url,)).fetchone()
        if row is None:
            return None
        polled = row["last_polled_at"]
        return FeedState(
            url=row["url"],
            last_polled_at=_from_db(polled) if polled else None,
            etag=row["etag"],
            last_modified=row["last_modified"],
            error_count=row["error_count"],
        )

    def save_feed_state(self, state: FeedState) -> None:
        polled = _to_db(state.last_polled_at) if state.last_polled_at else None
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO feeds (url, last_polled_at, etag, last_modified, "
                "error_count) VALUES (?, ?, ?, ?, ?)",
                (state.url, polled, state.etag, state.last_modified, state.error_count),
            )

    # ---------- extras (not part of the interface) ----------

    def backup(self, target: Path | str) -> None:
        """Write a consistent copy of the database to `target` (safe while others write).

        The copy uses a rollback journal instead of WAL, so it can be opened read-only.
        """
        target_path = Path(target)
        if target_path.exists():
            raise FileExistsError(target_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(target_path) as copy:
            self._conn.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")
        copy.close()

    def fingerprint(self) -> str:
        """Short hash of the content that search depends on (ids, URLs, times, texts).

        Two databases with the same fingerprint give the same search results, so runs
        record it to show which data they were measured on.
        """
        digest = hashlib.sha256()
        rows = self._conn.execute(
            "SELECT id, url, published_at, fetch_status, length(title), length(body), "
            "length(description) FROM articles ORDER BY id"
        )
        for row in rows:
            digest.update("|".join(str(v) for v in tuple(row)).encode())
            digest.update(b"\n")
        return digest.hexdigest()[:12]

    def info(self) -> dict[str, object]:
        """Summary used in run files: size, time range, fingerprint."""
        row = self._conn.execute(
            "SELECT COUNT(*), MIN(published_at), MAX(published_at), MAX(indexed_at) FROM articles"
        ).fetchone()
        return {
            "articles": row[0],
            "with_body": self.count_by_status()[FetchStatus.OK],
            "first_published_at": row[1],
            "last_published_at": row[2],
            "last_indexed_at": row[3],
            "fingerprint": self.fingerprint(),
        }

    def last_indexed_at(self) -> datetime | None:
        """When the newest article was stored (None for an empty database)."""
        value = self._conn.execute("SELECT MAX(indexed_at) FROM articles").fetchone()[0]
        return _from_db(value) if value else None

    # ---------- StoryStore ----------

    def replace_stories(self, stories: dict[int, int]) -> None:
        """Replace all story assignments (article id -> story id) in one transaction."""
        with self._conn:
            self._conn.execute("DELETE FROM stories")
            self._conn.executemany(
                "INSERT INTO stories (article_id, story_id) VALUES (?, ?)", stories.items()
            )

    def has_stories(self) -> bool:
        """False for databases created before stories existed (e.g. old snapshots)."""
        row = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'stories'"
        ).fetchone()
        return row is not None

    def stories_of(self, article_ids: Sequence[int]) -> dict[int, int]:
        """Story id per article. An article without an assignment is its own story."""
        found = {
            row["article_id"]: row["story_id"]
            for row in self._query_in(
                "SELECT article_id, story_id FROM stories WHERE article_id IN ({})", article_ids
            )
        }
        return {i: found.get(i, i) for i in article_ids}

    def stories_by_url(self, urls: Sequence[str]) -> dict[str, int]:
        """Story id per stored URL (URLs not in the database are left out)."""
        rows = self._query_in(
            "SELECT a.url, COALESCE(s.story_id, a.id) AS story_id FROM articles a"
            " LEFT JOIN stories s ON s.article_id = a.id WHERE a.url IN ({})",
            urls,
        )
        return {row["url"]: row["story_id"] for row in rows}

    def story_sizes(self, story_ids: Sequence[int]) -> dict[int, int]:
        """Number of articles per story (1 for a story with no stored assignment)."""
        found = {
            row["story_id"]: row["n"]
            for row in self._query_in(
                "SELECT story_id, COUNT(*) AS n FROM stories WHERE story_id IN ({})"
                " GROUP BY story_id",
                story_ids,
            )
        }
        return {i: found.get(i, 1) for i in story_ids}

    def _query_in(self, sql_template: str, values: Sequence[int | str]) -> list[sqlite3.Row]:
        """Run `sql_template` with an `IN ({})` list, in chunks (SQLite caps parameters)."""
        rows: list[sqlite3.Row] = []
        unique = list(dict.fromkeys(values))
        for i in range(0, len(unique), _MAX_PARAMS):
            chunk = unique[i : i + _MAX_PARAMS]
            sql = sql_template.format(",".join("?" * len(chunk)))
            rows.extend(self._conn.execute(sql, chunk))
        return rows

    def count_by_status(self) -> dict[FetchStatus, int]:
        """Number of articles per fetch status (all statuses present, zero if none)."""
        counts = {status: 0 for status in FetchStatus}
        for row in self._conn.execute(
            "SELECT fetch_status, COUNT(*) AS n FROM articles GROUP BY fetch_status"
        ):
            counts[FetchStatus(row["fetch_status"])] = int(row["n"])
        return counts


def _row_to_article(row: sqlite3.Row) -> Article:
    return Article(
        id=row["id"],
        url=row["url"],
        title=row["title"],
        description=row["description"],
        body=row["body"],
        source=row["source"],
        feed_url=row["feed_url"],
        language=row["language"],
        fetch_status=FetchStatus(row["fetch_status"]),
        published_at=_from_db(row["published_at"]),
        indexed_at=_from_db(row["indexed_at"]),
    )
