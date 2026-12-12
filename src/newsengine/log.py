"""Logging setup shared by the CLI, the API and scripts."""

import logging

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
HANDLER_NAME = "newsengine"


def configure_logging(level: str = "INFO") -> None:
    """Attach our stderr handler to the root logger once, and set the level.

    Handlers added by others (pytest, uvicorn, ...) are left alone; we only check for our own,
    so calling this again never duplicates output.
    """
    root = logging.getLogger()
    if not any(h.get_name() == HANDLER_NAME for h in root.handlers):
        handler = logging.StreamHandler()
        handler.set_name(HANDLER_NAME)
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(handler)
    root.setLevel(level)
    # httpx logs every request at INFO: too noisy for a collector polling hundreds of URLs.
    logging.getLogger("httpx").setLevel(max(logging.WARNING, root.level))
