#!/usr/bin/env bash
# Run every repository check: lock consistency, lint, formatting, strict
# typing and the test suite. Exits non-zero on the first failure.
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync --locked --extra browser
uv run --locked --extra browser ruff check
uv run --locked --extra browser ruff format --check
uv run --locked --extra browser mypy
uv run --locked --extra browser pytest "$@"
