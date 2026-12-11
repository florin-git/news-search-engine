# DESIGN: News Search Engine

Living document: design choices, reasons, and status. Update it when a decision changes (see the Decision log at the end).
Last updated: 2026-12-11 · Status: ingestion and BM25 search work; evaluation next (see section 2).

---

## 1. Goal and scope
Given a free-text query, return a ranked list of relevant news articles, each with a **snippet** (best-matching passage) and a **link to the original page**.

- **Accent:** retrieval, ranking, evaluation, latency. Not crawling at scale, not UI.
- **Constraints:** CPU only (GPU optional, offline only), no LLM API, limited build time (~4h of coding), small index built over a few hours.
- **Principle:** get a simple version working end to end, then add one improvement at a time and **measure it**.

## 2. Status

| Component | Status |
|---|---|
| Project skeleton (uv, settings, CLI, lint/types/tests, CI) | **done** |
| Collector (RSS poller + page fetch + extraction) | **done** (69 feeds in `configs/feeds.toml`) |
| Storage (SQLite + FTS5 sync, repository interface) | **done** |
| v0 search: BM25 pipeline, snippets, CLI | **done** |
| API | planned |
| Dedupe / clustering | planned |
| v1 dense retrieval + RRF fusion | planned |
| v2 cross-encoder rerank | planned |
| Evaluation harness + label sets | planned |
| Time-sensitive ("latest") queries | **deferred** |
| GDELT as second source | **deferred** |

## 3. Key decisions

| # | Decision | Choice | Why | Alternatives (and why not now) |
|---|---|---|---|---|
| D1 | How news gets in | **Index fed by a poller** | Local queries are fast, rankable, reproducible. Freshness lag = poll interval. | Live fetch per query: slow, rate-limited, nothing to rank, not reproducible. Hybrid: later, as extra candidates into the same ranker. |
| D2 | Source | **RSS** (~100 feeds across sections) | Free, no auth, fast, stable fields. | GDELT: DOC API throttled us on every call; raw files are noisy and have no text. News APIs: snippets only, tiny quotas. HF CC-News dump: possible bootstrap for scale. |
| D3 | Text | **Fetch article page, extract main text** (trafilatura). RSS title/description kept as fallback | RSS gives only ~100-500 chars; we need the body to rank and to build snippets. | RSS text only: too thin. |
| D4 | Result unit | **Article** with best snippet + link out | Users read the original; republishing full text is a copyright problem. | Returning chunks: duplicates, worse UX. |
| D5 | Index size | **Small (low thousands, a few hours of polling)** | Enough to show the pipeline works. | Days of polling: not needed at this stage. Caveat: too small for strong claims on dense vs BM25. |
| D6 | Retrieval | **BM25 first, then add dense, fuse with RRF** | BM25 is a strong, cheap baseline. RRF needs no score calibration. | Dense only: weak on names and exact terms. Learned sparse (e.g. SPLADE): good next step. |
| D7 | Reranking | **Small cross-encoder on top-30, CPU** | Biggest quality gain per effort. Latency affordable on 30 docs. | LLM reranker: no API. Big cross-encoder: too slow on CPU. |
| D8 | Ranking signals | **Freshness decay, source prior, near-dup clustering** | Signals "beyond relevance" are where news ranking differs from generic search. | Learned LTR: not enough labels. |
| D9 | Evaluation | **Two label sets, no LLM judge** (see section 8) | No labels exist and no LLM API. | LLM judge: unavailable. Cross-encoder as judge: circular. |
| D10 | "Latest news" queries | **Deferred** | Needs the base pipeline first. | Planned approach in section 10. |
| D11 | Python and packaging | **Python 3.12 + uv** | Latest numpy/scipy/scikit-learn need 3.12+. torch, onnxruntime, faiss-cpu, trafilatura, sentence-transformers, fastapi all support it. uv gives a fast, locked, reproducible env. | 3.11: works but pins older numpy/scipy. 3.13/3.14: supported by most, but no gain here. |
| D12 | Search index backend | **SQLite FTS5 now**, OpenSearch later behind the `Retriever` interface | No Docker access on the dev machine, and FTS5 needs no server. Articles stay in SQLite (source of truth), the index can be rebuilt from it. | OpenSearch: better analyzers, highlighting, vectors; first choice once Docker is available. PostgreSQL as document store: drop-in later via the repository interface. |
| D13 | Collector concurrency | **Thread pool for network, one worker per host for pages, all DB writes on one thread** | Parallel across hosts, never parallel on one host; no SQLite write contention; simple to reason about. | asyncio: faster at large scale, more complex. A queue + separate fetcher workers: the scaling path (section 13). |

## 4. Stack

