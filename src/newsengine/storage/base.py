"""Storage interface. Callers depend on this, not on a concrete database."""

from collections.abc import Iterator, Sequence
from datetime import datetime
from typing import Protocol

from newsengine.models import Article, FeedState, FetchStatus


class ArticleRepository(Protocol):
    """What the rest of the system needs from article storage.

    SQLite implements it today; PostgreSQL can implement it later without changing callers.
    """

    def upsert(self, article: Article) -> int:
        """Insert the article, or update the existing row with the same URL. Return its id."""
        ...

    def get(self, article_id: int) -> Article | None:
        """Return the article with this id, or None."""
        ...

    def get_many(self, article_ids: Sequence[int]) -> dict[int, Article]:
        """Articles by id, in one round trip. Unknown ids are simply absent."""
        ...

    def get_by_url(self, url: str) -> Article | None:
        """Return the article with this canonical URL, or None."""
        ...

    def exists(self, url: str) -> bool:
        """True if an article with this canonical URL is stored."""
        ...

    def count(self) -> int:
        """Number of stored articles."""
        ...

    def iter_articles(self, since: datetime | None = None) -> Iterator[Article]:
        """Yield articles, newest first. With `since`, only those published at or after it."""
        ...

    def list_by_status(self, status: FetchStatus, limit: int) -> list[Article]:
        """Up to `limit` articles with this fetch status, newest first."""
        ...


class FeedStateStore(Protocol):
    """Per-feed poll state (for conditional GET and error tracking)."""

    def get_feed_state(self, url: str) -> FeedState | None:
        """Return the saved state of this feed, or None if never polled."""
        ...

    def save_feed_state(self, state: FeedState) -> None:
        """Insert or replace the state of a feed."""
        ...


class CollectorStore(ArticleRepository, FeedStateStore, Protocol):
    """Everything the collector needs from storage."""


class StoryStore(Protocol):
    """Story clusters: which articles report the same event (derived data)."""

    def replace_stories(self, stories: dict[int, int]) -> None:
        """Replace all assignments (article id -> story id)."""
        ...

    def stories_of(self, article_ids: Sequence[int]) -> dict[int, int]:
        """Story id per article; an unassigned article is its own story."""
        ...

    def story_sizes(self, story_ids: Sequence[int]) -> dict[int, int]:
        """Number of articles per story."""
        ...
