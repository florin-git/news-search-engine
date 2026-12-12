"""Ranking stages: steps after retrieval that re-order or filter candidates."""

import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from newsengine.search.base import Candidate, Query
from newsengine.search.terms import search_terms
from newsengine.search.time_intent import TimeIntent, detect_time_intent
from newsengine.storage import StoryStore

logger = logging.getLogger(__name__)

TimeLookup = Callable[[Sequence[int]], dict[int, datetime]]  # article id -> published_at
# (terms, article ids) -> article id -> how many terms it contains; a term is a tuple of
# alternative forms, any one of which counts
TermCounter = Callable[[Sequence[Sequence[str]], Sequence[int]], dict[int, int]]


@dataclass(frozen=True, slots=True)
class MinMatchConfig:
    """How many query topic terms an article must contain.

    Queries with up to `all_up_to` terms need all of them; longer queries need
    floor(fraction * terms). Same idea and defaults as Elasticsearch's
    `minimum_should_match: "2<75%"`.
    """

    fraction: float = 0.75
    all_up_to: int = 2

    def __post_init__(self) -> None:
        if not 0.0 < self.fraction <= 1.0 or self.all_up_to < 0:
            raise ValueError("min_match fraction must be in (0, 1] and all_up_to >= 0")

    def required(self, n_terms: int) -> int:
        """Terms an article must contain for a query with `n_terms` topic terms."""
        if n_terms <= self.all_up_to:
            return n_terms
        return max(1, math.floor(self.fraction * n_terms))


class MinMatch:
    """Drop candidates that match too few of the query's topic terms.

    BM25 over OR-ed terms returns an article as soon as one word matches, so a query
    about something we never indexed still gets (unrelated) results. This stage makes
    such queries return nothing instead. Unlike the freshness window, it may leave no
    candidates: an honest empty list beats a misleading one.
    Adds feature `matched`: the share of topic terms the article contains.
    """

    name = "min_match"

    def __init__(self, count_matches: TermCounter, config: MinMatchConfig = MinMatchConfig()):
        self._count_matches = count_matches
        self._config = config

    def apply(self, query: Query, candidates: list[Candidate]) -> list[Candidate]:
        terms = search_terms(query.text).terms
        if not candidates or not terms:
            return candidates
        needed = self._config.required(len(terms))
        counts = self._count_matches(terms, [c.article_id for c in candidates])
        return [
            replace(c, features={**c.features, "matched": counts[c.article_id] / len(terms)})
            for c in candidates
            if counts.get(c.article_id, 0) >= needed
        ]


class StoryDedupe:
    """Keep one article per story, at the rank of the story's best candidate.

    The article shown is that best candidate, except for queries asking for recent news
    ("latest ..."): then it is the story's newest candidate, so a developing story is
    not represented by an outdated version.

    Adds features to the kept candidate:
    - `story_dups`: how many candidates of the same story were collapsed into it;
    - `story_size`: how many stored articles the story has (how widely it is covered);
    - `story_newest`: 1.0 if the newest candidate replaced the best one.
    """

    name = "dedupe"

    def __init__(self, stories: StoryStore, published_times: TimeLookup | None = None) -> None:
        self._stories = stories
        self._published_times = published_times

    def apply(self, query: Query, candidates: list[Candidate]) -> list[Candidate]:
        story_of = self._stories.stories_of([c.article_id for c in candidates])
        groups: dict[int, list[Candidate]] = {}  # story id -> its candidates, in rank order
        for candidate in candidates:
            groups.setdefault(story_of[candidate.article_id], []).append(candidate)

        newest = self._newest_by_story(query, groups)
        sizes = self._stories.story_sizes(list(groups))
        kept = []
        for story, members in groups.items():
            best = members[0]
            shown = newest.get(story, best)
            kept.append(
                replace(
                    shown,
                    score=best.score,  # the story keeps the rank its best article earned
                    features={
                        **shown.features,
                        "story_dups": float(len(members) - 1),
                        "story_size": float(sizes[story]),
                        "story_newest": float(shown is not best),
                    },
                )
            )
        return kept

    def _newest_by_story(
        self, query: Query, groups: dict[int, list[Candidate]]
    ) -> dict[int, Candidate]:
        """Newest candidate per multi-candidate story, only for recent-intent queries."""
        if self._published_times is None or detect_time_intent(query.text).level != "recent":
            return {}
        multi = {story: members for story, members in groups.items() if len(members) > 1}
        times = self._published_times([c.article_id for m in multi.values() for c in m])
        return {
            story: max(members, key=lambda c: times[c.article_id])
            for story, members in multi.items()
        }


@dataclass(frozen=True, slots=True)
class FreshnessConfig:
    """How much age matters, per query time intent (see `time_intent`).

    weight w: share of the score that depends on age. An article keeps at least (1 - w)
    of its relevance however old it is, so freshness re-orders but never erases relevance.
    half_life_h: age at which the age-dependent part is halved.
    """

    weight: float = 0.2  # neutral queries: mild preference for fresh articles
    half_life_h: float = 72.0
    intent_weight: float = 0.4  # queries asking for recent news
    intent_half_life_h: float = 24.0
    evergreen_weight: float = 0.0  # background / explainer queries: age ignored

    def __post_init__(self) -> None:
        weights = (self.weight, self.intent_weight, self.evergreen_weight)
        if not all(0.0 <= w <= 1.0 for w in weights):
            raise ValueError("freshness weights must be in [0, 1]")
        if self.half_life_h <= 0 or self.intent_half_life_h <= 0:
            raise ValueError("freshness half-lives must be > 0")

    def for_intent(self, intent: TimeIntent) -> tuple[float, float]:
        """(weight, half-life in hours) for a query's intent."""
        if intent.level == "recent":
            return self.intent_weight, self.intent_half_life_h
        if intent.level == "evergreen":
            return self.evergreen_weight, self.half_life_h
        return self.weight, self.half_life_h


class Freshness:
    """Re-score candidates by age at query time: score * ((1 - w) + w * 0.5 ** (age / half_life)).

    Age is measured at `query.as_of` (evaluation, replays) or now (live search). A query
    with an explicit window ("today", "this week") also drops older candidates, unless
    that would leave nothing. Adds features `age_h` and `freshness` (the decay, 0..1).
    """

    name = "freshness"

    def __init__(
        self,
        published_times: TimeLookup,
        config: FreshnessConfig = FreshnessConfig(),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._published_times = published_times
        self._config = config
        self._clock = clock

    def apply(self, query: Query, candidates: list[Candidate]) -> list[Candidate]:
        if not candidates:
            return []
        intent = detect_time_intent(query.text)
        weight, half_life = self._config.for_intent(intent)
        now = query.as_of or self._clock()
        published = self._published_times([c.article_id for c in candidates])

        rescored = []
        for candidate in candidates:
            age_h = max(0.0, (now - published[candidate.article_id]).total_seconds() / 3600)
            decay = 0.5 ** (age_h / half_life)
            rescored.append(
                replace(
                    candidate,
                    score=candidate.score * ((1 - weight) + weight * decay),
                    features={**candidate.features, "age_h": age_h, "freshness": decay},
                )
            )
        rescored = _within_window(rescored, intent.window_h)
        return sorted(rescored, key=lambda c: c.score, reverse=True)  # stable on ties


def _within_window(candidates: list[Candidate], window_h: float | None) -> list[Candidate]:
    if window_h is None:
        return candidates
    inside = [c for c in candidates if c.features["age_h"] <= window_h]
    if not inside:
        logger.debug("no candidate within %.0f h; window ignored", window_h)
    return inside or candidates
