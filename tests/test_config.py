from pathlib import Path

import pytest
from pydantic import ValidationError

from newsengine.config import Settings, get_settings


def test_defaults() -> None:
    settings = Settings()
    assert settings.data_dir == Path("data")
    assert settings.db_path == Path("data") / "news.db"
    assert settings.log_level == "INFO"


def test_env_vars_override_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEWSENGINE_DATA_DIR", "other")
    monkeypatch.setenv("NEWSENGINE_DB_FILENAME", "test.db")
    assert Settings().db_path == Path("other") / "test.db"


def test_dotenv_file_is_read(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("NEWSENGINE_LOG_LEVEL=DEBUG\n")
    assert Settings().log_level == "DEBUG"


def test_invalid_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEWSENGINE_LOG_LEVEL", "LOUD")
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [("NEWSENGINE_COLLECTOR_WORKERS", "0"), ("NEWSENGINE_HTTP_TIMEOUT_S", "-1")],
)
def test_out_of_range_numbers_are_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_get_settings_is_cached() -> None:
    assert get_settings() is get_settings()
