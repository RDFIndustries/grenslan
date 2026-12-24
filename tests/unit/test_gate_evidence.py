"""The milestone gate evidence runner (scripts/gate_evidence.py)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

import gate_evidence
from gate_evidence import (
    MILESTONES,
    ExternalPortion,
    GateReport,
    GateSpec,
    NegativeAssertion,
    Outcome,
    Portion,
    TestResult,
    UnverifiedCriterion,
    environment_record,
    gate_outcome,
    load_manifest,
    merge_results,
    read_results,
    render_report,
    report_path,
)
from gate_ids import (
    ARTIFACTS_GATE_IDS,
    DOCUMENTS_GATE_IDS,
    EXTRACTION_GATE_IDS,
    FOUNDATION_GATE_IDS,
    INTEGRATION_GATE_IDS,
    RETRIEVAL_GATE_IDS,
)

MANIFEST = Path(__file__).resolve().parents[1] / "gates.toml"
CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"
INI = "[pytest]\nasyncio_default_fixture_loop_scope = function\nmarkers =\n    gate(*ids): g\n    slow: s\n"
PASS, FAIL, BLOCKED, NOT_RUN = Outcome.PASS, Outcome.FAIL, Outcome.BLOCKED, Outcome.NOT_RUN


def with_conftest(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makeini(INI)


def result(outcome: Outcome, node_id: str = "tests/unit/test_x.py::test_x") -> TestResult:
    return TestResult(node_id=node_id, outcome=outcome, doc="")


def portion(outcome: Outcome, cited: str | None = None) -> Portion:
    return Portion(name="portion", outcome=outcome, detail="detail", command="cmd", cited=cited)


@pytest.mark.parametrize(
    ("tests", "portions", "expected"),
    [
        ([PASS], [], PASS),
        ([PASS], [PASS], PASS),
        ([PASS], [NOT_RUN], NOT_RUN),
        ([PASS], [BLOCKED], BLOCKED),
        ([PASS, NOT_RUN], [BLOCKED], BLOCKED),
        ([FAIL], [BLOCKED], FAIL),
        ([PASS], [FAIL], FAIL),
        ([NOT_RUN], [], NOT_RUN),
        ([PASS, NOT_RUN], [], NOT_RUN),
    ],
)
def test_gate_outcome_takes_the_worst_portion(tests: list[Outcome], portions: list[Outcome], expected: Outcome) -> None:
    assert gate_outcome([result(o) for o in tests], [portion(o) for o in portions]) is expected


def test_gate_with_nothing_collected_fails() -> None:
    assert gate_outcome([], []) is FAIL
    assert gate_outcome([], [portion(PASS)]) is FAIL


def test_cited_portion_counts_as_pass() -> None:
    cited = portion(PASS, cited="FOUNDATION-VALIDATION.md §6.5")
    assert gate_outcome([result(PASS)], [cited]) is PASS
    spec = load_manifest(MANIFEST)["F-G09"]
    text = render_report({}, [GateReport(spec, [result(PASS)], [cited], "uv run pytest --gate F-G09")])
    assert "cited" in text
    assert "§6.5" in text


def test_errors_count_as_failures(pytester: pytest.Pytester) -> None:
    with_conftest(pytester)
    pytester.makepyfile(
        """
        import pytest

        @pytest.fixture
        def broken():
            raise RuntimeError("setup")

        def test_ok():
            \"\"\"Nothing is sent.

            More detail.
            \"\"\"

        def test_err(broken):
            pass

        def test_fail():
            assert False

        @pytest.mark.slow
        def test_skip():
            pass
        """
    )
    results = pytester.path / "results.json"
    pytester.runpytest("--gate-results", str(results))
    outcomes = {r.node_id.rsplit("::", 1)[1]: (r.outcome, r.doc) for r in read_results(results)}
    assert outcomes == {
        "test_ok": (PASS, "Nothing is sent."),
        "test_err": (FAIL, ""),
        "test_fail": (FAIL, ""),
        "test_skip": (NOT_RUN, "slow: run with --run-slow"),
    }


def test_a_collection_error_is_a_failure(pytester: pytest.Pytester) -> None:
    with_conftest(pytester)
    pytester.makepyfile("import missing_module_for_the_test\n\ndef test_a():\n    pass\n")
    results = pytester.path / "results.json"
    pytester.runpytest("--gate-results", str(results))
    assert [r.outcome for r in read_results(results)] == [FAIL]


def test_a_missing_results_file_is_a_failure(tmp_path: Path) -> None:
    assert [r.outcome for r in read_results(tmp_path / "absent.json")] == [FAIL]


def test_manifest_lists_exactly_the_twenty_gates(tmp_path: Path) -> None:
    manifest = load_manifest(MANIFEST)
    assert set(manifest) == set(FOUNDATION_GATE_IDS)
    for gate_id, spec in manifest.items():
        assert spec.gate_id == gate_id
        assert spec.title
        assert spec.t_refs
    assert [p.precondition for p in manifest["F-G09"].external] == ["cited"]
    broken = tmp_path / "gates.toml"
    broken.write_text(MANIFEST.read_text().replace("[F-G20]", "[F-G21]"))
    with pytest.raises(ValueError, match="F-G20"):
        load_manifest(broken)


def test_a_cited_portion_is_only_allowed_for_f_g09(tmp_path: Path) -> None:
    broken = tmp_path / "gates.toml"
    broken.write_text(
        MANIFEST.read_text().replace(
            "[F-G20]", '[[F-G19.external]]\nname = "x"\nprecondition = "cited"\ncited = "somewhere"\n\n[F-G20]'
        )
    )
    with pytest.raises(ValueError, match="cited"):
        load_manifest(broken)


def test_environment_record_has_no_environment_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRENSLAN_TEST_SECRET", "s3cr3t-value")
    record = environment_record()
    assert set(record) == {
        "timestamp_utc",
        "os",
        "kernel",
        "python",
        "uv",
        "mcp",
        "starlette",
        "uvicorn",
        "anyio",
        "httpx2",
        "mcp_protocol_revision",
        "searxng_build",
        "git_commit",
        "git_tree_clean",
    }
    assert not any("s3cr3t-value" in value for value in record.values())
    assert record["mcp_protocol_revision"] == "2026-07-28"


def test_report_has_the_evidence_fields_for_each_gate() -> None:
    manifest = load_manifest(MANIFEST)
    reports = [
        GateReport(
            manifest["F-G04"], [TestResult("tests/a.py::test_denied", PASS, "Denies a revoked token.")], [], "c4"
        ),
        GateReport(manifest["F-G17"], [result(PASS)], [portion(BLOCKED)], "c17"),
    ]
    text = render_report({"timestamp_utc": "2026-11-28T00:00:00Z"}, reports)
    for gate_id, refs, command in (
        ("F-G04", manifest["F-G04"].t_refs, "c4"),
        ("F-G17", manifest["F-G17"].t_refs, "c17"),
    ):
        assert gate_id in text
        assert all(ref in text for ref in refs)
        assert command in text
    assert "tests/a.py::test_denied" in text
    assert "Denies a revoked token." in text
    assert "BLOCKED" in text
    assert "2026-11-28T00:00:00Z" in text
    assert "Milestone gate demonstrated: no" in text


def listed(gate_id: str) -> list[TestResult]:
    """A passing result for each negative-assertion test the manifest lists for the gate."""
    return [result(PASS, item.test) for item in load_manifest(MANIFEST)[gate_id].negative]


def test_report_says_demonstrated_only_when_every_gate_passes() -> None:
    manifest = load_manifest(MANIFEST)
    reports = [GateReport(manifest[g], listed(g), [], "c") for g in FOUNDATION_GATE_IDS]
    assert "Milestone gate demonstrated: yes" in render_report({}, reports)


def test_every_gate_lists_a_negative_assertion(tmp_path: Path) -> None:
    """The manifest names at least one test per gate that asserts something must not happen."""
    manifest = load_manifest(MANIFEST)
    for spec in manifest.values():
        assert spec.negative, spec.gate_id
        assert all(item.test.startswith("tests/") and "::" in item.test and item.asserts for item in spec.negative)
    stripped = tmp_path / "gates.toml"
    text = MANIFEST.read_text()
    start = text.index("[[F-G20.negative]]")
    stripped.write_text(text[:start])
    with pytest.raises(ValueError, match=r"F-G20: .*negative"):
        load_manifest(stripped)


def test_a_listed_negative_assertion_that_did_not_run_fails_the_gate() -> None:
    """Renaming or deleting a listed negative-assertion test fails its gate instead of passing silently."""
    spec = load_manifest(MANIFEST)["F-G04"]
    assert GateReport(spec, [result(PASS)], [], "c").outcome is FAIL
    assert GateReport(spec, listed("F-G04"), [], "c").outcome is PASS


def test_a_parametrized_negative_assertion_matches_its_cases() -> None:
    spec = load_manifest(MANIFEST)["F-G04"]
    cases = [result(PASS, f"{item.test}[case]") for item in spec.negative]
    assert GateReport(spec, cases, [], "c").outcome is PASS


def test_report_names_each_gates_negative_assertions() -> None:
    manifest = load_manifest(MANIFEST)
    text = render_report({}, [GateReport(manifest["F-G13"], listed("F-G13"), [], "c")])
    assert "Negative assertions" in text
    for item in manifest["F-G13"].negative:
        assert item.test in text
        assert item.asserts in text


def test_a_test_that_never_ran_is_not_a_pass(pytester: pytest.Pytester) -> None:
    with_conftest(pytester)
    pytester.makepyfile("def test_first():\n    assert False\n\ndef test_second():\n    pass\n")
    results = pytester.path / "results.json"
    pytester.runpytest("-x", "--gate-results", str(results))
    assert [r.outcome for r in read_results(results)] == [FAIL, NOT_RUN]


def test_a_skip_whose_reason_starts_with_blocked_is_blocked(pytester: pytest.Pytester) -> None:
    """A test the environment prevents says so with pytest.skip("BLOCKED: ...") and is not counted as not run."""
    with_conftest(pytester)
    pytester.makepyfile(
        """
        import pytest

        def test_blocked():
            pytest.skip("BLOCKED: no wheel source is reachable")

        def test_skipped():
            pytest.skip("deliberately not run")
        """
    )
    results = pytester.path / "results.json"
    pytester.runpytest("--gate-results", str(results))
    assert [(r.outcome, r.doc) for r in read_results(results)] == [
        (BLOCKED, "BLOCKED: no wheel source is reachable"),
        (NOT_RUN, "deliberately not run"),
    ]


def test_report_path_never_reuses_an_existing_name(tmp_path: Path) -> None:
    def name(partial: bool = False) -> str:
        return report_path(tmp_path, "FOUNDATION-GATES", "2026-11-29", partial=partial).name

    assert name() == "FOUNDATION-GATES-2026-11-29.md"
    existing = tmp_path / "FOUNDATION-GATES-2026-11-29.md"
    existing.write_bytes(b"original evidence")
    assert name() == "FOUNDATION-GATES-2026-11-29-2.md"
    (tmp_path / "FOUNDATION-GATES-2026-11-29-2.md").write_bytes(b"second")
    assert name() == "FOUNDATION-GATES-2026-11-29-3.md"
    assert name(partial=True) == "FOUNDATION-GATES-2026-11-29-partial.md"
    (tmp_path / "FOUNDATION-GATES-2026-11-29-partial.md").write_bytes(b"partial")
    assert name(partial=True) == "FOUNDATION-GATES-2026-11-29-partial-2.md"
    assert existing.read_bytes() == b"original evidence"


def test_empty_retrieval_gate_is_not_run() -> None:
    assert gate_outcome([], [], require_tests=False) is NOT_RUN
    assert gate_outcome([], [], require_tests=True) is FAIL


def test_retrieval_gate_with_only_portions_takes_their_outcome() -> None:
    assert gate_outcome([], [portion(PASS)], require_tests=False) is PASS
    assert gate_outcome([], [portion(FAIL)], require_tests=False) is FAIL
    assert gate_outcome([], [portion(BLOCKED)], require_tests=False) is BLOCKED


def test_retrieval_gate_with_tests_but_no_negative_fails() -> None:
    """A retrieval gate that has evidence must also name what it asserts must not happen."""
    spec = GateSpec("R-G02", "Controlled static source", ("T-392",))
    report = GateReport(spec, [result(PASS, "tests/x.py::test_a")], [], "c", require_tests=False)
    assert report.outcome is FAIL
    text = render_report({}, [report], MILESTONES["retrieval"])
    assert "no negative assertion is listed" in text


def retrieval_manifest_text(extra: str = "") -> str:
    entries = "".join(f'[{gate_id}]\ntitle = "t {gate_id}"\nt_refs = ["T-384"]\n\n' for gate_id in RETRIEVAL_GATE_IDS)
    return entries + extra


def test_retrieval_manifest_may_omit_negatives(tmp_path: Path) -> None:
    path = tmp_path / "retrieval-gates.toml"
    path.write_text(retrieval_manifest_text())
    manifest = load_manifest(path, MILESTONES["retrieval"])
    assert list(manifest) == list(RETRIEVAL_GATE_IDS)
    assert all(spec.negative == () for spec in manifest.values())
    with pytest.raises(ValueError, match="F-G01 to F-G20"):
        load_manifest(path)


def test_retrieval_milestone_allows_no_cited_portion(tmp_path: Path) -> None:
    path = tmp_path / "retrieval-gates.toml"
    cited = '[[R-G01.external]]\nname = "old"\nprecondition = "cited"\ncited = "somewhere, 2026-11-28"\n'
    path.write_text(retrieval_manifest_text().replace("[R-G02]", cited + "\n[R-G02]"))
    with pytest.raises(ValueError, match="cited"):
        load_manifest(path, MILESTONES["retrieval"])


def test_portion_timeout_and_none_precondition_are_read(tmp_path: Path) -> None:
    path = tmp_path / "retrieval-gates.toml"
    portion_text = '[[R-G01.external]]\nname = "run"\ncommand = ["true"]\nprecondition = "none"\ntimeout_seconds = {}\n'
    path.write_text(retrieval_manifest_text().replace("[R-G02]", portion_text.format(5400) + "\n[R-G02]"))
    loaded = load_manifest(path, MILESTONES["retrieval"])["R-G01"].external
    assert loaded == (ExternalPortion("run", ("true",), "none", timeout_seconds=5400.0),)
    path.write_text(retrieval_manifest_text().replace("[R-G02]", portion_text.format(0) + "\n[R-G02]"))
    with pytest.raises(ValueError, match="timeout_seconds"):
        load_manifest(path, MILESTONES["retrieval"])


class _NoDocker(gate_evidence._Docker):
    def _build(self) -> tuple[bool, str]:
        raise AssertionError("a portion without the docker-image precondition must not build the image")


def test_none_portion_runs_without_docker(tmp_path: Path) -> None:
    docker = _NoDocker(tmp_path)
    passed = gate_evidence._run_portion(ExternalPortion("ok", ("true",), "none"), docker, tmp_path)
    failed = gate_evidence._run_portion(ExternalPortion("bad", ("false",), "none"), docker, tmp_path)
    assert passed.outcome is PASS
    assert failed.outcome is FAIL


def test_retrieval_report_names_its_milestone() -> None:
    spec = GateSpec("R-G03", "JS-dependent fixture", ("T-396",))
    text = render_report({}, [GateReport(spec, [], [], "c", require_tests=False)], MILESTONES["retrieval"])
    assert text.startswith("# Retrieval milestone gate evidence")
    assert "PRP-002 §7" in text
    assert "PRP-001" not in text
    assert "Milestone gate demonstrated: no" in text


def test_foundation_report_keeps_its_wording() -> None:
    manifest = load_manifest(MANIFEST)
    text = render_report({}, [GateReport(manifest["F-G04"], listed("F-G04"), [], "c")])
    assert text.startswith("# Foundation milestone gate evidence")
    assert "Generated by `scripts/gate-evidence.sh` in the PRP-001 §8.1 format." in text
    assert "- **Required assertion (PRP-001 §8):**" in text
    assert "- **Coverage:** the foundation portion of the referenced criteria;" in text


RETRIEVAL_MANIFEST = Path(__file__).resolve().parents[1] / "retrieval-gates.toml"
ENVIRONMENT = {"timestamp_utc": "2026-11-29T00:00:00Z"}


def test_retrieval_manifest_lists_exactly_the_twenty_four_gates() -> None:
    manifest = load_manifest(RETRIEVAL_MANIFEST, MILESTONES["retrieval"])
    assert list(manifest) == list(RETRIEVAL_GATE_IDS)
    assert all(spec.title and spec.t_refs for spec in manifest.values())


def test_r_g01_runs_the_whole_foundation_gate_run() -> None:
    spec = load_manifest(RETRIEVAL_MANIFEST, MILESTONES["retrieval"])["R-G01"]
    assert spec.external == (
        ExternalPortion(
            "foundation gate run",
            ("scripts/gate-evidence.sh", "--milestone", "foundation", "--require-demonstrated"),
            "none",
            timeout_seconds=7200.0,
        ),
    )


EXTRACTION_MANIFEST = Path(__file__).resolve().parents[1] / "extraction-gates.toml"


def test_extraction_manifest_lists_exactly_the_eight_gates() -> None:
    manifest = load_manifest(EXTRACTION_MANIFEST, MILESTONES["extraction"])
    assert list(manifest) == list(EXTRACTION_GATE_IDS)
    assert all(spec.title and spec.t_refs for spec in manifest.values())
    assert [gate_id for gate_id, spec in manifest.items() if not spec.negative] == ["E-G01"]


def test_e_g01_runs_the_whole_retrieval_gate_run() -> None:
    spec = load_manifest(EXTRACTION_MANIFEST, MILESTONES["extraction"])["E-G01"]
    assert spec.external == (
        ExternalPortion("retrieval gate run", ("scripts/browser-gates.sh",), "none", timeout_seconds=14400.0),
    )


def test_extraction_report_names_its_milestone() -> None:
    spec = GateSpec("E-G03", "Golden HTML", ("T-401",))
    text = render_report({}, [GateReport(spec, [], [], "c", require_tests=False)], MILESTONES["extraction"])
    assert text.startswith("# Extraction milestone gate evidence")
    assert "PRP-003 §7" in text
    assert "PRP-002" not in text


def fake_run(
    monkeypatch: pytest.MonkeyPatch, portion_outcome: Callable[[str], Outcome], failing: str | None = None
) -> None:
    """Stub the test and portion runs: each gate's listed negative tests pass (none for a gate that lists none),
    except the test named ``failing``."""
    manifests = {
        **load_manifest(MANIFEST),
        **load_manifest(RETRIEVAL_MANIFEST, MILESTONES["retrieval"]),
        **load_manifest(EXTRACTION_MANIFEST, MILESTONES["extraction"]),
        **load_manifest(DOCUMENTS_MANIFEST, MILESTONES["documents"]),
        **load_manifest(ARTIFACTS_MANIFEST, MILESTONES["artifacts"]),
    }

    def run_tests(gate_id: str, directory: Path) -> tuple[list[TestResult], str]:
        tests = [result(FAIL if item.test == failing else PASS, item.test) for item in manifests[gate_id].negative]
        return tests, f"pytest --gate {gate_id}"

    def run_portion(part: ExternalPortion, docker: object, directory: Path) -> Portion:
        return Portion(part.name, portion_outcome(part.name), "detail", "cmd")

    monkeypatch.setattr(gate_evidence, "_run_gate_tests", run_tests)
    monkeypatch.setattr(gate_evidence, "_run_portion", run_portion)
    monkeypatch.setattr(gate_evidence, "environment_record", lambda: dict(ENVIRONMENT))


def test_require_demonstrated_fails_on_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A blocked portion leaves the exit status at 0 by default, but not when the milestone must be demonstrated."""
    fake_run(monkeypatch, lambda name: BLOCKED if name == "container start" else PASS)
    assert gate_evidence.main(["--output", str(tmp_path)]) == 0
    assert gate_evidence.main(["--output", str(tmp_path), "--require-demonstrated"]) == 1
    fake_run(monkeypatch, lambda name: PASS)
    assert gate_evidence.main(["--output", str(tmp_path), "--require-demonstrated"]) == 0


