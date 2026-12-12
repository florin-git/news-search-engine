from collections.abc import Iterator
from datetime import timedelta

import pytest

from newsengine.models import FetchStatus
from newsengine.search import Query
from newsengine.search.lexical import FTS5Retriever, build_match_expression, matched_term_counts
from newsengine.search.text import query_terms, tokenize
from newsengine.storage import SQLiteArticleStore
from tests.factories import DEFAULT_TIME, make_article


@pytest.fixture
def store() -> Iterator[SQLiteArticleStore]:
    with SQLiteArticleStore(":memory:") as s:
        s.upsert(
            make_article(
                url="https://a.example.com/floods",
                title="Floods hit the northern coast",
                body="Heavy rain flooded towns. Thousands were evacuated.",
                fetch_status=FetchStatus.OK,
            )
        )
        s.upsert(
            make_article(
                url="https://a.example.com/rates",
                title="Central bank holds interest rates",
                body="The bank kept rates unchanged. Some analysts expected floods of cash.",
                fetch_status=FetchStatus.OK,
                published_at=DEFAULT_TIME - timedelta(days=2),
            )
        )
        s.upsert(
            make_article(
                url="https://a.example.com/election",
                title="Elections postponed after protests",
                description="Officials delayed the vote.",  # body not fetched yet
                published_at=DEFAULT_TIME + timedelta(days=1),
            )
        )
        yield s


def urls(store: SQLiteArticleStore, text: str, **query: object) -> list[str]:
    retriever = FTS5Retriever(store.connection)
    candidates = retriever.retrieve(Query(text, **query), limit=10)  # type: ignore[arg-type]
    articles = store.get_many([c.article_id for c in candidates])
    return [articles[c.article_id].url for c in candidates]


# ---------- query parsing ----------


def test_tokenize_and_query_terms() -> None:
    assert tokenize("Floods, in the NORTH!") == ["floods", "in", "the", "north"]
    assert query_terms("the floods in the north") == ["floods", "north"]
    assert query_terms("the who") == ["the", "who"]  # only stopwords: keep them
    assert query_terms("rain rain go away") == ["rain", "go", "away"]  # deduplicated


def test_match_expression_quotes_every_term() -> None:
    assert build_match_expression("floods north") == '"floods" OR "north" OR "floods north"'
    expression = build_match_expression("US floods")
    assert expression is not None and '"united states"' in expression and '"floods"' in expression
    assert build_match_expression("   ?!  ") is None


# ---------- retrieval ----------


def test_title_match_ranks_above_body_mention(store: SQLiteArticleStore) -> None:
    # "floods" is in the title of one article and only in the body of another.
    assert urls(store, "floods") == [
        "https://a.example.com/floods",
        "https://a.example.com/rates",
    ]


def test_more_matching_terms_rank_higher(store: SQLiteArticleStore) -> None:
    assert urls(store, "bank interest rates")[0] == "https://a.example.com/rates"


def test_stemming_matches_word_variants(store: SQLiteArticleStore) -> None:
    assert urls(store, "election") == ["https://a.example.com/election"]
    # Porter reduces "evacuated", "evacuate" and "evacuation" to the same stem.
    assert urls(store, "evacuation") == ["https://a.example.com/floods"]
    assert urls(store, "evacuate") == ["https://a.example.com/floods"]


def test_description_is_searchable_before_body_is_fetched(store: SQLiteArticleStore) -> None:
    assert urls(store, "vote delayed") == ["https://a.example.com/election"]


def test_as_of_hides_later_articles(store: SQLiteArticleStore) -> None:
    assert urls(store, "elections", as_of=DEFAULT_TIME) == []
    assert urls(store, "elections", as_of=DEFAULT_TIME + timedelta(days=1)) == [
        "https://a.example.com/election"
    ]


def test_limit_and_scores(store: SQLiteArticleStore) -> None:
    candidates = FTS5Retriever(store.connection).retrieve(Query("floods"), limit=1)
    assert len(candidates) == 1
    assert candidates[0].score > 0
    assert candidates[0].features == {"bm25": candidates[0].score}


@pytest.mark.parametrize(
    "nasty",
    ['he said "hi', "C++ AND NOT", "title:floods", "floods*", "NEAR(a b)", "-", "(", "^x"],
)
def test_user_input_cannot_break_fts_syntax(store: SQLiteArticleStore, nasty: str) -> None:
    urls(store, nasty)  # must not raise sqlite3.OperationalError


def test_empty_query_returns_nothing(store: SQLiteArticleStore) -> None:
    assert urls(store, "   ") == []


# ---------- term counts (min_match stage) ----------


def test_matched_term_counts_use_the_index_tokenizer(store: SQLiteArticleStore) -> None:
    ids = {store.get_many([i])[i].url.rsplit("/", 1)[1]: i for i in range(1, 4)}
    counts = matched_term_counts(
        store.connection, [("flood",), ("coast",), ("election",)], list(ids.values())
    )
    # Stemming agrees with retrieval: "flood" counts for "Floods" and "flooded".
    assert counts == {ids["floods"]: 2, ids["rates"]: 1, ids["election"]: 1}


def test_matched_term_counts_only_look_at_given_articles(store: SQLiteArticleStore) -> None:
    assert matched_term_counts(store.connection, [("floods",)], [3]) == {}
    assert matched_term_counts(store.connection, [("floods",)], []) == {}


def test_a_term_counts_once_if_any_form_matches(store: SQLiteArticleStore) -> None:
    # "floods" article: both forms match, still one term.
    counts = matched_term_counts(store.connection, [("flood", "coast"), ("vote",)], [1, 2, 3])
    assert counts == {1: 1, 2: 1, 3: 1}
