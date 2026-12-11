import pytest

from newsengine.ingest.urls import canonicalize_url, source_of


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # tracking params dropped (exact names and prefixes), case-insensitive
        (
            "https://www.bbc.co.uk/news/articles/c9m2?at_medium=RSS&at_campaign=rss",
            "https://www.bbc.co.uk/news/articles/c9m2",
        ),
        (
            "https://example.com/a?utm_source=x&UTM_Medium=y&id=3",
            "https://example.com/a?id=3",
        ),
        ("https://example.com/a?traffic_source=rss", "https://example.com/a"),
        # remaining params sorted, fragment removed
        ("https://example.com/a?b=2&a=1#comments", "https://example.com/a?a=1&b=2"),
        # scheme/host lowercased, default port dropped, path case kept
        ("HTTPS://Example.COM:443/Path/To", "https://example.com/Path/To"),
        # non-default port kept, empty path becomes "/"
        ("http://example.com:8080", "http://example.com:8080/"),
        # surrounding whitespace ignored
        ("  https://example.com/x  ", "https://example.com/x"),
    ],
)
def test_canonicalize_url(raw: str, expected: str) -> None:
    assert canonicalize_url(raw) == expected


def test_canonicalize_is_idempotent() -> None:
    url = canonicalize_url("https://Example.com/a?utm_source=x&z=1&a=2#top")
    assert canonicalize_url(url) == url


def test_http_is_not_rewritten_to_https() -> None:
    assert canonicalize_url("http://example.com/a") == "http://example.com/a"


@pytest.mark.parametrize(
    "bad", ["", "/relative/path", "mailto:someone@example.com", "ftp://x.org/f"]
)
def test_canonicalize_rejects_non_http_urls(bad: str) -> None:
    with pytest.raises(ValueError):
        canonicalize_url(bad)


@pytest.mark.parametrize(
    ("url", "source"),
    [
        ("https://www.bbc.co.uk/news/1", "bbc.co.uk"),
        ("https://feeds.npr.org/1001/rss.xml", "feeds.npr.org"),
        ("https://EXAMPLE.com/a", "example.com"),
    ],
)
def test_source_of(url: str, source: str) -> None:
    assert source_of(url) == source
