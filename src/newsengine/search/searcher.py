"""The search pipeline: retrieve -> ranking stages -> hydrate -> snippets.

The CLI, the API and the evaluation harness all call `Searcher.search`, so what we
measure is exactly what users get.
"""

import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from newsengine.models import Article
from newsengine.search.base import Candidate, Query, RankingStage, Retriever
from newsengine.search.snippets import best_snippet
from newsengine.storage import ArticleRepository


@dataclass(frozen=True, slots=True)
class SearchResult:
    article_id: int
    title: str
    url: str
    source: str
    published_at: datetime
    snippet: str
    score: float
    features: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SearchResponse:
    query: Query
    results: list[SearchResult]
    candidates: int  # how many the retriever returned
    timings_ms: dict[str, float]  # per stage, in pipeline order
    # candidates left after each ranking stage, e.g. {"min_match": 4, "dedupe": 3}
    stage_counts: dict[str, int] = field(default_factory=dict)

    @property
    def total_ms(self) -> float:
        return sum(self.timings_ms.values())

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly form (used by `--json` and the API)."""
        return {
            "query": self.query.text,
            "k": self.query.k,
            "as_of": self.query.as_of.isoformat() if self.query.as_of else None,
            "candidates": self.candidates,
            "timings_ms": {k: round(v, 2) for k, v in self.timings_ms.items()},
            "total_ms": round(self.total_ms, 2),
            "results": [
                {
                    "rank": rank,
                    "title": r.title,
                    "url": r.url,
                    "source": r.source,
                    "published_at": r.published_at.isoformat(),
                    "snippet": r.snippet,
                    "score": round(r.score, 4),
                    "features": {k: round(v, 4) for k, v in r.features.items()},
                }
                for rank, r in enumerate(self.results, start=1)
            ],
        }


class Searcher:
    """Runs a query through the pipeline and times every stage."""

    def __init__(
        self,
        retriever: Retriever,
        repository: ArticleRepository,
        stages: Sequence[RankingStage] = (),
        *,
        candidate_limit: int = 100,
        snippet_chars: int = 400,
        timer: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._retriever = retriever
        self._repository = repository
        self._stages = list(stages)
        self._candidate_limit = candidate_limit
        self._snippet_chars = snippet_chars
        self._timer = timer

    def search(self, query: Query, *, snippets: bool = True) -> SearchResponse:
        """Run the pipeline. `snippets=False` skips snippet building (evaluation at depth 100)."""
        timings: dict[str, float] = {}

        with self._timed(timings, f"retrieve:{self._retriever.name}"):
            candidates = self._retriever.retrieve(query, max(self._candidate_limit, query.k))
        retrieved = len(candidates)

        counts: dict[str, int] = {}
        for stage in self._stages:
            with self._timed(timings, stage.name):
                candidates = stage.apply(query, candidates)
            counts[stage.name] = len(candidates)

        top = candidates[: query.k]
        with self._timed(timings, "hydrate"):
            articles = self._repository.get_many([c.article_id for c in top])

        with self._timed(timings, "snippets" if snippets else "results"):
            results = [
                self._to_result(candidate, articles[candidate.article_id], query, snippets)
                for candidate in top
                if candidate.article_id in articles  # deleted since indexing: skip
            ]

        return SearchResponse(query, results, retrieved, timings, counts)

    def _to_result(
        self, candidate: Candidate, article: Article, query: Query, with_snippet: bool
    ) -> SearchResult:
        return SearchResult(
            article_id=candidate.article_id,
            title=article.title,
            url=article.url,
            source=article.source,
            published_at=article.published_at,
            snippet=(
                best_snippet(article.text, query.text, self._snippet_chars) if with_snippet else ""
            ),
            score=candidate.score,
            features=candidate.features,
        )

    @contextmanager
    def _timed(self, timings: dict[str, float], name: str) -> Iterator[None]:
        started = self._timer()
        try:
            yield
        finally:
            timings[name] = (self._timer() - started) * 1000
