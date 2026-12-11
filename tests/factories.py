"""Builders for test objects. Override only the fields a test cares about."""

from datetime import UTC, datetime
from typing import Any

from newsengine.models import Article

DEFAULT_TIME = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def make_article(**overrides: Any) -> Article:
    fields: dict[str, Any] = {
        "url": "https://news.example.com/world/story-1",
        "title": "Floods hit the northern coast",
        "source": "news.example.com",
        "published_at": DEFAULT_TIME,
        "description": "Heavy rain caused floods along the coast.",
    }
    fields.update(overrides)
    return Article(**fields)
