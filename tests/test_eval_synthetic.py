from datetime import UTC, datetime

from newsengine.evaluation.synthetic import (
    KIND_BODY,
    KIND_TITLE,
    body_query,
    document_frequencies,
    generate_known_item,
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
