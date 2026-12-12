"""Measure what a live RSS check would cost at query time (real network).

Polls every configured feed once, like a live check would: in parallel, polite (at
least 1 s between requests to one host), with or without conditional GET. Records per
feed: latency, outcome, number of items and how far back its items go (the "window":
a live check can only find articles that are still in the feeds).

Usage (from the repo root):
    uv run python experiments/live_rss/measure_poll.py --workers 16
    uv run python experiments/live_rss/measure_poll.py --workers 16 --conditional

Writes data/experiments/live_poll-<time>[-conditional].json (not committed).
"""

import argparse
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from newsengine.config import get_settings
from newsengine.ingest.factory import build_http_client
from newsengine.ingest.feeds import FeedSource, load_feed_sources, parse_feed
from newsengine.ingest.http import FetchError, HttpFetcher
from newsengine.storage import SQLiteArticleStore

logger = logging.getLogger(__name__)


def poll_one(
    fetcher: HttpFetcher, source: FeedSource, etag: str | None, modified: str | None, t0: float
) -> dict[str, Any]:
    """Fetch and parse one feed; times are seconds since the start of the whole poll."""
    started = time.perf_counter()
    record: dict[str, Any] = {"url": source.url, "host": urlsplit(source.url).netloc}
    try:
        response = fetcher.fetch_feed(source.url, etag, modified)
        if response.not_modified:
            record["outcome"] = "not_modified"
        else:
            items = parse_feed(response.content)
            dates = [i.published_at for i in items if i.published_at is not None]
            now = datetime.now(UTC)
            record.update(
                outcome="ok",
                items=len(items),
                window_h=max(((now - d).total_seconds() / 3600 for d in dates), default=None),
                newest_age_h=min(((now - d).total_seconds() / 3600 for d in dates), default=None),
            )
    except (FetchError, ValueError) as exc:
        record.update(outcome="failed", error=str(exc)[:200])
    ended = time.perf_counter()
    record.update(latency_s=ended - started, done_at_s=ended - t0)
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--conditional", action="store_true", help="send stored ETags")
    args = parser.parse_args()

    settings = get_settings()
    sources = load_feed_sources(settings.feeds_file)
    states = {}
    if args.conditional:
        with SQLiteArticleStore(settings.db_path, read_only=True) as store:
            states = {s.url: store.get_feed_state(s.url) for s in sources}

    with build_http_client(settings) as client:
        fetcher = HttpFetcher(client, settings.robots_agent, settings.per_host_delay_s)
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            records = list(
                pool.map(
                    lambda s: poll_one(
                        fetcher,
                        s,
                        getattr(states.get(s.url), "etag", None),
                        getattr(states.get(s.url), "last_modified", None),
                        t0,
                    ),
                    sources,
                )
            )
        wall_s = time.perf_counter() - t0

    result = {
        "measured_at": datetime.now(UTC).isoformat(),
        "workers": args.workers,
        "conditional": args.conditional,
        "per_host_delay_s": settings.per_host_delay_s,
        "timeout_s": settings.http_timeout_s,
        "wall_s": wall_s,
        "feeds": records,
    }
    out = Path("data/experiments")
    out.mkdir(parents=True, exist_ok=True)
    suffix = "-conditional" if args.conditional else ""
    path = out / f"live_poll-{datetime.now(UTC):%Y%m%d-%H%M%S}{suffix}.json"
    path.write_text(json.dumps(result, indent=2))
    outcomes = [r["outcome"] for r in records]
    print(
        f"{len(records)} feeds in {wall_s:.1f}s "
        f"({outcomes.count('ok')} ok, {outcomes.count('not_modified')} not modified, "
        f"{outcomes.count('failed')} failed) -> {path}"
    )


if __name__ == "__main__":
    main()