| Layer | Choice | Note |
|---|---|---|
| Language / env | **Python 3.12**, managed with **uv** (`uv.lock` committed) | Wide wheel support for all planned libraries. torch installed CPU-only. See D11. |
| Collector | `httpx`, `feedparser`, `trafilatura`, `urllib.robotparser` | Conditional GET (ETag/Last-Modified), per-host rate limit, robots.txt. |
| Scheduling | Simple loop / cron | A few hours of polling every 10-15 min. No Airflow. |
| Storage | **SQLite** (WAL mode) | One file, zero ops, easy to snapshot. |
| Lexical search | **SQLite FTS5** (`bm25()`, column weights: title > body) | No extra service. Hidden behind a `Retriever` interface so we can swap in Tantivy/bm25s/Vespa. |
| Dense | `sentence-transformers`, **bge-small-en-v1.5** (384-d) | CPU friendly. At this size, brute-force numpy search is enough. `faiss-cpu` (prebuilt wheels) if it grows. |
| Reranker | Cross-encoder **MiniLM** (ms-marco), ONNX/int8 as stretch | Top-30 only. |
| Dedupe | MinHash on title + lead (`datasketch`) | Gives `cluster_id`. |
| API | **FastAPI** + uvicorn | Returns per-stage timings. |
| Eval / tests | `pytest`, plain Python scripts, `pandas` | `make eval` reproduces all numbers. |
| Packaging | `Makefile`, optional Dockerfile | Docker is cut first if time is short. |

(Model names are starting points; confirm they run well on CPU before locking.)

## 5. Architecture

```
RSS feeds ──► collector ──► page fetch + extract ──► SQLite (articles, FTS5)
                                                         │
                                         dedupe/cluster ─┤
                                         embeddings ─────┘   (offline step)
                                                         │
query ─► retrieve (BM25 [+ dense]) ─► fuse (RRF) ─► rerank ─► final score ─► snippet ─► JSON
                                                              (freshness, source, cluster)
```

### Collector: one poll
1. Fetch all feeds in parallel with conditional GET (ETag / Last-Modified, so unchanged feeds cost a 304).
2. Parse items, canonicalize URLs (drop tracking params, fragments), skip URLs already stored.
3. Store new items at once as `pending` (searchable via their feed description).
4. Fetch pages of **all pending articles** (new ones and leftovers from earlier polls), newest first, one worker per host: robots.txt respected, ≥1 s between requests to a host, at most 50 pages per host per poll, host skipped for this poll after 3 non-OK pages in a row (blocked, timeout or empty extraction).
5. Extract the main text (trafilatura). Under 200 chars counts as `failed`. Each host's results are saved as soon as that host is done.

Feed failures are counted per feed (`error_count`) and never stop the poll. `newsengine collect` loops every 15 min; `--once` runs a single poll.

## 6. Data model (SQLite)
- `articles`: id, canonical_url (unique), title, body, description, source (domain), published_at, indexed_at, fetch_status (ok / blocked / failed), cluster_id, language.
- `articles_fts`: FTS5 over title + body.
- `feeds`: url, last_polled_at, etag, last_modified, error_count.
- `embeddings`: article_id, vector (added in v1).
- **Canonical URL:** strip tracking params, normalize scheme/host. Dedup key.
- **Time:** always use `published_at` from the feed (not fetch or modified time). Store `indexed_at` to measure **ingestion lag**. All times stored as UTC ISO 8601; naive datetimes are rejected.
- **Upsert rule:** one row per canonical URL. Re-seeing an item in a feed never erases a fetched body; first `published_at` and `indexed_at` win.
- **FTS sync:** triggers keep `articles_fts` in sync. It indexes the body, or the feed description until the body is fetched, so new articles are searchable at once. Tokenizer: Porter stemming + unicode folding.
- **Schema version** tracked with `PRAGMA user_version`; code refuses a newer database.

## 7. Ranking pipeline (built in layers)

| Version | Adds | Done when |
|---|---|---|
| v0 | BM25 over title+body, API, snippets | End-to-end search works, baseline metrics recorded |
| v1 | Near-dup clustering, freshness decay, dense retrieval + RRF | Each measured in the ablation table |
| v2 | Cross-encoder rerank on top-30, final score blend | Weights tuned on dev queries, reported on held-out |

- **Pipeline (`Searcher`):** retrieve (top 100) → ranking stages (none in v0) → keep top k → hydrate articles → snippets. Every stage is timed. CLI, API and evaluation share it.
- **Query parsing:** lowercase word tokens, stopwords dropped (unless the query is only stopwords), each term double-quoted and OR-ed. Quoting makes user input unable to inject FTS5 syntax; BM25 ranks docs matching more and rarer terms higher. Title weight 3× body.
- **`as_of`:** hides articles published after a given time, for reproducible evaluation on a moving index.
- **Snippet:** at query time, split the text into sentences, take windows of whole sentences up to 400 chars, pick the window covering the most distinct query terms (light stemming); ties go to the earlier window; no match → the lead. Highlighting is left to the client. No chunk index in v0.
- **Chunking:** v0 indexes whole articles (news is short). Dense embeds title + first ~256 tokens. Real passage chunks (~200 tokens, title-prefixed) only if dense results show a need. Chunk scores would aggregate to article by max.
- **API response:** `{query, took_ms, timings, results: [{title, url, source, published_at, snippet, score}]}`. Full text is never returned.

