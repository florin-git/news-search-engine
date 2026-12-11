from datetime import timedelta

from newsengine.indexing.stories import (
    StoryConfig,
    assign_stories,
    cosine,
    rebuild_stories,
    story_terms,
    summarize,
    tfidf_vectors,
)
from newsengine.models import Article
from newsengine.storage import SQLiteArticleStore
from tests.factories import DEFAULT_TIME, make_article


def article(article_id: int, title: str, lead: str, hours: float = 0, **kw: object) -> Article:
    return make_article(
        id=article_id,
        url=f"https://site{article_id}.example.com/a",
        title=title,
        description=lead,
        published_at=DEFAULT_TIME + timedelta(hours=hours),
        **kw,
    )


def corpus() -> list[Article]:
    """Two outlets on the same event, plus unrelated stories (they give the words an IDF)."""
    return [
        article(
            1,
            "Volcano erupts on Atlantic island, villages evacuated",
            "Lava from the volcano forced thousands of villagers to leave their homes.",
        ),
        article(
            2,
            "Thousands evacuated as island volcano erupts",
            "Villagers left their homes as lava flowed from the erupting volcano.",
            hours=3,
        ),
        article(
            3,
            "Central bank holds interest rates steady",
            "The bank kept rates unchanged and signalled cuts next year.",
            hours=1,
        ),
        article(
            4,
            "Football club appoints new manager",
            "The club named a manager after a poor run of results.",
            hours=2,
        ),
        article(
            5,
            "Island tourism grows after record summer",
            "Hotels on the island reported a record number of visitors.",
            hours=4,
        ),
    ]


def test_story_terms_weight_the_title_and_skip_stopwords() -> None:
    terms = story_terms(article(1, "Floods hit coast", "The rain fell."))
    assert terms.count("flood") == 2  # light stem, title counted twice
    assert "the" not in terms and "rain" in terms


def test_vectors_are_unit_length_and_drop_unique_terms() -> None:
    vectors = tfidf_vectors({1: ["lava", "lava", "only1"], 2: ["lava", "bank"], 3: ["bank"]})
    assert "only1" not in vectors[1]
    assert cosine(vectors[1], vectors[1]) == 1.0
    assert cosine(vectors[1], vectors[3]) == 0.0


def test_same_event_from_two_outlets_is_one_story() -> None:
    stories = assign_stories(corpus())
    assert stories[1] == stories[2] == 1  # story id = id of its first article
    assert len({stories[3], stories[4], stories[5], stories[1]}) == 4  # the rest stand alone


def test_story_id_is_the_earliest_article_not_the_lowest_id() -> None:
    items = corpus()
    items[0] = article(1, items[0].title, items[0].description, hours=10)  # now published last
    assert assign_stories(items)[1] == 2


def test_articles_far_apart_in_time_are_separate_stories() -> None:
    items = corpus()
    items[1] = article(2, items[1].title, items[1].description, hours=24 * 5)
    stories = assign_stories(items, StoryConfig(window_h=72))
    assert stories[1] != stories[2]


def test_threshold_controls_merging() -> None:
    assert len(set(assign_stories(corpus(), StoryConfig(threshold=0.99)).values())) == 5


def test_rebuild_stories_saves_and_summarizes() -> None:
    with SQLiteArticleStore(":memory:") as store:
        ids = [store.upsert(a) for a in corpus()]  # ids assigned by the store
        summary = rebuild_stories(store)
        assert summary == {
            "articles": 5,
            "stories": 4,
            "multi_article_stories": 1,
            "articles_in_multi": 2,
            "largest": 2,
        }
        story_of = store.stories_of(ids)
        assert story_of[ids[0]] == story_of[ids[1]] == ids[0]
        assert store.story_sizes([ids[0], ids[2]]) == {ids[0]: 2, ids[2]: 1}


def test_summarize_empty() -> None:
    assert summarize({})["largest"] == 0
