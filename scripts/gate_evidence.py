"""Run a milestone's gate evidence and write a dated report.

The foundation milestone's gates (PRP-001 §8) are listed in
``tests/gates.toml``, the retrieval milestone's (PRP-002 §7) in
``tests/retrieval-gates.toml``, the extraction milestone's (PRP-003 §7) in
``tests/extraction-gates.toml``, the documents milestone's (PRP-004 §7) in
``tests/documents-gates.toml`` and the artifacts milestone's (PRP-005 §7) in
``tests/artifacts-gates.toml``. Each gate is run as its own pytest selection
(``--gate ID``), and its non-pytest portions are run when their precondition
holds. The report in ``docs/implementation/evidence/`` follows the
milestone's evidence format (PRP-001 §8.1, PRP-002 §7.1 or PRP-003 §7.1) and is
regenerated, never edited by hand. An existing report is never overwritten:
a later run on the same date gets a ``-2``, ``-3``, ... suffix.

Outcomes:

- PASS: every selected test and every portion passed (a cited portion counts
  as passed and is labeled with its source).
- FAIL: a test or portion failed or errored, or a foundation gate has no
  tests at all, or a retrieval or extraction gate has tests but lists no
  negative assertion.
- BLOCKED: the environment prevented a portion, such as an image that does
  not build.
- NOT RUN: a test or portion was deliberately not executed, such as a skip,
  or a retrieval or extraction gate has no evidence yet, or the gate lists a criterion it
  cannot verify yet (an ``unverified`` entry with its reference and reason).
  Such an entry is reported as a NOT RUN part beside the gate's own tests,
  which still run and keep their results; a failing test still fails the gate.

A gate's outcome is the worst of its parts, in the order FAIL, BLOCKED,
NOT RUN, PASS. ``--import-results`` merges the results of a run in the test
container (browser tests do not run on the host) with each gate's host run,
and given more than once merges each such run in turn. Per test: FAIL if any
run failed it, else PASS if any run passed it, else BLOCKED or NOT RUN. A
mapped test that no run executed leaves the gate NOT RUN. The script exits 1 if any gate failed and 0 otherwise; the
report says whether the milestone gate is demonstrated.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import importlib.metadata
import itertools
import json
import platform
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tests" / "support") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests" / "support"))

from gate_ids import (  # noqa: E402 - needs the path above
    ARTIFACTS_GATE_IDS,
    DOCUMENTS_GATE_IDS,
    EXTRACTION_GATE_IDS,
    FOUNDATION_GATE_IDS,
    INTEGRATION_GATE_IDS,
    RETRIEVAL_GATE_IDS,
)

MANIFEST = ROOT / "tests" / "gates.toml"
RETRIEVAL_MANIFEST = ROOT / "tests" / "retrieval-gates.toml"
EXTRACTION_MANIFEST = ROOT / "tests" / "extraction-gates.toml"
DOCUMENTS_MANIFEST = ROOT / "tests" / "documents-gates.toml"
ARTIFACTS_MANIFEST = ROOT / "tests" / "artifacts-gates.toml"
INTEGRATION_MANIFEST = ROOT / "tests" / "integration-gates.toml"
EVIDENCE = ROOT / "docs" / "implementation" / "evidence"
IMAGE = "grenslan:gate"
BUILD = ("docker", "build", "-f", "docker/Dockerfile", "-t", IMAGE, ".")
EXTERNAL_TIMEOUT_SECONDS = 1800
PRECONDITIONS = frozenset({"docker-image", "cited", "none"})
VERSIONED = ("mcp", "starlette", "uvicorn", "anyio", "httpx2")


class Outcome(StrEnum):
    PASS = "PASS"  # noqa: S105 - an outcome name, not a credential
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    NOT_RUN = "NOT RUN"


_SEVERITY = (Outcome.FAIL, Outcome.BLOCKED, Outcome.NOT_RUN, Outcome.PASS)


@dataclass(frozen=True)
class Milestone:
    """One milestone's gates, manifest and report naming.

    ``require_tests``: a gate with no tests fails. Without it, a gate with no
    tests and no portions is NOT RUN, and one with tests must list a negative
    assertion.
    """

    name: str
    gate_ids: tuple[str, ...]
    manifest: Path
    report_prefix: str
    heading: str
    source: str
    citable: frozenset[str]
    require_tests: bool
    extras: tuple[str, ...] = ()
    """The project's optional dependency groups its gates' tests need installed, such as ``layout``."""


MILESTONES: dict[str, Milestone] = {
    "foundation": Milestone(
        "foundation",
        FOUNDATION_GATE_IDS,
        MANIFEST,
        "FOUNDATION-GATES",
        "Foundation milestone gate evidence",
        "PRP-001 §8",
        frozenset({"F-G09"}),
        require_tests=True,
    ),
    "retrieval": Milestone(
        "retrieval",
        RETRIEVAL_GATE_IDS,
        RETRIEVAL_MANIFEST,
        "RETRIEVAL-GATES",
        "Retrieval milestone gate evidence",
        "PRP-002 §7",
        frozenset(),
        require_tests=False,
    ),
    "extraction": Milestone(
        "extraction",
        EXTRACTION_GATE_IDS,
        EXTRACTION_MANIFEST,
        "EXTRACTION-GATES",
        "Extraction milestone gate evidence",
        "PRP-003 §7",
        frozenset(),
        require_tests=False,
    ),
    "documents": Milestone(
        "documents",
        DOCUMENTS_GATE_IDS,
        DOCUMENTS_MANIFEST,
        "DOCUMENTS-GATES",
        "Documents milestone gate evidence",
        "PRP-004 §7",
        frozenset(),
        require_tests=False,
        extras=("layout",),
    ),
    "artifacts": Milestone(
        "artifacts",
        ARTIFACTS_GATE_IDS,
        ARTIFACTS_MANIFEST,
        "ARTIFACTS-GATES",
        "Artifacts milestone gate evidence",
        "PRP-005 §7",
        frozenset(),
        require_tests=False,
        extras=("layout",),
    ),
    "integration": Milestone(
        "integration",
        INTEGRATION_GATE_IDS,
        INTEGRATION_MANIFEST,
        "INTEGRATION-GATES",
        "Integration milestone gate evidence",
        "PRP-006 §7",
        frozenset(),
        require_tests=False,
        extras=("layout",),
    ),
}


@dataclass(frozen=True)
class ExternalPortion:
    name: str
    command: tuple[str, ...]
    precondition: str
    cited: str | None = None
    timeout_seconds: float = EXTERNAL_TIMEOUT_SECONDS


@dataclass(frozen=True)
class NegativeAssertion:
    """A test that asserts something must not happen, and what that is."""

    test: str
    asserts: str

    def matches(self, node_id: str) -> bool:
        return node_id == self.test or node_id.startswith(f"{self.test}[")


@dataclass(frozen=True)
class UnverifiedCriterion:
    """A criterion a gate references but cannot verify yet, and the one-line reason why."""

    ref: str
    reason: str


@dataclass(frozen=True)
class GateSpec:
    gate_id: str
    title: str
    t_refs: tuple[str, ...]
    external: tuple[ExternalPortion, ...] = ()
    negative: tuple[NegativeAssertion, ...] = ()
    unverified: tuple[UnverifiedCriterion, ...] = ()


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
    require_tests: bool = True

    @property
    def outcome(self) -> Outcome:
        if self.missing_negative() or self.unlisted_negative():
            return Outcome.FAIL
        outcome = gate_outcome(self.tests, self.portions, require_tests=self.require_tests)
        if self.spec.unverified:
            return min(outcome, Outcome.NOT_RUN, key=_SEVERITY.index)
        return outcome

    def unlisted_negative(self) -> bool:
        """A gate that need not have tests, has some, and names no negative assertion."""
        return not self.require_tests and bool(self.tests) and not self.spec.negative

    def missing_negative(self) -> list[NegativeAssertion]:
        """Listed negative-assertion tests with no result in this gate's run."""
        return [item for item in self.spec.negative if not any(item.matches(t.node_id) for t in self.tests)]


