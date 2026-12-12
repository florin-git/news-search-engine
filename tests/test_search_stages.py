from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

import pytest

from newsengine.search.base import Candidate, Query
from newsengine.search.stages import (
    Freshness,
    FreshnessConfig,
    MinMatch,
    MinMatchConfig,
    StoryDedupe,
    TimeLookup,
)


class FakeStories:
    def __init__(self, story_of: dict[int, int], sizes: dict[int, int]) -> None:
        self._story_of, self._sizes = story_of, sizes

    def replace_stories(self, stories: dict[int, int]) -> None:
        raise NotImplementedError

    def stories_of(self, article_ids: Sequence[int]) -> dict[int, int]:
        return {i: self._story_of.get(i, i) for i in article_ids}

    def story_sizes(self, story_ids: Sequence[int]) -> dict[int, int]:
        return {s: self._sizes.get(s, 1) for s in story_ids}


def test_dedupe_keeps_the_best_article_per_story_in_rank_order() -> None:
    stories = FakeStories({10: 1, 11: 1, 12: 2, 13: 1}, {1: 5, 2: 1})
    candidates = [
        Candidate(11, 9.0, {"bm25": 9.0}),
        Candidate(12, 8.0),
        Candidate(10, 7.0),
        Candidate(13, 6.0),
        Candidate(14, 5.0),
    ]
    kept = StoryDedupe(stories).apply(Query("x"), candidates)

    assert [c.article_id for c in kept] == [11, 12, 14]
    assert kept[0].score == 9.0  # scores are not changed
    assert kept[0].features == {
        "bm25": 9.0,
        "story_dups": 2.0,
        "story_size": 5.0,
        "story_newest": 0.0,
    }
    assert kept[1].features == {"story_dups": 0.0, "story_size": 1.0, "story_newest": 0.0}


def test_dedupe_of_nothing() -> None:
    assert StoryDedupe(FakeStories({}, {})).apply(Query("x"), []) == []


NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def published(hours_ago: Mapping[int, float]) -> TimeLookup:
    times = {i: NOW - timedelta(hours=h) for i, h in hours_ago.items()}
    return lambda ids: {i: times[i] for i in ids}


def fresh(
    candidates: list[Candidate], hours_ago: Mapping[int, float], text: str, **config: float
) -> list[Candidate]:
    stage = Freshness(published(hours_ago), FreshnessConfig(**config), clock=lambda: NOW)
    return stage.apply(Query(text), candidates)


def test_freshness_scales_scores_by_age_and_reorders() -> None:
    candidates = [Candidate(1, 10.0, {"bm25": 10.0}), Candidate(2, 9.0)]
    ranked = fresh(candidates, {1: 72, 2: 0}, "ukraine", weight=0.5, half_life_h=72)

    assert [c.article_id for c in ranked] == [2, 1]
    assert ranked[0].score == pytest.approx(9.0)  # brand new: full score
    assert ranked[1].score == pytest.approx(10.0 * (0.5 + 0.5 * 0.5))  # one half-life old
    assert ranked[1].features == {"bm25": 10.0, "age_h": 72.0, "freshness": 0.5}


def test_freshness_strength_follows_query_intent() -> None:
    candidates = [Candidate(1, 10.0), Candidate(2, 8.0)]
    ages = {1: 48, 2: 1}
    # neutral query, mild weight: relevance still wins
    assert [c.article_id for c in fresh(candidates, ages, "ukraine")] == [1, 2]
    # "latest": strong weight, short half-life: the fresh article wins
    assert [c.article_id for c in fresh(candidates, ages, "latest ukraine")] == [2, 1]
    # evergreen: age ignored, scores unchanged
    explained = fresh(candidates, ages, "what is ukraine")
    assert [c.score for c in explained] == [10.0, 8.0]


def test_explicit_window_drops_old_candidates_unless_none_remain() -> None:
    candidates = [Candidate(1, 10.0), Candidate(2, 5.0)]
    assert [c.article_id for c in fresh(candidates, {1: 30, 2: 2}, "floods today")] == [2]
    assert len(fresh(candidates, {1: 30, 2: 40}, "floods today")) == 2


