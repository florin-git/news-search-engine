from datetime import UTC, datetime, timedelta
from pathlib import Path

from newsengine.querylog import (
    JsonlQueryLog,
    NullQueryLog,
    QueryRecord,
    query_key,
    read_records,
    summarize,
)

T0 = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


def record(query: str, results: int, minutes: int = 0) -> QueryRecord:
    return QueryRecord(
        at=T0 + timedelta(minutes=minutes),
        query=query,
        intent="neutral",
        k=10,
        results=results,
        candidates=results,
        matched=results,
        total_ms=3.2,
        last_indexed_at=T0 - timedelta(minutes=5),
    )


def test_jsonl_log_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "queries.jsonl"  # parent folder is created
    log = JsonlQueryLog(path)
    first, second = record("cricket scores", 0), record("floods", 4, minutes=1)
    log.record(first)
    log.record(second)
    assert list(read_records(path)) == [first, second]


def test_reading_skips_broken_lines_and_missing_files(tmp_path: Path) -> None:
    path = tmp_path / "queries.jsonl"
    assert list(read_records(path)) == []
    path.write_text(record("floods", 1).to_json() + "\nnot json\n{}\n")
    assert [r.query for r in read_records(path)] == ["floods"]


def test_write_errors_never_break_search(tmp_path: Path) -> None:
    JsonlQueryLog(tmp_path).record(record("floods", 1))  # a folder, not a file: logged only
    NullQueryLog().record(record("floods", 1))


def test_query_key_groups_wordings_of_the_same_query() -> None:
    assert query_key("Cricket scores") == query_key("cricket score") == "cricket scor"
    assert query_key("latest cricket scores today") == "cricket scor"  # time cues ignored


def test_summarize_counts_empty_queries_by_key() -> None:
    records = [
        record("cricket scores", 0),
        record("floods", 3),
        record("Cricket score", 0, minutes=5),
        record("ferrari restoration", 0),
    ]
    report = summarize(records, top=1)
    assert (report.total, report.empty) == (4, 3)
    assert report.empty_rate == 0.75
    [top] = report.top_empty
    assert (top.key, top.count, top.example) == ("cricket scor", 2, "Cricket score")
    assert top.last_at == T0 + timedelta(minutes=5)


def test_summarize_nothing() -> None:
    report = summarize([])
    assert (report.total, report.empty, report.empty_rate, report.top_empty) == (0, 0, 0.0, [])
