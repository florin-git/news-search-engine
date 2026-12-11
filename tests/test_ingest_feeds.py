from datetime import UTC, datetime
from pathlib import Path

import pytest

from newsengine.ingest.feeds import (
    FeedParseError,
    FeedSource,
    clean_html,
    load_feed_sources,
    parse_feed,
)
from tests.factories import fixture_bytes

REPO_FEEDS_FILE = Path(__file__).parents[1] / "configs" / "feeds.toml"


# ---------- parsing ----------


def test_parse_rss_items() -> None:
    items = parse_feed(fixture_bytes("feeds/rss_sample.xml"))
    assert [i.title for i in items] == [
        "Floods hit the northern coast",
        "Central bank holds rates",
        "Item without a date",
    ]  # the item without a link is skipped

    floods = items[0]
    assert floods.url == "https://news.example.com/world/floods?utm_source=rss&id=7"  # raw link
    assert floods.description == "Heavy rain caused floods. Thousands moved to shelters."
    assert floods.published_at == datetime(2026, 12, 10, 11, 20, 41, tzinfo=UTC)
    assert floods.language == "en"


def test_parse_rss_prefers_longer_full_content_and_normalizes_timezone() -> None:
    rates = parse_feed(fixture_bytes("feeds/rss_sample.xml"))[1]
    assert rates.description.startswith("The central bank kept rates unchanged")
    assert rates.published_at == datetime(2026, 12, 10, 14, 58, 59, tzinfo=UTC)  # -0500 -> UTC


def test_parse_rss_missing_date_is_none() -> None:
    assert parse_feed(fixture_bytes("feeds/rss_sample.xml"))[2].published_at is None


def test_parse_atom() -> None:
    [item] = parse_feed(fixture_bytes("feeds/atom_sample.xml"))
    assert item.url == "https://science.example.org/exoplanet"
    assert item.description == "Astronomers report a rocky planet."
    assert item.published_at == datetime(2026, 12, 10, 8, 0, tzinfo=UTC)


def test_parse_garbage_raises() -> None:
    with pytest.raises(FeedParseError):
        parse_feed(b"<html><body>not a feed</body></html><<<")


def test_clean_html() -> None:
    assert clean_html("<p>One.</p><p>Two &amp; three.</p>") == "One. Two & three."
    assert clean_html("  plain\n\ttext  ") == "plain text"


# ---------- config ----------


def test_load_feed_sources(tmp_path: Path) -> None:
    path = tmp_path / "feeds.toml"
    path.write_text(
        '[[feeds]]\nurl = "https://a.example.com/rss"\nname = "A"\ncategory = "world"\n\n'
        '[[feeds]]\nurl = "https://b.example.com/rss"\nname = "B"\n'
    )
    assert load_feed_sources(path) == [
        FeedSource("https://a.example.com/rss", "A", "world"),
        FeedSource("https://b.example.com/rss", "B", None),
    ]


def test_duplicate_feed_urls_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "feeds.toml"
    path.write_text('[[feeds]]\nurl = "https://a/rss"\nname = "A"\n' * 2)
    with pytest.raises(ValueError, match="duplicate"):
        load_feed_sources(path)


def test_repo_feeds_file_is_valid() -> None:
    sources = load_feed_sources(REPO_FEEDS_FILE)
    assert len(sources) >= 50
    assert all(s.url.startswith("https://") and s.name for s in sources)
