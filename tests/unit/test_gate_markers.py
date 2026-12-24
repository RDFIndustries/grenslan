"""The gate marker, gate selection and slow-test options defined in tests/conftest.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from gate_ids import (
    ARTIFACTS_GATE_IDS,
    DOCUMENTS_GATE_IDS,
    EXTRACTION_GATE_IDS,
    FOUNDATION_GATE_IDS,
    GATE_IDS,
    INTEGRATION_GATE_IDS,
    MILESTONE_GATE_IDS,
    RETRIEVAL_GATE_IDS,
)

CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makeini(
        "[pytest]\n"
        "addopts = --strict-markers\n"
        "asyncio_default_fixture_loop_scope = function\n"
        "markers =\n"
        "    gate(*ids): evidence for foundation gates\n"
        "    slow: long-running\n"
    )
    pytester.syspathinsert(Path(__file__).resolve().parents[1] / "support")
    return pytester


def test_unknown_gate_id_is_a_collection_error(project: pytest.Pytester) -> None:
    project.makepyfile(
        """
        import pytest

        @pytest.mark.gate("F-G21")
        def test_a():
            pass
        """
    )
    result = project.runpytest()
    assert result.ret != 0
    assert "unknown gate id 'F-G21'" in result.stdout.str() + result.stderr.str()


def test_a_gate_marker_without_ids_is_a_collection_error(project: pytest.Pytester) -> None:
    project.makepyfile(
        """
        import pytest

        @pytest.mark.gate()
        def test_a():
            pass
        """
    )
    result = project.runpytest()
    assert result.ret != 0
    assert "gate marker needs at least one gate id" in result.stdout.str() + result.stderr.str()


def test_gate_option_selects_only_marked_tests(project: pytest.Pytester) -> None:
    project.makepyfile(
        """
        import pytest

        @pytest.mark.gate("F-G01")
        def test_one():
            pass

        @pytest.mark.gate("F-G02", "F-G05")
        def test_two():
            pass

        def test_unmarked():
            pass
        """
    )
    project.runpytest("--gate", "F-G02").assert_outcomes(passed=1, deselected=2)
    project.runpytest("--gate", "F-G05", "--gate", "F-G01").assert_outcomes(passed=2, deselected=1)


def test_module_level_markers_count(project: pytest.Pytester) -> None:
    project.makepyfile(
        """
        import pytest

        pytestmark = pytest.mark.gate("F-G07")

        def test_one():
            pass
        """
    )
    project.runpytest("--gate", "F-G07").assert_outcomes(passed=1)


def test_an_unknown_gate_option_is_refused(project: pytest.Pytester) -> None:
    project.makepyfile("def test_a():\n    pass\n")
    result = project.runpytest("--gate", "F-G99")
    assert result.ret != 0
    assert "unknown gate id 'F-G99'" in result.stdout.str() + result.stderr.str()


def test_slow_tests_skip_without_run_slow(project: pytest.Pytester) -> None:
    project.makepyfile(
        """
        import pytest

        @pytest.mark.slow
        def test_long():
            pass
        """
    )
    skipped = project.runpytest("-rs")
    skipped.assert_outcomes(skipped=1)
    assert "slow: run with --run-slow" in skipped.stdout.str()
    project.runpytest("--run-slow").assert_outcomes(passed=1)


def test_gate_ids_are_the_twenty_foundation_gates() -> None:
    assert tuple(f"F-G{n:02d}" for n in range(1, 21)) == FOUNDATION_GATE_IDS


def test_gate_ids_cover_every_milestone() -> None:
    assert len(FOUNDATION_GATE_IDS) == 20
    assert tuple(f"R-G{n:02d}" for n in range(1, 26)) == RETRIEVAL_GATE_IDS
    assert tuple(f"E-G{n:02d}" for n in range(1, 9)) == EXTRACTION_GATE_IDS
    assert tuple(f"D-G{n:02d}" for n in range(1, 9)) == DOCUMENTS_GATE_IDS
    assert tuple(f"A-G{n:02d}" for n in range(1, 9)) == ARTIFACTS_GATE_IDS
    assert tuple(f"I-G{n:02d}" for n in range(1, 9)) == INTEGRATION_GATE_IDS
    assert GATE_IDS == (
        FOUNDATION_GATE_IDS
        + RETRIEVAL_GATE_IDS
        + EXTRACTION_GATE_IDS
        + DOCUMENTS_GATE_IDS
        + ARTIFACTS_GATE_IDS
        + INTEGRATION_GATE_IDS
    )
    assert MILESTONE_GATE_IDS == {
        "foundation": FOUNDATION_GATE_IDS,
        "retrieval": RETRIEVAL_GATE_IDS,
        "extraction": EXTRACTION_GATE_IDS,
        "documents": DOCUMENTS_GATE_IDS,
        "artifacts": ARTIFACTS_GATE_IDS,
        "integration": INTEGRATION_GATE_IDS,
    }


def test_retrieval_gate_id_is_accepted(project: pytest.Pytester) -> None:
    project.makepyfile(
        """
        import pytest

        @pytest.mark.gate("R-G05")
        def test_a():
            pass

        def test_unmarked():
            pass
        """
    )
    project.runpytest("--gate", "R-G05").assert_outcomes(passed=1, deselected=1)


def test_unknown_retrieval_gate_id_is_a_collection_error(project: pytest.Pytester) -> None:
    project.makepyfile(
        """
        import pytest

        @pytest.mark.gate("R-G26")
        def test_a():
            pass
        """
    )
    result = project.runpytest()
    assert result.ret != 0
    assert "unknown gate id 'R-G26'" in result.stdout.str() + result.stderr.str()