def test_freshness_uses_query_as_of_and_never_negative_ages() -> None:
    stage = Freshness(published({1: 10, 2: -5}), clock=lambda: NOW)
    as_of = NOW - timedelta(hours=10)
    ranked = stage.apply(Query("x", as_of=as_of), [Candidate(1, 1.0), Candidate(2, 1.0)])
    assert {c.article_id: c.features["age_h"] for c in ranked} == {1: 0.0, 2: 0.0}


@pytest.mark.parametrize("bad", [{"weight": 1.5}, {"intent_weight": -0.1}, {"half_life_h": 0}])
def test_freshness_config_validation(bad: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        FreshnessConfig(**bad)


def test_dedupe_shows_the_newest_story_article_for_recent_queries() -> None:
    stories = FakeStories({10: 1, 11: 1, 12: 2}, {1: 2})
    candidates = [Candidate(10, 9.0), Candidate(12, 8.0), Candidate(11, 3.0)]
    times = published({10: 30, 11: 2, 12: 5})  # 11 is the newest article of story 1
    stage = StoryDedupe(stories, times)

    neutral = stage.apply(Query("volcano"), candidates)
    assert [c.article_id for c in neutral] == [10, 12]

    latest = stage.apply(Query("latest volcano"), candidates)
    assert [c.article_id for c in latest] == [11, 12]  # same slot, newer article
    assert latest[0].score == 9.0  # keeps the rank its story earned
    assert latest[0].features["story_newest"] == 1.0


# ---------- min_match ----------


def counter(
    contains: dict[int, set[str]],
) -> Callable[[Sequence[Sequence[str]], Sequence[int]], dict[int, int]]:
    """Fake term counter: article id -> the words it contains. A term (a tuple of
    alternative forms) counts once if any form is contained."""

    def count(terms: Sequence[Sequence[str]], ids: Sequence[int]) -> dict[int, int]:
        hits = {
            i: sum(any(form in contains.get(i, set()) for form in forms) for forms in terms)
            for i in ids
        }
        return {i: n for i, n in hits.items() if n}

    return count


@pytest.mark.parametrize(
    ("n_terms", "needed"), [(1, 1), (2, 2), (3, 2), (4, 3), (5, 3), (6, 4), (8, 6)]
)
def test_min_match_required_terms(n_terms: int, needed: int) -> None:
    assert MinMatchConfig().required(n_terms) == needed


def test_min_match_drops_partial_matches_and_keeps_order() -> None:
    stage = MinMatch(
        counter({1: {"cricket"}, 2: {"cricket", "scores"}, 3: {"scores"}, 4: {"cricket", "scores"}})
    )
    candidates = [Candidate(i, score=10.0 - i) for i in (1, 2, 3, 4)]
    kept = stage.apply(Query("cricket scores"), candidates)
    assert [c.article_id for c in kept] == [2, 4]
    assert kept[0].features["matched"] == 1.0


def test_min_match_may_return_nothing() -> None:
    stage = MinMatch(counter({1: {"scores"}}))
    assert stage.apply(Query("cricket scores"), [Candidate(1, 1.0)]) == []


def test_min_match_ignores_time_cues_and_stopwords() -> None:
    stage = MinMatch(counter({1: {"cricket", "scores"}}))
    # topic terms are "cricket scores": "latest", "the" and "today" do not have to match
    kept = stage.apply(Query("the latest cricket scores today"), [Candidate(1, 1.0)])
    assert [c.article_id for c in kept] == [1]


def test_min_match_of_nothing() -> None:
    assert MinMatch(counter({})).apply(Query("cricket"), []) == []


@pytest.mark.parametrize("bad", [{"fraction": 0.0}, {"fraction": 1.5}, {"all_up_to": -1}])
def test_min_match_config_validation(bad: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="min_match"):
        MinMatchConfig(**bad)  # type: ignore[arg-type]


def test_min_match_counts_an_acronym_once_whatever_form_matched() -> None:
    stage = MinMatch(counter({1: {"election", "american"}, 2: {"election"}}))
    kept = stage.apply(Query("US election"), [Candidate(1, 2.0), Candidate(2, 1.0)])
    assert [c.article_id for c in kept] == [1]