## 8. Evaluation (centerpiece)
No labels exist, so build two sets and compare them:
1. **Synthetic known-item set** (hundreds of queries): query from an article's headline/entities, with the headline removed from indexed text for that probe. Measures recall/MRR. Biased toward lexical match (stated limitation).
2. **Hand-graded set** (~30-50 queries): pool top-10 from each system variant, grade 0-2 by hand. Re-grade ~10% to measure my own consistency.

Metrics: nDCG@10, Recall@50, MRR, dedupe rate, per-stage latency p50/p95, ingestion lag, index build time and RAM.
Output: an **ablation table** (BM25 → +freshness → +dedupe → +dense/RRF → +rerank), 5-10 failure cases, and notes where the two label sets disagree.
Reproducibility: freeze a **snapshot** of the DB; queries take an `as_of` timestamp so recency scoring is deterministic.
Caveat to state: a small index limits how far results generalize.

## 9. Latency targets (CPU, to measure and report)
BM25 < 20 ms · dense (+query embedding) < 50 ms · cross-encoder on 30 docs ~100-300 ms · end-to-end p95 < ~500 ms.

## 10. Deferred: time-sensitive queries
Plan, not built yet:
- Detect time intent with rules ("latest", "today", "breaking", "this week").
- Explicit window → filter on `published_at`. Implicit → freshness boost scaled by intent strength.
- Topic-less "latest news" → rank by recency × importance (importance = number of outlets in the story cluster).
- Existing systems do the same idea (query deserves freshness; Exa/Tavily expose date filters; live crawl is an escape hatch).

## 11. Findings that shaped the design (measured 2026-12-10)
- 7 of 8 sample feeds worked. Descriptions are short (median ~80-190 chars; Guardian ~590). Only Ars Technica ships body text. Feeds hold only 10-56 items, so polling must be continuous. ETag/Last-Modified only on some.
- Article page fetch: 6 of 7 returned the page (5-16k chars of text with a naive regex); NYT returned 403. Paywalls and blocking are expected, so keep the RSS fallback and record `fetch_status`.
- GDELT DOC API throttled every request. A raw 15-min file had ~1,440 URLs from ~263 domains, noisy, no body text.
- First real poll (2026-12-11, 69 feeds): 2,371 items, 2,280 new articles, 1,106 bodies extracted (median 4,090 chars), 30 blocked, 38 failed, 1,106 left pending (per-host cap), 475 s.
  - Blocked = correct behaviour: NPR disallows us in robots.txt; NYT, Sky News, Politico return 403.
  - Washington Post pages hang until the 15 s timeout: 24 timeouts used most of the poll time. Led to two fixes: retry pending articles every poll, and count any non-OK page (not only blocks) in the per-host failure streak.
- Search v0 on 2,342 real articles: 5-9 ms end to end (BM25 3-4 ms, snippets 2-5 ms).
- Known issues: the same story from several outlets fills the top results (planned: near-dup clustering); DW links keep an RSS tracking parameter (`maca`) that canonicalization does not strip yet (fix together with a URL migration, to avoid duplicate rows).

## 12. Left out on purpose
Large-scale crawling, UI, auth, distributed serving, model training/fine-tuning, multilingual support, user personalization, Kubernetes/Terraform.

## 13. Scaling path
- **Ingestion:** more feeds, push/sitemaps instead of polling, a queue between fetchers and indexers, ingestion-lag alerts.
- **Storage / serving:** SQLite → a search engine (e.g. Vespa) with BM25 + ANN, sharded by time.
- **Ranking:** learned sparse retrieval, reranker distillation and quantization, learning-to-rank once click or label data exists.
- **Quality:** eval in CI to catch regressions, larger label sets, per-query-type metrics.

## 14. Risks and open questions
- Small index may hide differences between retrievers.
- Page fetching: paywalls, bot blocking, robots.txt, extraction quality.
- CPU latency of embeddings and reranker (measure early).
- Hand-grading takes about an hour of the budget.
- Open: exact feed list; whether to bootstrap with a historical dump; final model choices.

## 15. Decision log

| Date | Decision |
|---|---|
| 2026-12-10 | Index + poller, not live fetch (D1) |
| 2026-12-10 | RSS as the only source for now; GDELT deferred (D2) |
| 2026-12-10 | Fetch full text, return snippet + link (D3, D4) |
| 2026-12-10 | Small index, a few hours of polling (D5) |
| 2026-12-10 | "Latest" queries deferred (D10) |
| 2026-12-11 | Python 3.12 + uv, CPU-only torch, no hnswlib (D11) |
| 2026-12-11 | SQLite FTS5 as search index for now, OpenSearch later (D12) |
| 2026-12-11 | Collector: thread pool, one worker per host, single-thread DB writes (D13) |
