"""Run the foundation milestone gate evidence and write a dated report.

Each gate in ``tests/gates.toml`` is run as its own pytest selection
(``--gate F-Gnn``), and its non-pytest portions are run when their
precondition holds. The report in ``docs/implementation/evidence/`` follows
the PRP-001 §8.1 evidence format and is regenerated, never edited by hand.

Outcomes:

- PASS: every selected test and every portion passed (a cited portion counts
  as passed and is labelled with its source).
- FAIL: a test or portion failed or errored, or the gate has no tests at all.
- BLOCKED: the environment prevented a portion, such as an image that does
  not build.
- NOT RUN: a test or portion was deliberately not executed, such as a skip.

A gate's outcome is the worst of its parts, in the order FAIL, BLOCKED,
NOT RUN, PASS. The script exits 1 if any gate failed and 0 otherwise; the
report says whether the milestone gate is demonstrated.
"""

from __future__ import annotations

import argparse
import datetime
import importlib.metadata
import json
import platform
import shlex
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tests" / "gates.toml"
EVIDENCE = ROOT / "docs" / "implementation" / "evidence"
IMAGE = "grenslan:gate"
BUILD = ("docker", "build", "--network=host", "-f", "docker/Dockerfile", "-t", IMAGE, ".")
EXTERNAL_TIMEOUT_SECONDS = 1800
GATE_IDS = tuple(f"F-G{number:02d}" for number in range(1, 21))
CITABLE = frozenset({"F-G09"})
PRECONDITIONS = frozenset({"docker-image", "cited"})
VERSIONED = ("mcp", "starlette", "uvicorn", "anyio", "httpx2")


class Outcome(StrEnum):
    PASS = "PASS"  # noqa: S105 - an outcome name, not a credential
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    NOT_RUN = "NOT RUN"


_SEVERITY = (Outcome.FAIL, Outcome.BLOCKED, Outcome.NOT_RUN, Outcome.PASS)


@dataclass(frozen=True)
class ExternalPortion:
    name: str
    command: tuple[str, ...]
    precondition: str
    cited: str | None = None


@dataclass(frozen=True)
class NegativeAssertion:
    """A test that asserts something must not happen, and what that is."""

    test: str
    asserts: str

    def matches(self, node_id: str) -> bool:
        return node_id == self.test or node_id.startswith(f"{self.test}[")


@dataclass(frozen=True)
class GateSpec:
    gate_id: str
    title: str
    t_refs: tuple[str, ...]
    external: tuple[ExternalPortion, ...] = ()
    negative: tuple[NegativeAssertion, ...] = ()


@dataclass(frozen=True)
class TestResult:
    __test__ = False  # not a pytest test class

    node_id: str
    outcome: Outcome
    doc: str


@dataclass(frozen=True)
class Portion:
    name: str
    outcome: Outcome
    detail: str
    command: str
    cited: str | None = None


@dataclass(frozen=True)
class GateReport:
    spec: GateSpec
    tests: Sequence[TestResult]
    portions: Sequence[Portion]
    command: str

    @property
    def outcome(self) -> Outcome:
        if self.missing_negative():
            return Outcome.FAIL
        return gate_outcome(self.tests, self.portions)

    def missing_negative(self) -> list[NegativeAssertion]:
        """Listed negative-assertion tests with no result in this gate's run."""
        return [item for item in self.spec.negative if not any(item.matches(t.node_id) for t in self.tests)]


