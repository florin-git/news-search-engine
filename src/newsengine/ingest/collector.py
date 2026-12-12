"""The collector. One poll = fetch feeds, store new items, fetch pages of pending articles.

Threading model: network work (feeds, pages, extraction) runs in a thread pool; every
database read and write happens on the calling thread. Pages are fetched with one worker
per host, so a host is never hit in parallel and the per-host delay stays simple.
"""

import dataclasses
import logging
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime

from newsengine.ingest.extract import extract_main_text
from newsengine.ingest.feeds import FeedItem, FeedParseError, FeedSource, parse_feed
from newsengine.ingest.http import FeedResponse, Fetcher, FetchError
from newsengine.ingest.urls import canonicalize_url, source_of
from newsengine.models import Article, FeedState, FetchStatus
from newsengine.storage import CollectorStore

logger = logging.getLogger(__name__)

Extractor = Callable[[str, str], str]


@dataclass(frozen=True, slots=True)
class CollectorConfig:
    max_workers: int = 8
    max_pages_per_host: int = 50  # per poll; the rest stays pending for the next poll
    min_body_chars: int = 200  # shorter extractions count as failures
    max_consecutive_failures: int = 3  # skip a host for this poll after N non-OK pages
    max_pending_per_poll: int = 5000  # pending articles considered for page fetch


@dataclass(slots=True)
class PollReport:
    """What one poll did. Logged after each cycle."""

    feeds_total: int = 0
    feeds_ok: int = 0
    feeds_not_modified: int = 0
    feeds_failed: int = 0
    items_seen: int = 0
    new_articles: int = 0
    pages: dict[FetchStatus, int] = field(default_factory=lambda: dict.fromkeys(FetchStatus, 0))
    duration_s: float = 0.0

    def summary(self) -> str:
        return (
            f"feeds ok={self.feeds_ok} not_modified={self.feeds_not_modified} "
            f"failed={self.feeds_failed}/{self.feeds_total} | items={self.items_seen} "
            f"new={self.new_articles} | pages ok={self.pages[FetchStatus.OK]} "
            f"blocked={self.pages[FetchStatus.BLOCKED]} failed={self.pages[FetchStatus.FAILED]} "
            f"left_pending={self.pages[FetchStatus.PENDING]} | {self.duration_s:.1f}s"
        )


