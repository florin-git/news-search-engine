"""Evaluation datasets: queries with judgments, stored as JSON files.

Every query carries the time it is asked (`as_of`) and every judgment the document's
publication time, so time-aware metrics (result age, freshness) can be computed later.
Documents are identified by canonical URL, which is stable across database rebuilds.
"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from newsengine.models import to_utc

MAX_GRADE = 3


def _time(value: str | None) -> datetime | None:
    return to_utc(datetime.fromisoformat(value)) if value else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@dataclass(frozen=True, slots=True)
class Judgment:
    """How relevant one document is for a query. `grade=None` means not graded yet."""

    url: str
    grade: int | None
    published_at: datetime | None = None
    title: str | None = None
    snippet: str | None = None  # shown to the grader, not used by metrics

    def __post_init__(self) -> None:
        if self.grade is not None and not 0 <= self.grade <= MAX_GRADE:
            raise ValueError(f"grade must be 0..{MAX_GRADE} or null, got {self.grade}")


@dataclass(frozen=True, slots=True)
class EvalQuery:
    id: str
    text: str
    kind: str  # e.g. known_item_title, known_item_body, hand
    as_of: datetime | None = None  # when the query is asked; results after it are hidden
    judgments: tuple[Judgment, ...] = ()

    @property
    def grades(self) -> dict[str, int]:
        """Graded judgments only: url -> grade."""
        return {j.url: j.grade for j in self.judgments if j.grade is not None}

    @property
    def n_relevant(self) -> int:
        return sum(1 for g in self.grades.values() if g > 0)


@dataclass(frozen=True, slots=True)
class Dataset:
    name: str
    queries: tuple[EvalQuery, ...]
    created_at: datetime | None = None
    description: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        ids = [q.id for q in self.queries]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"duplicate query ids: {sorted(duplicates)}")

    def fingerprint(self) -> str:
        """Short hash of queries and grades: two runs on the same fingerprint are comparable."""
        payload = json.dumps(
            [[q.id, q.text, _iso(q.as_of), sorted(q.grades.items())] for q in self.queries]
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:12]


def dataset_to_dict(dataset: Dataset) -> dict[str, Any]:
    return {
        "name": dataset.name,
        "description": dataset.description,
        "created_at": _iso(dataset.created_at),
        "metadata": dataset.metadata,
        "queries": [
            {
                "id": q.id,
                "text": q.text,
                "kind": q.kind,
                "as_of": _iso(q.as_of),
                "judgments": [
                    {
                        "url": j.url,
                        "grade": j.grade,
                        "published_at": _iso(j.published_at),
                        "title": j.title,
                        "snippet": j.snippet,
                    }
                    for j in q.judgments
                ],
            }
            for q in dataset.queries
        ],
    }


def dataset_from_dict(data: dict[str, Any]) -> Dataset:
    return Dataset(
        name=data["name"],
        description=data.get("description", ""),
        created_at=_time(data.get("created_at")),
        metadata=data.get("metadata", {}),
        queries=tuple(
            EvalQuery(
                id=q["id"],
                text=q["text"],
                kind=q.get("kind", "hand"),
                as_of=_time(q.get("as_of")),
                judgments=tuple(
                    Judgment(
                        url=j["url"],
                        grade=j.get("grade"),
                        published_at=_time(j.get("published_at")),
                        title=j.get("title"),
                        snippet=j.get("snippet"),
                    )
                    for j in q.get("judgments", [])
                ),
            )
            for q in data["queries"]
        ),
    )


def save_dataset(dataset: Dataset, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dataset_to_dict(dataset), indent=2, ensure_ascii=False) + "\n")


def load_dataset(path: Path) -> Dataset:
    return dataset_from_dict(json.loads(path.read_text()))
