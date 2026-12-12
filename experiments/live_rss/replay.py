"""Replay: how much would a live RSS check at query time recover on a stale index?

For several query times T and staleness levels L (index last refreshed at R = T - L):
- full:        every article published up to T, with bodies (upper bound: index never stale);
- stale:       only articles published up to R;
- stale+live:  stale, plus the articles published in (R, T] that a live feed poll at T
               would find: still inside their feed's window, from a feed that answers
               within the time budget. Live items have title + feed description only
               (no time to fetch pages).

Queries: "latest <shared headline words>" for every story at T (>= 2 articles); the
newest article is the target (newest-in-story generator). Metrics from the evaluation
harness: recall@10 and MRR of the newest article, MRR at story level.

Feed windows and response times come from measure_poll.py (one measurement, so this is
an approximation). Usage, from the repo root:
    uv run python experiments/live_rss/replay.py --db data/snapshots/X.db \\
        --windows data/experiments/live_poll-A.json --timings data/experiments/live_poll-B.json
"""

import argparse
import json
import logging
import math
import time
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from newsengine.evaluation.datasets import Dataset
from newsengine.evaluation.runner import evaluate
from newsengine.evaluation.synthetic import KIND_NEWEST, generate_newest_in_story
from newsengine.indexing.stories import assign_stories, rebuild_stories
from newsengine.models import Article, FetchStatus
from newsengine.search.factory import SystemConfig, build_searcher
from newsengine.storage import SQLiteArticleStore

STALENESS_H = (0.25, 1.0, 3.0, 6.0, 12.0)
BUDGETS_S = (math.inf, 2.0, 1.0)
METRICS = ("recall@10", "mrr", "mrr_story")
SYSTEM = SystemConfig(name="default", stages=("freshness", "dedupe"))


def build_index(articles: list[Article]) -> tuple[SQLiteArticleStore, float]:
    """In-memory index with stories; returns the store and the story-assignment time."""
    store = SQLiteArticleStore(":memory:")
    for article in articles:
        store.upsert(replace(article, id=None))
    started = time.perf_counter()
    rebuild_stories(store)
    return store, time.perf_counter() - started


def as_live(article: Article) -> Article:
    """What a live check sees: the feed item only."""
    return replace(article, body="", fetch_status=FetchStatus.PENDING)


def visible_live(
    article: Article,
    as_of: datetime,
    windows: dict[str, float],
    done_at: dict[str, float],
    budget: float,
) -> bool:
    feed = article.feed_url or ""
    if feed not in windows or done_at.get(feed, math.inf) > budget:
        return False
    return (as_of - article.published_at).total_seconds() / 3600 <= windows[feed]


def queries_at(articles: list[Article], as_of: datetime) -> Dataset:
    stories = assign_stories(articles)
    data = generate_newest_in_story(articles, stories, 10**6, as_of=as_of, min_size=2, min_span_h=0)
    kept = tuple(q for q in data.queries if q.kind == KIND_NEWEST)
    return replace(data, queries=kept)


def run(store: SQLiteArticleStore, data: Dataset) -> dict[str, dict[str, float]]:
    result = evaluate(
        build_searcher(SYSTEM, store),
        data,
        system=SYSTEM.to_dict(),
        snapshot={},
        stories=store.stories_by_url,
    )
    return {q.id: q.metrics for q in result.queries}


