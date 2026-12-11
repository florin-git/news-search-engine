"""Ranking stages: steps after retrieval that re-order or filter candidates."""

from dataclasses import replace

from newsengine.search.base import Candidate, Query
from newsengine.storage import StoryStore


class StoryDedupe:
    """Keep one article per story: the first (best ranked) one seen.

    Adds two features to the kept candidate:
    - `story_dups`: how many candidates of the same story were collapsed into it;
    - `story_size`: how many stored articles the story has (how widely it is covered).
    """

    name = "dedupe"

    def __init__(self, stories: StoryStore) -> None:
        self._stories = stories

    def apply(self, query: Query, candidates: list[Candidate]) -> list[Candidate]:
        story_of = self._stories.stories_of([c.article_id for c in candidates])
        kept: dict[int, Candidate] = {}  # story id -> best candidate, in rank order
        dups: dict[int, int] = {}
        for candidate in candidates:
            story = story_of[candidate.article_id]
            if story in kept:
                dups[story] += 1
            else:
                kept[story], dups[story] = candidate, 0

        sizes = self._stories.story_sizes(list(kept))
        return [
            replace(
                candidate,
                features={
                    **candidate.features,
                    "story_dups": float(dups[story]),
                    "story_size": float(sizes[story]),
                },
            )
            for story, candidate in kept.items()
        ]
