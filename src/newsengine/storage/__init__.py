"""Article storage: the source of truth. Search indexes are derived from it."""

from newsengine.storage.base import ArticleRepository
from newsengine.storage.sqlite import SQLiteArticleStore

__all__ = ["ArticleRepository", "SQLiteArticleStore"]
