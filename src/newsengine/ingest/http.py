"""Polite HTTP fetching: robots.txt, a per-host delay, and conditional GET for feeds."""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from newsengine.models import FetchStatus

logger = logging.getLogger(__name__)

# Status codes that mean "you may not read this" rather than "something broke".
BLOCKED_HTTP_STATUSES = frozenset({401, 402, 403, 451})


class FetchError(Exception):
    """A feed could not be downloaded (network error or HTTP error status)."""


@dataclass(frozen=True, slots=True)
class FeedResponse:
    not_modified: bool
    content: bytes = b""
    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True, slots=True)
class PageResponse:
    status: FetchStatus  # OK, BLOCKED or FAILED
    html: str = ""
    http_status: int | None = None
    reason: str = ""


class Fetcher(Protocol):
    """Network access used by the collector. Swap in a fake for tests."""

    def fetch_feed(
        self, url: str, etag: str | None = None, last_modified: str | None = None
    ) -> FeedResponse: ...

    def fetch_page(self, url: str) -> PageResponse: ...


class HttpFetcher:
    """`Fetcher` over httpx. Thread-safe: the collector calls it from worker threads.

    - Waits at least `per_host_delay_s` between two requests to the same host.
    - Reads robots.txt once per host and refuses disallowed pages (RFC 9309 rules:
      4xx means no restrictions, 5xx or unreachable means "do not crawl").
    """

    def __init__(
        self,
        client: httpx.Client,
        robots_agent: str,
        per_host_delay_s: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._robots_agent = robots_agent
        self._delay = per_host_delay_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._next_allowed: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    # ---------- public API ----------

    def fetch_feed(
        self, url: str, etag: str | None = None, last_modified: str | None = None
    ) -> FeedResponse:
        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        try:
            response = self._get(url, headers)
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc!r}") from exc
        if response.status_code == 304:
            return FeedResponse(not_modified=True, etag=etag, last_modified=last_modified)
        if response.status_code >= 400:
            raise FetchError(f"{url}: HTTP {response.status_code}")
        return FeedResponse(
            not_modified=False,
            content=response.content,
            etag=response.headers.get("ETag"),
            last_modified=response.headers.get("Last-Modified"),
        )

    def fetch_page(self, url: str) -> PageResponse:
        if not self._robots_for(url).can_fetch(self._robots_agent, url):
            return PageResponse(FetchStatus.BLOCKED, reason="robots.txt")
        try:
            response = self._get(url)
        except httpx.HTTPError as exc:
            return PageResponse(FetchStatus.FAILED, reason=repr(exc))

        code = response.status_code
        if code in BLOCKED_HTTP_STATUSES:
            return PageResponse(FetchStatus.BLOCKED, http_status=code, reason=f"HTTP {code}")
        if code >= 400:
            return PageResponse(FetchStatus.FAILED, http_status=code, reason=f"HTTP {code}")
        content_type = response.headers.get("Content-Type", "")
        if "html" not in content_type:
            return PageResponse(
                FetchStatus.FAILED, http_status=code, reason=f"not HTML: {content_type}"
            )
        return PageResponse(FetchStatus.OK, html=response.text, http_status=code)

    # ---------- internals ----------

    def _lock_for(self, key: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(key, threading.Lock())

    def _throttle(self, host: str) -> None:
        """Block until this host may be contacted again."""
        with self._lock_for(f"throttle:{host}"):
            now = self._monotonic()
            wait = self._next_allowed.get(host, 0.0) - now
            if wait > 0:
                self._sleep(wait)
                now += wait
            self._next_allowed[host] = now + self._delay

    def _get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
        self._throttle(urlsplit(url).netloc.lower())
        return self._client.get(url, headers=headers)

    def _robots_for(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc.lower()}"
        with self._lock_for(f"robots:{origin}"):
            if origin not in self._robots:
                self._robots[origin] = self._load_robots(origin)
            return self._robots[origin]

    def _load_robots(self, origin: str) -> RobotFileParser:
        parser = RobotFileParser()
        try:
            response = self._get(f"{origin}/robots.txt")
        except httpx.HTTPError as exc:
            logger.info("robots.txt unreachable for %s (%r): not crawling it", origin, exc)
            parser.parse(["User-agent: *", "Disallow: /"])
            return parser
        if response.status_code >= 500:
            parser.parse(["User-agent: *", "Disallow: /"])
        elif response.status_code >= 400:
            parser.parse([])  # no robots.txt: everything allowed
        else:
            parser.parse(response.text.splitlines())
        return parser
