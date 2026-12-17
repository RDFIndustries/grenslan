"""The environment a parser worker starts with: fixed, and with no thread pools sized to the host."""

from __future__ import annotations

from grenslan.extraction.worker import _environment


def test_a_worker_runs_numeric_libraries_on_one_thread() -> None:
    environment = _environment(())
    assert environment["OPENBLAS_NUM_THREADS"] == "1"
    assert environment["OMP_NUM_THREADS"] == "1"


def test_a_worker_inherits_nothing_from_the_service() -> None:
    assert set(_environment(())) == {
        "PATH",
        "LANG",
        "HOME",
        "TMPDIR",
        "PYTHONDONTWRITEBYTECODE",
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
    }
