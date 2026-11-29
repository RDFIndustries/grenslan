#!/usr/bin/env bash
# Run the foundation milestone gate evidence (PRP-001 §8) and write a dated
# report to docs/implementation/evidence/. Usage: scripts/gate-evidence.sh
# [--gate F-Gnn ...]. Exits 1 if any gate failed.
set -euo pipefail
cd "$(dirname "$0")/.."
exec uv run --locked python scripts/gate_evidence.py "$@"
