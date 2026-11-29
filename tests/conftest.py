"""Gate markers and slow-test selection for the whole test suite.

``@pytest.mark.gate("F-G05", ...)`` marks a test as evidence for foundation
gates (PRP-001 §8). Every ID is checked at collection so a mistyped ID fails
the run instead of silently dropping evidence. ``--gate F-Gnn`` (repeatable)
keeps only the tests marked for those gates; ``scripts/gate-evidence.sh`` uses
it to run each gate's evidence.

``@pytest.mark.slow`` tests are skipped unless ``--run-slow`` is given, so the
everyday check stays fast. A skipped slow test is reported as not run.
"""

from __future__ import annotations

import pytest

from gate_ids import GATE_IDS

_KNOWN = frozenset(GATE_IDS)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("grenslan")
    group.addoption(
        "--gate",
        action="append",
        default=[],
        metavar="F-Gnn",
        help="run only tests marked as evidence for this foundation gate (repeatable)",
    )
    group.addoption("--run-slow", action="store_true", default=False, help="run tests marked slow")


def _check(gate_id: object) -> str:
    if not isinstance(gate_id, str) or gate_id not in _KNOWN:
        raise pytest.UsageError(f"unknown gate id {gate_id!r}")
    return gate_id


def _gates(item: pytest.Item) -> set[str]:
    found: set[str] = set()
    for marker in item.iter_markers("gate"):
        if not marker.args:
            raise pytest.UsageError(f"{item.nodeid}: the gate marker needs at least one gate id")
        found.update(_check(gate_id) for gate_id in marker.args)
    return found


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    wanted = {_check(gate_id) for gate_id in config.getoption("gate")}
    kept: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for item in items:
        gates = _gates(item)
        (kept if not wanted or gates & wanted else deselected).append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = kept
    if not config.getoption("run_slow"):
        skip = pytest.mark.skip(reason="slow: run with --run-slow")
        for item in items:
            if item.get_closest_marker("slow") is not None:
                item.add_marker(skip)
