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
from importlib.resources import files
from typing import Annotated

from fastapi import FastAPI, Request
from fastapi import Query as QueryParam
from fastapi.responses import HTMLResponse, JSONResponse

from newsengine import __version__
from newsengine.api.schemas import HealthOut, SearchOut
from newsengine.querylog import NullQueryLog, QueryLog, QueryRecord, intent_of
from newsengine.search import Query
from newsengine.search.factory import SystemConfig, build_searcher
from newsengine.search.searcher import SearchResponse
from newsengine.storage import SQLiteArticleStore

logger = logging.getLogger(__name__)

StoreOpener = Callable[[], AbstractContextManager[SQLiteArticleStore]]

MAX_QUERY_CHARS = 500
MAX_K = 100
SEARCH_PAGE = "static/index.html"  # a single page calling /search; no build step


def create_app(
    system: SystemConfig,
    open_store: StoreOpener,
    query_log: QueryLog | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    """Build the API for one search system. `open_store` gives a store per request;
    every search served is recorded in `query_log` (nothing is recorded if None)."""
    log = query_log or NullQueryLog()
    app = FastAPI(
        title="News Search API",
        version=__version__,
        description="Search news articles; each result has a snippet and a link.",
    )

    @app.exception_handler(FileNotFoundError)
    def index_missing(request: Request, exc: FileNotFoundError) -> JSONResponse:
        logger.error("database not found: %s", exc)
        return JSONResponse(status_code=503, content={"detail": "search index not available"})

    page = files("newsengine.api").joinpath(SEARCH_PAGE).read_text(encoding="utf-8")

    @app.get("/", include_in_schema=False)
    def search_page() -> HTMLResponse:
        """The search page: a box and a list of results with links."""
        return HTMLResponse(page)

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
            last_indexed_at = store.last_indexed_at()
        log.record(_record(response, clock(), last_indexed_at))
        logger.info(
            "search k=%d results=%d total_ms=%.1f", k, len(response.results), response.total_ms
        )
        return SearchOut.model_validate({**response.to_dict(), "system": system.name})

    return app


def _record(
    response: SearchResponse, at: datetime, last_indexed_at: datetime | None
) -> QueryRecord:
    return QueryRecord(
        at=at,
        query=response.query.text,
        intent=intent_of(response.query.text),
        k=response.query.k,
        results=len(response.results),
        candidates=response.candidates,
        matched=response.stage_counts.get("min_match"),
        total_ms=round(response.total_ms, 2),
        last_indexed_at=last_indexed_at,
    )


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)
