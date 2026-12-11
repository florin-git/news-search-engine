"""Search building blocks. Every retriever and ranking stage speaks these types."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from newsengine.models import to_utc


@dataclass(frozen=True, slots=True)
class Query:
    """A search request.

    `as_of` hides articles published after that time. Evaluation uses it to replay
    queries against a frozen moment, so results are reproducible.
    """

    text: str
    k: int = 10
    as_of: datetime | None = None

    def __post_init__(self) -> None:
        if self.k < 1:
            raise ValueError(f"k must be >= 1, got {self.k}")
        if self.as_of is not None:
            object.__setattr__(self, "as_of", to_utc(self.as_of))


@dataclass(frozen=True, slots=True)
class Candidate:
    """An article id with a score. Higher score = more relevant.

    `features` keeps per-signal scores (e.g. {"bm25": 7.1}) so later stages and
    evaluation can see where a ranking came from.
    """

    article_id: int
    score: float
    features: dict[str, float] = field(default_factory=dict)


class Retriever(Protocol):
    """First stage: find candidate articles for a query."""

    name: str

    def retrieve(self, query: Query, limit: int) -> list[Candidate]:
        """Return up to `limit` candidates, best first."""
        ...


class RankingStage(Protocol):
    """A later stage: re-score or re-order candidates (fusion, freshness, reranker, ...)."""

    name: str

    def apply(self, query: Query, candidates: list[Candidate]) -> list[Candidate]:
        """Return candidates in their new order (may drop some, never invents ids)."""
        ...
