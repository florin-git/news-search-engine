from collections.abc import Sequence

from newsengine.search.base import Candidate, Query
from newsengine.search.stages import StoryDedupe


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
    assert kept[0].features == {"bm25": 9.0, "story_dups": 2.0, "story_size": 5.0}
    assert kept[1].features == {"story_dups": 0.0, "story_size": 1.0}


def test_dedupe_of_nothing() -> None:
    assert StoryDedupe(FakeStories({}, {})).apply(Query("x"), []) == []
