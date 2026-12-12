from datetime import UTC, datetime, timedelta

from newsengine.evaluation.synthetic import (
    KIND_BODY,
    KIND_NEWEST,
    KIND_NEWEST_NOCUE,
    KIND_TITLE,
    body_query,
    document_frequencies,
    generate_known_item,
    generate_newest_in_story,
    story_query,
    title_query,
)
from newsengine.models import Article, FetchStatus
from tests.factories import make_article

AS_OF = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
# Non-repeating padding shared by all bodies (so they pass min_body_chars): each word has
# tf=1 and appears in every article, so its TF-IDF stays low.
FILLER = " " + " ".join(f"filler{i}" for i in range(80))


def corpus() -> list[Article]:
    return [
        make_article(
            url="https://a.example.com/volcano",
            title="Volcano erupts near the island capital",
            body="Lava reached the harbour. Lava flows closed roads. Evacuation began." + FILLER,
            fetch_status=FetchStatus.OK,
        ),
        make_article(
            url="https://a.example.com/harbour",
            title="New harbour opens",
            body="The harbour opened with lava-proof roads." + FILLER,
            fetch_status=FetchStatus.OK,
        ),
        make_article(
            url="https://a.example.com/pending",
            title="Pending article without a body",
            description="Only a teaser.",
        ),
        make_article(
            url="https://a.example.com/evac",
            title="Evacuation drills",
            body="Evacuation drills were held." + FILLER,
            fetch_status=FetchStatus.OK,
        ),
    ]


def test_title_query_keeps_content_words() -> None:
    assert title_query(corpus()[0]) == "volcano erupts near island capital"
    assert title_query(make_article(title="Up and in")) is None  # too few terms
    assert title_query(make_article(title="I\u2019d never queue for vouchers")) == (
        "never queue vouchers"
    )


def test_body_query_prefers_distinctive_terms_not_in_title() -> None:
    articles = corpus()
    df, n = document_frequencies(articles)
    text = body_query(articles[0], df, n)
    assert text is not None
    terms = text.split()
    assert terms[0] == "lava"  # frequent in this body, rare elsewhere
    assert "volcano" not in terms  # headline words are excluded
    assert "harbour" in terms and "roads" in terms


def test_generate_is_reproducible_and_samples_only_fetched_bodies() -> None:
    first = generate_known_item(corpus(), 10, as_of=AS_OF, seed=1)
    second = generate_known_item(corpus(), 10, as_of=AS_OF, seed=1)
    assert first == second

    targets = {j.url for q in first.queries for j in q.judgments}
    assert "https://a.example.com/pending" not in targets
    assert first.metadata["sampled_articles"] == 3


def test_generated_queries_carry_query_and_document_times() -> None:
    dataset = generate_known_item(corpus(), 10, as_of=AS_OF, seed=1)
    assert {q.kind for q in dataset.queries} <= {KIND_TITLE, KIND_BODY}
    for query in dataset.queries:
        assert query.as_of == AS_OF
        [judgment] = query.judgments
        assert judgment.grade == 2
        assert judgment.published_at is not None


def test_generate_skips_articles_published_after_as_of() -> None:
    future = make_article(
        url="https://a.example.com/future",
        title="Tomorrow's story is dated ahead",
        body="Dated after the snapshot." + FILLER,
        fetch_status=FetchStatus.OK,
        published_at=datetime(2026, 12, 12, tzinfo=UTC),
    )
    dataset = generate_known_item([*corpus(), future], 10, as_of=AS_OF, seed=1)
    targets = {j.url for q in dataset.queries for j in q.judgments}
    assert "https://a.example.com/future" not in targets


def developing_corpus() -> tuple[list[Article], dict[int, int]]:
    """Story 1: three articles over 10 h. Story 4: three articles within 1 h. Article 7 alone."""

    def art(i: int, title: str, hours: float) -> Article:
        return make_article(
            id=i,
            url=f"https://site{i}.example.com/a",
            title=title,
            published_at=AS_OF - timedelta(hours=hours),
        )

    articles = [
        art(1, "Volcano erupts on Tenerife", 12),
        art(2, "Tenerife volcano: thousands evacuated", 6),
        art(3, "Tenerife volcano eruption slows", 2),
        art(4, "Bank holds interest rates", 3),
        art(5, "Interest rates unchanged by bank", 2.5),
        art(6, "Why the bank kept interest rates", 2),
        art(7, "Football final tonight", 1),
    ]
    stories = {1: 1, 2: 1, 3: 1, 4: 4, 5: 4, 6: 4, 7: 7}
    return articles, stories


def test_story_query_uses_words_shared_by_headlines() -> None:
    articles, _ = developing_corpus()
    df, n = document_frequencies(articles)
    assert set(story_query(articles[:3], df, n).split()) == {"tenerife", "volcano"}


def test_newest_in_story_targets_the_latest_article_of_developing_stories() -> None:
    articles, stories = developing_corpus()
    dataset = generate_newest_in_story(articles, stories, 10, as_of=AS_OF, min_span_h=6)

    assert dataset.metadata["developing_stories"] == 1  # story 4 spans only 1 h
    by_kind = {q.kind: q for q in dataset.queries}
    assert set(by_kind) == {KIND_NEWEST, KIND_NEWEST_NOCUE}
    assert by_kind[KIND_NEWEST].text.startswith("latest ")
    assert by_kind[KIND_NEWEST].text.removeprefix("latest ") == by_kind[KIND_NEWEST_NOCUE].text
    [judgment] = by_kind[KIND_NEWEST].judgments
    assert judgment.url == "https://site3.example.com/a"  # the newest of story 1
    assert by_kind[KIND_NEWEST].as_of == AS_OF


def test_newest_in_story_ignores_articles_after_as_of() -> None:
    articles, stories = developing_corpus()
    early = AS_OF - timedelta(hours=5)  # the 2 h-old article is not published yet
    dataset = generate_newest_in_story(articles, stories, 10, as_of=early, min_span_h=1)
    assert dataset.queries == ()  # story 1 has only 2 articles by then
