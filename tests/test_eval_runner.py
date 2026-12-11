import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from newsengine.evaluation.compare import format_comparison
from newsengine.evaluation.datasets import Dataset, EvalQuery, Judgment
from newsengine.evaluation.pool import pool_for_grading, ungraded_count
from newsengine.evaluation.runner import RunResult, evaluate, load_run, save_run
from newsengine.models import FetchStatus
from newsengine.search.factory import SystemConfig, build_searcher
from newsengine.storage import SQLiteArticleStore
from tests.factories import DEFAULT_TIME, make_article

AS_OF = DEFAULT_TIME + timedelta(hours=10)
FLOODS = "https://a.example.com/floods"
RATES = "https://a.example.com/rates"
SNAPSHOT = {"articles": 3, "fingerprint": "abc123"}


@pytest.fixture
def store() -> Iterator[SQLiteArticleStore]:
    with SQLiteArticleStore(":memory:") as s:
        s.upsert(
            make_article(
                url=FLOODS,
                title="Floods hit the coast",
                body="Rain and floods.",
                fetch_status=FetchStatus.OK,
            )
        )
        s.upsert(
            make_article(
                url=RATES,
                title="Bank holds rates",
                body="Rates unchanged.",
                fetch_status=FetchStatus.OK,
                published_at=DEFAULT_TIME - timedelta(hours=10),
            )
        )
        s.upsert(
            make_article(
                url="https://a.example.com/late",
                title="Floods return",
                body="More floods.",
                published_at=AS_OF + timedelta(hours=1),
            )
        )
        yield s


def dataset() -> Dataset:
    return Dataset(
        name="tiny",
        queries=(
            EvalQuery("q-floods", "floods", "kind_a", AS_OF, (Judgment(FLOODS, 2),)),
            EvalQuery("q-rates", "rates bank", "kind_b", AS_OF, (Judgment(RATES, 1),)),
            EvalQuery("q-miss", "volcano", "kind_b", AS_OF, (Judgment(RATES, 2),)),
            EvalQuery("q-nojudge", "floods", "kind_a", AS_OF, (Judgment(FLOODS, 0),)),
        ),
    )


def run_bm25(store: SQLiteArticleStore, title_weight: float = 3.0) -> RunResult:
    system = SystemConfig(name=f"bm25-t{title_weight:g}", title_weight=title_weight)
    return evaluate(
        build_searcher(system, store),
        dataset(),
        system=system.to_dict(),
        snapshot=SNAPSHOT,
        clock=lambda: datetime(2026, 12, 11, 21, 0, tzinfo=UTC),
    )


def test_per_query_metrics_and_skips(store: SQLiteArticleStore) -> None:
    run = run_bm25(store)
    by_id = {q.id: q for q in run.queries}

    assert run.evaluated == 3 and run.skipped == 1  # q-nojudge has no relevant doc
    assert by_id["q-floods"].metrics["mrr"] == 1.0
    assert by_id["q-floods"].metrics["ndcg@10"] == 1.0
    assert by_id["q-miss"].metrics["mrr"] == 0.0
    assert by_id["q-miss"].ranked == []


def test_as_of_is_applied_and_result_times_recorded(store: SQLiteArticleStore) -> None:
    floods = {q.id: q for q in run_bm25(store).queries}["q-floods"]
    assert [d.url for d in floods.ranked] == [FLOODS]  # the later "Floods return" is hidden
    assert floods.ranked[0].published_at == DEFAULT_TIME.isoformat()
    assert floods.ranked[0].grade == 2
    assert floods.metrics["age_h@10"] == pytest.approx(10.0)  # AS_OF - published_at


def test_aggregates_by_kind_and_latency(store: SQLiteArticleStore) -> None:
    run = run_bm25(store)
    assert run.metrics["mrr"] == pytest.approx((1.0 + 1.0 + 0.0) / 3)
    assert run.by_kind["kind_a"]["mrr"] == 1.0
    assert run.by_kind["kind_b"]["mrr"] == pytest.approx(0.5)
    assert run.latency_ms["p95"] >= run.latency_ms["p50"] >= 0
    assert run.run_id == "20261211-210000-bm25-t3-tiny"
    assert run.dataset["fingerprint"] == dataset().fingerprint()
    assert run.snapshot == SNAPSHOT


