"""Gate markers and slow-test selection for the whole test suite.

``@pytest.mark.gate("F-G05", ...)`` marks a test as evidence for milestone
gates: foundation ``F-Gnn`` (PRP-001 §8) or retrieval ``R-Gnn`` (PRP-002 §7).
Every ID is checked at collection so a mistyped ID fails the run instead of
silently dropping evidence. ``--gate ID`` (repeatable)
keeps only the tests marked for those gates; ``scripts/gate-evidence.sh`` uses
it to run each gate's evidence.

``@pytest.mark.slow`` tests are skipped unless ``--run-slow`` is given, so the
everyday check stays fast. A skipped slow test is reported as not run.

``@pytest.mark.live_inference`` tests call a real model endpoint and are skipped unless
``--run-live-inference`` is given.

``@pytest.mark.browser`` tests need the pinned headless browser, which only the
browser test image (``scripts/browser-gates.sh``) contains. Elsewhere they are
skipped, which is reported as not run.

``--gate-results PATH`` writes one entry per test (node ID, outcome, the
first line of its docstring and the gates it is marked for) as JSON for the gate evidence report. A failure
or error in any phase, or a collection error, is ``FAIL``; a skip or expected
failure, or a test that never ran, is ``NOT RUN``; a test whose call passed
with no failing phase is ``PASS``. A test the environment prevents from running
skips with a reason starting ``BLOCKED:`` and is recorded as ``BLOCKED``. For a
skipped test the entry's description is the skip reason.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from browser_fixtures import browser_runtime_available
from gate_ids import GATE_IDS

_KNOWN = frozenset(GATE_IDS)
BROWSER_SKIP_REASON = "browser runtime not installed (run scripts/browser-gates.sh)"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("grenslan")
    group.addoption(
        "--gate",
        action="append",
        default=[],
        metavar="GATE",
        help="run only tests marked as evidence for this milestone gate, F-Gnn or R-Gnn (repeatable)",
    )
    group.addoption("--run-slow", action="store_true", default=False, help="run tests marked slow")
    group.addoption(
        "--run-live-inference",
        action="store_true",
        default=False,
        help="run tests marked live_inference against a real model endpoint (GRENSLAN_LIVE_OLLAMA)",
    )
    group.addoption("--gate-results", default=None, metavar="PATH", help="write per-test outcomes as JSON")


def pytest_configure(config: pytest.Config) -> None:
    path = config.getoption("gate_results")
    if path is not None:
        config.pluginmanager.register(_ResultWriter(Path(path)), "grenslan-gate-results")


class _ResultWriter:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._results: dict[str, dict[str, Any]] = {}

    def _entry(self, node_id: str) -> dict[str, Any]:
        return self._results.setdefault(node_id, {"node_id": node_id, "outcome": "NOT RUN", "doc": ""})

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self._entry(report.nodeid or "<collection>")["outcome"] = "FAIL"

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        for item in session.items:
            doc = getattr(getattr(item, "obj", None), "__doc__", None) or ""
            entry = self._entry(item.nodeid)
            entry["doc"] = doc.strip().split("\n", 1)[0].strip()
            entry["gates"] = sorted(_gates(item))

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        entry = self._entry(report.nodeid)
        if report.failed:
            entry["outcome"] = "FAIL"
        elif entry["outcome"] != "FAIL":
            if report.skipped:
                reason = _skip_reason(report)
                entry["outcome"] = "BLOCKED" if reason.startswith("BLOCKED:") else "NOT RUN"
                entry["doc"] = reason
            elif report.when == "call":
                entry["outcome"] = "PASS"

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        self._path.write_text(json.dumps(list(self._results.values()), indent=1), encoding="utf-8")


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
    if not config.getoption("run_live_inference"):
        skip_live = pytest.mark.skip(reason="live inference: run with --run-live-inference")
        for item in items:
            if item.get_closest_marker("live_inference") is not None:
                item.add_marker(skip_live)
    if not config.getoption("run_slow"):
        skip = pytest.mark.skip(reason="slow: run with --run-slow")
        for item in items:
            if item.get_closest_marker("slow") is not None:
                item.add_marker(skip)
    if any(item.get_closest_marker("browser") is not None for item in items) and not browser_runtime_available():
        skip_browser = pytest.mark.skip(reason=BROWSER_SKIP_REASON)
        for item in items:
            if item.get_closest_marker("browser") is not None:
                item.add_marker(skip_browser)


def _skip_reason(report: pytest.TestReport) -> str:
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2]).removeprefix("Skipped: ")
    return "skipped"
