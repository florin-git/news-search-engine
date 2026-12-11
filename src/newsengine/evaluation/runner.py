"""Run a dataset through a system and record everything needed to trust the numbers.

A run file holds: the system config, the dataset name and fingerprint, the database
fingerprint, aggregate metrics (overall and per query kind), latency percentiles, and
every query's ranked results with grades and publication times.
"""

import json
import math
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from newsengine.evaluation import metrics as m
from newsengine.evaluation.datasets import Dataset, EvalQuery
from newsengine.search import Query, Searcher

DEPTH = 100  # results retrieved per query (enough for recall@50 and MRR)
WARMUP_QUERIES = 5  # run first, not timed (cold caches would inflate latency)
METRIC_NAMES = (
    "ndcg@10",
    "recall@10",
    "recall@50",
    "mrr",
    "mrr_story",
    "judged@10",
    "dup@10",
    "age_h@10",
)

# url -> story id, for the urls found in the database (see SQLiteArticleStore.stories_by_url)
StoryLookup = Callable[[Sequence[str]], dict[str, int]]


@dataclass(frozen=True, slots=True)
class RankedDoc:
    url: str
    title: str
    published_at: str
    score: float
    grade: int | None  # None = not judged
    story_id: int | None = None  # None = stories not available


@dataclass(frozen=True, slots=True)
class QueryRun:
    id: str
    text: str
    kind: str
    as_of: str | None
    n_relevant: int
    latency_ms: float
    metrics: dict[str, float]
    ranked: list[RankedDoc] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    created_at: str
    system: dict[str, Any]
    dataset: dict[str, Any]
    snapshot: dict[str, Any]
    metrics: dict[str, float]
    by_kind: dict[str, dict[str, float]]
    latency_ms: dict[str, float]
    evaluated: int  # queries with at least one relevant judgment
    skipped: int  # queries without any relevant judgment (not in the averages)
    queries: list[QueryRun]

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready dict. NaN (metric undefined) becomes null: standard JSON has no NaN."""
        cleaned: dict[str, Any] = _nan_to_none(asdict(self))
        return cleaned

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunResult":
        queries = [
            QueryRun(
                **{
                    **q,
                    "metrics": _none_to_nan(q["metrics"]),
                    "ranked": [RankedDoc(**d) for d in q["ranked"]],
                }
            )
            for q in data["queries"]
        ]
        return cls(
            **{
                **data,
                "metrics": _none_to_nan(data["metrics"]),
                "by_kind": {k: _none_to_nan(v) for k, v in data["by_kind"].items()},
                "latency_ms": _none_to_nan(data["latency_ms"]),
                "queries": queries,
            }
        )


def _nan_to_none(value: Any) -> Any:
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, dict):
        return {k: _nan_to_none(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_nan_to_none(v) for v in value]
    return value


def _none_to_nan(values: dict[str, float | None]) -> dict[str, float]:
    return {k: math.nan if v is None else v for k, v in values.items()}


def _age_hours(as_of: datetime | None, published: Sequence[datetime]) -> float:
    """Median age of the results at query time, in hours (nan without as_of or results)."""
    if as_of is None or not published:
        return math.nan
    return m.percentile([(as_of - p).total_seconds() / 3600 for p in published], 50)


def _query_metrics(
    query: EvalQuery,
    grades: list[int | None],
    ages: float,
    story_ids: list[int] | None,
    relevant_stories: set[int],
) -> dict[str, float]:
    ranked = [g or 0 for g in grades]
    judged = list(query.grades.values())
    story_metrics = {"mrr_story": math.nan, "dup@10": math.nan}
    if story_ids is not None:
        # Story level: a result counts if its story holds a relevant judged article.
        in_relevant = [int(s in relevant_stories) for s in story_ids]
        story_metrics = {
            "mrr_story": m.reciprocal_rank(in_relevant),
            "dup@10": m.duplicate_rate_at_k(story_ids, 10),
        }
    return {
        "ndcg@10": m.ndcg_at_k(ranked, judged, 10),
        "recall@10": m.recall_at_k(ranked, query.n_relevant, 10),
        "recall@50": m.recall_at_k(ranked, query.n_relevant, 50),
        "mrr": m.reciprocal_rank(ranked),
        "judged@10": m.judged_at_k([g is not None for g in grades], 10),
        "age_h@10": ages,
        **story_metrics,
    }


def _story_ids(
    stories: StoryLookup | None, query: EvalQuery, urls: list[str]
) -> tuple[list[int] | None, set[int]]:
    """Story id of each result, and the stories of the relevant judged articles."""
    if stories is None:
        return None, set()
    relevant = [url for url, grade in query.grades.items() if grade > 0]
    found = stories([*urls, *relevant])
    # A result missing from the lookup cannot share a story: give it a unique negative id.
    ids = [found.get(url, -rank) for rank, url in enumerate(urls, start=1)]
    return ids, {found[url] for url in relevant if url in found}


def _average(runs: list[QueryRun]) -> dict[str, float]:
    result = {}
    for name in METRIC_NAMES:
        values = [q.metrics[name] for q in runs if not math.isnan(q.metrics[name])]
        result[name] = m.mean(values)
    return result


def evaluate(
    searcher: Searcher,
    dataset: Dataset,
    *,
    system: dict[str, Any],
    snapshot: dict[str, Any],
    depth: int = DEPTH,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    stories: StoryLookup | None = None,
) -> RunResult:
    """Run every query of `dataset` and compute per-query and aggregate metrics.

    With `stories`, also story-level metrics (`mrr_story`, `dup@10`); else they are NaN.
    """
    for query in dataset.queries[:WARMUP_QUERIES]:
        searcher.search(Query(query.text, k=depth, as_of=query.as_of), snippets=False)

    runs: list[QueryRun] = []
    skipped = 0
    for query in dataset.queries:
        if query.n_relevant == 0:
            skipped += 1
            continue
        response = searcher.search(Query(query.text, k=depth, as_of=query.as_of), snippets=False)
        grades_by_url = query.grades
        grades = [grades_by_url.get(r.url) for r in response.results]
        ages = _age_hours(query.as_of, [r.published_at for r in response.results[:10]])
        story_ids, relevant_stories = _story_ids(stories, query, [r.url for r in response.results])
        runs.append(
            QueryRun(
                id=query.id,
                text=query.text,
                kind=query.kind,
                as_of=query.as_of.isoformat() if query.as_of else None,
                n_relevant=query.n_relevant,
                latency_ms=response.total_ms,
                metrics=_query_metrics(query, grades, ages, story_ids, relevant_stories),
                ranked=[
                    RankedDoc(
                        r.url,
                        r.title,
                        r.published_at.isoformat(),
                        r.score,
                        g,
                        story_ids[i] if story_ids else None,
                    )
                    for i, (r, g) in enumerate(zip(response.results, grades, strict=True))
                ],
            )
        )

    by_kind_runs: dict[str, list[QueryRun]] = defaultdict(list)
    for run in runs:
        by_kind_runs[run.kind].append(run)
    latencies = [r.latency_ms for r in runs]
    created = clock()

    return RunResult(
        run_id=f"{created:%Y%m%d-%H%M%S}-{system['name']}-{dataset.name}",
        created_at=created.isoformat(),
        system=system,
        dataset={
            "name": dataset.name,
            "fingerprint": dataset.fingerprint(),
            "queries": len(dataset.queries),
        },
        snapshot=snapshot,
        metrics=_average(runs),
        by_kind={kind: _average(kind_runs) for kind, kind_runs in sorted(by_kind_runs.items())},
        latency_ms={
            "p50": m.percentile(latencies, 50),
            "p95": m.percentile(latencies, 95),
            "mean": m.mean(latencies),
            "max": max(latencies, default=math.nan),
        },
        evaluated=len(runs),
        skipped=skipped,
        queries=runs,
    )


def save_run(run: RunResult, runs_dir: Path) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"{run.run_id}.json"
    text = json.dumps(run.to_dict(), indent=1, ensure_ascii=False, allow_nan=False)
    path.write_text(text + "\n")
    return path


def load_run(path: Path) -> RunResult:
    return RunResult.from_dict(json.loads(path.read_text()))
