"""Keep the index fresh while it is being searched.

`poll_session` wires one collector (store, HTTP client, feed list) and gives a function
that runs a poll and then regroups stories. `BackgroundCollection` runs that function
periodically on a thread, so the API can serve searches while new articles arrive.
"""

import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager

from newsengine.config import Settings
from newsengine.indexing.stories import StoryConfig, rebuild_stories
from newsengine.ingest.collector import run_periodically
from newsengine.ingest.factory import build_collector, build_http_client
from newsengine.ingest.feeds import FeedSource
from newsengine.storage import SQLiteArticleStore

logger = logging.getLogger(__name__)

Poll = Callable[[], str]  # runs one poll, returns its summary


@contextmanager
def poll_session(
    settings: Settings,
    sources: Sequence[FeedSource],
    story_config: StoryConfig,
    *,
    fetch_pages: bool = True,
) -> Iterator[Poll]:
    """Open the store and HTTP client, and yield a function that polls then regroups.

    Use the poll function on the thread that opened the session: SQLite connections
    must stay on their thread.
    """
    with SQLiteArticleStore(settings.db_path) as store, build_http_client(settings) as client:
        collector = build_collector(settings, store, client)

        def poll() -> str:
            report = collector.poll_once(sources, fetch_pages=fetch_pages)
            logger.info("stories: %s", rebuild_stories(store, story_config))
            return report.summary()

        yield poll


class BackgroundCollection:
    """Polls every `interval_s` seconds on a daemon thread until `stop()`.

    `open_session` is entered on that thread, so the store it opens belongs to it.
    The first poll starts right away. A daemon thread does not keep the process alive:
    on exit, a poll in progress is cut short, which is safe because every article is
    committed on its own.
    """

    def __init__(
        self, open_session: Callable[[], AbstractContextManager[Poll]], interval_s: float
    ) -> None:
        self._open_session = open_session
        self._interval_s = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="collector", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout_s: float = 2.0) -> None:
        """Ask the loop to stop and wait up to `timeout_s` for the current poll to end."""
        self._stop.set()
        self._thread.join(timeout_s)

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def _run(self) -> None:
        try:
            with self._open_session() as poll:
                run_periodically(
                    poll, self._interval_s, should_stop=self._stop.is_set, sleep=self._stop.wait
                )
        except Exception:  # keep serving searches even if collection cannot start
            logger.exception("background collection stopped")