def load_manifest(path: Path, milestone: Milestone = MILESTONES["foundation"]) -> dict[str, GateSpec]:
    """Read and check a milestone's gate manifest; raises ValueError naming the problem."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    gate_ids = milestone.gate_ids
    if set(data) != set(gate_ids):
        missing = sorted(set(gate_ids) - set(data))
        extra = sorted(set(data) - set(gate_ids))
        raise ValueError(
            f"the manifest must list exactly {gate_ids[0]} to {gate_ids[-1]} (missing {missing}, unexpected {extra})"
        )
    specs: dict[str, GateSpec] = {}
    for gate_id in gate_ids:
        entry = data[gate_id]
        title, refs = entry.get("title"), entry.get("t_refs")
        if not isinstance(title, str) or not title or not isinstance(refs, list) or not refs:
            raise ValueError(f"{gate_id}: a title and at least one T reference are required")
        portions = tuple(_portion(gate_id, raw, milestone.citable) for raw in entry.get("external", []))
        negative = tuple(_negative(gate_id, raw) for raw in entry.get("negative", []))
        if milestone.require_tests and not negative:
            raise ValueError(f"{gate_id}: at least one negative assertion is required")
        unverified = tuple(_unverified(gate_id, raw) for raw in entry.get("unverified", []))
        specs[gate_id] = GateSpec(gate_id, title, tuple(str(ref) for ref in refs), portions, negative, unverified)
    return specs


def _negative(gate_id: str, raw: Mapping[str, object]) -> NegativeAssertion:
    test, asserts = raw.get("test"), raw.get("asserts")
    if not isinstance(test, str) or "::" not in test or not isinstance(asserts, str) or not asserts:
        raise ValueError(f"{gate_id}: a negative assertion needs a test node ID and what it asserts")
    return NegativeAssertion(test, asserts)


def _unverified(gate_id: str, raw: Mapping[str, object]) -> UnverifiedCriterion:
    ref, reason = raw.get("ref"), raw.get("reason")
    if (
        set(raw) != {"ref", "reason"}
        or not isinstance(ref, str)
        or not ref
        or not isinstance(reason, str)
        or not reason
        or "\n" in reason
    ):
        raise ValueError(f"{gate_id}: an unverified entry needs exactly a ref and a one-line reason")
    return UnverifiedCriterion(ref, reason)


def _portion(gate_id: str, raw: Mapping[str, object], citable: frozenset[str]) -> ExternalPortion:
    name, precondition = raw.get("name"), raw.get("precondition")
    if not isinstance(name, str) or not name or precondition not in PRECONDITIONS:
        raise ValueError(f"{gate_id}: an external portion needs a name and a precondition in {sorted(PRECONDITIONS)}")
    assert isinstance(precondition, str)  # noqa: S101 - narrowed by the membership check above
    if precondition == "cited":
        cited = raw.get("cited")
        if gate_id not in citable:
            raise ValueError(f"{gate_id}: only {sorted(citable)} may use cited evidence")
        if not isinstance(cited, str) or not cited:
            raise ValueError(f"{gate_id}: a cited portion must name its source and date")
        return ExternalPortion(name, (), precondition, cited)
    command = raw.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
        raise ValueError(f"{gate_id}: portion {name!r} needs a command")
    timeout = raw.get("timeout_seconds", EXTERNAL_TIMEOUT_SECONDS)
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout <= 0:
        raise ValueError(f"{gate_id}: portion {name!r} timeout_seconds must be a positive number")
    return ExternalPortion(name, tuple(command), precondition, timeout_seconds=float(timeout))


def gate_outcome(tests: Sequence[TestResult], portions: Sequence[Portion], *, require_tests: bool = True) -> Outcome:
    """The worst outcome among the tests and portions.

    With ``require_tests`` a gate without tests fails; without it, a gate with
    neither tests nor portions has not been run.
    """
    if not tests:
        if require_tests:
            return Outcome.FAIL
        if not portions:
            return Outcome.NOT_RUN
    seen = {result.outcome for result in tests} | {part.outcome for part in portions}
    return next(outcome for outcome in _SEVERITY if outcome in seen)


def read_results(path: Path) -> list[TestResult]:
    """Read the results file written by ``pytest --gate-results``; a missing or unreadable file is a failure."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        return [TestResult(str(e["node_id"]), Outcome(e["outcome"]), str(e["doc"])) for e in entries]
    except OSError, ValueError, KeyError, TypeError:
        return [TestResult("<test run>", Outcome.FAIL, "the test run produced no readable results")]


