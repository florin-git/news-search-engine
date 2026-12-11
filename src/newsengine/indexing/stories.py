"""Story clustering: group articles that report the same event, across outlets.

Each article is compared with earlier articles (by publication time) that share some
of its most distinctive words. It joins the story of the most similar one if the
TF-IDF cosine of their title + lead is at least `threshold` and they were published
within `window_h` hours of each other; otherwise it starts a new story. A story id is
the id of its first article.

Choices (measured on real data, see DESIGN.md):
- title + lead, not the full body: outlets agree on the facts up front, bodies drift;
- title words count twice: headlines name the event;
- threshold 0.5: precision first. A wrong merge hides a relevant article from the
  results, a missed merge only shows one duplicate more;
- link to the single best earlier match (greedy, time order): deterministic and cheap.
  Time windows stop long chains of loosely related stories.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from newsengine.models import Article
from newsengine.search.text import STOPWORDS, light_stem, tokenize
from newsengine.storage import ArticleRepository, StoryStore

Vector = dict[str, float]


@dataclass(frozen=True, slots=True)
class StoryConfig:
    threshold: float = 0.5
    window_h: float = 72.0
    lead_chars: int = 300
    title_weight: int = 2
    probe_terms: int = 8  # look for earlier articles sharing one of these top terms


def story_terms(article: Article, config: StoryConfig = StoryConfig()) -> list[str]:
    """Light-stemmed content words of the title (repeated) and the lead."""
    lead = article.description or article.body[: config.lead_chars]
    title = _content(article.title)
    return title * config.title_weight + _content(lead)


def _content(text: str) -> list[str]:
    return [
        light_stem(t)
        for t in tokenize(text)
        if t not in STOPWORDS and len(t) > 2 and not t.isdigit()
    ]


def tfidf_vectors(term_lists: dict[int, list[str]]) -> dict[int, Vector]:
    """Unit-length TF-IDF vectors. Terms seen in a single article are dropped
    (they cannot link two articles)."""
    df: Counter[str] = Counter(t for terms in term_lists.values() for t in set(terms))
    n = len(term_lists)
    vectors = {}
    for article_id, terms in term_lists.items():
        weights = {t: c * math.log(n / df[t]) for t, c in Counter(terms).items() if df[t] > 1}
        norm = math.sqrt(sum(w * w for w in weights.values())) or 1.0
        vectors[article_id] = {t: w / norm for t, w in weights.items()}
    return vectors


def cosine(a: Vector, b: Vector) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(w * b.get(t, 0.0) for t, w in a.items())


def assign_stories(
    articles: Iterable[Article], config: StoryConfig = StoryConfig()
) -> dict[int, int]:
    """Map every article id to a story id (the id of the story's first article)."""
    ordered = sorted(articles, key=lambda a: (a.published_at, _id(a)))
    vectors = tfidf_vectors({_id(a): story_terms(a, config) for a in ordered})
    window_s = config.window_h * 3600

    story: dict[int, int] = {}
    published = {_id(a): a.published_at for a in ordered}
    postings: dict[str, list[int]] = defaultdict(list)  # term -> earlier article ids
    for article in ordered:
        article_id = _id(article)
        vector = vectors[article_id]
        match = _best_match(article_id, vector, vectors, postings, published, window_s, config)
        story[article_id] = story[match] if match is not None else article_id
        for term in vector:
            postings[term].append(article_id)
    return story


def _best_match(
    article_id: int,
    vector: Vector,
    vectors: dict[int, Vector],
    postings: dict[str, list[int]],
    published: dict[int, datetime],
    window_s: float,
    config: StoryConfig,
) -> int | None:
    probe = sorted(vector, key=lambda t: (-vector[t], t))[: config.probe_terms]
    candidates = {other for term in probe for other in postings.get(term, ())}
    best_id, best_sim = None, 0.0
    for other in sorted(candidates):  # sorted: ties go to the earliest id
        if abs((published[article_id] - published[other]).total_seconds()) > window_s:
            continue
        sim = cosine(vector, vectors[other])
        if sim >= config.threshold and sim > best_sim:
            best_id, best_sim = other, sim
    return best_id


def story_sizes(stories: dict[int, int]) -> Counter[int]:
    """Number of articles per story id."""
    return Counter(stories.values())


def _id(article: Article) -> int:
    if article.id is None:
        raise ValueError(f"article without id: {article.url}")
    return article.id


def summarize(stories: dict[int, int]) -> dict[str, int]:
    """Counts for logs and the CLI."""
    sizes = story_sizes(stories)
    multi = [n for n in sizes.values() if n > 1]
    return {
        "articles": len(stories),
        "stories": len(sizes),
        "multi_article_stories": len(multi),
        "articles_in_multi": sum(multi),
        "largest": max(sizes.values(), default=0),
    }


class StoryIndexStore(ArticleRepository, StoryStore, Protocol):
    """What `rebuild_stories` needs: read articles, write stories."""


def rebuild_stories(store: StoryIndexStore, config: StoryConfig = StoryConfig()) -> dict[str, int]:
    """Recompute stories for every stored article and save them. Returns `summarize`.

    A full rebuild is simple and deterministic, and takes about a second for a few
    thousand articles. At a larger scale it would become incremental (DESIGN.md, 13).
    """
    stories = assign_stories(store.iter_articles(), config)
    store.replace_stories(stories)
    return summarize(stories)
