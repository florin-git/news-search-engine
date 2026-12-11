"""Build a `Searcher` from a system config.

A "system" is one complete search configuration (retriever, its parameters, ranking
stages). Each lives in a small TOML file under `configs/systems/`, so comparing two
systems in evaluation means comparing two files.
"""

import tomllib
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

from newsengine.config import Settings
from newsengine.search.base import RankingStage
from newsengine.search.lexical import FTS5Retriever
from newsengine.search.searcher import Searcher
from newsengine.search.stages import StoryDedupe
from newsengine.storage import SQLiteArticleStore

RETRIEVERS = ("bm25",)
STAGES = ("dedupe",)  # ranking stages, applied in the order a system lists them


@dataclass(frozen=True, slots=True)
class SystemConfig:
    name: str
    retriever: str = "bm25"
    title_weight: float = 3.0
    candidate_limit: int = 100
    snippet_chars: int = 400
    stages: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.retriever not in RETRIEVERS:
            raise ValueError(f"unknown retriever {self.retriever!r}, expected one of {RETRIEVERS}")
        unknown = [s for s in self.stages if s not in STAGES]
        if unknown:
            raise ValueError(f"unknown stages {unknown}, expected some of {STAGES}")
        if self.title_weight <= 0 or self.candidate_limit < 1:
            raise ValueError("title_weight must be > 0 and candidate_limit >= 1")

    @classmethod
    def from_settings(cls, settings: Settings) -> "SystemConfig":
        """The default system, tuned through NEWSENGINE_* settings."""
        return cls(
            name="default",
            title_weight=settings.title_weight,
            candidate_limit=settings.candidate_limit,
            snippet_chars=settings.snippet_chars,
        )

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly form (stages as a list), stored in run files."""
        return {**asdict(self), "stages": list(self.stages)}


def load_system(path: Path) -> SystemConfig:
    """Read a system TOML file. Unknown keys are an error (catches typos)."""
    data = tomllib.loads(path.read_text())
    allowed = {f.name for f in fields(SystemConfig)}
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
    if "stages" in data:
        data["stages"] = tuple(data["stages"])
    return SystemConfig(**data)


def active_system(settings: Settings) -> SystemConfig:
    """The system the CLI and API use: `system_file` if set, else the search settings."""
    if settings.system_file is not None:
        return load_system(settings.system_file)
    return SystemConfig.from_settings(settings)


def build_searcher(system: SystemConfig, store: SQLiteArticleStore) -> Searcher:
    retriever = FTS5Retriever(store.connection, title_weight=system.title_weight)
    return Searcher(
        retriever,
        store,
        [_build_stage(name, store) for name in system.stages],
        candidate_limit=system.candidate_limit,
        snippet_chars=system.snippet_chars,
    )


def _build_stage(name: str, store: SQLiteArticleStore) -> RankingStage:
    if name == "dedupe":
        if not store.has_stories():
            raise ValueError("system uses 'dedupe' but this database has no stories table")
        return StoryDedupe(store)
    raise ValueError(f"unknown stage {name!r}")  # SystemConfig validates names first
