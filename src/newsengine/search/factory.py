"""Wire a `Searcher` from settings."""

from newsengine.config import Settings
from newsengine.search.lexical import FTS5Retriever
from newsengine.search.searcher import Searcher
from newsengine.storage import SQLiteArticleStore


def build_searcher(settings: Settings, store: SQLiteArticleStore) -> Searcher:
    """v0 system: BM25 only, no ranking stages."""
    retriever = FTS5Retriever(store.connection, title_weight=settings.title_weight)
    return Searcher(
        retriever,
        store,
        candidate_limit=settings.candidate_limit,
        snippet_chars=settings.snippet_chars,
    )
