.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test check eval

help:  ## List available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-10s %s\n", $$1, $$2}'

install:  ## Create the virtual env and install all dependencies from the lock file
	uv sync --locked

lint:  ## Check style and common bugs
	uv run ruff check .
	uv run ruff format --check .

format:  ## Auto-fix lint issues and format the code
	uv run ruff check --fix .
	uv run ruff format .

typecheck:  ## Static type checks
	uv run mypy

test:  ## Run unit tests (integration tests are skipped)
	uv run pytest

check: lint typecheck test  ## Everything CI runs. Must pass before every push.

# Evaluation: make eval DB=data/snapshots/<file>.db DATASET=data/eval/<file>.json
SYSTEMS ?= $(addprefix configs/systems/,bm25.toml bm25-dedupe.toml bm25-fresh.toml bm25-fresh-dedupe.toml bm25-match-fresh-dedupe.toml)

eval:  ## Run SYSTEMS on DATASET over snapshot DB and print the comparison
	uv run newsengine eval run --db $(DB) --dataset $(DATASET) $(addprefix --system ,$(SYSTEMS))
