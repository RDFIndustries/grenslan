#!/usr/bin/env bash
# Run a milestone's gate evidence and write a dated report to
# docs/implementation/evidence/, never overwriting an existing one.
# Usage: scripts/gate-evidence.sh [--milestone foundation|retrieval|extraction|documents|artifacts|integration]
# [--gate ID ...] [--require-demonstrated]
# [--import-results PATH --import-environment PATH ...] (merge each
# test-container run's results and environment record into the report). The default milestone is the
# foundation (PRP-001 §8); retrieval is PRP-002 §7, extraction PRP-003 §7 and documents PRP-004 §7. Exits 1 if any gate
# failed, or with --require-demonstrated unless every selected gate passed.
set -euo pipefail
cd "$(dirname "$0")/.."
exec uv run --locked python scripts/gate_evidence.py "$@"
