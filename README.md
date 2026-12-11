# News Search Engine

Search news articles collected from RSS feeds. Results are ranked articles, each with a snippet and a link to the original page.

Design choices, status and reasoning live in [DESIGN.md](DESIGN.md).

> Status: early development. Ingestion and BM25 search work; evaluation comes next (see DESIGN.md, section 2).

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
```
The collector respects robots.txt, waits at least 1 s between requests to the same host, and uses conditional GET for feeds. Edit `configs/feeds.toml` to change sources.

## Searching
```bash
uv run newsengine search "interest rates inflation"          # top 10 with snippets
uv run newsengine search "floods" -k 5 --json                # JSON output
uv run newsengine search "election" --as-of 2026-12-10       # only articles up to that date
```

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

All settings are in `src/newsengine/config.py`.

## Project layout
```
src/newsengine/   core library (CLI and API are thin adapters over it)
  ingest/         feeds, URL canonicalization, polite HTTP, extraction, collector
  storage/        SQLite repository + FTS5 index
  search/         retrievers, ranking stages, snippets, Searcher pipeline
configs/          feed list
tests/            unit tests (no network) + fixtures
DESIGN.md         design decisions and status
```

## License
MIT, see [LICENSE](LICENSE).
