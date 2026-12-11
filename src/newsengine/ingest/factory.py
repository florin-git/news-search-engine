"""Wire the collector from settings. The only place that builds real network clients."""

import httpx

from newsengine.config import Settings
from newsengine.ingest.collector import Collector, CollectorConfig
from newsengine.ingest.http import HttpFetcher
from newsengine.storage import CollectorStore


def build_http_client(settings: Settings) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": settings.user_agent},
        timeout=settings.http_timeout_s,
        follow_redirects=True,
        limits=httpx.Limits(max_connections=settings.collector_workers * 2),
    )


def build_collector(settings: Settings, store: CollectorStore, client: httpx.Client) -> Collector:
    fetcher = HttpFetcher(
        client,
        robots_agent=settings.robots_agent,
        per_host_delay_s=settings.per_host_delay_s,
    )
    config = CollectorConfig(
        max_workers=settings.collector_workers,
        max_pages_per_host=settings.max_pages_per_host,
        min_body_chars=settings.min_body_chars,
    )
    return Collector(store, fetcher, config=config)
