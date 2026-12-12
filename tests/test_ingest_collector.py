import threading
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from newsengine.ingest.collector import Collector, CollectorConfig, run_periodically
from newsengine.ingest.feeds import FeedSource
from newsengine.ingest.http import FeedResponse, FetchError, PageResponse
from newsengine.models import Article, FetchStatus
from newsengine.storage import SQLiteArticleStore
from tests.factories import fixture_bytes

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
FEED = FeedSource("https://news.example.com/rss", "Example")
SAMPLE_URLS = [  # canonical URLs of the 3 valid items in rss_sample.xml
    "https://news.example.com/world/floods?id=7",
    "https://news.example.com/business/rates",
    "https://news.example.com/world/undated",
]
BODY = "Full article body " * 5  # long enough to pass min_body_chars


def rss(*links: str) -> bytes:
    items = "".join(
        f"<item><title>Story {i}</title><link>{link}</link>"
        f"<description>Teaser {i}</description></item>"
        for i, link in enumerate(links)
    )
    return f"<rss version='2.0'><channel><title>T</title>{items}</channel></rss>".encode()


class FakeFetcher:
    """In-memory `Fetcher`: canned responses, records every call."""

    def __init__(self) -> None:
        self.feeds: dict[str, FeedResponse | Exception] = {}
        self.pages: dict[str, PageResponse] = {}
        self.feed_calls: list[tuple[str, str | None, str | None]] = []
        self.page_calls: list[str] = []

    def fetch_feed(
        self, url: str, etag: str | None = None, last_modified: str | None = None
    ) -> FeedResponse:
        self.feed_calls.append((url, etag, last_modified))
        response = self.feeds[url]
        if isinstance(response, Exception):
            raise response
        return response

    def fetch_page(self, url: str) -> PageResponse:
        self.page_calls.append(url)
        return self.pages.get(url, PageResponse(FetchStatus.OK, html=BODY))


@pytest.fixture
def store() -> Iterator[SQLiteArticleStore]:
    with SQLiteArticleStore(":memory:", clock=lambda: NOW) as s:
        yield s


@pytest.fixture
def fetcher() -> FakeFetcher:
    f = FakeFetcher()
    f.feeds[FEED.url] = FeedResponse(
        not_modified=False, content=fixture_bytes("feeds/rss_sample.xml"), etag='"v1"'
    )
    return f


def make_collector(store: SQLiteArticleStore, fetcher: FakeFetcher, **config: int) -> Collector:
    return Collector(
        store,
        fetcher,
        extractor=lambda html, url: html,  # the fake page html *is* the body
        config=CollectorConfig(max_workers=2, min_body_chars=20, **config),
        clock=lambda: NOW,
    )


# ---------- happy path ----------


def test_first_poll_stores_new_articles_with_bodies(
    store: SQLiteArticleStore, fetcher: FakeFetcher
) -> None:
    report = make_collector(store, fetcher).poll_once([FEED])

    assert report.feeds_ok == 1
    assert report.items_seen == 3
    assert report.new_articles == 3
    assert report.pages[FetchStatus.OK] == 3
    assert sorted(fetcher.page_calls) == sorted(SAMPLE_URLS)

    floods = store.get_by_url(SAMPLE_URLS[0])
    assert floods is not None
    assert floods.body == BODY
    assert floods.fetch_status is FetchStatus.OK
    assert floods.source == "news.example.com"
    assert floods.feed_url == FEED.url
    assert floods.description == "Heavy rain caused floods. Thousands moved to shelters."

    undated = store.get_by_url(SAMPLE_URLS[2])
    assert undated is not None and undated.published_at == NOW  # poll time as fallback


def test_second_poll_skips_known_articles_and_sends_etag(
    store: SQLiteArticleStore, fetcher: FakeFetcher
) -> None:
    collector = make_collector(store, fetcher)
    collector.poll_once([FEED])
    fetcher.page_calls.clear()

    report = collector.poll_once([FEED])
    assert report.new_articles == 0
    assert fetcher.page_calls == []
    assert fetcher.feed_calls[-1] == (FEED.url, '"v1"', None)
    assert store.count() == 3


def test_not_modified_feed(store: SQLiteArticleStore, fetcher: FakeFetcher) -> None:
    fetcher.feeds[FEED.url] = FeedResponse(not_modified=True, etag='"v1"')
    report = make_collector(store, fetcher).poll_once([FEED])
    assert report.feeds_not_modified == 1
    assert report.items_seen == 0
    state = store.get_feed_state(FEED.url)
    assert state is not None and state.etag == '"v1"' and state.last_polled_at == NOW


