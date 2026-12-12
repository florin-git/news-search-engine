"""End-to-end: snapshot -> generate -> run -> compare -> pool, through the CLI."""

import json
from pathlib import Path

from typer.testing import CliRunner

from newsengine.cli import app
from newsengine.evaluation.datasets import load_dataset
from newsengine.models import FetchStatus
from newsengine.storage import SQLiteArticleStore
from tests.factories import make_article

runner = CliRunner()
TOPICS = [
    "volcano lava island",
    "election ballot recount",
    "football league final",
    "vaccine trial results",
    "bank interest rates",
]
SYSTEMS = Path(__file__).parents[1] / "configs" / "systems"


def seed_live_db() -> None:
    with SQLiteArticleStore(Path("data") / "news.db") as store:
        for i, topic in enumerate(TOPICS):
            words = topic.split()
            body = " ".join(f"{w} report{i} detail{i}" for w in words * 30)
            store.upsert(
                make_article(
                    url=f"https://a.example.com/{i}",
                    title=f"{topic.title()} story number {i}",
                    body=body,
                    fetch_status=FetchStatus.OK,
                )
            )


def invoke(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.stdout


def test_full_evaluation_flow(tmp_path: Path) -> None:
    seed_live_db()
    snap = tmp_path / "snap.db"
    assert "articles: 5" in invoke("snapshot", "--output", str(snap))

    dataset = tmp_path / "ds.json"
    invoke("eval", "generate", "--db", str(snap), "--n", "5", "--output", str(dataset))
    data = load_dataset(dataset)
    assert len(data.queries) >= 5
    assert data.metadata["snapshot"]["articles"] == 5

    runs_dir = tmp_path / "runs"
    out = invoke(
        "eval",
        "run",
        "--db",
        str(snap),
        "--dataset",
        str(dataset),
        "--system",
        str(SYSTEMS / "bm25.toml"),
        "--system",
        str(SYSTEMS / "bm25-title1.toml"),
        "--runs-dir",
        str(runs_dir),
    )
    assert "| bm25 |" in out and "| bm25-title1 |" in out
    run_files = sorted(runs_dir.glob("*.json"))
    assert len(run_files) == 2
    assert json.loads(run_files[0].read_text())["snapshot"]["articles"] == 5

    report = tmp_path / "report.md"
    out = invoke("eval", "compare", *map(str, run_files), "--output", str(report))
    assert report.read_text().strip() == out.strip()

    hand = tmp_path / "hand.json"
    hand.write_text('{"name": "hand", "queries": [{"id": "h1", "text": "volcano lava"}]}')
    out = invoke(
        "eval",
        "pool",
        "--db",
        str(snap),
        "--dataset",
        str(hand),
        "--system",
        str(SYSTEMS / "bm25.toml"),
    )
    assert "judgments to grade" in out
    [query] = load_dataset(hand).queries
    assert query.judgments[0].grade is None
    assert query.as_of is not None  # filled with the snapshot time


def test_generate_newest_in_story(tmp_path: Path) -> None:
    seed_live_db()
    invoke("stories")
    snap = tmp_path / "snap.db"
    invoke("snapshot", "--output", str(snap))
    out = tmp_path / "newest.json"
    invoke("eval", "generate", "--db", str(snap), "--kind", "newest-in-story", "--output", str(out))
    assert load_dataset(out).metadata["generator"] == "newest_in_story"

    with SQLiteArticleStore(snap) as store:  # simulate a snapshot from before stories existed
        store.connection.execute("DROP TABLE stories")
    old = runner.invoke(app, ["eval", "generate", "--db", str(snap), "--kind", "newest-in-story"])
    assert old.exit_code != 0
    assert "no stories" in old.output
