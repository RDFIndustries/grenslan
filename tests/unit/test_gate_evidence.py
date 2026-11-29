"""The foundation gate evidence runner (scripts/gate_evidence.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from gate_evidence import (
    GateReport,
    Outcome,
    Portion,
    TestResult,
    environment_record,
    gate_outcome,
    load_manifest,
    read_results,
    render_report,
)
from gate_ids import GATE_IDS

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
    assert set(manifest) == set(GATE_IDS)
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


def test_report_says_demonstrated_only_when_every_gate_passes() -> None:
    manifest = load_manifest(MANIFEST)
    reports = [GateReport(manifest[g], [result(PASS)], [], "c") for g in GATE_IDS]
    assert "Milestone gate demonstrated: yes" in render_report({}, reports)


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
