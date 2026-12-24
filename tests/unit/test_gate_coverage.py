"""Every foundation gate has marked test evidence (PRP-001 §8), and every listed negative assertion is marked."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from gate_evidence import MILESTONES, GateSpec, load_manifest
from gate_ids import EXTRACTION_GATE_IDS, FOUNDATION_GATE_IDS

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def collected(tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    """Every collected test with the gates it is marked for."""
    results = tmp_path_factory.mktemp("collected") / "collected.json"
    run = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "--gate-results", str(results), "tests"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert run.returncode == 0, run.stdout[-2000:]
    entries: list[dict[str, Any]] = json.loads(results.read_text(encoding="utf-8"))
    return entries


def unmarked_negatives(manifest: dict[str, GateSpec], entries: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Each listed negative-assertion test that does not exist or is not marked for its gate."""
    return [
        (spec.gate_id, item.test)
        for spec in manifest.values()
        for item in spec.negative
        if not any(
            spec.gate_id in entry["gates"]
            and (entry["node_id"] == item.test or entry["node_id"].startswith(f"{item.test}["))
            for entry in entries
        )
    ]


def test_every_gate_has_evidence(collected: list[dict[str, Any]]) -> None:
    """Each gate has at least one marked pytest test; external portions add to that evidence, never replace it."""
    # Every foundation gate needs a marked test; retrieval gates gain theirs as the milestone is built.
    marked: dict[str, int] = dict.fromkeys(FOUNDATION_GATE_IDS, 0)
    for entry in collected:
        for gate_id in entry["gates"]:
            if gate_id in marked:
                marked[gate_id] += 1
    assert [gate_id for gate_id, count in marked.items() if count == 0] == []
    manifest = load_manifest(ROOT / "tests" / "gates.toml")
    assert set(manifest) == set(FOUNDATION_GATE_IDS)
    assert unmarked_negatives(manifest, collected) == []


def test_every_extraction_negative_assertion_is_a_marked_test(collected: list[dict[str, Any]]) -> None:
    manifest = load_manifest(ROOT / "tests" / "extraction-gates.toml", MILESTONES["extraction"])
    assert set(manifest) == set(EXTRACTION_GATE_IDS)
    assert unmarked_negatives(manifest, collected) == []
