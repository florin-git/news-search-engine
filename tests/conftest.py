"""Shared test fixtures."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from newsengine.config import get_settings


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run every test in an empty temp dir with no NEWSENGINE_* env vars and fresh settings.

    This keeps a developer's local `.env` or shell variables from leaking into tests.
    """
    for key in list(os.environ):
        if key.startswith("NEWSENGINE_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
