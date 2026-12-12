# News Search Engine

Type a query, get a ranked list of news articles, each with a snippet and a link to the original page. Articles come from about 70 English RSS feeds that the app collects itself.

Design choices, measurements and reasoning are in [DESIGN.md](DESIGN.md). Background on how search engines handle freshness, and how our choices compare, is in [docs/freshness.md](docs/freshness.md).

## Try it

Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you), `make` and internet access.

```bash
git clone <this repository> news-search-engine && cd news-search-engine
make install                 # or: uv sync --locked
uv run newsengine serve      # then open http://127.0.0.1:8000
```

No data ships with the repository: the app builds its own index when it starts.

1. It reads all feeds first (about 30 s). About 2,000 articles become searchable from their title and summary.
2. The search page opens at http://127.0.0.1:8000. The API docs are at `/docs`.
3. While it runs, it polls the feeds every 15 minutes and downloads full article texts in the background. About half arrive in the first 3-4 minutes, the rest over the next polls. Results improve as texts arrive.

Press Ctrl-C to stop. A later start reuses the index and only adds what is new. `uv run newsengine serve --no-collect` serves the existing index without using the network.

### What running it locally means
- The server listens on 127.0.0.1 only: nothing is reachable from other machines.
- While it runs, it sends requests to the news sites about every 15 minutes. It respects robots.txt, waits at least 1 s between requests to the same site, and uses conditional requests.
- Everything is stored in `data/`: the SQLite index (about 8 MB per 1,000 articles) and `data/logs/queries.jsonl`, a log of your searches used to find topics the index lacks ([details](#query-log)). Delete `data/` to start over.
- Nothing keeps running after Ctrl-C.

## How results are ranked
1. **Matching:** BM25 over title and text, with words in the title counting 3x. Stopwords and filler words ("news", "situation") are ignored, and word endings are folded ("elections" finds "election"). Words typed next to each other also count as a phrase, so "green card" ranks above articles that only mention a card. "US", "UK", "EU" and "UN" typed in capitals also match their usual forms ("U.S.", "United States", "American"...).
2. **Most words must match:** an article must contain all the query's words (for one or two words) or at least 75% of them. A query about something that is not in the index returns "No results" rather than unrelated articles.
3. **Freshness:** among relevant articles, newer ones rank a little higher. Queries with "latest", "breaking" or "today" favour recent articles strongly. "today" and "this week" also limit results to that window. Background questions ("what is", "history of") ignore age.
4. **One result per story:** when several outlets cover the same event, only one article is shown, with "N more articles on this story". For "latest ..." queries it is the newest one.

## Limitations
- **Coverage.** The app only knows what it collected: about 70 English feeds (see `configs/feeds.toml`), from what the feeds still list when you start it (usually the last one to three days) onwards. Older events and other topics find nothing. This is the price of owning the index instead of calling a web search API (see DESIGN.md, D1 and section 14).
- **Words, not meaning.** Results must share words with the query. Synonyms and paraphrases are missed, and an unrelated article that shares enough words can still appear. A dense (embedding) retriever would help; it is the next planned step.
- **Partial texts.** Some sites block downloads or are paywalled. Their articles are searchable by title and summary only, and their links may ask for a subscription. Some texts keep page boilerplate, which can show up in snippets.
- **Small scale.** Built and measured on a few thousand articles. It is not tuned for millions of articles or many users.
- **Platforms.** Tested on Linux. uv also supports macOS and Windows, but they have not been tried.
- **Evaluation blind spots.** The query sets are synthetic, built from the articles' own words, so they miss problems real queries show. Failure cases found by hand are in DESIGN.md, section 11.
- **Evaluation data.** The numbers below come from snapshots of our own index, which are not shared because they contain article text, which can be under copyright. The evaluation commands work the same on the data you collect.

## Results
Measured on a frozen snapshot (3,147 articles) with synthetic query sets. Full tables and caveats are in DESIGN.md, section 11.

| | plain BM25 | default pipeline |
|---|---|---|
| Known-item queries (595): MRR | 0.962 | 0.935 |
| "latest ..." queries (54): newest article ranked first (MRR) | 0.414 | 0.860 |
| Duplicate stories in the top 10 (known-item) | 11% | 0% |
| Search latency on known-item queries, p50 / p95 | 3.9 / 7.0 ms | 3.4 / 7.7 ms |

The default pipeline gives up a few points on finding one exact article, and in exchange shows up-to-date coverage of developing stories without duplicates.

## Developer guide
```bash
make check             # lint + type check + tests (must pass before every commit)
uv run newsengine --help
```

### Collecting news
```bash
uv run newsengine collect --once   # one poll over configs/feeds.toml
uv run newsengine collect          # poll every 15 minutes until Ctrl-C
uv run newsengine stats            # articles stored, per fetch status
uv run newsengine stories          # group articles into stories (also runs after each poll)
```
The collector respects robots.txt, waits at least 1 s between requests to the same host, and uses conditional GET for feeds. Edit `configs/feeds.toml` to change sources.

### Searching
```bash
uv run newsengine search "interest rates inflation"          # top 10 with snippets
uv run newsengine search "floods" -k 5 --json                # JSON output
uv run newsengine search "election" --as-of 2026-12-10       # only articles up to that date
uv run newsengine search "latest election news"                  # recent intent: newest coverage first
uv run newsengine search "election" --system configs/systems/bm25.toml  # plain BM25, no freshness/dedupe
```

By default results go through BM25 → **min_match** (an article must contain most of the query's words, so a query about something not in the index returns nothing instead of unrelated results) → **freshness** (newer articles get a boost; stronger for queries like "latest ...", none for "what is ...") → **dedupe** (one article per story; for "latest ..." queries, the story's newest). Each result's `features` show the signals (`bm25`, `matched`, `age_h`, `story_dups`, ...).

### HTTP API
```bash
uv run newsengine serve                          # fetch news, then open http://127.0.0.1:8000 (search page; API docs at /docs)
uv run newsengine serve --no-collect             # serve the existing index only, no network
curl "http://127.0.0.1:8000/search?q=interest+rates&k=5"
curl "http://127.0.0.1:8000/health"              # article count, last indexed time
```
`/search` takes `q`, `k` (1-100) and an optional `as_of` time. It returns ranked articles (title, link, source, time, snippet, score) and per-stage timings. The API reads the database without blocking the collector, so both can run at once.

`serve` first reads all feeds (about 30 s on first start; skipped if the index was updated within the poll interval), so search works right away on titles and summaries. It then polls every 15 minutes in the background, fetching full article texts too. Ctrl-C stops both.

#### Query log
Every search served by the API is appended to `data/logs/queries.jsonl`: time, query text, time intent, result counts, latency and when the index was last updated. Nothing about the user is stored (no IP address). It stays on your machine. Turn it off with `NEWSENGINE_QUERY_LOG=false`.
```bash
uv run newsengine queries          # share of searches with no results, most frequent empty queries
```
Queries that keep finding nothing show topics the index does not cover; adding feeds for them is the fix.

### Evaluating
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

### Configuration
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

### Project layout
```
src/newsengine/   core library (CLI and API are thin adapters over it)
  ingest/         feeds, URL canonicalization, polite HTTP, extraction, collector
  storage/        SQLite repository + FTS5 index
  querylog.py     query log (JSON Lines) and the empty-query report
  search/         retrievers, time intent, ranking stages (min_match, freshness, dedupe), snippets, Searcher
  indexing/       derived indexes: story clusters
  api/            HTTP API (FastAPI) and the search page (api/static/index.html)
  evaluation/     datasets, synthetic queries, metrics, runs, compare, pooling
configs/          feed list, system configs, hand-written eval queries
tests/            unit tests (no network) + fixtures
experiments/      one-off experiments (live RSS check)
docs/             background notes (freshness)
DESIGN.md         design decisions and status
```

## License
MIT, see [LICENSE](LICENSE).
