"""Response models of the HTTP API. They define the JSON contract (and the OpenAPI docs)."""

from datetime import datetime

from pydantic import BaseModel, Field


class ResultOut(BaseModel):
    """One ranked article. Full text is never returned: snippet + link to the original."""

    rank: int
    title: str
    url: str
    source: str
    published_at: datetime
    snippet: str
    score: float
    features: dict[str, float] = Field(default_factory=dict)


class SearchOut(BaseModel):
    """Search results with per-stage timings (milliseconds, in pipeline order)."""

    query: str
    k: int
    as_of: datetime | None
    system: str
    candidates: int
    timings_ms: dict[str, float]
    total_ms: float
    results: list[ResultOut]


class HealthOut(BaseModel):
    """Service status and index freshness."""

    status: str
    system: str
    articles: int
    last_indexed_at: datetime | None
