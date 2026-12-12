# News Search Engine

Search news articles collected from RSS feeds. Results are ranked articles, each with a snippet and a link to the original page.

Design choices, status and reasoning live in [DESIGN.md](DESIGN.md).

> Status: early development. Ingestion, BM25 search with minimum term match, freshness and story dedupe, the evaluation harness and the HTTP API work (see DESIGN.md, section 2).

## Requirements
- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you)
- `make`

## Quick start
```bash
make install           # create .venv and install locked dependencies
uv run newsengine --help
make check             # lint + type check + tests
```

## Collecting news
```bash
uv run newsengine collect --once   # one poll over configs/feeds.toml
uv run newsengine collect          # poll every 15 minutes until Ctrl-C
uv run newsengine stats            # articles stored, per fetch status
uv run newsengine stories          # group articles into stories (also runs after each poll)
```
The collector respects robots.txt, waits at least 1 s between requests to the same host, and uses conditional GET for feeds. Edit `configs/feeds.toml` to change sources.

## Searching
```bash
uv run newsengine search "interest rates inflation"          # top 10 with snippets
uv run newsengine search "floods" -k 5 --json                # JSON output
uv run newsengine search "election" --as-of 2026-12-10       # only articles up to that date
uv run newsengine search "latest election news"                  # recent intent: newest coverage first
uv run newsengine search "election" --system configs/systems/bm25.toml  # plain BM25, no freshness/dedupe
```

By default results go through BM25 → **min_match** (an article must contain most of the query's words, so a query about something not in the index returns nothing instead of unrelated results) → **freshness** (newer articles get a boost; stronger for queries like "latest ...", none for "what is ...") → **dedupe** (one article per story; for "latest ..." queries, the story's newest). Each result's `features` show the signals (`bm25`, `matched`, `age_h`, `story_dups`, ...).

## HTTP API
```bash
uv run newsengine serve                          # fetch news, then open http://127.0.0.1:8000 (search page; API docs at /docs)
uv run newsengine serve --no-collect             # serve the existing index only, no network
curl "http://127.0.0.1:8000/search?q=interest+rates&k=5"
curl "http://127.0.0.1:8000/health"              # article count, last indexed time
```
`/search` takes `q`, `k` (1-100) and an optional `as_of` time. It returns ranked articles (title, link, source, time, snippet, score) and per-stage timings. The API reads the database without blocking the collector, so both can run at once.

`serve` first reads all feeds (about 30 s on first start; skipped if the index was updated within the poll interval), so search works right away on titles and summaries. It then polls every 15 minutes in the background, fetching full article texts too. Ctrl-C stops both.

### Query log
Every search served by the API is appended to `data/logs/queries.jsonl`: time, query text, time intent, result counts, latency and when the index was last updated. Nothing about the user is stored (no IP address). It stays on your machine. Turn it off with `NEWSENGINE_QUERY_LOG=false`.
```bash
uv run newsengine queries          # share of searches with no results, most frequent empty queries
```
Queries that keep finding nothing show topics the index does not cover; adding feeds for them is the fix.

## Evaluating
Evaluation runs on a frozen copy of the database, so numbers are reproducible while the collector keeps running.
```bash
uv run newsengine snapshot                                    # -> data/snapshots/news-<time>.db
uv run newsengine eval generate --db data/snapshots/X.db      # synthetic known-item queries -> data/eval/
uv run newsengine eval generate --db data/snapshots/X.db --kind newest-in-story   # freshness queries
make eval DB=data/snapshots/X.db DATASET=data/eval/Y.json     # run every system, print a table
uv run newsengine eval compare data/runs/A.json data/runs/B.json --kind known_item_body
```
A system is a TOML file in `configs/systems/`; the first one is the baseline and the table shows deltas against it. Each run writes `data/runs/<id>.json` with the config, snapshot fingerprint, metrics and per-query rankings.

Hand-graded queries: write a dataset with only query ids and texts (see `configs/eval/hand-queries.json`), then
```bash
uv run newsengine eval pool --db data/snapshots/X.db --dataset data/eval/hand.json \
  --system configs/systems/bm25.toml --system configs/systems/bm25-title1.toml
```
fills in the top results of every system with `"grade": null`. Set each grade (0 not relevant, 1 related, 2 relevant, 3 best answer) and run `make eval` on it.

Network tests are skipped by default. Run them with `uv run pytest -m integration`.

## Configuration
Settings are read from environment variables prefixed with `NEWSENGINE_`, or from a `.env` file.

| Variable | Default | Meaning |
|---|---|---|
| `NEWSENGINE_DATA_DIR` | `data` | Where the database and indexes are stored |
| `NEWSENGINE_DB_FILENAME` | `news.db` | SQLite file name inside the data dir |
| `NEWSENGINE_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `NEWSENGINE_FEEDS_FILE` | `configs/feeds.toml` | Feed list |
| `NEWSENGINE_POLL_INTERVAL_MIN` | `15` | Minutes between polls |
| `NEWSENGINE_PER_HOST_DELAY_S` | `1.0` | Minimum seconds between requests to one host |
| `NEWSENGINE_MAX_PAGES_PER_HOST` | `50` | Page fetches per host per poll |
| `NEWSENGINE_TITLE_WEIGHT` | `3.0` | BM25 weight of the title vs the body |
| `NEWSENGINE_SNIPPET_CHARS` | `400` | Maximum snippet length |
| `NEWSENGINE_STORY_THRESHOLD` | `0.5` | Minimum similarity for two articles to be the same story |
| `NEWSENGINE_STORY_WINDOW_H` | `72` | Maximum hours between articles of one story |
| `NEWSENGINE_SEARCH_STAGES` | `["min_match", "freshness", "dedupe"]` | Ranking stages of the default system (`[]` = plain BM25) |
| `NEWSENGINE_SYSTEM_FILE` | none | System config used by `search` and `serve` (e.g. `configs/systems/bm25.toml`) |
| `NEWSENGINE_API_HOST` | `127.0.0.1` | API bind address |
| `NEWSENGINE_API_PORT` | `8000` | API port |
| `NEWSENGINE_QUERY_LOG` | `true` | Record searches served by the API in `data/logs/queries.jsonl` |

All settings are in `src/newsengine/config.py`.

## Project layout
```
src/newsengine/   core library (CLI and API are thin adapters over it)
  ingest/         feeds, URL canonicalization, polite HTTP, extraction, collector
  storage/        SQLite repository + FTS5 index
  querylog.py     query log (JSON Lines) and the empty-query report
  search/         retrievers, time intent, ranking stages (min_match, freshness, dedupe), snippets, Searcher
  indexing/       derived indexes: story clusters
  api/            HTTP API (FastAPI)
  evaluation/     datasets, synthetic queries, metrics, runs, compare, pooling
configs/          feed list, system configs, hand-written eval queries
tests/            unit tests (no network) + fixtures
DESIGN.md         design decisions and status
```

## License
MIT, see [LICENSE](LICENSE).
