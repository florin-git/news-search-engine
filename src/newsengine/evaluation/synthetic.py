"""Synthetic "known-item" queries: pick an article, write a query for it, expect it back.

No labels or LLM needed, so it scales to hundreds of queries. Two kinds:
- known_item_title: content words of the headline. Easy; a sanity check (BM25 should be
  near perfect, a big drop means something broke).
- known_item_body: the most distinctive body words (TF-IDF) that are NOT in the
  headline. Harder, closer to someone remembering what a story was about.

A third generator targets time: for a developing story (several articles over hours),
the query is the words its headlines share and the relevant article is the newest one.
Plain MRR then measures "is the up-to-date article first?", while `mrr_story` measures
"was the story found at all?". The gap is the cost of stale results.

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
KIND_NEWEST = "newest_in_story"  # query starts with "latest": recent intent
KIND_NEWEST_NOCUE = "newest_in_story_nocue"  # same query without the cue: neutral intent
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


def story_query(members: list[Article], df: Counter[str], n_docs: int, n_terms: int = 4) -> str:
    """Words shared by the headlines of a story (in at least 2 of them), rarest first."""
    in_titles: Counter[str] = Counter()
    for article in members:
        in_titles.update(set(_content_tokens(article.title)))
    scored = [
        (count * math.log(n_docs / max(df[term], 1)), term)
        for term, count in in_titles.items()
        if count >= 2
    ]
    return " ".join(term for _, term in sorted(scored, reverse=True)[:n_terms])


def generate_newest_in_story(
    articles: list[Article],
    stories: dict[int, int],
    n: int,
    *,
    as_of: datetime,
    seed: int = 13,
    min_size: int = 3,
    min_span_h: float = 6.0,
) -> Dataset:
    """Up to `n` developing stories, two queries each (with and without "latest").

    A story qualifies with at least `min_size` articles published before `as_of`,
    spread over at least `min_span_h` hours. Its newest article is the only relevant one.
    """
    df, n_docs = document_frequencies(articles)
    members: dict[int, list[Article]] = {}
    for article in articles:
        if article.id is not None and article.published_at <= as_of:
            members.setdefault(stories.get(article.id, article.id), []).append(article)
    developing = [
        sorted(group, key=lambda a: (a.published_at, a.url))
        for _, group in sorted(members.items())
        if len(group) >= min_size
        and (
            max(a.published_at for a in group) - min(a.published_at for a in group)
        ).total_seconds()
        >= min_span_h * 3600
    ]
    rng = random.Random(seed)
    chosen = rng.sample(developing, min(n, len(developing)))

    queries: list[EvalQuery] = []
    for i, group in enumerate(chosen):
        text = story_query(group, df, n_docs)
        if len(text.split()) < 2:
            continue
        newest = group[-1]
        judgment = (
            Judgment(url=newest.url, grade=2, published_at=newest.published_at, title=newest.title),
        )
        for kind, query_text in ((KIND_NEWEST, f"latest {text}"), (KIND_NEWEST_NOCUE, text)):
            queries.append(
                EvalQuery(
                    id=f"{kind}-{i:04d}",
                    text=query_text,
                    kind=kind,
                    as_of=as_of,
                    judgments=judgment,
                )
            )

    return Dataset(
        name=f"newest-in-story-n{n}-seed{seed}",
        description="Developing stories: shared headline words; the newest article is relevant.",
        created_at=as_of,
        metadata={
            "generator": "newest_in_story",
            "seed": seed,
            "requested": n,
            "developing_stories": len(developing),
            "sampled_stories": len(chosen),
            "min_size": min_size,
            "min_span_h": min_span_h,
        },
        queries=tuple(queries),
    )