def merge_results(host: Sequence[TestResult], imported: Sequence[TestResult]) -> list[TestResult]:
    """Combine the host run with an imported run, one result per node ID.

    A test fails if either run failed it; otherwise it passes if either run
    passed it; otherwise it is blocked if either run was blocked, and not run
    if neither ran it. A test only one run knows keeps that run's result. The
    description comes from the run that decided the outcome.
    """
    merged: dict[str, TestResult] = {result.node_id: result for result in host}
    for result in imported:
        current = merged.get(result.node_id)
        if current is None:
            merged[result.node_id] = result
            continue
        outcome = _merged_outcome(current.outcome, result.outcome)
        merged[result.node_id] = result if outcome is not current.outcome else current
    return list(merged.values())


_MERGE_ORDER = (Outcome.FAIL, Outcome.PASS, Outcome.BLOCKED, Outcome.NOT_RUN)


def _merged_outcome(first: Outcome, second: Outcome) -> Outcome:
    return min(first, second, key=_MERGE_ORDER.index)


def read_imported(path: Path) -> list[tuple[TestResult, frozenset[str] | None]]:
    """Read an imported results file with each test's gates.

    An entry without a ``gates`` field belongs to no gate and is dropped. A
    file or ``gates`` value that cannot be read becomes a failure paired with
    ``None``, which every gate that imports the file includes.
    """
    unreadable = TestResult("<imported run>", Outcome.FAIL, "the imported results are malformed")
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        parsed: list[tuple[TestResult, frozenset[str] | None]] = []
        for entry in entries:
            result = TestResult(str(entry["node_id"]), Outcome(entry["outcome"]), str(entry["doc"]))
            if "gates" not in entry:
                continue
            gates = entry["gates"]
            if not isinstance(gates, list) or not all(isinstance(gate, str) for gate in gates):
                parsed.append((unreadable, None))
                continue
            parsed.append((result, frozenset(gates)))
    except OSError, ValueError, KeyError, TypeError:
        return [(TestResult("<imported run>", Outcome.FAIL, "the imported results are missing or unreadable"), None)]
    return parsed


