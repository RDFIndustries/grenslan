#!/usr/bin/env bash
# Run every repository check: lock consistency, lint, formatting, strict
# typing, the generated AppArmor profile and the test suite. Exits non-zero on the first failure.
# The environment includes the layout extra the image installs, so the PDF layout and OCR tests run;
# they skip only what needs the fetched models (scripts/fetch_layout_models.py .cache/grenslan-models).
set -euo pipefail
cd "$(dirname "$0")/.."
run=(uv run --locked --extra layout)
uv sync --locked --extra layout
"${run[@]}" ruff check
"${run[@]}" ruff format --check
"${run[@]}" mypy
"${run[@]}" python docker/apparmor.py --check
"${run[@]}" pytest "$@"
