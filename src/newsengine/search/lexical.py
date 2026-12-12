"""BM25 retrieval with SQLite FTS5."""

import sqlite3
from collections.abc import Sequence

from newsengine.models import iso_utc
from newsengine.search.base import Candidate, Query
from newsengine.search.terms import search_terms


def build_match_expression(text: str) -> str | None:
    """Turn free text into a safe FTS5 MATCH expression, or None if nothing to search.

    Every form of every term (see `terms.search_terms`) and every adjacent-word phrase is
    double-quoted, so user input can never inject FTS5 syntax (AND, NEAR, column filters,
    `*`, unbalanced quotes...); forms come from word tokens or fixed acronym lists. All
    are OR-ed: BM25 ranks documents matching more (and rarer) terms higher, and a phrase
    match adds to the score of the words it contains. FTS5 applies the index tokenizer
    (Porter stemming) to quoted strings too, so "elections" matches "election".
    """
    parsed = search_terms(text)
    parts = list(dict.fromkeys([*parsed.forms(), *parsed.phrases]))
    if not parts:
        return None
    return " OR ".join(f'"{part}"' for part in parts)


class FTS5Retriever:
    """`Retriever` over the `articles_fts` table. `title_weight` boosts title matches."""

    name = "bm25"

    def __init__(self, connection: sqlite3.Connection, title_weight: float = 3.0) -> None:
        self._conn = connection
        self._title_weight = title_weight

    def retrieve(self, query: Query, limit: int) -> list[Candidate]:
        expression = build_match_expression(query.text)
        if expression is None:
            return []

        # bm25() returns lower-is-better negative numbers; negate so higher = better.
        sql = (
            "SELECT articles_fts.rowid AS id, -bm25(articles_fts, ?, 1.0) AS score "
            "FROM articles_fts JOIN articles ON articles.id = articles_fts.rowid "
            "WHERE articles_fts MATCH ?"
        )
        params: list[object] = [self._title_weight, expression]
        if query.as_of is not None:
            sql += " AND articles.published_at <= ?"
            params.append(iso_utc(query.as_of))
        sql += " ORDER BY score DESC, articles.published_at DESC LIMIT ?"
        params.append(limit)

        return [
            Candidate(article_id=row[0], score=row[1], features={self.name: row[1]})
            for row in self._conn.execute(sql, params)
        ]


def matched_term_counts(
    connection: sqlite3.Connection,
    terms: Sequence[Sequence[str]],
    article_ids: Sequence[int],
) -> dict[int, int]:
    """How many of `terms` each article contains (title or text).

    A term is a group of alternative forms ("US" = "us", "u s", "united states", ...):
    an article contains it if it contains any form. Uses the same FTS5 index and
    tokenizer as retrieval, so stemming agrees with it. Articles matching no term are
    left out. Filtering ids in Python is ~20x faster than a `rowid IN (...)` clause,
    which FTS5 does not use as an index.
    """
    wanted = set(article_ids)
    counts: dict[int, int] = {}
    sql = "SELECT rowid FROM articles_fts WHERE articles_fts MATCH ?"
    for forms in terms:
        expression = " OR ".join(f'"{form}"' for form in dict.fromkeys(forms))
        for (article_id,) in connection.execute(sql, (expression,)):
            if article_id in wanted:
                counts[article_id] = counts.get(article_id, 0) + 1
    return counts
