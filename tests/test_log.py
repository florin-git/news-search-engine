import logging
from collections.abc import Iterator

import pytest

from newsengine.log import HANDLER_NAME, configure_logging


@pytest.fixture
def root_logger() -> Iterator[logging.Logger]:
    """Yield the root logger and remove our handler afterwards, restoring the level."""
    root = logging.getLogger()
    saved_level = root.level
    yield root
    root.handlers[:] = [h for h in root.handlers if h.get_name() != HANDLER_NAME]
    root.setLevel(saved_level)


def own_handlers(logger: logging.Logger) -> list[logging.Handler]:
    return [h for h in logger.handlers if h.get_name() == HANDLER_NAME]


def test_configure_logging_sets_level_and_adds_our_handler(root_logger: logging.Logger) -> None:
    configure_logging("DEBUG")
    assert root_logger.level == logging.DEBUG
    assert len(own_handlers(root_logger)) == 1


def test_configure_logging_twice_does_not_duplicate_handler(root_logger: logging.Logger) -> None:
    configure_logging("INFO")
    configure_logging("WARNING")
    assert len(own_handlers(root_logger)) == 1
    assert root_logger.level == logging.WARNING


def test_foreign_handlers_do_not_prevent_setup(root_logger: logging.Logger) -> None:
    foreign = logging.NullHandler()
    root_logger.addHandler(foreign)
    try:
        configure_logging("INFO")
        assert len(own_handlers(root_logger)) == 1
        assert foreign in root_logger.handlers
    finally:
        root_logger.removeHandler(foreign)