def test_require_demonstrated_fails_a_retrieval_run_with_a_failing_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retrieval milestone is demonstrated when every gate passes, and not when one negative test fails."""
    arguments = ["--milestone", "retrieval", "--output", str(tmp_path), "--require-demonstrated"]
    fake_run(monkeypatch, lambda name: PASS)
    assert gate_evidence.main(arguments) == 0
    failing = "tests/unit/packaging/test_debian_locks.py::test_check_packages_names_a_missing_copyright_file"
    fake_run(monkeypatch, lambda name: PASS, failing=failing)
    assert gate_evidence.main(arguments) == 1


@pytest.mark.parametrize(
    ("milestone", "gate_id"),
    [
        ("foundation", "R-G05"),
        ("retrieval", "F-G05"),
        ("extraction", "R-G05"),
        ("documents", "E-G05"),
        ("artifacts", "D-G05"),
    ],
)
def test_gate_from_another_milestone_is_rejected(
    milestone: str, gate_id: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        gate_evidence.main(["--milestone", milestone, "--gate", gate_id, "--output", str(tmp_path)])
    assert raised.value.code != 0
    assert f"{gate_id} is not a {milestone} gate" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_documents_milestone_is_demonstrated_only_when_its_nested_run_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arguments = ["--milestone", "documents", "--output", str(tmp_path), "--require-demonstrated"]
    fake_run(monkeypatch, lambda name: PASS)
    assert gate_evidence.main(arguments) == 0
    [report] = tmp_path.glob("DOCUMENTS-GATES-*.md")
    assert report.read_text(encoding="utf-8").startswith("# Documents milestone gate evidence")
    fake_run(monkeypatch, lambda name: FAIL if name == "extraction gate run" else PASS)
    assert gate_evidence.main(arguments) == 1


def test_cli_writes_a_new_report_beside_an_existing_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    existing = tmp_path / "RETRIEVAL-GATES-2026-11-29-partial.md"
    existing.write_bytes(b"keep")
    assert gate_evidence.main(["--milestone", "retrieval", "--gate", "R-G02", "--output", str(tmp_path)]) == 0
    written = tmp_path / "RETRIEVAL-GATES-2026-11-29-partial-2.md"
    assert written.read_text(encoding="utf-8").startswith("# Retrieval milestone gate evidence")
    assert existing.read_bytes() == b"keep"


def test_portion_detail_names_the_report_a_nested_run_wrote(tmp_path: Path) -> None:
    """A portion that runs another gate run records which report backs it, not only its last line."""
    command = (
        "sh",
        "-c",
        "echo 'report: /x/docs/implementation/evidence/FOUNDATION-GATES-2026-11-29-2.md' >&2; echo F-G20 PASS",
    )
    part = gate_evidence._run_portion(ExternalPortion("nested", command, "none"), _NoDocker(tmp_path), tmp_path)
    assert part.outcome is PASS
    assert "FOUNDATION-GATES-2026-11-29-2.md" in part.detail
    assert "F-G20 PASS" in part.detail


def test_a_failed_nested_run_names_the_gates_that_did_not_pass(tmp_path: Path) -> None:
    """A nested run whose last line is a passing gate still names, in the portion's detail, the gates that failed."""
    lines = "E-G02  PASS", "E-G03  FAIL", "E-G04  NOT RUN", "E-G05  BLOCKED", "E-G08  PASS"
    command = ("sh", "-c", "printf '%s\\n' " + " ".join(f"'{line}'" for line in lines) + "; exit 1")
    part = gate_evidence._run_portion(ExternalPortion("nested", command, "none"), _NoDocker(tmp_path), tmp_path)
    assert part.outcome is FAIL
    assert "not passed: E-G03 FAIL, E-G04 NOT RUN, E-G05 BLOCKED" in part.detail