def load_manifest(path: Path) -> dict[str, GateSpec]:
    """Read and check the gate manifest; raises ValueError naming the problem."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if set(data) != set(GATE_IDS):
        missing = sorted(set(GATE_IDS) - set(data))
        extra = sorted(set(data) - set(GATE_IDS))
        raise ValueError(f"the manifest must list exactly F-G01 to F-G20 (missing {missing}, unexpected {extra})")
    specs: dict[str, GateSpec] = {}
    for gate_id in GATE_IDS:
        entry = data[gate_id]
        title, refs = entry.get("title"), entry.get("t_refs")
        if not isinstance(title, str) or not title or not isinstance(refs, list) or not refs:
            raise ValueError(f"{gate_id}: a title and at least one T reference are required")
        portions = tuple(_portion(gate_id, raw) for raw in entry.get("external", []))
        negative = tuple(_negative(gate_id, raw) for raw in entry.get("negative", []))
        if not negative:
            raise ValueError(f"{gate_id}: at least one negative assertion is required")
        specs[gate_id] = GateSpec(gate_id, title, tuple(str(ref) for ref in refs), portions, negative)
    return specs


def _negative(gate_id: str, raw: Mapping[str, object]) -> NegativeAssertion:
    test, asserts = raw.get("test"), raw.get("asserts")
    if not isinstance(test, str) or "::" not in test or not isinstance(asserts, str) or not asserts:
        raise ValueError(f"{gate_id}: a negative assertion needs a test node ID and what it asserts")
    return NegativeAssertion(test, asserts)


def _portion(gate_id: str, raw: Mapping[str, object]) -> ExternalPortion:
    name, precondition = raw.get("name"), raw.get("precondition")
    if not isinstance(name, str) or not name or precondition not in PRECONDITIONS:
        raise ValueError(f"{gate_id}: an external portion needs a name and a precondition in {sorted(PRECONDITIONS)}")
    assert isinstance(precondition, str)  # noqa: S101 - narrowed by the membership check above
    if precondition == "cited":
        cited = raw.get("cited")
        if gate_id not in CITABLE:
            raise ValueError(f"{gate_id}: only {sorted(CITABLE)} may use cited evidence")
        if not isinstance(cited, str) or not cited:
            raise ValueError(f"{gate_id}: a cited portion must name its source and date")
        return ExternalPortion(name, (), precondition, cited)
    command = raw.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
        raise ValueError(f"{gate_id}: portion {name!r} needs a command")
    return ExternalPortion(name, tuple(command), precondition)


def gate_outcome(tests: Sequence[TestResult], portions: Sequence[Portion]) -> Outcome:
    """The worst outcome among the tests and portions; a gate without tests fails."""
    if not tests:
        return Outcome.FAIL
    seen = {result.outcome for result in tests} | {part.outcome for part in portions}
    return next(outcome for outcome in _SEVERITY if outcome in seen)


def read_results(path: Path) -> list[TestResult]:
    """Read the results file written by ``pytest --gate-results``; a missing or unreadable file is a failure."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        return [TestResult(str(e["node_id"]), Outcome(e["outcome"]), str(e["doc"])) for e in entries]
    except (OSError, ValueError, KeyError, TypeError):
        return [TestResult("<test run>", Outcome.FAIL, "the test run produced no readable results")]


def _run(command: Sequence[str], timeout: float = 60) -> str:
    try:
        completed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    return completed.stdout.strip() if completed.returncode == 0 else "unavailable"