def test_save_and_load_roundtrip(store: SQLiteArticleStore, tmp_path: Path) -> None:
    run = run_bm25(store)
    path = save_run(run, tmp_path / "runs")
    assert load_run(path) == run


def test_comparison_table_shows_deltas_and_warnings(store: SQLiteArticleStore) -> None:
    base, other = run_bm25(store, 3.0), run_bm25(store, 1.0)
    table = format_comparison([base, other])
    assert "| bm25-t3 |" in table and "| bm25-t1 |" in table
    assert "(+0.000)" in table  # same results on this tiny corpus
    assert "Warning" not in table

    moved = RunResult.from_dict({**other.to_dict(), "snapshot": {"fingerprint": "zzz"}})
    assert "different database snapshots" in format_comparison([base, moved])
    by_kind = format_comparison([base], kind="kind_b")
    assert "kind `kind_b`" in by_kind
    assert by_kind.endswith(" | 2 |")  # counts only the 2 kind_b queries, not all 3


def test_pool_adds_ungraded_results_and_keeps_grades(store: SQLiteArticleStore) -> None:
    searchers = {
        "a": build_searcher(SystemConfig(name="a"), store),
        "b": build_searcher(SystemConfig(name="b", title_weight=1.0), store),
    }
    pooled = pool_for_grading(dataset(), searchers, depth=10)
    floods = {q.id: q for q in pooled.queries}["q-floods"]

    assert [j.url for j in floods.judgments] == [FLOODS]  # already judged, not duplicated
    assert floods.judgments[0].grade == 2
    rates = {q.id: q for q in pooled.queries}["q-rates"]
    assert rates.judgments[0].grade == 1
    assert pooled.metadata["pooled_from"] == ["a", "b"]
    assert ungraded_count(pooled) == 0

    new = Dataset(name="hand", queries=(EvalQuery("h1", "floods coast", "hand", AS_OF),))
    pooled_new = pool_for_grading(new, searchers)
    [judgment] = pooled_new.queries[0].judgments
    assert judgment.grade is None and judgment.snippet and judgment.title
    assert ungraded_count(pooled_new) == 1


def test_pool_fills_missing_as_of(store: SQLiteArticleStore) -> None:
    searchers = {"a": build_searcher(SystemConfig(name="a"), store)}
    before_any_article = datetime(2000, 1, 1, tzinfo=UTC)
    new = Dataset(name="hand", queries=(EvalQuery("h1", "floods coast", "hand"),))
    pooled = pool_for_grading(new, searchers, default_as_of=before_any_article)
    [query] = pooled.queries
    assert query.as_of == before_any_article
    assert query.judgments == ()  # nothing was published yet at that time


def test_story_metrics_credit_a_duplicate_that_stands_in_for_the_target() -> None:
    other = "https://b.example.com/floods-too"
    with SQLiteArticleStore(":memory:") as store:
        target = store.upsert(
            make_article(url=FLOODS, title="Coast hit", body="Floods.", fetch_status=FetchStatus.OK)
        )
        dup = store.upsert(
            make_article(url=other, title="Floods, floods", body="Floods and floods.")
        )
        store.replace_stories({target: target, dup: target})
        data = Dataset(
            name="story",
            queries=(EvalQuery("q", "floods", "kind_a", AS_OF, (Judgment(FLOODS, 2),)),),
        )

        def run(stages: tuple[str, ...], with_stories: bool = True) -> dict[str, float]:
            system = SystemConfig(name="s", stages=stages)
            result = evaluate(
                build_searcher(system, store),
                data,
                system=system.to_dict(),
                snapshot=SNAPSHOT,
                stories=store.stories_by_url if with_stories else None,
            )
            return result.queries[0].metrics

        plain = run(())  # ranking: dup, target
        assert plain["mrr"] == 0.5 and plain["mrr_story"] == 1.0
        assert plain["dup@10"] == 0.5

        deduped = run(("dedupe",))  # the target is collapsed into its duplicate
        assert deduped["mrr"] == 0.0 and deduped["mrr_story"] == 1.0
        assert deduped["dup@10"] == 0.0

        assert math.isnan(run((), with_stories=False)["mrr_story"])