def read_import_environment(path: Path) -> dict[str, str] | None:
    """The imported run's image, command, date and, if recorded, seccomp profile digest.

    ``None`` if the record is missing or unreadable, or lacks the image, command or date.
    """
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        found = {key: str(record[key]) for key in ("image", "command", "date")}
        if "seccomp profile" in record:
            found["seccomp profile"] = str(record["seccomp profile"])
        return found
    except OSError, ValueError, KeyError, TypeError, AttributeError:
        return None


def _imported_for_gate(gate_id: str, imported: Sequence[tuple[TestResult, frozenset[str] | None]]) -> list[TestResult]:
    """The imported results marked for a gate, and the failure entries that apply to every gate."""
    found: dict[str, TestResult] = {}
    for result, gates in imported:
        if gates is None or gate_id in gates:
            found.setdefault(result.node_id, result)
    return list(found.values())


def _run(command: Sequence[str], timeout: float = 60) -> str:
    try:
        completed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
    except OSError, subprocess.TimeoutExpired:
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
    """The pytest run of one gate, with the dependency groups its milestone's tests need, so none of them skips."""
    milestone = next(item for item in MILESTONES.values() if gate_id in item.gate_ids)
    extras = [argument for extra in milestone.extras for argument in ("--extra", extra)]
    return [
        "uv", "run", "--locked", *extras,
        "pytest", "--gate", gate_id, "--run-slow", "-q", "--gate-results", str(results),
    ]  # fmt: skip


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
    if portion.precondition == "docker-image":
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
                timeout=portion.timeout_seconds,
                check=False,
            )
    except (OSError, subprocess.TimeoutExpired) as error:
        return Portion(portion.name, Outcome.FAIL, f"could not complete: {type(error).__name__}", command)
    outcome = Outcome.PASS if completed.returncode == 0 else Outcome.FAIL
    parts = [part for part in (_nested_report(log), _nested_shortfall(log), _failed_checks(log)) if part]
    parts.append(_last_line(log))
    return Portion(portion.name, outcome, "; ".join(parts), command)


_FAILED_CHECKS_SHOWN = 5


