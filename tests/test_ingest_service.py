import threading
from collections.abc import Iterator
from contextlib import contextmanager

from newsengine.ingest.service import BackgroundCollection, Poll


def test_background_collection_polls_until_stopped() -> None:
    polled = threading.Event()
    threads: list[str] = []

    @contextmanager
    def session() -> Iterator[Poll]:
        threads.append(threading.current_thread().name)  # opened on the collector thread

        def poll() -> str:
            polled.set()
            return "ok"

        yield poll

    background = BackgroundCollection(session, interval_s=3600)
    background.start()
    assert polled.wait(5)  # first poll starts right away
    background.stop()
    assert not background.running  # woken from its wait, not after an hour
    assert threads == ["collector"]


def test_a_failing_session_does_not_raise() -> None:
    @contextmanager
    def broken() -> Iterator[Poll]:
        raise OSError("disk full")
        yield lambda: "never"

    background = BackgroundCollection(broken, interval_s=1)
    background.start()
    background.stop()
    assert not background.running
