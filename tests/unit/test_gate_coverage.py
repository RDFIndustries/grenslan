"""Every foundation gate has marked test evidence (PRP-001 §8)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from gate_evidence import load_manifest
from gate_ids import FOUNDATION_GATE_IDS

ROOT = Path(__file__).resolve().parents[2]


def test_every_gate_has_evidence(tmp_path: Path) -> None:
    """Each gate has at least one marked pytest test; external portions add to that evidence, never replace it."""
    results = tmp_path / "collected.json"
    collected = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "--gate-results", str(results), "tests"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert collected.returncode == 0, collected.stdout[-2000:]
    entries = json.loads(results.read_text(encoding="utf-8"))
    # Every foundation gate needs a marked test; retrieval gates gain theirs as the milestone is built.
    marked: dict[str, int] = dict.fromkeys(FOUNDATION_GATE_IDS, 0)
    for entry in entries:
        for gate_id in entry["gates"]:
            if gate_id in marked:
                marked[gate_id] += 1
    assert [gate_id for gate_id, count in marked.items() if count == 0] == []
    manifest = load_manifest(ROOT / "tests" / "gates.toml")
    assert set(manifest) == set(FOUNDATION_GATE_IDS)
    # Each listed negative-assertion test exists and is marked for its gate.
    unmarked = [
        (spec.gate_id, item.test)
        for spec in manifest.values()
        for item in spec.negative
        if not any(
            spec.gate_id in entry["gates"]
            and (entry["node_id"] == item.test or entry["node_id"].startswith(f"{item.test}["))
            for entry in entries
        )
    ]
    assert unmarked == []
