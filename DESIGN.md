# DESIGN: News Search Engine

Living document: design choices, reasons, and status. Update it when a decision changes (see the Decision log at the end).
Last updated: 2026-12-12 · Status: first version complete for local use: collection, BM25 search with minimum term match, freshness and story dedupe, evaluation harness, HTTP API, search page, query log. Next steps: dense retrieval and reranking, once labels exist (see section 2).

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
| Collector (RSS poller + page fetch + extraction) | **done** (70 feeds in `configs/feeds.toml`) |
| Storage (SQLite + FTS5 sync, repository interface) | **done** |
| v0 search: BM25 pipeline, snippets, CLI | **done** |
| HTTP API (FastAPI): `/search`, `/health`, `newsengine serve` | **done** |
| Story clustering + `dedupe` stage | **done** |
| Time intent + freshness stage | **done** |
| Minimum term match (`min_match`); default pipeline = BM25 → min_match → freshness → dedupe | **done** |
| Query log (JSON Lines) + `queries` report of searches with no results | **done** |
| `serve` = first feed read, then API + background collection (one command for a local demo) | **done** |
| Search page at `/` (one static HTML file, plain JS calling `/search`) | **done** |
| Live RSS check for recent-intent queries on a stale index | measured (experiment), not built: continuous collection keeps the index fresh enough |
| v1 dense retrieval + RRF fusion | planned |
| v2 cross-encoder rerank | planned |
| Evaluation harness: snapshots, synthetic set, runs, compare, pooling | **done** |
| Hand-graded query set | queries drafted and pooled; grading not done (synthetic sets used instead) |
| Time-sensitive ("latest") queries | **done** (time intent + freshness, section 10); topic-less "latest news" still open |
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
| D10 | "Latest news" queries | **Partly built** (D17): time intent, freshness, newest-per-story. Topic-less "latest news" and the live RSS check still open | Needed the base pipeline and stories first. | See section 10. |
| D11 | Python and packaging | **Python 3.12 + uv** | Latest numpy/scipy/scikit-learn need 3.12+. torch, onnxruntime, faiss-cpu, trafilatura, sentence-transformers, fastapi all support it. uv gives a fast, locked, reproducible env. | 3.11: works but pins older numpy/scipy. 3.13/3.14: supported by most, but no gain here. |
| D12 | Search index backend | **SQLite FTS5 now**, OpenSearch later behind the `Retriever` interface | No Docker access on the dev machine, and FTS5 needs no server. Articles stay in SQLite (source of truth), the index can be rebuilt from it. | OpenSearch: better analyzers, highlighting, vectors; first choice once Docker is available. PostgreSQL as document store: drop-in later via the repository interface. |
| D13 | Collector concurrency | **Thread pool for network, one worker per host for pages, all DB writes on one thread** | Parallel across hosts, never parallel on one host; no SQLite write contention; simple to reason about. | asyncio: faster at large scale, more complex. A queue + separate fetcher workers: the scaling path (section 13). |
| D14 | Evaluation harness | **Frozen SQLite snapshot + JSON datasets + one JSON file per run + Markdown compare table** | Plain files are diffable and easy to read; the same `Searcher` as the API is evaluated; fingerprints of data and dataset make runs comparable or flag them. | MLflow / W&B: a server or account for a few runs. pandas: not needed for a table of means. `ranx`/`pytrec_eval`: fine, but the metrics are ~50 lines and tested. |
| D15 | API | **FastAPI, sync endpoints, one read-only SQLite connection per request**; typed response models; no auth/CORS yet | FastAPI gives validation and OpenAPI docs for a future UI. SQLite connections are bound to one thread and opening one costs well under 1 ms, so per request is simplest and safe; WAL keeps reads from blocking the collector. | A shared connection with a lock: serializes requests. Async endpoints: SQLite calls would block the event loop. A connection pool: not needed at this load. |
| D16 | Story clustering | **TF-IDF cosine on title (×2) + lead, greedy in time order: join the story of the most similar earlier article if cosine ≥ 0.5 and within 72 h. Full rebuild after each poll into a separate `stories` table. `dedupe` stage keeps the best-ranked article per story** | No labels or models needed, ~1 s for 2.5k articles, deterministic. Threshold chosen by reading pairs at each similarity band: ≥ 0.5 is almost always the same event; 0.4-0.5 mixes in same-topic stories. Precision first: a wrong merge hides a relevant article. | MinHash: finds near-identical text only, misses the same event rewritten by another outlet. Embeddings: better recall on paraphrased headlines; reuse them once dense retrieval exists. Batch clustering (HDBSCAN, agglomerative): no natural incremental form, harder to explain. |
| D17 | Freshness | **Rule-based time intent (recent / neutral / evergreen, plus explicit windows). Stage: score × ((1 − w) + w · 0.5^(age / half-life)), age at `as_of` or now. w = 0.2, half-life 72 h for neutral queries; 0.4 and 24 h for recent intent; 0 for evergreen. Time cues are removed from the search terms. For recent intent, `dedupe` shows the story's newest candidate. Default pipeline (with D18): BM25 → min_match → freshness → dedupe** | Multiplying keeps relevance in charge: an old article keeps at least 1 − w of its score. Rules need no query logs and are easy to read. Weights picked on the newest-in-story and known-item sets (section 11): stronger neutral freshness finds more up-to-date articles but costs known-item precision. | Learned intent classifier and learning-to-rank on age: need logs or labels. Hard date filter for every query: hides relevant background. Additive recency bonus: depends on the scale of BM25 scores. |
| D18 | Queries with no good match | **`min_match` stage: an article must contain most of the query's topic terms (all of them up to 2 terms, else floor(75 %)), counted with the FTS5 index so stemming agrees with retrieval. It may return nothing** | BM25 over OR-ed terms returns something as soon as one word matches, so a query about something we never indexed shows unrelated results, which looks like bad ranking. An empty list is honest. Same rule as Elasticsearch's `minimum_should_match: "2<75%"`. No loss on known-item queries, one arguable loss on newest-in-story (section 11), and it is faster (later stages see fewer candidates). | A BM25 score threshold: scores are not comparable across queries. AND of all terms: empties real questions and longer queries (4 of 32 hand queries). A semantic check (dense similarity or reranker score): better, but needs the dense step first. |
| D19 | Query log | **The API appends one JSON line per search to `data/logs/queries.jsonl` (time, query, intent, k, results, candidates, left after `min_match`, latency, `last_indexed_at`), behind a `QueryLog` interface. No user data. `newsengine queries` reports the share of searches with no results and the most frequent empty queries, grouped by normalized topic terms. On by default, `NEWSENGINE_QUERY_LOG=false` turns it off** | The share of zero-result searches is a standard search metric and the cheapest way to find coverage gaps. All queries are logged, not only empty ones, so the share can be computed. `last_indexed_at` tells "not covered" from "index was behind". A file keeps writes away from the read-only news database and is easy to inspect. Only the API logs: CLI searches and evaluation are not user traffic. | Log only empty queries: no rate, no weak-result view. A table in the news database: the API opens it read-only and would compete with the collector for writes. Acting on the log automatically: see section 13. |
| D20 | Delivery | **Local only: the repo, no shared data, no hosted server, no login. `newsengine serve` reads all feeds first (feeds only, ~30 s on first start: ~2,250 searchable articles), then serves on 127.0.0.1 while a background thread polls every 15 min (pages included). `--no-collect` serves the existing index** | Nothing is exposed and nobody needs an account. The collected article text cannot be redistributed, so each install builds its own index. Reading feeds without pages makes the first start short; full texts follow within minutes. Search never waits for a poll (reads and writes are decoupled, D15); the live RSS check is not needed while collection runs. | A hosted server: uptime, exposure and cost. Sharing our index: copyright of article text. Polling when someone opens the page: slow first search, load on publishers tied to traffic. Two processes (collector + API): one command is simpler for a tester. |
| D21 | Query parsing | **Acronyms in capitals (US, UK, EU, UN) expand to their usual forms as one term; filler words ("news", "situation") are not search terms; adjacent query words also search as a phrase** | Found by trying real queries, which the synthetic sets cannot contain: "US" was lowercased into the stopword "us", so "US election" searched only `election`; "situation" and "news" had to appear in articles; "green card" matched any "card". The phrase boost is the usual fix for split compounds (Elasticsearch `match_phrase` boost, Lucene shingles). | Acronym forms only as a filter: worse, since "us" also matches the pronoun and lets almost anything through. A full synonym list or entity linking: more coverage, much more work; "president of the US" = Trump needs world knowledge (dense retrieval or a language model). |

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
| Dedupe | Own TF-IDF + inverted index (pure Python) | Gives a story id per article. See D16. |
| API | **FastAPI** + uvicorn | Returns per-stage timings. Docs at `/docs`. See D15. |
| Eval / tests | `pytest`; own metrics module, JSON datasets and run files | `newsengine eval ...` and `make eval` reproduce all numbers. See D14. |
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
- `articles`: id, canonical_url (unique), title, body, description, source (domain), published_at, indexed_at, fetch_status (ok / blocked / failed), language.
- `stories`: article_id → story_id (id of the story's first article). Derived from `articles`, rebuilt after each poll (`newsengine stories`).
- `articles_fts`: FTS5 over title + body.
- `feeds`: url, last_polled_at, etag, last_modified, error_count.
- `embeddings`: article_id, vector (added in v1).
- **Canonical URL:** strip tracking params, normalize scheme/host. Dedup key.
- **Time:** always use `published_at` from the feed (not fetch or modified time). Store `indexed_at` to measure **ingestion lag**. All times stored as UTC ISO 8601; naive datetimes are rejected.
- **Upsert rule:** one row per canonical URL. Re-seeing an item in a feed never erases a fetched body; first `published_at` and `indexed_at` win.
- **FTS sync:** triggers keep `articles_fts` in sync. It indexes the body, or the feed description until the body is fetched, so new articles are searchable at once. Tokenizer: Porter stemming + unicode folding.
- **Schema version** tracked with `PRAGMA user_version`; code refuses a newer database. v2 added `stories`; changes so far only add tables, so an older file upgrades when opened for writing. Old read-only snapshots have no stories: story metrics are then empty and the `dedupe` stage refuses to run.

## 7. Ranking pipeline (built in layers)

| Version | Adds | Done when |
|---|---|---|
| v0 | BM25 over title+body, API, snippets | End-to-end search works, baseline metrics recorded |
| v1 | Near-dup clustering, freshness decay, dense retrieval + RRF | Each measured in the ablation table |
| v2 | Cross-encoder rerank on top-30, final score blend | Weights tuned on dev queries, reported on held-out |

- **Pipeline (`Searcher`):** retrieve (top 100) → ranking stages (listed in the system file; default `min_match`, `freshness`, `dedupe`) → keep top k → hydrate articles → snippets. Every stage is timed. CLI, API and evaluation share it.
- **Query parsing** (`terms.py`, D21): lowercase word tokens; stopwords, recent-time cues ("latest", "today") and filler words ("news", "situation") dropped, unless nothing else is left. Acronyms typed in capitals or with dots ("US", "U.S.", "UK", "EU", "UN") become one term with several forms ("US" = us, u s, usa, united states, america, american); lowercase "us" stays a stopword. Adjacent topic words also form a phrase ("green card"). Every form and phrase is double-quoted and OR-ed, so user input cannot inject FTS5 syntax; BM25 ranks docs matching more and rarer terms higher, and a phrase match adds to the score. Title weight 3x body. `min_match` counts a term once if any of its forms matches.
- **Time intent** (`time_intent.py`): recent if the query has a cue like "latest", "breaking", "today" (some cues also set a window: "today" 24 h, "this week" 7 days); evergreen for "what is", "how does", "history of", ...; else neutral. Recent wins when both appear.
- **`min_match` stage:** see D18. Drops candidates containing too few of the query's topic terms (time cues and stopwords do not count), so out-of-index queries return little or nothing. Adds feature `matched` (share of topic terms found). Runs first, so later stages work on fewer candidates.
- **Freshness stage:** see D17. Adds features `age_h` and `freshness` (the decay). An explicit window drops older candidates unless none would remain. Runs before `dedupe`, so story order already reflects age.
- **Stories and `dedupe`:** see D16. The stage groups candidates by story and keeps one per story at the rank of its best candidate. The article shown is that best one, or the story's newest candidate for recent-intent queries (feature `story_newest`). Kept results carry `story_dups` (duplicates collapsed among the candidates) and `story_size` (articles in the story: how widely it is covered, a future importance signal). A UI can show "+N more outlets".
- **`as_of`:** hides articles published after a given time, for reproducible evaluation on a moving index.
- **Snippet:** at query time, split the text into sentences, take windows of whole sentences up to 400 chars, pick the window covering the most distinct query terms (light stemming); ties go to the earlier window; no match → the lead. Highlighting is left to the client. No chunk index in v0.
- **Chunking:** v0 indexes whole articles (news is short). Dense embeds title + first ~256 tokens. Real passage chunks (~200 tokens, title-prefixed) only if dense results show a need. Chunk scores would aggregate to article by max.
- **Search page:** `GET /` serves one static HTML file (no build step, no external resources) with a search box and up to 10 results: title linking to the original, source, age, "N more articles on this story" (from `story_size`), snippet. The query is kept in the URL (`/?q=...`), so a search can be shared or reloaded. It shows no index status; limitations are in the README.
- **API:** `GET /search?q=&k=&as_of=` → `{query, k, as_of, system, candidates, timings_ms, total_ms, results: [{rank, title, url, source, published_at, snippet, score, features}]}`. Full text is never returned. `GET /health` → article count and `last_indexed_at` (how fresh the index is). Invalid input → 422, missing database → 503. The system served is chosen by `NEWSENGINE_SYSTEM_FILE` or `--system`.

## 8. Evaluation (centerpiece)
No labels exist, so build two sets and compare them:
1. **Synthetic known-item set** (hundreds of queries, `eval generate`): sample articles with a fetched body (≥500 chars, published before `as_of`) and write two queries per article; the article itself is the only relevant document (grade 2).
   - `known_item_title`: up to 6 content words of the headline. A sanity check: BM25 should be near perfect.
   - `known_item_body`: the 4 body words with the highest TF-IDF that are not in the headline (df ≥ 2, to skip typos). Closer to "I remember what the story was about".
   - Limits: only the source article counts, so the same story from another outlet is a miss; queries are bags of rare words, which favours lexical retrieval.
2. **Hand-graded set** (~30-50 queries): write realistic queries, pool the top 10 of every system (`eval pool`), grade each result by hand. Re-grade ~10% to measure my own consistency.
   - Grades: 0 not relevant · 1 related (same topic, not what was asked) · 2 relevant · 3 the best answer (main story, recent, complete).
3. **Newest-in-story set** (`eval generate --kind newest-in-story`): developing stories (≥ 3 articles over ≥ 6 h before `as_of`); query = words shared by their headlines; the newest article is the only relevant one. Each story gives two queries: with a "latest" cue (`newest_in_story`) and without (`newest_in_story_nocue`). Plain MRR = "is the up-to-date article first?", `mrr_story` = "was the story found?". Limits: assumes the newest article is the best answer (clearly true with "latest", debatable without); inherits clustering errors; only measures staleness *within* a story.
   - Pooling keeps existing grades, so adding a system only asks for its new documents. `judged@10` in the results shows when a system returns many unjudged documents (pool again).

**Time is recorded everywhere**, so "latest" queries (section 10) can be evaluated later with the same files:
- each query has `as_of` (when it is asked; search hides later articles). Synthetic and pooled queries use the snapshot's last indexed time;
- each judgment and each ranked result keeps the article's `published_at`;
- `age_h@10` = median age of the top 10 at `as_of`, in hours. Today it is only reported; a freshness stage will be judged on it.

**Metrics:** nDCG@10 (exponential gain), Recall@10, Recall@50, MRR, judged@10, age_h@10, and two story-level ones (need a snapshot with stories): `mrr_story` (a result counts if its story holds a relevant judged article: fair to `dedupe`, which may show another outlet's copy of the target) and `dup@10` (share of the top 10 repeating a story already shown); latency p50/p95 (5 warm-up queries first). Per query kind and overall. Queries without any relevant judgment are skipped and counted.

**Reproducibility:**
- `newsengine snapshot` copies the live DB with the SQLite backup API (consistent while the collector writes). Evaluation opens it read-only.
- The snapshot has a content fingerprint (ids, URLs, times, status, text lengths); a dataset has a fingerprint of its queries and grades. Both are stored in every run file. `eval compare` warns when runs differ in either.
- A system is a small TOML file in `configs/systems/` (retriever, weights, stages). Same snapshot + dataset + system → same metrics.

**Files:**
```
configs/systems/*.toml        system configs (committed)
data/snapshots/*.db           frozen databases (not committed)
data/eval/*.json              datasets: queries, as_of, judgments
data/runs/*.json              one per run: config, snapshot info, metrics, per-query rankings
```

Output: an **ablation table** (BM25 → +freshness → +dedupe → +dense/RRF → +rerank), 5-10 failure cases, and notes where the two label sets disagree.
Caveat to state: a small index limits how far results generalize.

**What the synthetic sets cannot see.** Their queries are built from the articles' own words, lowercase, without stopwords. So they never contain acronyms ("US"), filler words ("situation"), compounds split into common words ("green card"), or concepts worded differently from the article ("green card" vs "H-1B visa"). A few minutes of real queries found problems that ~700 synthetic queries did not (failure cases in section 11). Real queries with hand grades are the missing piece; the query log (D19) is where they would come from.

## 9. Latency targets (CPU, to measure and report)
BM25 < 20 ms · dense (+query embedding) < 50 ms · cross-encoder on 30 docs ~100-300 ms · end-to-end p95 < ~500 ms.

## 10. Time-sensitive queries
Background: established practice and how our choices relate to it are in [docs/freshness.md](docs/freshness.md).

Built (D17): rule-based time intent; explicit window → filter on `published_at`; freshness boost scaled by intent; newest article per story for recent intent; time cues removed from the search terms.

Still open:
- **Live RSS check:** measured (section 11, "Live RSS check experiment") and not built (D20). Worth it only as a guarded fallback when the index is more than ~1 h stale; with 15-minute polling it costs about 2 s per query for about +2 points of recall, and `serve` keeps polling while it runs. Design if it is ever needed: only for recent-intent queries when `last_indexed_at` is older than ~30-60 min, a 2 s budget, one feed per host first, feeds only (no page fetch), new items stored as `pending`, and the response says results come from a live check.
- Topic-less "latest news" → rank by recency × importance (importance = `story_size`, the number of outlets covering the story).
- Staleness *across* stories (last week's rate decision vs today's: different stories) is handled only by the freshness decay, and cannot be measured on a corpus of a few days. Needs a longer collection and a replay set.
- Existing systems do the same idea (query deserves freshness; Exa/Tavily expose date filters; live crawl is an escape hatch).
- **Close but obsolete** (the risk that motivated D17): an old article that matches the words well beating a newer one on the same topic. Now handled in two layers: freshness re-weights by age, and `dedupe` never shows an outdated version of a developing story to a recent-intent query.
- **How to evaluate:** grade 3 already rewards recent, complete answers; `age_h@10` is in every run; replay the same query at several `as_of` times and check that results move with the news.

## 11. Findings that shaped the design (measured 2026-12-10)
- 7 of 8 sample feeds worked. Descriptions are short (median ~80-190 chars; Guardian ~590). Only Ars Technica ships body text. Feeds hold only 10-56 items, so polling must be continuous. ETag/Last-Modified only on some.
- Article page fetch: 6 of 7 returned the page (5-16k chars of text with a naive regex); NYT returned 403. Paywalls and blocking are expected, so keep the RSS fallback and record `fetch_status`.
- GDELT DOC API throttled every request. A raw 15-min file had ~1,440 URLs from ~263 domains, noisy, no body text.
- First real poll (2026-12-11, 69 feeds): 2,371 items, 2,280 new articles, 1,106 bodies extracted (median 4,090 chars), 30 blocked, 38 failed, 1,106 left pending (per-host cap), 475 s.
  - Blocked = correct behaviour: NPR disallows us in robots.txt; NYT, Sky News, Politico return 403.
  - Washington Post pages hang until the 15 s timeout: 24 timeouts used most of the poll time. Led to two fixes: retry pending articles every poll, and count any non-OK page (not only blocks) in the per-host failure streak.
- Search v0 on 2,342 real articles: 5-9 ms end to end (BM25 3-4 ms, snippets 2-5 ms).
- After ~1 h of polling every 15 min (70 feeds): 2,438 articles, 1,964 with a body, 179 blocked, 64 failed, 231 still pending. Each poll adds 15-45 new articles and takes 45-80 s.
- **First evaluation** (snapshot `60f0bbf10ea8`, 596 synthetic known-item queries):

  | system | nDCG@10 | Recall@10 | MRR | p50 / p95 ms |
  |---|---|---|---|---|
  | bm25 (title weight 3) | 0.980 | 1.000 | 0.973 | 3.7 / 6.4 |
  | bm25, title weight 1 | 0.974 (-0.006) | 0.998 | 0.966 (-0.007) | 3.7 / 6.4 |

  - The synthetic set is near the ceiling for BM25: good as a regression check, too easy to rank systems. Comparing systems needs the hand-graded set.
  - Title weight 3 helps headline queries (MRR +0.016) and is neutral on body queries: kept as default.
  - Most misses are the same story from another outlet ranked above the target: a dedupe problem, not a relevance one.
  - Fixes found by the trial run: the generator now skips articles dated after `as_of` (CBS publishes date-only times, some in the future), and drops one-letter leftovers of contractions ("I'd" → "d").
- API on the live DB (32 hand queries × 3, warm, 10 results with snippets): pipeline p50 8 ms / p95 17 ms, HTTP p50 11 ms / p95 20 ms. Snippets were the largest cost (p95 23 ms): each sentence is now tokenized once instead of once per window, 2× faster with identical output (checked on 320 snippets).
- **Stories** on 2,480 articles: 2,175 stories, 164 with several articles (469 articles), largest 20 (Eisenkot replacing Netanyahu, 20 outlets). Others: Punch the monkey's death (11), Fury v Joshua (10, incl. two URLs of one live blog), Wired coupon pages (9). Rebuild: 0.9 s.
- **Dedupe evaluation** (snapshot `7b4c51864307`, 597 known-item queries):

  | system | nDCG@10 | Recall@10 | MRR | MRR story | dup@10 | p50 / p95 ms |
  |---|---|---|---|---|---|---|
  | bm25 | 0.983 | 0.998 | 0.978 | 0.984 | 0.08 | 3.6 / 6.3 |
  | bm25-dedupe | 0.978 | 0.988 | 0.974 | 0.984 (+0.000) | 0.00 | 4.0 / 6.9 |

  - Duplicates leave the top 10 (8% → 0%) and no story is lost (MRR story unchanged). The strict metrics drop by about 1 point only because the target is sometimes collapsed into another outlet's copy: expected, and why `mrr_story` exists.
  - Limit: lexical similarity merges clear duplicates but misses paraphrases. For "celebrity passports exposed in data breach", 5 of the top 6 still report the same leak with different words. Embeddings should raise clustering recall: a reason to add the dense model even before labels exist.
- **Freshness evaluation** (snapshot `927e65474db9`, 3,147 articles; 108 newest-in-story queries from 54 developing stories, 595 known-item queries). MRR = newest article first; MRR story = story found:

  | system | newest: MRR | newest: MRR story | "latest" queries: MRR | no-cue queries: MRR | known-item MRR | dup@10 | age_h@10 (known-item) |
  |---|---|---|---|---|---|---|---|
  | bm25 | 0.414 | 0.951 | 0.414 | 0.414 | 0.962 | 0.11 | 46 |
  | bm25-dedupe | 0.573 | 0.951 | 0.941 | 0.204 | 0.944 | 0.00 | 45 |
  | bm25-fresh | 0.549 | 0.895 | 0.618 | 0.481 | 0.953 | 0.11 | 35 |
  | **bm25-fresh-dedupe** (default) | 0.583 | 0.895 | 0.869 | 0.297 | 0.935 | 0.00 | 35 |

  - Removing "latest" from the search terms: before, "latest X" found the story less often than "X" (MRR story 0.913 vs 0.951); now they retrieve the same.
  - Showing the newest story article for recent intent: "latest" queries MRR 0.13 → 0.94 with dedupe. Before that change, dedupe kept the best-matching (often older) article and made staleness worse.
  - Freshness weight sweep (fresh + dedupe): neutral w 0 / 0.2 / 0.4 / 0.6 → no-cue newest MRR 0.19 / 0.30 / 0.42 / 0.49, known-item MRR 0.943 / 0.934 / 0.906 / 0.867. Kept 0.2: stronger freshness needs labels or clicks to justify. Recent-intent w 0.2 / 0.4 / 0.6 → "latest" MRR 0.90 / 0.87 / 0.85: on this set extra weight only lets other fresh stories pass the target story, because staleness inside a story is already handled by `dedupe`. Lowered from 0.6 to 0.4; the cross-story benefit cannot be measured yet.
  - Example on the live index the morning after the Fury v Joshua fight: plain BM25 answers "fury joshua" with pre-fight predictions (Dec 7-11); the default pipeline shows the result and reactions.
  - Cost: about +0.7 ms p50; known-item MRR −0.027 (mostly dedupe hiding the exact target behind another outlet's copy; MRR story −0.010).
  - New issue: results can come from one outlet only (top 4 of "fury joshua" all Sky Sports). Source diversity (e.g. at most 2 per outlet in the top 10) is a cheap next stage.
- **Live RSS check experiment** (2026-12-12; scripts in `experiments/live_rss/`). Replay on snapshot `cf9bbc9dc4cb`: at 9 query times T, an index last refreshed L hours before T, with and without a live poll at T that adds the gap's feed items (title + description, no page fetch; only items still inside their feed's window, only feeds that answer within the budget). 1,195 "latest" queries pooled (newest-in-story, stories of ≥ 2 articles). R@10 = the newest article of the story is in the top 10 (default pipeline):

  | index staleness | stale | + live, all feeds | + live, 2 s budget | + live, 1 s budget | always fresh |
  |---|---|---|---|---|---|
  | 15 min | 0.941 | 0.970 | 0.964 | 0.946 | 0.971 |
  | 1 h | 0.885 | 0.969 | 0.952 | 0.909 | 0.971 |
  | 3 h | 0.751 | 0.962 | 0.927 | 0.816 | 0.971 |
  | 6 h | 0.605 | 0.944 | 0.885 | 0.713 | 0.971 |
  | 12 h | 0.405 | 0.918 | 0.818 | 0.568 | 0.971 |

  - **Quality:** a full live poll recovers almost everything up to 3 h of staleness, and most of it at 12 h (feeds still hold the items: median feed window 62 h, shortest 2 h). Ranking with titles + descriptions only is close to full text for these queries (gap queries at 3 h: MRR 0.93 vs 0.96).
  - **Cost:** a full poll of the 70 feeds takes 15-19 s: one feed (CBC) times out at 15 s, and politeness (≥ 1 s between requests to a host) serializes the 8 BBC and 8 Guardian feeds. Single feeds answer in 0.15-0.4 s (median). With one worker per feed: 17 feeds answer within 1 s, 42 within 2 s, 61 within 5 s. So a live check needs a hard budget, and a 2 s budget recovers about 75-80% of what a full poll finds. Search itself takes about 8 ms, so even a 2 s check makes such queries ~250× slower.
  - **Ingesting live items:** 3-4 ms per item as written (each insert commits on its own; one transaction per batch should fix it), and a full story rebuild takes 0.7-1.9 s: a live check would need incremental story assignment.
  - **Conclusion:** with the collector healthy (index ≤ 15 min stale) the gain is small (+2.3 points of R@10 on "latest" queries for +2 s). With an index stale for an hour or more (collector down or lagging, like the 7 h outage of 2026-12-12 night) the gain is large (3 h: 0.75 → 0.93 with a 2 s budget). Keeping the index fresh is cheaper: conditional polling is mostly 304s, and alerting on `last_indexed_at` catches outages.
  - Caveats: feed windows and response times come from one measurement (a Saturday morning); `published_at` stands in for when an item appears in its feed; queries are synthetic and built from the same data.
- **Minimum term match** (2026-12-12, snapshot `927e65474db9`). `bm25-fresh-dedupe` → `bm25-match-fresh-dedupe`:
  - Known-item (595 queries): all quality metrics unchanged (nDCG@10 0.942, MRR 0.935); p50 latency 4.7 → 3.4 ms.
  - Newest-in-story (108 queries): recall@10 0.630 → 0.620; the "latest ..." half: MRR 0.869 → 0.860. One query lost its target: "latest nobel prize pillay navi", whose target is an article about the chemistry Nobel that never mentions Navi Pillay (story grouping merged the two Nobel stories). Dropping it is arguably right.
  - 32 hand queries: none empty, top result unchanged for all 32; average results per query 10 → 7.8 (partial matches removed from the tail).
  - 10 queries about things we did not index (e.g. "Ferrari Testarossa restoration", "tax rules for freelancers in Portugal"): 2 now return nothing, the average result count drops 10 → 4.5. The rest still match 2 of 3 or 3 of 4 words somewhere ("lattice quantum chromodynamics" → an article on quantum computing and lattice cryptography): word overlap cannot tell those apart, a semantic check could.
  - Fraction sweep (off-index empty / hand queries empty): 0.5 → 0/10, 0/32; **0.75 → 2/10, 0/32**; 1.0 → 5/10, 4/32.
  - Counting terms: one FTS5 query per term, ids filtered in Python: 0.46 ms per query, against 9.3 ms with `rowid IN (...)`, which FTS5 does not use as an index.
- **First start of `serve` on an empty data folder** (2026-12-12, 70 feeds): feeds-only read 31 s (CBC timed out at 15 s), 2,254 articles searchable on title + description, page ready 32 s after the command. The first background poll then took 203 s: 1,092 full texts, 27 blocked, 22 failed, 1,114 left for later polls (50 pages per host per poll).
- **Query parsing** (D21; snapshot `927e65474db9`, default pipeline; rows: before / acronyms + fillers / + phrases):

  | set | MRR before | acronyms + fillers | + phrase boost |
  |---|---|---|---|
  | known-item (595) | 0.935 | 0.935 | **0.950** |
  | "latest ..." newest-in-story (54) | 0.860 | 0.842 | **0.870** (story found 0.874 → 0.914) |
  | newest-in-story, no cue (54) | 0.297 | 0.279 | 0.242 |
  - Acronyms and fillers change nothing on the synthetic sets (their queries are lowercase), except one query whose headline really contains "news" ("bulletin 11th latest news"), lost in both newest sets.
  - The phrase boost helps known-item and "latest" queries and finds stories more often, but for no-cue queries it sometimes prefers the article whose wording matches over the newest one. Kept: larger gains on larger sets; the no-cue newest case is the weakest signal already.
  - Real queries (live index): "green card situation in the US": before, 2 relevant in the top 6 (then Christmas cards, a DUI story); after, all 5 of the top 5 relevant (green card freezes, foreign-worker wage rules, H-1B). "US election" no longer returns a French mayor. Remaining limit: each acronym form adds its own BM25 score, so an article naming the country in its title can outrank a better topic match ("UK inflation" → "U.K. bars Eritrean nationals" first).
- **Failure cases** (real queries on the live index, 2026-12-12). Causes: **C** coverage (not in the index), **P** query parsing, **S** no semantics (words, not meaning), **R** ranking.

  | query | what happened | cause | status |
  |---|---|---|---|
  | president in the US | "US" lowercased into the stopword "us": searched only `president`; Duterte, Ghana, Indonesia first | P, S | P fixed (D21). Still weak: "the US president" = Trump needs world knowledge |
  | US election | searched only `election`: a French mayor first | P | fixed (D21) |
  | green card situation in the US | "situation" was a required word, "green card" matched any "card" (Christmas cards, a DUI story); H-1B visa articles never say "green card" | P, S | P fixed (D21): top 5 all relevant now. The vocabulary gap needs dense retrieval |
  | president in Italy | no article on Italy's president (0 mentions of Mattarella); results mention "Italy" and "president" somewhere | C, S | open: coverage |
  | UK inflation | "U.K. bars Eritrean nationals" first: each acronym form adds BM25 score, a country in the title outweighs the topic | R | open (D21 finding) |
  | lattice quantum chromodynamics | passes `min_match` with 2 of 3 words via an article on quantum computing and lattice cryptography | S | open: needs a semantic check |
  | celebrity passports exposed in data breach | 5 of the top 6 report the same leak in different words: lexical story grouping misses paraphrases | S | open: embeddings for stories |
  | many topics | the top results can all come from one outlet | R | open: a source-diversity stage |
  | "latest ukraine" (France24 result) | the snippet shows a video-player notice left by text extraction | extraction | open (known issue) |
- Known issues: DW links keep an RSS tracking parameter (`maca`) that canonicalization does not strip yet. Harmless today (each DW article has one URL); fix together with a URL migration, to avoid duplicate rows. Some extracted texts keep page boilerplate (e.g. a video-player notice on France24 pages), which can show up in snippets; a per-site cleanup or a better extractor setting would fix it.

## 12. Left out on purpose
Large-scale crawling, a full UI (only a minimal search page), auth, distributed serving, model training/fine-tuning, multilingual support, user personalization, Kubernetes/Terraform.

## 13. Scaling path
- **Ingestion:** more feeds, push/sitemaps instead of polling, a queue between fetchers and indexers, ingestion-lag alerts.
- **Storage / serving:** SQLite → a search engine (e.g. Vespa) with BM25 + ANN, sharded by time.
- **Stories:** incremental assignment (keep document frequencies and recent vectors, assign only new articles), embeddings + ANN for candidates; full rebuilds only offline.
- **Ranking:** learned sparse retrieval, reranker distillation and quantization, learning-to-rank once click or label data exists.
- **Quality:** eval in CI to catch regressions, larger label sets, per-query-type metrics.
- **Coverage from the query log (D19):** today a person reads `newsengine queries` and adds feeds for topics that keep finding nothing. Automatic next steps: turn frequent empty queries into saved searches polled each cycle from a search-capable source (e.g. a news search RSS or GDELT), or fetch in the background after an empty query so the next user finds results. Both bring back an outside dependency and less control over what enters the index, and need a minimum count (typos and junk queries should not drive fetching); some empty queries need spelling correction, not new documents. In a local install each user's log stays on their machine, so patterns across users only appear once logs are sent to one place (a hosted service).

## 14. Risks and open questions
- **Coverage is the main limit.** We search our own index: about 70 English feeds over the days the collector ran. A query about anything else finds little or nothing; `min_match` makes that an empty or short list rather than unrelated results. This is the price of owning the index (control over retrieval and ranking, latency in ms, reproducible evaluation), against calling a web search API that covers everything but does the retrieval for us. More coverage is a matter of scale (more feeds, sitemaps, archives; section 13), not of architecture.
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
| 2026-12-11 | Evaluation harness: frozen snapshots, JSON datasets and run files, Markdown compare; hand grades 0-3 (D14) |
| 2026-12-11 | HTTP API: FastAPI, one read-only connection per request (D15) |
| 2026-12-11 | Story clustering (TF-IDF, threshold 0.5, 72 h) and `dedupe` stage; story-level metrics (D16) |
| 2026-12-12 | Time intent + freshness stage; newest article per story for recent intent; default pipeline BM25 → freshness → dedupe (D17) |
| 2026-12-12 | Freshness background written up (docs/freshness.md); live RSS check measured: only worth it as a fallback when the index is more than ~1 h stale |
| 2026-12-12 | Live RSS check not built: the demo collects continuously while it runs, which keeps the index fresh |
| 2026-12-12 | `min_match` stage in the default pipeline: out-of-index queries return nothing rather than unrelated results (D18) |
| 2026-12-12 | Query log of API searches + `queries` report of empty searches (D19) |
| 2026-12-12 | Delivery as a local install: `serve` fetches news, then serves while collecting (D20) |
| 2026-12-12 | Minimal search page at `/`; snippets ignore time cues and fix spaces before punctuation |
| 2026-12-12 | Query parsing: acronyms, filler words, phrase boost (D21) |
| 2026-12-12 | Failure cases from real queries recorded; synthetic-set blind spots stated (section 8) |
