"""Feed sources (from config) and feed parsing (RSS and Atom)."""

import calendar
import html
import re
import time
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser


class FeedParseError(Exception):
    """The document could not be parsed as a feed."""


@dataclass(frozen=True, slots=True)
class FeedSource:
    """A feed to poll, as listed in the feeds config file."""

    url: str
    name: str
    category: str | None = None


@dataclass(frozen=True, slots=True)
class FeedItem:
    """One entry of a feed, before it becomes an `Article`."""

    url: str
    title: str
    description: str
    published_at: datetime | None
    language: str | None = None


def load_feed_sources(path: Path) -> list[FeedSource]:
    """Read feed sources from a TOML file with `[[feeds]]` tables (url, name, category)."""
    data = tomllib.loads(path.read_text())
    sources = [
        FeedSource(url=entry["url"], name=entry["name"], category=entry.get("category"))
        for entry in data.get("feeds", [])
    ]
    seen: set[str] = set()
    for source in sources:
        if source.url in seen:
            raise ValueError(f"duplicate feed url in {path}: {source.url}")
        seen.add(source.url)
    return sources


_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def clean_html(text: str) -> str:
    """Turn an HTML snippet into plain text: drop tags, decode entities, collapse spaces."""
    # Tags become spaces so "</p><p>" does not glue two sentences together.
    return _SPACE_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", text))).strip()


def _to_datetime(value: time.struct_time | None) -> datetime | None:
    # feedparser normalizes dates to UTC struct_time.
    if value is None:
        return None
    return datetime.fromtimestamp(calendar.timegm(value), tz=UTC)


def _language(code: str | None) -> str | None:
    """`en-GB` -> `en`."""
    return code.split("-")[0].lower() if code else None


def _description(entry: Any) -> str:
    """Longest of the summary and the full content (some feeds ship the whole article)."""
    candidates = [entry.get("summary", "")]
    candidates += [part.get("value", "") for part in entry.get("content", [])]
    return max((clean_html(c) for c in candidates), key=len, default="")


def parse_feed(content: bytes) -> list[FeedItem]:
    """Parse an RSS/Atom document. Entries without a link or a title are skipped."""
    parsed = feedparser.parse(content)
    if parsed.bozo and not parsed.entries:
        raise FeedParseError(str(parsed.get("bozo_exception", "invalid feed")))

    language = _language(parsed.feed.get("language"))
    items = []
    for entry in parsed.entries:
        link = (entry.get("link") or "").strip()
        title = clean_html(entry.get("title", ""))
        if not link or not title:
            continue
        published = entry.get("published_parsed") or entry.get("updated_parsed")
        items.append(
            FeedItem(
                url=link,
                title=title,
                description=_description(entry),
                published_at=_to_datetime(published),
                language=language,
            )
        )
    return items
