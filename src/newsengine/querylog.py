"""Query log: one record per search served to users, and a report of what found nothing.

Queries with no results show where the index lacks coverage (topics, sources, dates).
Reading the report, a person can add feeds for topics that keep coming up empty.

Only the search itself is stored: no IP address or anything else about the user.
The API writes records; the CLI reads them (`newsengine queries`). `QueryLog` is the
interface, so the JSON Lines file can become a database table or a log pipeline later.
"""

import json
import logging
import threading
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from newsengine.search.terms import search_terms
from newsengine.search.text import light_stem
from newsengine.search.time_intent import detect_time_intent

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class QueryRecord:
    """One served search."""

    at: datetime
    query: str
    intent: str  # recent / neutral / evergreen
    k: int
    results: int
    candidates: int  # retrieved before ranking stages
    matched: int | None  # left after min_match (None if the system has no such stage)
    total_ms: float
    last_indexed_at: datetime | None  # tells "not covered" from "index was behind"

    def to_json(self) -> str:
        data = asdict(self)
        data["at"] = self.at.isoformat()
        data["last_indexed_at"] = self.last_indexed_at.isoformat() if self.last_indexed_at else None
        return json.dumps(data, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "QueryRecord":
        last = data.get("last_indexed_at")
        return cls(
            at=datetime.fromisoformat(data["at"]),
            query=data["query"],
            intent=data["intent"],
            k=data["k"],
            results=data["results"],
            candidates=data["candidates"],
            matched=data.get("matched"),
            total_ms=data["total_ms"],
            last_indexed_at=datetime.fromisoformat(last) if last else None,
        )


def intent_of(query: str) -> str:
    """Time intent level of a query, as stored in records."""
    return detect_time_intent(query).level


class QueryLog(Protocol):
    """Where served searches are recorded."""

    def record(self, entry: QueryRecord) -> None:
        """Store one record. Must never make the search fail."""
        ...


class NullQueryLog:
    """Records nothing (query logging turned off)."""

    def record(self, entry: QueryRecord) -> None:
        return None


class JsonlQueryLog:
    """Appends one JSON object per line. Safe across the API's worker threads."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def record(self, entry: QueryRecord) -> None:
        line = entry.to_json() + "\n"
        try:
            with self._lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as f:
                    f.write(line)
        except OSError as exc:  # logging must not break search
            logger.warning("could not write query log %s: %s", self._path, exc)


def read_records(path: Path) -> Iterator[QueryRecord]:
    """Records from a JSON Lines log, skipping unreadable lines."""
    if not path.exists():
        return
    with path.open(encoding="utf-8") as f:
        for number, line in enumerate(f, start=1):
            try:
                yield QueryRecord.from_dict(json.loads(line))
            except (ValueError, KeyError, TypeError) as exc:
                logger.warning("%s:%d: skipped (%s)", path, number, exc)


def query_key(query: str) -> str:
    """Normalized form used to group queries: sorted, lightly stemmed topic terms.

    "Cricket scores", "cricket score" and "latest cricket scores" share one key.
    """
    first_forms = [term[0] for term in search_terms(query).terms]  # "US" -> "us"
    return " ".join(sorted({_group_stem(t) for t in first_forms}))


def _group_stem(term: str) -> str:
    # light_stem maps "scores" to "scor" but keeps "score": drop a final "e" to match.
    stem = light_stem(term)
    return stem[:-1] if stem.endswith("e") and len(stem) > 3 else stem


@dataclass(frozen=True, slots=True)
class EmptyQuery:
    key: str
    count: int
    example: str  # the most recent wording
    last_at: datetime


@dataclass(frozen=True, slots=True)
class QueryReport:
    total: int
    empty: int
    top_empty: list[EmptyQuery] = field(default_factory=list)

    @property
    def empty_rate(self) -> float:
        return self.empty / self.total if self.total else 0.0


def summarize(records: Iterable[QueryRecord], top: int = 20) -> QueryReport:
    """Count searches, the ones with no results, and the most frequent empty queries."""
    total = 0
    counts: Counter[str] = Counter()
    latest: dict[str, QueryRecord] = {}
    for record in records:
        total += 1
        if record.results:
            continue
        key = query_key(record.query)
        counts[key] += 1
        if key not in latest or record.at >= latest[key].at:
            latest[key] = record
    top_empty = [
        EmptyQuery(key, n, latest[key].query, latest[key].at) for key, n in counts.most_common(top)
    ]
    return QueryReport(total=total, empty=sum(counts.values()), top_empty=top_empty)