def test_a_failed_portion_names_its_failed_checks(tmp_path: Path) -> None:
    """A portion's detail names each check it printed as failed, not only its summary line."""
    lines = "PASS  the service starts", "FAIL  the consumer's checks pass", "FAIL  the search ran", "1 check(s) failed"
    command = ("sh", "-c", "printf '%s\\n' " + " ".join(f'"{line}"' for line in lines) + "; exit 1")
    part = gate_evidence._run_portion(ExternalPortion("profiles", command, "none"), _NoDocker(tmp_path), tmp_path)
    assert part.outcome is FAIL
    assert "failed checks: the consumer's checks pass; the search ran" in part.detail
    assert "the service starts" not in part.detail
    assert part.detail.endswith("1 check(s) failed")


def test_a_passing_nested_run_lists_no_failed_gates(tmp_path: Path) -> None:
    command = ("sh", "-c", "printf 'E-G02  PASS\\nE-G03  PASS\\n'")
    part = gate_evidence._run_portion(ExternalPortion("nested", command, "none"), _NoDocker(tmp_path), tmp_path)
    assert part.outcome is PASS
    assert "not passed" not in part.detail


def test_report_is_never_overwritten_even_if_the_name_appears_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report created by a concurrent run after the name was chosen is not overwritten."""
    existing = tmp_path / "RETRIEVAL-GATES-2026-11-29-partial.md"
    existing.write_bytes(b"concurrent run")
    monkeypatch.setattr(Path, "exists", lambda self: False)
    written = gate_evidence.write_report(tmp_path, "RETRIEVAL-GATES", "2026-11-29", partial=True, text="new")
    assert written.name == "RETRIEVAL-GATES-2026-11-29-partial-2.md"
    assert written.read_text(encoding="utf-8") == "new"
    assert existing.read_bytes() == b"concurrent run"


def named(outcome: Outcome, node_id: str) -> TestResult:
    return TestResult(node_id=node_id, outcome=outcome, doc="")


def test_merge_passes_a_test_that_only_the_container_ran() -> None:
    """A test skipped on the host and passed in the container is a pass."""
    merged = merge_results([named(NOT_RUN, "t::a"), named(PASS, "t::b")], [named(PASS, "t::a")])
    assert {t.node_id: t.outcome for t in merged} == {"t::a": PASS, "t::b": PASS}


def test_merge_uses_the_result_of_a_test_only_one_run_has() -> None:
    merged = merge_results([named(PASS, "t::a")], [named(BLOCKED, "t::b")])
    assert {t.node_id: t.outcome for t in merged} == {"t::a": PASS, "t::b": BLOCKED}


@pytest.mark.parametrize(("host", "container"), [(FAIL, PASS), (PASS, FAIL), (FAIL, NOT_RUN), (BLOCKED, FAIL)])
def test_merge_fails_when_either_run_failed(host: Outcome, container: Outcome) -> None:
    assert [t.outcome for t in merge_results([named(host, "t::a")], [named(container, "t::a")])] == [FAIL]


def test_merge_leaves_a_test_skipped_in_both_runs_not_run() -> None:
    assert [t.outcome for t in merge_results([named(NOT_RUN, "t::a")], [named(NOT_RUN, "t::a")])] == [NOT_RUN]
    assert [t.outcome for t in merge_results([named(NOT_RUN, "t::a")], [named(BLOCKED, "t::a")])] == [BLOCKED]


def test_gate_with_an_unrun_browser_test_is_not_run() -> None:
    """One passing test and one skipped in both runs leave the gate not run, not passed."""
    merged = merge_results([named(PASS, "t::host"), named(NOT_RUN, "t::browser")], [named(NOT_RUN, "t::browser")])
    assert gate_outcome(merged, []) is NOT_RUN


def run_files(tmp_path: Path, entries: Sequence[Mapping[str, object]], environment: bool = True) -> list[str]:
    results = tmp_path / "results.json"
    results.write_text(json.dumps(entries), encoding="utf-8")
    argv = ["--milestone", "retrieval", "--gate", "R-G02", "--output", str(tmp_path / "out")]
    argv += ["--import-results", str(results)]
    if environment:
        record = tmp_path / "environment.json"
        details = {"image": "sha256:abc123", "command": "docker run x", "date": "2026-11-30T01:02:03Z"}
        record.write_text(json.dumps(details), encoding="utf-8")
        argv += ["--import-environment", str(record)]
    return argv


def test_import_requires_the_environment_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    with pytest.raises(SystemExit) as raised:
        gate_evidence.main(run_files(tmp_path, [], environment=False))
    assert raised.value.code != 0
    assert not (tmp_path / "out").exists()


def test_report_names_the_imported_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    entries = [{"node_id": "t::browser", "outcome": "PASS", "doc": "d", "gates": ["R-G02"]}]
    assert gate_evidence.main(run_files(tmp_path, entries)) == 0
    text = next((tmp_path / "out").iterdir()).read_text(encoding="utf-8")
    assert "sha256:abc123" in text
    assert "docker run x" in text
    assert "2026-11-30T01:02:03Z" in text
    assert "`t::browser`" in text


def test_imported_tests_of_other_gates_are_not_added(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    entries = [{"node_id": "t::other", "outcome": "PASS", "doc": "d", "gates": ["R-G14"]}]
    gate_evidence.main(run_files(tmp_path, entries))
    assert "t::other" not in next((tmp_path / "out").iterdir()).read_text(encoding="utf-8")


def test_an_unreadable_import_fails_the_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    argv = run_files(tmp_path, [])
    (tmp_path / "results.json").write_text("not json", encoding="utf-8")
    assert gate_evidence.main(argv) == 1


def report_text(tmp_path: Path) -> str:
    return next((tmp_path / "out").iterdir()).read_text(encoding="utf-8")


def test_imported_entry_without_gates_is_not_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    gate_evidence.main(run_files(tmp_path, [{"node_id": "t::loose", "outcome": "PASS", "doc": "d"}]))
    assert "t::loose" not in report_text(tmp_path)


def test_malformed_gates_fail_every_imported_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    entries: list[Mapping[str, object]] = [
        {"node_id": "t::ok", "outcome": "PASS", "doc": "d", "gates": ["R-G02"]},
        {"node_id": "t::bad", "outcome": "PASS", "doc": "d", "gates": 7},
    ]
    assert gate_evidence.main(run_files(tmp_path, entries)) == 1
    assert "`<imported run>`" in report_text(tmp_path)


def test_imported_pass_for_another_gate_does_not_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    entries = [{"node_id": "t::other", "outcome": "PASS", "doc": "d", "gates": ["R-G14"]}]
    gate_evidence.main(run_files(tmp_path, entries))
    assert "t::other" not in report_text(tmp_path)


def test_require_demonstrated_exits_1_for_a_gate_left_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    entries = [{"node_id": "t::browser", "outcome": "NOT RUN", "doc": "d", "gates": ["R-G02"]}]
    argv = run_files(tmp_path, entries)
    assert gate_evidence.main(argv) == 0
    assert gate_evidence.main([*argv, "--require-demonstrated"]) == 1


def second_run(tmp_path: Path, entries: Sequence[Mapping[str, object]]) -> list[str]:
    results = tmp_path / "results-2.json"
    results.write_text(json.dumps(entries), encoding="utf-8")
    record = tmp_path / "environment-2.json"
    details = {
        "image": "sha256:abc123",
        "command": "docker run variant",
        "date": "2026-11-30T04:05:06Z",
        "seccomp profile": "sha256:def456",
    }
    record.write_text(json.dumps(details), encoding="utf-8")
    return ["--import-results", str(results), "--import-environment", str(record)]


def test_a_test_skipped_in_one_imported_run_passes_from_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    first = [{"node_id": "t::variant", "outcome": "NOT RUN", "doc": "d", "gates": ["R-G02"]}]
    second = [{"node_id": "t::variant", "outcome": "PASS", "doc": "d", "gates": ["R-G02"]}]
    argv = [*run_files(tmp_path, first), *second_run(tmp_path, second), "--require-demonstrated"]
    assert gate_evidence.main(argv) == 0
    text = report_text(tmp_path)
    assert "docker run x" in text
    assert "docker run variant" in text
    assert "| imported run 2 seccomp profile | sha256:def456 |" in text
    assert "| `t::variant` | PASS |" in text


def test_a_failure_in_any_imported_run_fails_the_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    first = [{"node_id": "t::variant", "outcome": "PASS", "doc": "d", "gates": ["R-G02"]}]
    second = [{"node_id": "t::variant", "outcome": "FAIL", "doc": "d", "gates": ["R-G02"]}]
    assert gate_evidence.main(run_files(tmp_path, first) + second_run(tmp_path, second)) == 1


def test_each_import_needs_its_own_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run(monkeypatch, lambda name: PASS)
    argv = [*run_files(tmp_path, []), "--import-results", str(tmp_path / "results.json")]
    with pytest.raises(SystemExit) as raised:
        gate_evidence.main(argv)
    assert raised.value.code != 0


UNVERIFIED = '[[R-G23.unverified]]\nref = "T-454"\nreason = "alternative engine evaluation deferred"\n'


def unverified_report(outcome: Outcome) -> GateReport:
    spec = GateSpec(
        "R-G23",
        "Reference browser",
        ("T-393", "T-454"),
        negative=(NegativeAssertion("tests/x.py::test_a", "nothing forbidden is reached"),),
        unverified=(UnverifiedCriterion("T-454", "alternative engine evaluation deferred"),),
    )
    return GateReport(spec, [result(outcome, "tests/x.py::test_a")], [], "c", require_tests=False)


def test_a_gate_with_an_unverified_criterion_is_not_run_although_its_tests_pass() -> None:
    report = unverified_report(PASS)
    assert report.outcome is NOT_RUN
    text = render_report({}, [report], MILESTONES["retrieval"])
    assert "## R-G23: NOT RUN" in text
    assert "| `tests/x.py::test_a` | PASS |" in text
    assert "T-454" in text
    assert "alternative engine evaluation deferred" in text
    assert "Milestone gate demonstrated: no" in text


def test_a_gate_with_an_unverified_criterion_still_fails_when_a_test_fails() -> None:
    assert unverified_report(FAIL).outcome is FAIL


def test_unverified_entries_are_read_from_the_manifest(tmp_path: Path) -> None:
    path = tmp_path / "retrieval-gates.toml"
    path.write_text(retrieval_manifest_text(UNVERIFIED))
    loaded = load_manifest(path, MILESTONES["retrieval"])["R-G23"].unverified
    assert loaded == (UnverifiedCriterion("T-454", "alternative engine evaluation deferred"),)


@pytest.mark.parametrize(
    "entry",
    [
        '[[R-G23.unverified]]\nref = "T-454"\n',
        '[[R-G23.unverified]]\nreason = "deferred"\n',
        '[[R-G23.unverified]]\nref = ""\nreason = "deferred"\n',
        '[[R-G23.unverified]]\nref = "T-454"\nreason = ""\n',
        '[[R-G23.unverified]]\nref = "T-454"\nreason = 3\n',
        '[[R-G23.unverified]]\nref = "T-454"\nreason = "two\\nlines"\n',
        '[[R-G23.unverified]]\nref = "T-454"\nreason = "deferred"\nwhy = "extra"\n',
    ],
)
def test_a_malformed_unverified_entry_is_rejected(tmp_path: Path, entry: str) -> None:
    path = tmp_path / "retrieval-gates.toml"
    path.write_text(retrieval_manifest_text(entry))
    with pytest.raises(ValueError, match="R-G23: an unverified entry"):
        load_manifest(path, MILESTONES["retrieval"])


def test_r_g23_holds_no_criterion_unverified() -> None:
    manifest = load_manifest(gate_evidence.RETRIEVAL_MANIFEST, MILESTONES["retrieval"])
    assert manifest["R-G23"].t_refs == ("T-393", "T-454", "T-460", "T-462", "T-524")
    assert manifest["R-G23"].unverified == ()
    negatives = [item.test for item in manifest["R-G23"].negative]
    assert (
        "tests/unit/packaging/test_debian_locks.py::test_check_packages_names_a_package_whose_version_differs"
        in negatives
    )


DOCUMENTS_MANIFEST = Path(__file__).resolve().parents[1] / "documents-gates.toml"
ARTIFACTS_MANIFEST = Path(__file__).resolve().parents[1] / "artifacts-gates.toml"
INTEGRATION_MANIFEST = Path(__file__).resolve().parents[1] / "integration-gates.toml"


def test_documents_manifest_lists_exactly_the_eight_gates() -> None:
    manifest = load_manifest(DOCUMENTS_MANIFEST, MILESTONES["documents"])
    assert list(manifest) == list(DOCUMENTS_GATE_IDS)
    assert all(spec.title and spec.t_refs for spec in manifest.values())
    assert [gate_id for gate_id, spec in manifest.items() if not spec.negative] == ["D-G01"]


def test_d_g01_runs_the_whole_extraction_gate_run() -> None:
    spec = load_manifest(DOCUMENTS_MANIFEST, MILESTONES["documents"])["D-G01"]
    assert spec.external == (
        ExternalPortion(
            "extraction gate run",
            ("scripts/gate-evidence.sh", "--milestone", "extraction", "--require-demonstrated"),
            "none",
            timeout_seconds=21600.0,
        ),
    )


def test_documents_report_names_its_milestone() -> None:
    spec = GateSpec("D-G03", "PDFs", ("T-405",))
    text = render_report({}, [GateReport(spec, [], [], "c", require_tests=False)], MILESTONES["documents"])
    assert text.startswith("# Documents milestone gate evidence")
    assert "PRP-004 §7" in text


def test_documents_gates_run_with_the_layout_extra() -> None:
    command = gate_evidence._pytest_command("D-G03", Path("r.json"))
    assert command[: command.index("pytest")] == ["uv", "run", "--locked", "--extra", "layout"]


def test_artifacts_manifest_lists_exactly_the_eight_gates() -> None:
    manifest = load_manifest(ARTIFACTS_MANIFEST, MILESTONES["artifacts"])
    assert list(manifest) == list(ARTIFACTS_GATE_IDS)
    assert all(spec.title and spec.t_refs for spec in manifest.values())
    assert [gate_id for gate_id, spec in manifest.items() if not spec.negative] == ["A-G01"]


def test_a_g01_runs_the_whole_documents_gate_run() -> None:
    spec = load_manifest(ARTIFACTS_MANIFEST, MILESTONES["artifacts"])["A-G01"]
    assert spec.external == (
        ExternalPortion(
            "documents gate run",
            ("scripts/gate-evidence.sh", "--milestone", "documents", "--require-demonstrated"),
            "none",
            timeout_seconds=28800.0,
        ),
    )


def test_artifacts_milestone_is_demonstrated_only_when_its_nested_run_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arguments = ["--milestone", "artifacts", "--output", str(tmp_path), "--require-demonstrated"]
    fake_run(monkeypatch, lambda name: PASS)
    assert gate_evidence.main(arguments) == 0
    [report] = tmp_path.glob("ARTIFACTS-GATES-*.md")
    text = report.read_text(encoding="utf-8")
    assert text.startswith("# Artifacts milestone gate evidence")
    assert "PRP-005 §7" in text
    fake_run(monkeypatch, lambda name: FAIL if name == "documents gate run" else PASS)
    assert gate_evidence.main(arguments) == 1


def test_artifacts_gates_run_with_the_layout_extra() -> None:
    command = gate_evidence._pytest_command("A-G05", Path("r.json"))
    assert command[: command.index("pytest")] == ["uv", "run", "--locked", "--extra", "layout"]


def test_other_milestones_run_without_extras() -> None:
    for gate_id in ("F-G05", "R-G05", "E-G05"):
        command = gate_evidence._pytest_command(gate_id, Path("r.json"))
        assert "--extra" not in command


def test_integration_manifest_lists_exactly_the_eight_gates() -> None:
    manifest = load_manifest(INTEGRATION_MANIFEST, MILESTONES["integration"])
    assert list(manifest) == list(INTEGRATION_GATE_IDS)
    assert all(spec.title and spec.t_refs for spec in manifest.values())
    assert manifest["I-G01"].external[0].command == (
        "scripts/gate-evidence.sh",
        "--milestone",
        "artifacts",
        "--require-demonstrated",
    )
    assert manifest["I-G02"].negative