def load_poll(windows_path: Path, timings_path: Path) -> tuple[dict[str, float], dict[str, float]]:
    windows = {
        f["url"]: f["window_h"]
        for f in json.loads(windows_path.read_text())["feeds"]
        if f.get("window_h") is not None
    }
    done_at = {
        f["url"]: f["done_at_s"]
        for f in json.loads(timings_path.read_text())["feeds"]
        if f["outcome"] != "failed"
    }
    return windows, done_at


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--windows", type=Path, required=True, help="unconditional poll file")
    parser.add_argument("--timings", type=Path, required=True, help="poll file for done times")
    parser.add_argument("--start", default="2026-12-11T06:00:00+00:00")
    parser.add_argument("--end", default="2026-12-12T09:00:00+00:00")
    parser.add_argument("--step-h", type=float, default=3.0)
    args = parser.parse_args()

    windows, done_at = load_poll(args.windows, args.timings)
    with SQLiteArticleStore(args.db, read_only=True) as source:
        corpus = list(source.iter_articles())
    last = max(a.indexed_at for a in corpus if a.indexed_at)
    end = min(datetime.fromisoformat(args.end), last)

    # (variant, L) -> query id -> metrics (+ "gap" flag), pooled over all T
    pooled: dict[tuple[str, float], dict[str, dict[str, float]]] = defaultdict(dict)
    costs: dict[str, list[float]] = defaultdict(list)
    t = datetime.fromisoformat(args.start)
    while t <= end:
        full_articles = [a for a in corpus if a.published_at <= t]
        data = queries_at(full_articles, t)
        target_time = {q.id: q.judgments[0].published_at for q in data.queries}
        full_store, _ = build_index(full_articles)
        full = run(full_store, data)
        full_store.close()
        for length in STALENESS_H:
            refresh = t - timedelta(hours=length)
            stale_articles = [a for a in full_articles if a.published_at <= refresh]
            gap_articles = [a for a in full_articles if a.published_at > refresh]
            gap = {qid for qid, when in target_time.items() if when and when > refresh}

            variants = {"full": full}
            stale_store, _ = build_index(stale_articles)
            variants["stale"] = run(stale_store, data)
            stale_store.close()
            for budget in BUDGETS_S:
                live = [
                    as_live(a) for a in gap_articles if visible_live(a, t, windows, done_at, budget)
                ]
                costs[f"live_items_L{length:g}"].append(len(live))
                costs[f"gap_items_L{length:g}"].append(len(gap_articles))
                store, story_s = build_index(stale_articles + live)
                costs["story_rebuild_s"].append(story_s)
                label = "stale+live" + ("" if math.isinf(budget) else f" ({budget:g}s budget)")
                variants[label] = run(store, data)
                store.close()
            for label, metrics in variants.items():
                for qid, values in metrics.items():
                    pooled[(label, length)][f"{t:%m%d%H}-{qid}"] = {
                        **values,
                        "gap": float(qid in gap),
                    }
        print(f"T={t:%Y-%m-%d %H:%M}Z: {len(full_articles)} articles, {len(data.queries)} queries")
        t += timedelta(hours=args.step_h)

    rows = summarize(pooled)
    print_table(rows, costs)
    out = Path("data/experiments") / f"live_replay-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps({"rows": rows, "costs": {k: v for k, v in costs.items()}}, indent=2))
    print(f"\n-> {out}")


def summarize(pooled: dict[tuple[str, float], dict[str, dict[str, float]]]) -> list[dict[str, Any]]:
    rows = []
    for (label, length), per_query in sorted(pooled.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        values = list(per_query.values())
        gap = [v for v in values if v["gap"]]
        row: dict[str, Any] = {
            "L_h": length,
            "variant": label,
            "queries": len(values),
            "gap": len(gap),
        }
        for name in METRICS:
            row[name] = sum(v[name] for v in values) / len(values)
            row[f"gap_{name}"] = sum(v[name] for v in gap) / len(gap) if gap else math.nan
        rows.append(row)
    return rows


HEADER = ("L", "variant", "queries", "gap share", "R@10", "MRR", "MRR story")
GAP_HEADER = ("gap R@10", "gap MRR", "gap MRR story")
ORDER = ["full", "stale", "stale+live", "stale+live (2s budget)", "stale+live (1s budget)"]


def print_table(rows: list[dict[str, Any]], costs: dict[str, list[float]]) -> None:
    header = (*HEADER, *GAP_HEADER)
    print("\n| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    for row in sorted(rows, key=lambda r: (r["L_h"], ORDER.index(r["variant"]))):
        cells = [f"{row['L_h']:g} h", row["variant"], str(row["queries"])]
        cells.append(f"{row['gap'] / row['queries']:.0%}")
        cells += [f"{row[name]:.3f}" for name in METRICS]
        cells += [f"{row['gap_' + name]:.3f}" for name in METRICS]
        print("| " + " | ".join(cells) + " |")
    for length in STALENESS_H:
        live, gap = costs[f"live_items_L{length:g}"], costs[f"gap_items_L{length:g}"]
        found = [sum(live[i::3]) / max(len(live[i::3]), 1) for i in range(3)]
        print(
            f"L={length:g} h: gap items per T {sum(gap) / len(gap):.0f}, "
            f"found live (no budget / 2s / 1s): {found[0]:.0f} / {found[1]:.0f} / {found[2]:.0f}"
        )
    rebuild = costs["story_rebuild_s"]
    print(f"story rebuild per index: mean {sum(rebuild) / len(rebuild):.2f}s")


if __name__ == "__main__":
    main()
