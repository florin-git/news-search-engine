"""Core domain objects shared by every layer."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum


class FetchStatus(StrEnum):
    """Outcome of fetching the full article page."""

    PENDING = "pending"  # known from the feed, page not fetched yet
    OK = "ok"  # body extracted from the page
    BLOCKED = "blocked"  # paywall, 401/403, robots.txt disallow
    FAILED = "failed"  # network error, timeout, extraction gave nothing


def to_utc(value: datetime) -> datetime:
    """Return `value` in UTC. Naive datetimes are rejected: their time zone is unknown."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"datetime must be timezone-aware, got naive {value!r}")
    return value.astimezone(UTC)


def iso_utc(value: datetime) -> str:
    """Fixed-width ISO 8601 in UTC (seconds). String order equals time order."""
    return to_utc(value).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class Article:
    """One news article.

    `url` is the canonical URL and the article's identity (one row per URL).
    `body` is empty until the page is fetched; `description` comes from the feed.
    """

    url: str
    title: str
    source: str
    published_at: datetime
    description: str = ""
    body: str = ""
    feed_url: str | None = None
    language: str | None = None
    fetch_status: FetchStatus = FetchStatus.PENDING
    id: int | None = None
    indexed_at: datetime | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if not self.url:
            raise ValueError("url must not be empty")
        if not self.title.strip():
            raise ValueError("title must not be empty")
        # Frozen dataclass: assign normalized values through object.__setattr__.
        object.__setattr__(self, "published_at", to_utc(self.published_at))
        if self.indexed_at is not None:
            object.__setattr__(self, "indexed_at", to_utc(self.indexed_at))

    @property
    def text(self) -> str:
        """Best available text: the extracted body, else the feed description."""
        return self.body or self.description


@dataclass(frozen=True, slots=True)
class FeedState:
    """What we remember about a feed between polls."""

    url: str
    last_polled_at: datetime | None = None
    etag: str | None = None
    last_modified: str | None = None
    error_count: int = 0  # consecutive failed polls; reset on success
