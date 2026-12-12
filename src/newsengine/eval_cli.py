"""`newsengine eval ...` commands. Thin adapters over `newsengine.evaluation`."""

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from newsengine.evaluation.compare import format_comparison
from newsengine.evaluation.datasets import load_dataset, save_dataset
from newsengine.evaluation.pool import pool_for_grading, ungraded_count
from newsengine.evaluation.runner import evaluate, load_run, save_run
from newsengine.evaluation.synthetic import generate_known_item, generate_newest_in_story
from newsengine.search.factory import build_searcher, load_system
from newsengine.storage import SQLiteArticleStore

eval_app = typer.Typer(help="Evaluate and compare search systems.", no_args_is_help=True)

DbOption = Annotated[Path, typer.Option("--db", help="Database snapshot (opened read-only).")]
SystemsOption = Annotated[
    list[Path], typer.Option("--system", help="System config (repeat to compare several).")
]


class DatasetKind(StrEnum):
    KNOWN_ITEM = "known-item"
    NEWEST_IN_STORY = "newest-in-story"


@eval_app.command()
def generate(
    db: DbOption,
    kind: Annotated[
        DatasetKind, typer.Option(help="known-item: find one article; newest-in-story: freshness.")
    ] = DatasetKind.KNOWN_ITEM,
    n: Annotated[int, typer.Option(help="Articles or stories to sample (2 queries each).")] = 300,
    seed: Annotated[int, typer.Option(help="Random seed (same seed = same dataset).")] = 13,
    output: Annotated[Path | None, typer.Option(help="Dataset file to write.")] = None,
) -> None:
    """Create a synthetic dataset from a snapshot."""
    with SQLiteArticleStore(db, read_only=True) as store:
        info = store.info()
        articles = list(store.iter_articles())
        stories: dict[int, int] = {}
        if kind is DatasetKind.NEWEST_IN_STORY:
            if not store.has_stories():
                raise typer.BadParameter("this snapshot has no stories; run `newsengine stories`")
            stories = store.stories_of([a.id for a in articles if a.id is not None])
    # Queries are asked "at the end of the snapshot": every stored article is visible.
    as_of = datetime.fromisoformat(str(info["last_indexed_at"]))
    if kind is DatasetKind.NEWEST_IN_STORY:
        dataset = generate_newest_in_story(articles, stories, n, as_of=as_of, seed=seed)
    else:
        dataset = generate_known_item(articles, n, as_of=as_of, seed=seed)
    dataset.metadata["snapshot"] = info
    path = output or Path("data") / "eval" / f"{dataset.name}.json"
    save_dataset(dataset, path)
    typer.echo(f"{len(dataset.queries)} queries -> {path} (fingerprint {dataset.fingerprint()})")


@eval_app.command()
def run(
    db: DbOption,
    dataset: Annotated[Path, typer.Option(help="Dataset file (JSON).")],
    system: SystemsOption,
    runs_dir: Annotated[Path, typer.Option(help="Where run files are written.")] = Path(
        "data/runs"
    ),
) -> None:
    """Run a dataset through one or more systems, save run files, print a comparison."""
    data = load_dataset(dataset)
    results = []
    with SQLiteArticleStore(db, read_only=True) as store:
        snapshot = store.info()
        for system_path in system:
            config = load_system(system_path)
            result = evaluate(
                build_searcher(config, store),
                data,
                system=config.to_dict(),
                snapshot=snapshot,
                stories=store.stories_by_url if store.has_stories() else None,
            )
            typer.echo(f"saved {save_run(result, runs_dir)}")
            results.append(result)
    typer.echo("\n" + format_comparison(results))


@eval_app.command()
def compare(
    runs: Annotated[list[Path], typer.Argument(help="Run files; the first is the baseline.")],
    kind: Annotated[str | None, typer.Option(help="Only this query kind.")] = None,
    output: Annotated[Path | None, typer.Option(help="Also write the table here.")] = None,
) -> None:
    """Compare saved runs side by side."""
    table = format_comparison([load_run(p) for p in runs], kind=kind)
    typer.echo(table)
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(table + "\n")


@eval_app.command()
def pool(
    db: DbOption,
    dataset: Annotated[Path, typer.Option(help="Queries to pool (JSON dataset).")],
    system: SystemsOption,
    depth: Annotated[int, typer.Option(help="Top results per system.")] = 10,
    output: Annotated[Path | None, typer.Option(help="Defaults to overwriting --dataset.")] = None,
) -> None:
    """Add every system's top results to a dataset as ungraded judgments, for hand grading.

    Queries without `as_of` are asked at the end of the snapshot (its last indexed time).
    """
    data = load_dataset(dataset)
    with SQLiteArticleStore(db, read_only=True) as store:
        as_of = datetime.fromisoformat(str(store.info()["last_indexed_at"]))
        searchers = {
            config.name: build_searcher(config, store)
            for config in (load_system(p) for p in system)
        }
        pooled = pool_for_grading(data, searchers, depth=depth, default_as_of=as_of)
    path = output or dataset
    save_dataset(pooled, path)
    typer.echo(f"{ungraded_count(pooled)} judgments to grade in {path} (set grade 0-3)")
