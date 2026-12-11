from datetime import UTC, datetime
from pathlib import Path

import pytest

from newsengine.evaluation.datasets import (
    Dataset,
    EvalQuery,
    Judgment,
    load_dataset,
    save_dataset,
)

AS_OF = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
PUBLISHED = datetime(2026, 12, 10, 9, 30, tzinfo=UTC)


def make_dataset(grade: int | None = 2) -> Dataset:
    return Dataset(
        name="tiny",
        created_at=AS_OF,
        queries=(
            EvalQuery(
                id="q1",
                text="floods north",
                kind="hand",
                as_of=AS_OF,
                judgments=(
                    Judgment("https://a.example.com/1", grade, PUBLISHED, "Floods"),
                    Judgment("https://a.example.com/2", 0),
                    Judgment("https://a.example.com/3", None),
                ),
            ),
        ),
    )


def test_roundtrip_keeps_times_and_grades(tmp_path: Path) -> None:
    path = tmp_path / "eval" / "tiny.json"
    save_dataset(make_dataset(), path)
    loaded = load_dataset(path)

    assert loaded == make_dataset()
    query = loaded.queries[0]
    assert query.as_of == AS_OF
    assert query.judgments[0].published_at == PUBLISHED


def test_grades_and_relevant_count_ignore_ungraded() -> None:
    query = make_dataset().queries[0]
    assert query.grades == {"https://a.example.com/1": 2, "https://a.example.com/2": 0}
    assert query.n_relevant == 1


def test_fingerprint_is_stable_and_tracks_grades() -> None:
    assert make_dataset().fingerprint() == make_dataset().fingerprint()
    assert make_dataset(grade=1).fingerprint() != make_dataset(grade=2).fingerprint()


def test_validation() -> None:
    with pytest.raises(ValueError, match="grade"):
        Judgment("https://a.example.com", 5)
    query = EvalQuery(id="same", text="x", kind="hand")
    with pytest.raises(ValueError, match="duplicate"):
        Dataset(name="d", queries=(query, query))


def test_loading_a_minimal_hand_written_file(tmp_path: Path) -> None:
    path = tmp_path / "hand.json"
    path.write_text('{"name": "hand", "queries": [{"id": "h1", "text": "fed rates"}]}')
    dataset = load_dataset(path)
    assert dataset.queries[0].kind == "hand"
    assert dataset.queries[0].as_of is None
    assert dataset.queries[0].judgments == ()


def test_committed_hand_queries_load() -> None:
    path = Path(__file__).parents[1] / "configs" / "eval" / "hand-queries.json"
    dataset = load_dataset(path)
    assert len(dataset.queries) >= 30
    assert all(q.kind == "hand" and not q.judgments for q in dataset.queries)
