"""Metric values checked against hand computations."""

import math

import pytest

from newsengine.evaluation import metrics as m


def test_dcg_hand_computed() -> None:
    # gains 2^g - 1 = [3, 0, 1]; discounts log2(rank + 1) = [1, 1.585, 2]
    assert m.dcg_at_k([2, 0, 1], 3) == pytest.approx(3 / 1 + 0 + 1 / 2)
    assert m.dcg_at_k([2, 0, 1], 1) == pytest.approx(3.0)
    assert m.dcg_at_k([], 10) == 0.0


def test_ndcg() -> None:
    # The only relevant doc (grade 2) is at rank 2 instead of rank 1.
    assert m.ndcg_at_k([0, 2], [2], 10) == pytest.approx((3 / math.log2(3)) / 3)
    assert m.ndcg_at_k([2, 1], [2, 1], 10) == pytest.approx(1.0)  # ideal order
    assert m.ndcg_at_k([1, 2], [2, 1], 10) < 1.0
    assert m.ndcg_at_k([0, 0], [], 10) == 0.0  # nothing judged relevant
    assert m.ndcg_at_k([0] * 10 + [2], [2], 10) == 0.0  # found, but below the cutoff


def test_recall() -> None:
    ranked = [1, 0, 2, 0]
    assert m.recall_at_k(ranked, 3, 2) == pytest.approx(1 / 3)
    assert m.recall_at_k(ranked, 3, 4) == pytest.approx(2 / 3)
    assert m.recall_at_k(ranked, 0, 4) == 0.0


def test_reciprocal_rank() -> None:
    assert m.reciprocal_rank([0, 0, 1]) == pytest.approx(1 / 3)
    assert m.reciprocal_rank([2]) == 1.0
    assert m.reciprocal_rank([0, 0]) == 0.0
    assert m.reciprocal_rank([]) == 0.0


def test_judged_at_k() -> None:
    assert m.judged_at_k([True, False, True, False], 4) == 0.5
    assert m.judged_at_k([True, False], 10) == 0.5  # fewer results than k
    assert m.judged_at_k([], 10) == 0.0


def test_percentile_linear_interpolation() -> None:
    values = [4.0, 1.0, 3.0, 2.0]
    assert m.percentile(values, 0) == 1.0
    assert m.percentile(values, 50) == pytest.approx(2.5)
    assert m.percentile(values, 95) == pytest.approx(3.85)
    assert m.percentile(values, 100) == 4.0
    assert math.isnan(m.percentile([], 50))
    with pytest.raises(ValueError):
        m.percentile(values, 101)


def test_mean() -> None:
    assert m.mean([1.0, 2.0]) == 1.5
    assert math.isnan(m.mean([]))


def test_duplicate_rate_at_k() -> None:
    assert m.duplicate_rate_at_k([1, 2, 1, 3, 2], 5) == pytest.approx(2 / 5)
    assert m.duplicate_rate_at_k([1, 1, 1], 2) == pytest.approx(1 / 2)
    assert m.duplicate_rate_at_k([], 10) == 0.0
