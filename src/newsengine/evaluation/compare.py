"""Side-by-side comparison of runs, as a Markdown table (first run = baseline)."""

import math
from collections.abc import Sequence

from newsengine.evaluation import metrics as m
from newsengine.evaluation.runner import RunResult

QUALITY = ("ndcg@10", "recall@10", "recall@50", "mrr", "mrr_story")
OTHER = ("judged@10", "dup@10", "age_h@10")


def _cell(value: float, baseline: float | None, digits: int = 3) -> str:
    if math.isnan(value):
        return "n/a"
    text = f"{value:.{digits}f}"
    if baseline is not None and not math.isnan(baseline):
        text += f" ({value - baseline:+.{digits}f})"
    return text


def comparability_warnings(runs: Sequence[RunResult]) -> list[str]:
    """Runs are only comparable on the same dataset and the same data snapshot."""
    warnings = []
    if len({r.dataset["fingerprint"] for r in runs}) > 1:
        warnings.append("runs use different datasets (fingerprints differ)")
    if len({r.snapshot.get("fingerprint") for r in runs}) > 1:
        warnings.append("runs use different database snapshots (fingerprints differ)")
    return warnings


def format_comparison(runs: Sequence[RunResult], *, kind: str | None = None) -> str:
    """Markdown table of metrics and latency. With `kind`, only that query kind."""
    if not runs:
        return "No runs."
    header = ["system", *QUALITY, *OTHER, "p50 ms", "p95 ms", "queries"]
    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "---|" * len(header),
    ]
    base = _metrics(runs[0], kind)
    for i, run in enumerate(runs):
        values = _metrics(run, kind)
        ref = None if i == 0 else base
        cells = [run.system["name"]]
        cells += [_cell(values.get(n, math.nan), ref.get(n) if ref else None) for n in QUALITY]
        cells += [_cell(values.get(n, math.nan), None, 2) for n in OTHER]
        p50, p95, count = _latency_and_count(run, kind)
        cells += [f"{p50:.1f}", f"{p95:.1f}", str(count)]
        lines.append("| " + " | ".join(cells) + " |")

    title = f"Dataset `{runs[0].dataset['name']}`" + (f", kind `{kind}`" if kind else "")
    snapshot = runs[0].snapshot
    notes = [
        title,
        f"Snapshot: {snapshot.get('articles')} articles, fingerprint {snapshot.get('fingerprint')}",
        "",
        *lines,
    ]
    notes += [f"\n> Warning: {w}" for w in comparability_warnings(runs)]
    return "\n".join(notes)


def _metrics(run: RunResult, kind: str | None) -> dict[str, float]:
    return run.metrics if kind is None else run.by_kind.get(kind, {})


def _latency_and_count(run: RunResult, kind: str | None) -> tuple[float, float, int]:
    if kind is None:
        return run.latency_ms["p50"], run.latency_ms["p95"], run.evaluated
    latencies = [q.latency_ms for q in run.queries if q.kind == kind]
    return m.percentile(latencies, 50), m.percentile(latencies, 95), len(latencies)
