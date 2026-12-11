"""Real-network checks. Deselected by default; run with `uv run pytest -m integration`."""

import pytest

from newsengine.config import Settings
from newsengine.ingest.extract import extract_main_text
from newsengine.ingest.factory import build_http_client
from newsengine.ingest.feeds import parse_feed
from newsengine.ingest.http import HttpFetcher
from newsengine.models import FetchStatus

pytestmark = pytest.mark.integration

FEED_URL = "https://feeds.bbci.co.uk/news/world/rss.xml"


def test_real_feed_and_first_article() -> None:
    settings = Settings()
    with build_http_client(settings) as client:
        fetcher = HttpFetcher(client, robots_agent=settings.robots_agent)
        items = parse_feed(fetcher.fetch_feed(FEED_URL).content)
        assert len(items) > 5

        page = fetcher.fetch_page(items[0].url)
        assert page.status in set(FetchStatus) - {FetchStatus.PENDING}
        if page.status is FetchStatus.OK:
            assert len(extract_main_text(page.html, items[0].url)) > settings.min_body_chars
