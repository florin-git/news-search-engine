"""Ranking stages: steps after retrieval that re-order or filter candidates."""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from newsengine.search.base import Candidate, Query
from newsengine.search.time_intent import TimeIntent, detect_time_intent
from newsengine.storage import StoryStore

logger = logging.getLogger(__name__)

TimeLookup = Callable[[Sequence[int]], dict[int, datetime]]  # article id -> published_at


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