@dataclass(frozen=True, slots=True)
class _FeedResult:
    source: FeedSource
    previous: FeedState | None
    response: FeedResponse | None = None
    items: tuple[FeedItem, ...] = ()
    error: str | None = None


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Collector:
    """Polls feeds and stores new articles. Safe to run repeatedly (idempotent per URL)."""

    def __init__(
        self,
        store: CollectorStore,
        fetcher: Fetcher,
        *,
        extractor: Extractor = extract_main_text,
        config: CollectorConfig | None = None,
        clock: Callable[[], datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._fetcher = fetcher
        self._extract = extractor
        self._config = config or CollectorConfig()
        self._clock = clock
        self._monotonic = monotonic

    def poll_once(self, sources: Sequence[FeedSource], *, fetch_pages: bool = True) -> PollReport:
        """Run one poll over `sources` and return what happened.

        With `fetch_pages=False` only the feeds are read: new articles are searchable at
        once (title + description) and stay pending until a later poll fetches their pages.
        """
        started = self._monotonic()
        now = self._clock()
        report = PollReport(feeds_total=len(sources))

        feed_results = self._fetch_feeds(sources)
        self._store_new_items(feed_results, now, report)
        # New items are pending now, together with leftovers from earlier polls
        # (host budget reached, host skipped). Newest first, so fresh news wins the budget.
        if fetch_pages:
            pending = self._store.list_by_status(
                FetchStatus.PENDING, limit=self._config.max_pending_per_poll
            )
            self._fetch_pages(pending, report)

        report.duration_s = self._monotonic() - started
        logger.info("poll done: %s", report.summary())
        return report

    # ---------- step 1: feeds ----------

    def _fetch_feeds(self, sources: Sequence[FeedSource]) -> list[_FeedResult]:
        previous = {s.url: self._store.get_feed_state(s.url) for s in sources}
        with ThreadPoolExecutor(max_workers=self._config.max_workers) as pool:
            return list(pool.map(lambda s: self._fetch_feed(s, previous[s.url]), sources))

    def _fetch_feed(self, source: FeedSource, previous: FeedState | None) -> _FeedResult:
        etag = previous.etag if previous else None
        last_modified = previous.last_modified if previous else None
        try:
            response = self._fetcher.fetch_feed(source.url, etag, last_modified)
            items = () if response.not_modified else tuple(parse_feed(response.content))
        except (FetchError, FeedParseError) as exc:
            return _FeedResult(source, previous, error=str(exc))
        return _FeedResult(source, previous, response=response, items=items)

    # ---------- step 2: new items -> pending articles ----------

    def _store_new_items(
        self, results: list[_FeedResult], now: datetime, report: PollReport
    ) -> None:
        new_articles: list[Article] = []
        seen: set[str] = set()
        for result in results:
            self._save_feed_state(result, now, report)
            report.items_seen += len(result.items)
            for item in result.items:
                article = self._to_article(item, result.source, now)
                if article is None or article.url in seen or self._store.exists(article.url):
                    continue
                seen.add(article.url)
                # Stored right away (searchable via the description) before the page fetch.
                self._store.upsert(article)
                new_articles.append(article)
        report.new_articles = len(new_articles)

    def _save_feed_state(self, result: _FeedResult, now: datetime, report: PollReport) -> None:
        prev = result.previous or FeedState(url=result.source.url)
        if result.error is not None or result.response is None:
            report.feeds_failed += 1
            logger.warning("feed failed: %s (%s)", result.source.url, result.error)
            state = dataclasses.replace(prev, last_polled_at=now, error_count=prev.error_count + 1)
        else:
            if result.response.not_modified:
                report.feeds_not_modified += 1
            else:
                report.feeds_ok += 1
            state = FeedState(
                url=result.source.url,
                last_polled_at=now,
                etag=result.response.etag,
                last_modified=result.response.last_modified,
                error_count=0,
            )
        self._store.save_feed_state(state)

    @staticmethod
    def _to_article(item: FeedItem, source: FeedSource, now: datetime) -> Article | None:
        try:
            url = canonicalize_url(item.url)
        except ValueError:
            logger.debug("skipping item with bad url %r from %s", item.url, source.url)
            return None
        return Article(
            url=url,
            title=item.title,
            source=source_of(url),
            # Items without a date get the poll time: our best estimate of "recent".
            published_at=item.published_at or now,
            description=item.description,
            feed_url=source.url,
            language=item.language,
        )

    # ---------- step 3: pages ----------

    def _fetch_pages(self, articles: list[Article], report: PollReport) -> None:
        by_host: dict[str, list[Article]] = defaultdict(list)
        for article in articles:
            by_host[source_of(article.url)].append(article)

        # Save each host's results as soon as that host is done (not at the end of the poll),
        # so progress is visible and a crash loses at most the hosts still in flight.
        with ThreadPoolExecutor(max_workers=self._config.max_workers) as pool:
            futures = [pool.submit(self._fetch_host, group) for group in by_host.values()]
            for future in as_completed(futures):
                fetched, left_pending = future.result()
                report.pages[FetchStatus.PENDING] += left_pending
                for article in fetched:
                    self._store.upsert(article)
                    report.pages[article.fetch_status] += 1

    def _fetch_host(self, articles: list[Article]) -> tuple[list[Article], int]:
        """Fetch pages of one host in order. Returns (fetched articles, number left pending)."""
        budget = articles[: self._config.max_pages_per_host]
        fetched: list[Article] = []
        consecutive_failures = 0
        for article in budget:
            # Blocks, timeouts and empty extractions all suggest the host will not serve us
            # (paywall, bot protection, JS-only pages): stop early instead of burning time.
            if consecutive_failures >= self._config.max_consecutive_failures:
                break
            result = self._fetch_article(article)
            consecutive_failures = (
                0 if result.fetch_status is FetchStatus.OK else consecutive_failures + 1
            )
            fetched.append(result)
        return fetched, len(articles) - len(fetched)

    def _fetch_article(self, article: Article) -> Article:
        page = self._fetcher.fetch_page(article.url)
        if page.status is not FetchStatus.OK:
            logger.debug("page %s: %s (%s)", page.status, article.url, page.reason)
            return dataclasses.replace(article, fetch_status=page.status)
        try:
            body = self._extract(page.html, article.url)
        except Exception:  # extraction parses untrusted HTML; never let it kill a poll
            logger.exception("extraction crashed for %s", article.url)
            body = ""
        if len(body) < self._config.min_body_chars:
            return dataclasses.replace(article, fetch_status=FetchStatus.FAILED)
        return dataclasses.replace(article, body=body, fetch_status=FetchStatus.OK)


def run_periodically(
    task: Callable[[], object],
    interval_s: float,
    *,
    max_cycles: int | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    sleep: Callable[[float], object] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Run `task` every `interval_s` seconds (start to start). Returns the cycles run.

    A failing cycle is logged and the loop goes on. It stops after `max_cycles`, when
    `should_stop()` is true (checked before each cycle), or on Ctrl-C (KeyboardInterrupt).
    For a loop another thread can wake and stop, pass `sleep=event.wait` and
    `should_stop=event.is_set`.
    """
    cycles = 0
    while (max_cycles is None or cycles < max_cycles) and not should_stop():
        started = monotonic()
        try:
            task()
        except Exception:
            logger.exception("cycle %d failed", cycles + 1)
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        sleep(max(0.0, interval_s - (monotonic() - started)))
    return cycles
