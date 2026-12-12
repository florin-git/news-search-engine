"""Typed application settings.

Values come from defaults, then a `.env` file, then environment variables
prefixed with `NEWSENGINE_` (e.g. `NEWSENGINE_DATA_DIR=/tmp/news`).
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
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

    # Collector
    feeds_file: Path = Path("configs/feeds.toml")
    user_agent: str = "newsengine/0.1 (news search crawler; respects robots.txt)"
    robots_agent: str = "newsengine"
    http_timeout_s: float = Field(default=15.0, gt=0)
    per_host_delay_s: float = Field(default=1.0, ge=0)
    poll_interval_min: float = Field(default=15.0, gt=0)
    collector_workers: int = Field(default=8, ge=1, le=64)
    max_pages_per_host: int = Field(default=50, ge=0)
    min_body_chars: int = Field(default=200, ge=0)

    # Search
    title_weight: float = Field(default=3.0, gt=0)  # BM25 weight of title vs body (1.0)
    candidate_limit: int = Field(default=100, ge=1)  # retrieved before ranking stages
    snippet_chars: int = Field(default=400, ge=50)
    # ranking stages of the default system; "[]" = plain BM25 (env: JSON list)
    search_stages: list[str] = Field(default_factory=lambda: ["min_match", "freshness", "dedupe"])
    story_threshold: float = Field(default=0.5, gt=0, le=1)  # min cosine to join a story
    story_window_h: float = Field(default=72.0, gt=0)  # max hours between two articles
    system_file: Path | None = None  # a configs/systems/*.toml; None = the settings above

    # API
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    query_log: bool = True  # record searches served by the API (no user data) in query_log_path

    @property
    def db_path(self) -> Path:
        """Location of the SQLite database."""
        return self.data_dir / self.db_filename

    @property
    def query_log_path(self) -> Path:
        """JSON Lines file of searches served by the API."""
        return self.data_dir / "logs" / "queries.jsonl"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (read once, then cached)."""
    return Settings()