def environment_record() -> dict[str, str]:
    """Facts about where the evidence was produced; an allowlist, never environment variable values."""
    from grenslan.server.mcp_endpoint import SUPPORTED_PROTOCOL_VERSION

    record = {
        "timestamp_utc": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "os": platform.platform(),
        "kernel": platform.release(),
        "python": platform.python_version(),
        "uv": _run(("uv", "--version")),
    }
    for name in VERSIONED:
        try:
            record[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            record[name] = "not installed"
    record["mcp_protocol_revision"] = SUPPORTED_PROTOCOL_VERSION
    record["searxng_build"] = _searxng_build()
    record["git_commit"] = _run(("git", "rev-parse", "HEAD"))
    status = _run(("git", "status", "--porcelain", "--untracked-files=no"))
    record["git_tree_clean"] = "unknown" if status == "unavailable" else ("yes" if not status else "no")
    return record


def _searxng_build() -> str:
    source = ROOT / "packaging" / "searxng" / "SOURCE"
    for line in source.read_text(encoding="utf-8").splitlines():
        if line.startswith("version="):
            return line.removeprefix("version=")
    return "unknown"


def _pytest_command(gate_id: str, results: Path) -> list[str]:
    return ["uv", "run", "--locked", "pytest", "--gate", gate_id, "--run-slow", "-q", "--gate-results", str(results)]


def _run_gate_tests(gate_id: str, directory: Path) -> tuple[list[TestResult], str]:
    results = directory / f"{gate_id}.json"
    command = _pytest_command(gate_id, results)
    log = directory / f"{gate_id}.log"
    with log.open("w", encoding="utf-8") as output:
        completed = subprocess.run(command, cwd=ROOT, stdout=output, stderr=subprocess.STDOUT, check=False)  # noqa: S603
    tests = read_results(results)
    if completed.returncode not in (0, 1, 5):
        tests.append(TestResult("<test run>", Outcome.FAIL, f"pytest exited with code {completed.returncode}"))
    shown = _pytest_command(gate_id, Path(f"<tmp>/{gate_id}.json"))
    return tests, shlex.join(shown)


class _Docker:
    """Builds the image once per run, the precondition of every docker-image portion."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._state: tuple[bool, str] | None = None

    def ready(self) -> tuple[bool, str]:
        if self._state is None:
            self._state = self._build()
        return self._state

    def _build(self) -> tuple[bool, str]:
        log = self._directory / "docker-build.log"
        try:
            with log.open("w", encoding="utf-8") as output:
                completed = subprocess.run(  # noqa: S603
                    BUILD,
                    cwd=ROOT,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    timeout=EXTERNAL_TIMEOUT_SECONDS,
                    check=False,
                )
        except FileNotFoundError:
            return False, "docker is not installed"
        except subprocess.TimeoutExpired:
            return False, "the image build did not finish in time"
        if completed.returncode != 0:
            return False, f"the image does not build ({shlex.join(BUILD)}): {_last_line(log)}"
        return True, "image built"


def _last_line(log: Path) -> str:
    lines = [line.strip() for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    return lines[-1][:300] if lines else "no output"


def _run_portion(portion: ExternalPortion, docker: _Docker, directory: Path) -> Portion:
    if portion.precondition == "cited":
        return Portion(portion.name, Outcome.PASS, "recorded evidence, not re-run", "", cited=portion.cited)
    command = shlex.join(portion.command)
    ready, detail = docker.ready()
    if not ready:
        return Portion(portion.name, Outcome.BLOCKED, detail, command)
    log = directory / f"{portion.name.replace(' ', '-')}.log"
    try:
        with log.open("w", encoding="utf-8") as output:
            completed = subprocess.run(  # noqa: S603
                portion.command,
                cwd=ROOT,
                stdout=output,
                stderr=subprocess.STDOUT,
                timeout=EXTERNAL_TIMEOUT_SECONDS,
                check=False,
            )
    except (OSError, subprocess.TimeoutExpired) as error:
        return Portion(portion.name, Outcome.FAIL, f"could not complete: {type(error).__name__}", command)
    outcome = Outcome.PASS if completed.returncode == 0 else Outcome.FAIL
    return Portion(portion.name, outcome, _last_line(log), command)


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_report(environment: Mapping[str, str], gates: Sequence[GateReport]) -> str:
    demonstrated = len(gates) == len(GATE_IDS) and all(gate.outcome is Outcome.PASS for gate in gates)
    lines = [
        "# Foundation milestone gate evidence",
        "",
        "Generated by `scripts/gate-evidence.sh` in the PRP-001 §8.1 format. Regenerate it; do not edit it by hand.",
        "",
        f"Milestone gate demonstrated: {'yes' if demonstrated else 'no'}",
        "",
        "## Environment",
        "",
        "Configuration is fixture configuration only; no secrets are recorded.",
        "",
        "| Fact | Value |",
        "|---|---|",
        *(f"| {_cell(key)} | {_cell(value)} |" for key, value in environment.items()),
        "",
        "## Summary",
        "",
        "| Gate | Outcome | Tests (pass / fail / not run) | Portions |",
        "|---|---|---|---|",
    ]
    for gate in gates:
        counts = [sum(1 for t in gate.tests if t.outcome is o) for o in (Outcome.PASS, Outcome.FAIL, Outcome.NOT_RUN)]
        parts = ", ".join(f"{p.name}: {p.outcome}{' (cited)' if p.cited else ''}" for p in gate.portions) or "none"
        lines.append(f"| {gate.spec.gate_id} | {gate.outcome} | {' / '.join(map(str, counts))} | {_cell(parts)} |")
    for gate in gates:
        lines += _gate_section(gate)
    return "\n".join(lines) + "\n"


def _gate_section(gate: GateReport) -> list[str]:
    spec = gate.spec
    lines = [
        "",
        f"## {spec.gate_id}: {gate.outcome}",
        "",
        f"- **Required assertion (PRP-001 §8):** {spec.title}",
        f"- **T references:** {', '.join(spec.t_refs)}",
        f"- **Command:** `{gate.command}`",
        "- **Expected:** every marked test passes and every listed portion passes.",
        f"- **Observed:** {gate.outcome}.",
        "- **Coverage:** the foundation portion of the referenced criteria; "
        "`docs/implementation/ACCEPTANCE-STATUS.md` records each criterion's status.",
        "",
        "Tests (the description states what each asserts, including what must not happen):",
        "",
        "| Test | Outcome | Asserts |",
        "|---|---|---|",
        *(f"| `{_cell(t.node_id)}` | {t.outcome} | {_cell(t.doc) or '—'} |" for t in gate.tests),
    ]
    lines += ["", "Negative assertions (tests asserting that something must not happen):", ""]
    for item in gate.spec.negative:
        outcomes = sorted({t.outcome for t in gate.tests if item.matches(t.node_id)}, key=_SEVERITY.index)
        observed = outcomes[0] if outcomes else "missing (FAIL)"
        lines.append(f"- `{_cell(item.test)}`: {_cell(item.asserts)} ({observed})")
    if gate.portions:
        lines += ["", "Portions outside pytest:", "", "| Portion | Outcome | Command | Detail |", "|---|---|---|---|"]
        for part in gate.portions:
            command = f"`{_cell(part.command)}`" if part.command else "—"
            detail = f"cited: {part.cited}" if part.cited else part.detail
            lines.append(f"| {_cell(part.name)} | {part.outcome} | {command} | {_cell(detail)} |")
    open_items = [t.node_id for t in gate.tests if t.outcome is not Outcome.PASS]
    open_items += [f"{p.name} ({p.outcome}: {p.detail})" for p in gate.portions if p.outcome is not Outcome.PASS]
    if not gate.tests:
        open_items.append("no test is marked for this gate")
    open_items += [f"listed negative assertion did not run: {item.test}" for item in gate.missing_negative()]
    if open_items:
        lines += ["", "Limitations and open items:", "", *(f"- {_cell(item)}" for item in open_items)]
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--gate", action="append", choices=GATE_IDS, help="run only this gate (repeatable)")
    parser.add_argument("--output", type=Path, default=EVIDENCE, help="directory for the report")
    args = parser.parse_args(argv)
    manifest = load_manifest(MANIFEST)
    selected = args.gate or list(GATE_IDS)
    environment = environment_record()
    reports: list[GateReport] = []
    with tempfile.TemporaryDirectory(prefix="grenslan-gates-") as scratch:
        directory = Path(scratch)
        docker = _Docker(directory)
        for gate_id in selected:
            spec = manifest[gate_id]
            print(f"{gate_id}: running", file=sys.stderr, flush=True)
            tests, command = _run_gate_tests(gate_id, directory)
            portions = [_run_portion(portion, docker, directory) for portion in spec.external]
            report = GateReport(spec, tests, portions, command)
            reports.append(report)
            print(f"{gate_id}: {report.outcome}", file=sys.stderr, flush=True)
    args.output.mkdir(parents=True, exist_ok=True)
    date = environment["timestamp_utc"][:10]
    suffix = "" if args.gate is None else "-partial"
    path = args.output / f"FOUNDATION-GATES-{date}{suffix}.md"
    path.write_text(render_report(environment, reports), encoding="utf-8")
    print(f"report: {path}", file=sys.stderr)
    for report in reports:
        print(f"{report.spec.gate_id}  {report.outcome}")
    return 1 if any(report.outcome is Outcome.FAIL for report in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