def test_same_url_in_two_feeds_is_stored_and_fetched_once(
    store: SQLiteArticleStore, fetcher: FakeFetcher
) -> None:
    other = FeedSource("https://mirror.example.com/rss", "Mirror")
    fetcher.feeds[other.url] = FeedResponse(
        not_modified=False, content=rss("https://news.example.com/business/rates?utm_source=x")
    )
    report = make_collector(store, fetcher).poll_once([FEED, other])
    assert report.new_articles == 3
    assert fetcher.page_calls.count(SAMPLE_URLS[1]) == 1


# ---------- failures ----------


def test_failing_feed_counts_errors_and_does_not_stop_others(
    store: SQLiteArticleStore, fetcher: FakeFetcher
) -> None:
    broken = FeedSource("https://broken.example.com/rss", "Broken")
    fetcher.feeds[broken.url] = FetchError("HTTP 500")
    collector = make_collector(store, fetcher)

    report = collector.poll_once([broken, FEED])
    assert report.feeds_failed == 1 and report.feeds_ok == 1
    assert store.count() == 3

    collector.poll_once([broken, FEED])
    state = store.get_feed_state(broken.url)
    assert state is not None and state.error_count == 2

    fetcher.feeds[broken.url] = FeedResponse(not_modified=False, content=rss())
    collector.poll_once([broken])
    state = store.get_feed_state(broken.url)
    assert state is not None and state.error_count == 0


def test_unparseable_feed_counts_as_failed(store: SQLiteArticleStore, fetcher: FakeFetcher) -> None:
    fetcher.feeds[FEED.url] = FeedResponse(not_modified=False, content=b"<html><<<")
    assert make_collector(store, fetcher).poll_once([FEED]).feeds_failed == 1


def test_page_outcomes_are_stored(store: SQLiteArticleStore, fetcher: FakeFetcher) -> None:
    floods, rates, undated = SAMPLE_URLS
    fetcher.pages[floods] = PageResponse(FetchStatus.BLOCKED, reason="HTTP 403")
    fetcher.pages[rates] = PageResponse(FetchStatus.FAILED, reason="timeout")
    fetcher.pages[undated] = PageResponse(FetchStatus.OK, html="too short")

    report = make_collector(store, fetcher).poll_once([FEED])
    assert report.pages[FetchStatus.BLOCKED] == 1
    assert report.pages[FetchStatus.FAILED] == 2  # includes the too-short extraction

    blocked = store.get_by_url(floods)
    assert blocked is not None
    assert blocked.fetch_status is FetchStatus.BLOCKED
    assert blocked.body == "" and blocked.description  # still searchable via description
    short = store.get_by_url(undated)
    assert short is not None and short.fetch_status is FetchStatus.FAILED and short.body == ""


def test_extractor_crash_marks_failed_and_poll_continues(
    store: SQLiteArticleStore, fetcher: FakeFetcher
) -> None:
    def explode(html: str, url: str) -> str:
        raise RuntimeError("bad html")

    collector = Collector(store, fetcher, extractor=explode, clock=lambda: NOW)
    report = collector.poll_once([FEED])
    assert report.pages[FetchStatus.FAILED] == 3
    assert store.count() == 3


# ---------- politeness limits ----------


@pytest.mark.parametrize(
    "failure",
    [
        PageResponse(FetchStatus.BLOCKED, http_status=403, reason="HTTP 403"),
        PageResponse(FetchStatus.FAILED, reason="ReadTimeout"),
        PageResponse(FetchStatus.OK, html="tiny"),  # extraction too short
    ],
)
def test_host_is_skipped_after_consecutive_failures(
    store: SQLiteArticleStore, fetcher: FakeFetcher, failure: PageResponse
) -> None:
    links = [f"https://paywall.example.com/{i}" for i in range(5)]
    fetcher.feeds[FEED.url] = FeedResponse(not_modified=False, content=rss(*links))
    for link in links:
        fetcher.pages[link] = failure

    report = make_collector(store, fetcher, max_consecutive_failures=2).poll_once([FEED])
    assert len(fetcher.page_calls) == 2
    assert report.pages[FetchStatus.PENDING] == 3
    assert store.count_by_status()[FetchStatus.PENDING] == 3  # kept for a later poll