def _failed_checks(log: Path) -> str | None:
    """The checks a portion printed as ``FAIL  <check>``, or ``None`` when it printed none."""
    failed = [
        line.removeprefix("FAIL").strip()
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.startswith("FAIL  ")
    ]
    if not failed:
        return None
    shown = "; ".join(check[:200] for check in failed[:_FAILED_CHECKS_SHOWN])
    more = len(failed) - _FAILED_CHECKS_SHOWN
    return f"failed checks: {shown}" + (f" and {more} more" if more > 0 else "")


_GATE_LINE = re.compile(r"^([A-Z]-G\d\d)\s+(FAIL|BLOCKED|NOT RUN)$")


def _nested_shortfall(log: Path) -> str | None:
    """The gates a nested gate run's summary reports as not passed, or ``None`` when it names none."""
    found: dict[str, str] = {}
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        if matched := _GATE_LINE.match(line.strip()):
            found[matched.group(1)] = matched.group(2)
    if not found:
        return None
    return "not passed: " + ", ".join(f"{gate} {outcome}" for gate, outcome in found.items())


def _nested_report(log: Path) -> str | None:
    """The ``report:`` line a nested gate run printed, with the path relative to the repository when possible."""
    found = None
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("report: "):
            found = line.removeprefix("report: ").strip()
    if found is None:
        return None
    with contextlib.suppress(ValueError):
        found = str(Path(found).relative_to(ROOT))
    return f"report: {found}"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _report_names(directory: Path, prefix: str, date: str, *, partial: bool) -> Iterator[Path]:
    stem = f"{prefix}-{date}{'-partial' if partial else ''}"
    yield directory / f"{stem}.md"
    for number in itertools.count(2):
        yield directory / f"{stem}-{number}.md"


def report_path(directory: Path, prefix: str, date: str, *, partial: bool) -> Path:
    """The report's path: ``PREFIX-DATE[-partial].md``, or the first free ``-2``, ``-3``, ... variant."""
    return next(path for path in _report_names(directory, prefix, date, partial=partial) if not path.exists())


def write_report(directory: Path, prefix: str, date: str, *, partial: bool, text: str) -> Path:
    """Write the report under the first free name, creating it exclusively so that no report is ever replaced."""
    for path in _report_names(directory, prefix, date, partial=partial):
        if path.exists():
            continue
        try:
            with path.open("x", encoding="utf-8") as output:
                output.write(text)
        except FileExistsError:
            continue
        return path
    raise AssertionError("unreachable: the report names are unbounded")  # pragma: no cover


