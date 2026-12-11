"""Typed application settings.

Values come from defaults, then a `.env` file, then environment variables
prefixed with `NEWSENGINE_` (e.g. `NEWSENGINE_DATA_DIR=/tmp/news`).
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class Settings(BaseSettings):
    """All runtime settings in one place. Paths are relative to the working directory."""

    model_config = SettingsConfigDict(
        env_prefix="NEWSENGINE_",
        env_file=".env",
        extra="ignore",
    )

    data_dir: Path = Path("data")
    db_filename: str = "news.db"
    log_level: LogLevel = "INFO"

    @property
    def db_path(self) -> Path:
        """Location of the SQLite database."""
        return self.data_dir / self.db_filename


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (read once, then cached)."""
    return Settings()
