"""Ranking metrics. Pure functions over lists of relevance grades.

`ranked` is the grade of each returned document in rank order (0 = not relevant or
not judged). Grades: 0 not relevant, 1 partly relevant, 2 relevant, 3 perfect.
Unjudged documents count as not relevant; `judged_at_k` reports how often that happens.
"""

import math
from collections.abc import Hashable, Sequence


def dcg_at_k(grades: Sequence[int], k: int) -> float:
    """Discounted cumulative gain with exponential gain: sum (2^g - 1) / log2(rank + 1)."""
    return float(
        sum((2.0**g - 1) / math.log2(rank + 1) for rank, g in enumerate(grades[:k], start=1))
    )


def ndcg_at_k(ranked: Sequence[int], judged_grades: Sequence[int], k: int) -> float:
    """DCG of the ranking divided by the best possible DCG given all judgments (0..1)."""
    ideal = dcg_at_k(sorted(judged_grades, reverse=True), k)
    return dcg_at_k(ranked, k) / ideal if ideal > 0 else 0.0


def recall_at_k(ranked: Sequence[int], n_relevant: int, k: int) -> float:
    """Share of the relevant documents (grade > 0) found in the top k."""
    if n_relevant <= 0:
        return 0.0
    return sum(1 for g in ranked[:k] if g > 0) / n_relevant


def reciprocal_rank(ranked: Sequence[int]) -> float:
    """1 / rank of the first relevant document, 0 if none was returned."""
    for rank, g in enumerate(ranked, start=1):
        if g > 0:
            return 1.0 / rank
    return 0.0


def judged_at_k(judged: Sequence[bool], k: int) -> float:
    """Share of the top k that has a judgment. Low values mean metrics are unreliable."""
    top = judged[:k]
    return sum(top) / len(top) if top else 0.0


def duplicate_rate_at_k(groups: Sequence[Hashable], k: int) -> float:
    """Share of the top k whose group (e.g. story) already appeared at a higher rank."""
    top = groups[:k]
    if not top:
        return 0.0
    seen: set[Hashable] = set()
    repeats = 0
    for group in top:
        repeats += group in seen
        seen.add(group)
    return repeats / len(top)


def percentile(values: Sequence[float], q: float) -> float:
    """q-th percentile (0..100) with linear interpolation between closest ranks."""
    if not values:
        return math.nan
    if not 0 <= q <= 100:
        raise ValueError(f"q must be in [0, 100], got {q}")
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else math.nan
