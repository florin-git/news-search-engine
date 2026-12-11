"""Storage interface. Callers depend on this, not on a concrete database."""

from collections.abc import Iterator
from datetime import datetime
from typing import Protocol

from newsengine.models import Article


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
