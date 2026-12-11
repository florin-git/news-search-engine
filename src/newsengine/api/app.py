"""HTTP API. A thin adapter: it validates input, calls the same `Searcher` as the CLI and
the evaluation harness, and shapes the JSON response.

Each request opens its own read-only connection: SQLite connections must stay on one
thread, FastAPI runs sync endpoints on a thread pool, and opening a connection costs
well under a millisecond. Reads never block the collector (WAL mode).
"""

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import Annotated

from fastapi import FastAPI, Request
from fastapi import Query as QueryParam
from fastapi.responses import JSONResponse

from newsengine import __version__
from newsengine.api.schemas import HealthOut, SearchOut
from newsengine.search import Query
from newsengine.search.factory import SystemConfig, build_searcher
from newsengine.storage import SQLiteArticleStore

logger = logging.getLogger(__name__)

StoreOpener = Callable[[], AbstractContextManager[SQLiteArticleStore]]

MAX_QUERY_CHARS = 500
MAX_K = 100


def create_app(system: SystemConfig, open_store: StoreOpener) -> FastAPI:
    """Build the API for one search system. `open_store` gives a store per request."""
    app = FastAPI(
        title="News Search API",
        version=__version__,
        description="Search news articles; each result has a snippet and a link.",
    )

    @app.exception_handler(FileNotFoundError)
    def index_missing(request: Request, exc: FileNotFoundError) -> JSONResponse:
        logger.error("database not found: %s", exc)
        return JSONResponse(status_code=503, content={"detail": "search index not available"})

    @app.get("/health")
    def health() -> HealthOut:
        """Liveness plus index size and freshness (when the newest article was stored)."""
        with open_store() as store:
            return HealthOut(
                status="ok",
                system=system.name,
                articles=store.count(),
                last_indexed_at=store.last_indexed_at(),
            )

    @app.get("/search")
    def search(
        q: Annotated[str, QueryParam(min_length=1, max_length=MAX_QUERY_CHARS)],
        k: Annotated[int, QueryParam(ge=1, le=MAX_K)] = 10,
        as_of: Annotated[
            datetime | None,
            QueryParam(description="Only articles published up to this time (UTC if no zone)."),
        ] = None,
    ) -> SearchOut:
        """Ranked articles for `q`, with snippets and per-stage timings."""
        query = Query(text=q, k=k, as_of=_utc(as_of))
        with open_store() as store:
            response = build_searcher(system, store).search(query)
        logger.info(
            "search k=%d results=%d total_ms=%.1f", k, len(response.results), response.total_ms
        )
        return SearchOut.model_validate({**response.to_dict(), "system": system.name})

    return app


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)
