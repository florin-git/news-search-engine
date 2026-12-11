# Project rules

## Repo hygiene
- Keep the repo free of personal and environment details: no absolute filesystem paths, usernames or emails in any file (docs, code, comments, configs, commit messages). Use relative paths.
- Do not name the company or organization this project relates to, and do not describe the project as a take-home, exercise, assignment or interview task. Describe it only as a news search engine.
- `DESIGN.md` is the source of truth for design choices and status. Update it (including its Decision log) whenever a decision changes.
- Write in simple, concise language.

## Tooling
- **Python 3.12**, pinned in `.python-version` and `requires-python = ">=3.12,<3.14"`. Reason: every planned library ships wheels for it, and recent numpy, scipy and scikit-learn require 3.12 or newer. 3.13 also works but gains nothing here.
- **uv** manages Python, the virtual environment and dependencies. `pyproject.toml` declares them, `uv.lock` is committed. Never use bare `pip install`.
- **torch is CPU-only**: install from the PyTorch CPU index via `[tool.uv.sources]` (the default Linux build pulls several GB of CUDA libraries).
- Avoid `hnswlib` (no prebuilt wheels, needs a compiler). Vector search: `faiss-cpu` or plain numpy.
- Quality tools: `ruff` (lint + format), `mypy` (types), `pytest`. One command runs all of them: `make check`.
- When two options are close, prefer widely used production tools: PostgreSQL, OpenSearch, Vespa, GitHub Actions, Kubernetes, Terraform.
- No Docker on the dev machine for now: anything that needs a server stays optional, behind an interface.
- Heavy or optional dependencies (torch, sentence-transformers, faiss) go in optional dependency groups, so the core and the API install fast.

## Workflow
- Build step by step, following `DESIGN.md`. One small step = one branch (`feat/<name>`) = tests + implementation.
- Write tests with each step. `make check` must pass **before** every commit and push. Never push red.
- Unit tests never use the network or download models: use small fixtures in `tests/fixtures/` and `httpx.MockTransport`. Real-network tests are marked `integration` and skipped by default.
- Small commits, imperative messages ("Add feed parser"), merged into `main` when green.
- Generated data (SQLite files, embeddings, scraped text) is never committed.

## Code conventions
- `src/` layout, package name `newsengine`. Full type hints. Short functions, one job each. Docstrings on public classes and functions.
- Dependencies point inward: **core library** (models, storage, ingest, indexing, ranking, search, eval) knows nothing about the API, CLI or any UI. The API, CLI and a future UI are thin adapters over the core.
- Each swappable part sits behind a small interface (`typing.Protocol`): `Retriever`, `Reranker`, `Fetcher`, `Embedder`. New implementations plug in without touching callers.
- The search flow is a pipeline of stages built from a config, so a "system" (e.g. BM25 only, hybrid, hybrid + rerank) is just a config file.
- Settings come from one typed settings object (`pydantic-settings`, env vars and files). No hard-coded paths or magic numbers in logic.
- Use `logging`, not `print`. Raise specific exceptions. Keep I/O (network, disk) at the edges so logic stays easy to test.

## Evaluation and comparison
- The same `Searcher` is used by the API and by the evaluation harness, so measured quality is the quality users get.
- Every run is described by a config and writes a result file (metrics, latency, config, data snapshot id). A compare command prints a table of runs side by side. Every ranking change must show a before/after row.
- Evaluation runs on a frozen snapshot of the database, with a fixed `as_of` time, so results are reproducible.
