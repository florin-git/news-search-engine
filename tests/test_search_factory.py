from pathlib import Path

import pytest

from newsengine.config import Settings
from newsengine.search import Query
from newsengine.search.factory import SystemConfig, active_system, build_searcher, load_system
from newsengine.storage import SQLiteArticleStore

SYSTEMS_DIR = Path(__file__).parents[1] / "configs" / "systems"


def test_repo_system_files_are_valid() -> None:
    files = sorted(SYSTEMS_DIR.glob("*.toml"))
    assert files
    names = [load_system(path).name for path in files]
    assert len(names) == len(set(names))  # names identify runs: keep them unique


def test_load_system(tmp_path: Path) -> None:
    path = tmp_path / "s.toml"
    path.write_text('name = "x"\ntitle_weight = 2.0\n')
    assert load_system(path) == SystemConfig(name="x", title_weight=2.0)


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ('name = "x"\ntitel_weight = 2.0\n', "unknown keys"),
        ('name = "x"\nretriever = "magic"\n', "unknown retriever"),
        ('name = "x"\nstages = ["teleport"]\n', "unknown stages"),
        ('name = "x"\ntitle_weight = 0\n', "title_weight"),
    ],
)
def test_invalid_system_files(tmp_path: Path, content: str, error: str) -> None:
    path = tmp_path / "s.toml"
    path.write_text(content)
    with pytest.raises(ValueError, match=error):
        load_system(path)


def test_default_system_follows_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEWSENGINE_TITLE_WEIGHT", "5")
    assert SystemConfig.from_settings(Settings()).title_weight == 5.0


def test_active_system_prefers_the_system_file(monkeypatch: pytest.MonkeyPatch) -> None:
    assert active_system(Settings()).name == "default"
    monkeypatch.setenv("NEWSENGINE_SYSTEM_FILE", str(SYSTEMS_DIR / "bm25-title1.toml"))
    assert active_system(Settings()).title_weight == 1.0


def test_dedupe_stage_needs_a_stories_table(tmp_path: Path) -> None:
    path = tmp_path / "news.db"
    with SQLiteArticleStore(path) as store:
        searcher = build_searcher(SystemConfig(name="d", stages=("dedupe",)), store)
        assert searcher.search(Query("anything")).timings_ms.keys() >= {"dedupe"}
        store.connection.execute("DROP TABLE stories")
    with (
        SQLiteArticleStore(path, read_only=True) as old,
        pytest.raises(ValueError, match="no stories table"),
    ):
        build_searcher(SystemConfig(name="d", stages=("dedupe",)), old)
