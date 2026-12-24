"""The browser marker and its skip when the pinned headless browser is not installed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import browser_fixtures
from browser_fixtures import CHROMIUM_SHA256, browser_runtime_available

CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"
SKIP_REASON = "browser runtime not installed (run scripts/browser-gates.sh)"


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makeini(
        "[pytest]\n"
        "addopts = --strict-markers\n"
        "asyncio_default_fixture_loop_scope = function\n"
        "markers =\n"
        "    gate(*ids): evidence for milestone gates\n"
        "    slow: long-running\n"
        "    browser: needs the pinned headless browser\n"
    )
    pytester.syspathinsert(Path(__file__).resolve().parents[1] / "support")
    return pytester


def test_browser_tests_skip_without_the_runtime(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(browser_fixtures, "browser_executable", lambda: tmp_path / "missing")
    project.makepyfile(
        '''
        import pytest

        @pytest.mark.browser
        @pytest.mark.gate("R-G14")
        def test_needs_a_browser():
            """Launches the pinned browser."""
            raise AssertionError("must not run")
        '''
    )
    results = project.path / "results.json"
    result = project.runpytest("-rs", "--gate-results", str(results))
    assert result.ret == 0
    result.assert_outcomes(skipped=1)
    assert SKIP_REASON in result.stdout.str()
    entry = json.loads(results.read_text())[0]
    assert entry["outcome"] == "NOT RUN"
    assert entry["doc"] == SKIP_REASON


def test_the_runtime_is_unavailable_when_the_executable_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(browser_fixtures, "browser_executable", lambda: tmp_path / "missing")
    assert not browser_runtime_available()


def test_the_runtime_is_unavailable_when_the_executable_differs_from_the_pinned_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    executable = tmp_path / "chromium-headless-shell"
    executable.write_bytes(b"not the pinned browser")
    monkeypatch.setattr(browser_fixtures, "browser_executable", lambda: executable)
    assert len(CHROMIUM_SHA256) == 64
    assert not browser_runtime_available()
