from collections.abc import Iterator

import pytest

from newsengine.models import FetchStatus
from newsengine.search import Candidate, Query, Searcher
from newsengine.storage import SQLiteArticleStore
from tests.factories import make_article


class FixedRetriever:
    """Returns pre-set candidates and records the limit it was asked for."""

    name = "fixed"

    def __init__(self, candidates: list[Candidate]) -> None:
        self.candidates = candidates
        self.limits: list[int] = []

    def retrieve(self, query: Query, limit: int) -> list[Candidate]:
        self.limits.append(limit)
        return self.candidates[:limit]


class ReverseStage:
    name = "reverse"

    def apply(self, query: Query, candidates: list[Candidate]) -> list[Candidate]:
        return list(reversed(candidates))


@pytest.fixture
def store() -> Iterator[SQLiteArticleStore]:
    with SQLiteArticleStore(":memory:") as s:
        for i in range(3):
            s.upsert(
                make_article(
                    url=f"https://a.example.com/{i}",
                    title=f"Story {i}",
                    body=f"Story {i} is about floods. Nothing else here.",
                    fetch_status=FetchStatus.OK,
                )
            )
        yield s


def candidates(*ids: int) -> list[Candidate]:
    return [Candidate(article_id=i, score=10.0 - n) for n, i in enumerate(ids)]


def test_results_follow_candidate_order_with_snippets(store: SQLiteArticleStore) -> None:
    searcher = Searcher(FixedRetriever(candidates(3, 1, 2)), store)
    response = searcher.search(Query("floods", k=2))

    assert [r.title for r in response.results] == ["Story 2", "Story 0"]
    assert response.results[0].snippet == "Story 2 is about floods. Nothing else here."
    assert response.results[0].score == 10.0
    assert response.candidates == 3


def test_stages_run_in_order_and_are_timed(store: SQLiteArticleStore) -> None:
    searcher = Searcher(FixedRetriever(candidates(1, 2, 3)), store, stages=[ReverseStage()])
    response = searcher.search(Query("floods", k=3))

    assert [r.article_id for r in response.results] == [3, 2, 1]
    assert list(response.timings_ms) == ["retrieve:fixed", "reverse", "hydrate", "snippets"]
    assert response.total_ms == pytest.approx(sum(response.timings_ms.values()))
    assert response.stage_counts == {"reverse": 3}


def test_retrieves_at_least_k_candidates(store: SQLiteArticleStore) -> None:
    retriever = FixedRetriever(candidates(1, 2, 3))
    Searcher(retriever, store, candidate_limit=2).search(Query("floods", k=3))
    assert retriever.limits == [3]


def test_unknown_article_ids_are_skipped(store: SQLiteArticleStore) -> None:
    response = Searcher(FixedRetriever(candidates(99, 1)), store).search(Query("floods"))
    assert [r.article_id for r in response.results] == [1]


def test_to_dict_is_json_ready(store: SQLiteArticleStore) -> None:
    data = Searcher(FixedRetriever(candidates(1)), store).search(Query("floods")).to_dict()
    assert data["query"] == "floods"
    assert data["results"][0]["rank"] == 1
    assert data["results"][0]["url"] == "https://a.example.com/0"
    assert isinstance(data["results"][0]["published_at"], str)
    assert set(data["timings_ms"]) == {"retrieve:fixed", "hydrate", "snippets"}


def test_query_validation() -> None:
    with pytest.raises(ValueError, match="k must be"):
        Query("x", k=0)
