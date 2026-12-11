# News Search Engine

Search news articles collected from RSS feeds. Results are ranked articles, each with a snippet and a link to the original page.

Design choices, status and reasoning live in [DESIGN.md](DESIGN.md).

> Status: early development. Only the project skeleton exists so far.

## Requirements
- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you)
- `make`

## Quick start
```bash
make install           # create .venv and install locked dependencies
uv run newsengine --help
make check             # lint + type check + tests
```

## Configuration
Settings are read from environment variables prefixed with `NEWSENGINE_`, or from a `.env` file.

| Variable | Default | Meaning |
|---|---|---|
| `NEWSENGINE_DATA_DIR` | `data` | Where the database and indexes are stored |
| `NEWSENGINE_DB_FILENAME` | `news.db` | SQLite file name inside the data dir |
| `NEWSENGINE_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

## Project layout
```
src/newsengine/   core library (CLI and API are thin adapters over it)
tests/            unit tests, no network
DESIGN.md         design decisions and status
```

## License
MIT, see [LICENSE](LICENSE).
