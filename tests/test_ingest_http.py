from collections.abc import Callable

import httpx
import pytest

from newsengine.ingest.http import FetchError, HttpFetcher
from newsengine.models import FetchStatus

Handler = Callable[[httpx.Request], httpx.Response]
HTML = {"Content-Type": "text/html; charset=utf-8"}


class Recorder:
    """Mock transport that records requests and answers with a routing function."""

    def __init__(self, route: Handler) -> None:
        self.requests: list[httpx.Request] = []
        self._route = route

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._route(request)

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


def make_fetcher(
    route: Handler, sleeps: list[float] | None = None, delay: float = 0.0
) -> tuple[HttpFetcher, Recorder]:
    recorder = Recorder(route)
    client = httpx.Client(transport=httpx.MockTransport(recorder))
    fetcher = HttpFetcher(
        client,
        robots_agent="newsengine",
        per_host_delay_s=delay,
        sleep=(sleeps.append if sleeps is not None else lambda _: None),
        monotonic=lambda: 100.0,  # frozen clock: every wait is exactly the delay
    )
    return fetcher, recorder


def robots_then(robots: httpx.Response, page: httpx.Response) -> Handler:
    def route(request: httpx.Request) -> httpx.Response:
        return robots if request.url.path == "/robots.txt" else page

    return route


# ---------- feeds ----------


def test_fetch_feed_returns_content_and_validators() -> None:
    fetcher, _ = make_fetcher(
        lambda r: httpx.Response(
            200,
            content=b"<rss/>",
            headers={"ETag": '"v1"', "Last-Modified": "Thu, 10 Dec 2026 10:00:00 GMT"},
        )
    )
    response = fetcher.fetch_feed("https://a.example.com/rss")
    assert not response.not_modified
    assert response.content == b"<rss/>"
    assert response.etag == '"v1"'
    assert response.last_modified == "Thu, 10 Dec 2026 10:00:00 GMT"


def test_fetch_feed_sends_conditional_headers_and_handles_304() -> None:
    fetcher, recorder = make_fetcher(lambda r: httpx.Response(304))
    response = fetcher.fetch_feed("https://a.example.com/rss", etag='"v1"', last_modified="LM")
    assert response.not_modified
    assert response.etag == '"v1"' and response.last_modified == "LM"
    sent = recorder.requests[0].headers
    assert sent["If-None-Match"] == '"v1"'
    assert sent["If-Modified-Since"] == "LM"


def test_fetch_feed_errors_raise_fetch_error() -> None:
    fetcher, _ = make_fetcher(lambda r: httpx.Response(500))
    with pytest.raises(FetchError, match="HTTP 500"):
        fetcher.fetch_feed("https://a.example.com/rss")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    fetcher, _ = make_fetcher(refuse)
    with pytest.raises(FetchError, match="ConnectError"):
        fetcher.fetch_feed("https://a.example.com/rss")


# ---------- pages and robots.txt ----------


def test_fetch_page_ok() -> None:
    fetcher, recorder = make_fetcher(
        robots_then(
            httpx.Response(200, text="User-agent: *\nAllow: /"),
            httpx.Response(200, text="<html>hi</html>", headers=HTML),
        )
    )
    page = fetcher.fetch_page("https://a.example.com/story")
    assert page.status is FetchStatus.OK
    assert page.html == "<html>hi</html>"
    assert recorder.paths() == ["/robots.txt", "/story"]


def test_robots_disallow_blocks_without_requesting_the_page() -> None:
    fetcher, recorder = make_fetcher(
        robots_then(
            httpx.Response(200, text="User-agent: *\nDisallow: /private/"),
            httpx.Response(200, text="<html/>", headers=HTML),
        )
    )
    page = fetcher.fetch_page("https://a.example.com/private/story")
    assert page.status is FetchStatus.BLOCKED
    assert page.reason == "robots.txt"
    assert recorder.paths() == ["/robots.txt"]


def test_robots_rules_for_our_agent_apply() -> None:
    robots = "User-agent: newsengine\nDisallow: /\n\nUser-agent: *\nAllow: /"
    fetcher, _ = make_fetcher(
        robots_then(httpx.Response(200, text=robots), httpx.Response(200, headers=HTML))
    )
    assert fetcher.fetch_page("https://a.example.com/story").status is FetchStatus.BLOCKED


@pytest.mark.parametrize(
    ("robots_status", "expected"),
    [(404, FetchStatus.OK), (503, FetchStatus.BLOCKED)],  # RFC 9309: 4xx allow, 5xx disallow
)
def test_robots_error_statuses(robots_status: int, expected: FetchStatus) -> None:
    fetcher, _ = make_fetcher(
        robots_then(httpx.Response(robots_status), httpx.Response(200, text="<p/>", headers=HTML))
    )
    assert fetcher.fetch_page("https://a.example.com/story").status is expected


def test_robots_unreachable_blocks() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            raise httpx.ConnectTimeout("timeout", request=request)
        return httpx.Response(200, headers=HTML)

    fetcher, _ = make_fetcher(route)
    assert fetcher.fetch_page("https://a.example.com/story").status is FetchStatus.BLOCKED


def test_robots_is_fetched_once_per_host() -> None:
    fetcher, recorder = make_fetcher(
        robots_then(httpx.Response(404), httpx.Response(200, text="<p/>", headers=HTML))
    )
    fetcher.fetch_page("https://a.example.com/1")
    fetcher.fetch_page("https://a.example.com/2")
    fetcher.fetch_page("https://b.example.com/3")
    assert recorder.paths().count("/robots.txt") == 2


@pytest.mark.parametrize(
    ("response", "status"),
    [
        (httpx.Response(403), FetchStatus.BLOCKED),
        (httpx.Response(401), FetchStatus.BLOCKED),
        (httpx.Response(404), FetchStatus.FAILED),
        (httpx.Response(500), FetchStatus.FAILED),
        (
            httpx.Response(200, content=b"%PDF", headers={"Content-Type": "application/pdf"}),
            FetchStatus.FAILED,
        ),
    ],
)
def test_page_status_mapping(response: httpx.Response, status: FetchStatus) -> None:
    fetcher, _ = make_fetcher(robots_then(httpx.Response(404), response))
    assert fetcher.fetch_page("https://a.example.com/story").status is status


def test_page_network_error_is_failed() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ReadTimeout("slow", request=request)

    fetcher, _ = make_fetcher(route)
    page = fetcher.fetch_page("https://a.example.com/story")
    assert page.status is FetchStatus.FAILED
    assert "ReadTimeout" in page.reason


# ---------- politeness ----------


def test_per_host_delay_between_requests_to_same_host_only() -> None:
    sleeps: list[float] = []
    fetcher, _ = make_fetcher(lambda r: httpx.Response(200, content=b"x"), sleeps, delay=1.5)
    fetcher.fetch_feed("https://a.example.com/rss")
    fetcher.fetch_feed("https://b.example.com/rss")  # other host: no wait
    assert sleeps == []
    fetcher.fetch_feed("https://a.example.com/other")  # same host: waits the full delay
    assert sleeps == [1.5]