def render_report(
    environment: Mapping[str, str], gates: Sequence[GateReport], milestone: Milestone = MILESTONES["foundation"]
) -> str:
    demonstrated = len(gates) == len(milestone.gate_ids) and all(gate.outcome is Outcome.PASS for gate in gates)
    lines = [
        f"# {milestone.heading}",
        "",
        f"Generated by `scripts/gate-evidence.sh` in the {milestone.source}.1 format. "
        "Regenerate it; do not edit it by hand.",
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
        parts = (
            ", ".join(
                [f"{p.name}: {p.outcome}{' (cited)' if p.cited else ''}" for p in gate.portions]
                + [f"{item.ref}: {Outcome.NOT_RUN} (unverified)" for item in gate.spec.unverified]
            )
            or "none"
        )
        lines.append(f"| {gate.spec.gate_id} | {gate.outcome} | {' / '.join(map(str, counts))} | {_cell(parts)} |")
    for gate in gates:
        lines += _gate_section(gate, milestone)
    return "\n".join(lines) + "\n"


def _gate_section(gate: GateReport, milestone: Milestone) -> list[str]:
    spec = gate.spec
    lines = [
        "",
        f"## {spec.gate_id}: {gate.outcome}",
        "",
        f"- **Required assertion ({milestone.source}):** {spec.title}",
        f"- **T references:** {', '.join(spec.t_refs)}",
        f"- **Command:** `{gate.command}`",
        "- **Expected:** every marked test passes and every listed portion passes.",
        f"- **Observed:** {gate.outcome}.",
        f"- **Coverage:** the {milestone.name} portion of the referenced criteria; "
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
    if gate.spec.unverified:
        lines += [
            "",
            "Criteria this gate does not verify yet:",
            "",
            "| Criterion | Outcome | Reason |",
            "|---|---|---|",
        ]
        lines += [f"| {_cell(item.ref)} | {Outcome.NOT_RUN} | {_cell(item.reason)} |" for item in gate.spec.unverified]
    open_items = [t.node_id for t in gate.tests if t.outcome is not Outcome.PASS]
    open_items += [f"{p.name} ({p.outcome}: {p.detail})" for p in gate.portions if p.outcome is not Outcome.PASS]
    open_items += [f"{item.ref} unverified: {item.reason}" for item in gate.spec.unverified]
    if not gate.tests:
        open_items.append("no test is marked for this gate")
    if gate.unlisted_negative():
        open_items.append("no negative assertion is listed for this gate")
    open_items += [f"listed negative assertion did not run: {item.test}" for item in gate.missing_negative()]
    if open_items:
        lines += ["", "Limitations and open items:", "", *(f"- {_cell(item)}" for item in open_items)]
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--milestone", choices=sorted(MILESTONES), default="foundation", help="the milestone to run")
    parser.add_argument("--gate", action="append", metavar="ID", help="run only this milestone gate (repeatable)")
    parser.add_argument("--output", type=Path, default=EVIDENCE, help="directory for the report")
    parser.add_argument(
        "--require-demonstrated",
        action="store_true",
        help="exit 1 unless every selected gate passed (and, with no --gate, the milestone gate is demonstrated)",
    )
    parser.add_argument(
        "--import-results",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help="results of a test-container run to merge (repeatable, one per --import-environment)",
    )
    parser.add_argument(
        "--import-environment",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help="image, command and date of the imported run given by the --import-results in the same position",
    )
    args = parser.parse_args(argv)
    if len(args.import_results) != len(args.import_environment):
        parser.error("each --import-results needs its own --import-environment, in the same order")
    milestone = MILESTONES[args.milestone]
    for gate_id in args.gate or ():
        if gate_id not in milestone.gate_ids:
            parser.error(f"{gate_id} is not a {milestone.name} gate")
    manifest = load_manifest(milestone.manifest, milestone)
    selected = args.gate or list(milestone.gate_ids)
    environment = environment_record()
    runs: list[list[tuple[TestResult, frozenset[str] | None]]] = []
    for number, (results, record) in enumerate(zip(args.import_results, args.import_environment, strict=True), 1):
        imported = read_imported(results)
        run = read_import_environment(record)
        if run is None:
            unreadable = TestResult("<imported run>", Outcome.FAIL, "the imported run's environment is unreadable")
            imported.append((unreadable, None))
            run = {"image": "unavailable", "command": "unavailable", "date": "unavailable"}
        label = "imported run" if number == 1 else f"imported run {number}"
        environment.update({f"{label} {key}": value for key, value in run.items()})
        runs.append(imported)
    reports: list[GateReport] = []
    with tempfile.TemporaryDirectory(prefix="grenslan-gates-") as scratch:
        directory = Path(scratch)
        docker = _Docker(directory)
        for gate_id in selected:
            spec = manifest[gate_id]
            print(f"{gate_id}: running", file=sys.stderr, flush=True)
            tests, command = _run_gate_tests(gate_id, directory)
            for imported in runs:
                tests = merge_results(tests, _imported_for_gate(gate_id, imported))
            portions = [_run_portion(portion, docker, directory) for portion in spec.external]
            report = GateReport(spec, tests, portions, command, require_tests=milestone.require_tests)
            reports.append(report)
            print(f"{gate_id}: {report.outcome}", file=sys.stderr, flush=True)
    args.output.mkdir(parents=True, exist_ok=True)
    date = environment["timestamp_utc"][:10]
    text = render_report(environment, reports, milestone)
    path = write_report(args.output, milestone.report_prefix, date, partial=args.gate is not None, text=text)
    print(f"report: {path}", file=sys.stderr)
    for report in reports:
        print(f"{report.spec.gate_id}  {report.outcome}")
    if args.require_demonstrated:
        complete = args.gate is not None or len(reports) == len(milestone.gate_ids)
        return 0 if complete and all(report.outcome is Outcome.PASS for report in reports) else 1
    return 1 if any(report.outcome is Outcome.FAIL for report in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
