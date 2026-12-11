"""Synthetic "known-item" queries: pick an article, write a query for it, expect it back.

No labels or LLM needed, so it scales to hundreds of queries. Two kinds:
- known_item_title: content words of the headline. Easy; a sanity check (BM25 should be
  near perfect, a big drop means something broke).
- known_item_body: the most distinctive body words (TF-IDF) that are NOT in the
  headline. Harder, closer to someone remembering what a story was about.

Limitations (stated in DESIGN.md): only the source article is judged relevant, so the
same story from other outlets counts as a miss; queries are bags of words, not
natural questions; both kinds favour lexical retrieval.
"""

import math
import random
from collections import Counter
from collections.abc import Iterable
from datetime import datetime

from newsengine.evaluation.datasets import Dataset, EvalQuery, Judgment
from newsengine.models import Article, FetchStatus
from newsengine.search.text import STOPWORDS, query_terms, tokenize

KIND_TITLE = "known_item_title"
KIND_BODY = "known_item_body"
MIN_TERMS = 3


def _content_tokens(text: str) -> list[str]:
    """Tokens that can carry meaning: no stopwords, no pure numbers, at least 3 chars."""
    return [t for t in tokenize(text) if t not in STOPWORDS and not t.isdigit() and len(t) >= 3]


def document_frequencies(articles: Iterable[Article]) -> tuple[Counter[str], int]:
    """How many articles contain each token (title + text), and the number of articles."""
    df: Counter[str] = Counter()
    n = 0
    for article in articles:
        df.update(set(_content_tokens(f"{article.title} {article.text}")))
        n += 1
    return df, n


def title_query(article: Article, max_terms: int = 6) -> str | None:
    # Drop one-letter leftovers of contractions ("I'd" -> "i", "d").
    terms = [t for t in query_terms(article.title) if t not in STOPWORDS and len(t) > 1]
    terms = terms[:max_terms]
    return " ".join(terms) if len(terms) >= MIN_TERMS else None


def body_query(article: Article, df: Counter[str], n_docs: int, n_terms: int = 4) -> str | None:
    """Top TF-IDF body terms that do not appear in the title, best first."""
    title_terms = set(tokenize(article.title))
    tf = Counter(t for t in _content_tokens(article.body) if t not in title_terms)
    # Terms seen in a single article are often typos or names split oddly: require df >= 2.
    scored = [
        (count * math.log(n_docs / df[term]), term) for term, count in tf.items() if df[term] >= 2
    ]
    best = [term for _, term in sorted(scored, reverse=True)[:n_terms]]
    return " ".join(best) if len(best) >= MIN_TERMS else None


def generate_known_item(
    articles: list[Article],
    n: int,
    *,
    as_of: datetime,
    seed: int = 13,
    min_body_chars: int = 500,
) -> Dataset:
    """Build up to `n` queries of each kind from a random sample of articles with a body.

    `articles` should be the whole corpus (used for document frequencies); targets are
    sampled from those with an extracted body of at least `min_body_chars`, published at or
    before `as_of` (search hides later articles, so they could never be found).
    """
    df, n_docs = document_frequencies(articles)
    pool = [
        a
        for a in articles
        if a.fetch_status is FetchStatus.OK
        and len(a.body) >= min_body_chars
        and a.published_at <= as_of
    ]
    rng = random.Random(seed)
    targets = rng.sample(pool, min(n, len(pool)))

    queries: list[EvalQuery] = []
    for i, article in enumerate(targets):
        judgment = (
            Judgment(
                url=article.url, grade=2, published_at=article.published_at, title=article.title
            ),
        )
        for kind, text in (
            (KIND_TITLE, title_query(article)),
            (KIND_BODY, body_query(article, df, n_docs)),
        ):
            if text:
                queries.append(
                    EvalQuery(
                        id=f"{kind}-{i:04d}", text=text, kind=kind, as_of=as_of, judgments=judgment
                    )
                )

    return Dataset(
        name=f"known-item-n{n}-seed{seed}",
        description="Synthetic known-item queries (headline keywords and body keywords).",
        created_at=as_of,
        metadata={
            "generator": "known_item",
            "seed": seed,
            "requested": n,
            "sampled_articles": len(targets),
            "min_body_chars": min_body_chars,
            "corpus_articles": n_docs,
        },
        queries=tuple(queries),
    )