def test_a_success_resets_the_failure_streak(
    store: SQLiteArticleStore, fetcher: FakeFetcher
) -> None:
    links = [f"https://mixed.example.com/{i}" for i in range(4)]
    fetcher.feeds[FEED.url] = FeedResponse(not_modified=False, content=rss(*links))
    # Undated items share the poll time, so the fetch order is links[3], [2], [1], [0]:
    # OK, BLOCKED, OK, BLOCKED -> never two failures in a row.
    blocked = PageResponse(FetchStatus.BLOCKED, reason="HTTP 403")
    fetcher.pages[links[0]] = fetcher.pages[links[2]] = blocked

    make_collector(store, fetcher, max_consecutive_failures=2).poll_once([FEED])
    assert len(fetcher.page_calls) == 4  # never two failures in a row


def test_max_pages_per_host(store: SQLiteArticleStore, fetcher: FakeFetcher) -> None:
    links = [f"https://busy.example.com/{i}" for i in range(4)]
    fetcher.feeds[FEED.url] = FeedResponse(not_modified=False, content=rss(*links))

    report = make_collector(store, fetcher, max_pages_per_host=1).poll_once([FEED])
    assert len(fetcher.page_calls) == 1
    assert report.pages[FetchStatus.PENDING] == 3
    assert store.count() == 4


def test_pending_articles_are_retried_in_later_polls(
    store: SQLiteArticleStore, fetcher: FakeFetcher
) -> None:
    links = [f"https://busy.example.com/{i}" for i in range(3)]
    fetcher.feeds[FEED.url] = FeedResponse(not_modified=False, content=rss(*links))
    collector = make_collector(store, fetcher, max_pages_per_host=2)

    collector.poll_once([FEED])
    assert store.count_by_status()[FetchStatus.PENDING] == 1

    fetcher.feeds[FEED.url] = FeedResponse(not_modified=True)  # nothing new in the feed
    report = collector.poll_once([FEED])
    assert report.new_articles == 0
    assert report.pages[FetchStatus.OK] == 1
    assert store.count_by_status()[FetchStatus.PENDING] == 0
    assert sorted(fetcher.page_calls) == sorted(links)  # each page fetched exactly once


def test_feeds_only_poll_leaves_pages_for_later(
    store: SQLiteArticleStore, fetcher: FakeFetcher
) -> None:
    report = make_collector(store, fetcher).poll_once([FEED], fetch_pages=False)
    assert report.new_articles == 3 and fetcher.page_calls == []
    assert store.count_by_status()[FetchStatus.PENDING] == 3  # searchable, bodies come later


# ---------- loop ----------


def test_run_periodically_waits_the_remaining_interval() -> None:
    clock = iter([0.0, 2.0, 60.0, 61.0, 120.0, 125.0])  # (start, end) per cycle
    sleeps: list[float] = []
    calls: list[int] = []

    cycles = run_periodically(
        lambda: calls.append(1),
        60.0,
        max_cycles=3,
        sleep=sleeps.append,
        monotonic=lambda: next(clock),
    )
    assert cycles == 3 and len(calls) == 3
    assert sleeps == [58.0, 59.0]  # no sleep after the last cycle


def test_run_periodically_survives_a_failing_cycle() -> None:
    attempts: list[int] = []

    def flaky() -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("network down")

    assert run_periodically(flaky, 0.0, max_cycles=2, sleep=lambda _: None) == 2
    assert len(attempts) == 2


def test_run_periodically_can_be_stopped() -> None:
    stop = threading.Event()
    calls: list[int] = []

    def task() -> None:
        calls.append(1)
        stop.set()  # e.g. the server shuts down during a poll

    # The 1 h wait is cut short and no further cycle starts.
    assert run_periodically(task, 3600.0, should_stop=stop.is_set, sleep=stop.wait) == 1


def test_results_are_saved_per_host_without_waiting_for_slow_hosts() -> None:
    fast_url, slow_url = "https://fast.example.com/1", "https://slow.example.com/1"
    fast_saved = threading.Event()
    slow_saw_fast_saved: list[bool] = []

    class SignallingStore(SQLiteArticleStore):
        def upsert(self, article: Article) -> int:
            article_id = super().upsert(article)
            if article.url == fast_url and article.fetch_status is FetchStatus.OK:
                fast_saved.set()
            return article_id

    class SlowHostFetcher(FakeFetcher):
        def fetch_page(self, url: str) -> PageResponse:
            if url == slow_url:  # hold the slow host until the fast host's result is stored
                slow_saw_fast_saved.append(fast_saved.wait(timeout=5))
            return super().fetch_page(url)

    fetcher = SlowHostFetcher()
    fetcher.feeds[FEED.url] = FeedResponse(not_modified=False, content=rss(slow_url, fast_url))
    with SignallingStore(":memory:", clock=lambda: NOW) as store:
        make_collector(store, fetcher).poll_once([FEED])
    assert slow_saw_fast_saved == [True]
