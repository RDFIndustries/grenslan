"""Route decisions for web_open: the initial route and auto escalation."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.retrieval.html_signals import HtmlSignals
from grenslan.service.web_open_route import (
    Escalate,
    Stay,
    escalation,
    image_render_issue,
    initial_route,
)

SETTINGS = RetrievalSettings()
SHELL = HtmlSignals(script_elements=2, visible_text_chars=10, inspected_bytes=400, cut=False)
CONTENT = HtmlSignals(script_elements=2, visible_text_chars=5000, inspected_bytes=9000, cut=False)
NO_SCRIPT = HtmlSignals(script_elements=0, visible_text_chars=3, inspected_bytes=40, cut=False)
HTML = "text/html"
MARKER = ("cf-mitigated",)


def decide(**overrides: Any) -> Escalate | Stay:
    args: dict[str, Any] = {
        "status": 200,
        "issues": (),
        "media_type": HTML,
        "signals": SHELL,
        "challenge": (),
        "challenge_gate": None,
        "settings": SETTINGS,
        "may_render": True,
        "browser_available": True,
    }
    args.update(overrides)
    return escalation(
        args.pop("status"),
        args.pop("issues"),
        args.pop("media_type"),
        args.pop("signals"),
        args.pop("challenge"),
        args.pop("challenge_gate"),
        **args,
    )


@pytest.mark.parametrize(
    ("route", "render", "representation", "may_render", "available", "auto_render", "expected"),
    [
        ("http", None, "original", True, True, True, "http"),
        ("http", False, "image", True, True, True, "http"),
        ("auto", None, "original", True, True, True, "http"),
        ("auto", None, "text", True, True, True, "http"),
        ("auto", False, "original", False, False, True, "http"),
        ("auto", None, "image", True, True, True, "browser"),
        ("auto", None, "image", False, True, True, "http"),
        ("auto", None, "image", True, False, True, "http"),
        ("auto", None, "image", True, True, False, "http"),
        ("auto", True, "original", True, True, True, "browser"),
        ("auto", True, "original", True, True, False, "browser"),
        ("browser", None, "original", True, True, True, "browser"),
        ("browser", False, "text", True, True, False, "browser"),
        ("browser", None, "original", False, True, True, IssueCode.UNAUTHORIZED),
        ("browser", None, "original", False, False, True, IssueCode.UNAUTHORIZED),
        ("browser", None, "original", True, False, True, IssueCode.PROVIDER_UNAVAILABLE),
        ("auto", True, "original", False, True, True, IssueCode.UNAUTHORIZED),
        ("auto", True, "original", True, False, True, IssueCode.PROVIDER_UNAVAILABLE),
    ],
)
def test_initial_route(
    route: str,
    render: bool | None,
    representation: str,
    may_render: bool,
    available: bool,
    auto_render: bool,
    expected: str | IssueCode,
) -> None:
    result = initial_route(
        route,
        render,
        representation,
        may_render=may_render,
        browser_available=available,
        auto_render=auto_render,
    )
    if isinstance(expected, IssueCode):
        assert isinstance(result, Issue)
        assert result.code is expected
    else:
        assert result == expected


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"may_render": False}, "browser_render"),
        ({"auto_render": False}, "retrieval.auto_render"),
        ({"browser_available": False}, "browser provider"),
    ],
)
def test_image_on_http_names_missing_condition(overrides: dict[str, bool], needle: str) -> None:
    flags: dict[str, bool] = {"may_render": True, "browser_available": True, "auto_render": True}
    flags.update(overrides)
    issue = image_render_issue("auto", None, "image", **flags)
    assert issue is not None
    assert issue.code is IssueCode.UNSUPPORTED_CAPABILITY
    assert needle in issue.message


def test_image_render_issue_absent_when_not_applicable() -> None:
    can = {"may_render": True, "browser_available": True, "auto_render": True}
    cannot = {"may_render": False, "browser_available": False, "auto_render": False}
    assert image_render_issue("auto", None, "image", **can) is None
    assert image_render_issue("auto", None, "original", **cannot) is None
    assert image_render_issue("http", None, "image", **cannot) is None


def test_escalates_script_shell_with_permission() -> None:
    result = decide()
    assert result == Escalate("script_shell")
    assert isinstance(result, Escalate)
    assert result.condition == "auto_escalated:script_shell"


def test_xhtml_with_parameters_counts_as_html() -> None:
    assert decide(media_type="Application/XHTML+XML; charset=utf-8") == Escalate("script_shell")


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"may_render": False}, "browser_render"),
        ({"browser_available": False}, "browser provider"),
    ],
)
def test_stays_with_issue_without_permission(overrides: dict[str, bool], needle: str) -> None:
    result = decide(**overrides)
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.UNSUPPORTED_CAPABILITY
    assert "appears to need rendering" in result.issue.message
    assert needle in result.issue.message


def test_stays_when_auto_render_disabled() -> None:
    result = decide(settings=replace(SETTINGS, auto_render=False))
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.UNSUPPORTED_CAPABILITY
    assert "retrieval.auto_render" in result.issue.message


@pytest.mark.parametrize(
    "overrides",
    [
        {"media_type": "application/pdf"},
        {"media_type": None},
        {"signals": None},
        {"signals": CONTENT},
        {"signals": NO_SCRIPT},
        {"status": 404},
        {"status": 301},
        {"status": 500},
    ],
)
def test_never_escalates_non_html_or_non_2xx(overrides: dict[str, Any]) -> None:
    assert decide(**overrides) == Stay(None)


@pytest.mark.parametrize(
    "issues",
    [
        (IssueCode.RESOURCE_LIMIT,),
        (IssueCode.ACCESS_RESTRICTED,),
        (IssueCode.UNSUPPORTED_CAPABILITY, IssueCode.RESOURCE_LIMIT),
    ],
)
def test_never_escalates_when_http_result_has_issues(issues: tuple[IssueCode, ...]) -> None:
    assert decide(issues=issues) == Stay(None)


def test_network_failure_never_escalates() -> None:
    assert decide(status=None, issues=(IssueCode.NETWORK_ERROR,), media_type=None, signals=None) == Stay(None)
    assert decide(status=None, issues=(), media_type=None, signals=None, challenge=MARKER) == Stay(None)


def test_challenge_allowed_escalates() -> None:
    result = decide(challenge=MARKER, signals=CONTENT)
    assert result == Escalate("challenge")
    assert isinstance(result, Escalate)
    assert result.condition == "auto_escalated:challenge"


def test_marked_403_escalates_when_pass_honored() -> None:
    result = decide(status=403, issues=(IssueCode.ACCESS_RESTRICTED,), challenge=MARKER, signals=None, media_type=None)
    assert result == Escalate("challenge")


def test_marked_503_escalates_when_pass_honored() -> None:
    assert decide(status=503, challenge=MARKER) == Escalate("challenge")


def test_plain_403_never_escalates() -> None:
    result = decide(status=403, issues=(IssueCode.ACCESS_RESTRICTED,), signals=SHELL)
    assert result == Stay(None)
    assert decide(status=503, signals=SHELL) == Stay(None)


@pytest.mark.parametrize("status", [401, 407, 429])
def test_marked_429_keeps_its_own_issue(status: int) -> None:
    issues = (IssueCode.RATE_LIMITED,) if status == 429 else (IssueCode.UNAUTHORIZED,)
    assert decide(status=status, issues=issues, challenge=MARKER) == Stay(None)


@pytest.mark.parametrize(
    ("gate", "needle"),
    [
        ("the operator setting retrieval.challenges is refuse", "retrieval.challenges"),
        ("the browser_challenge permission is not held", "browser_challenge"),
        ("browser_render is not held", "browser_render"),
        ("challenges: pass was not requested", "not requested"),
    ],
)
def test_refused_challenge_names_missing_layer(gate: str, needle: str) -> None:
    result = decide(challenge=MARKER, challenge_gate=gate)
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.ACCESS_RESTRICTED
    assert "access challenge" in result.issue.message
    assert needle in result.issue.message


def test_refused_marked_403_and_503_fail_access_restricted() -> None:
    gate = "challenges: pass was not requested"
    for status, issues in ((403, (IssueCode.ACCESS_RESTRICTED,)), (503, ())):
        result = decide(status=status, issues=issues, challenge=MARKER, challenge_gate=gate)
        assert isinstance(result, Stay)
        assert result.issue is not None
        assert result.issue.code is IssueCode.ACCESS_RESTRICTED


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"may_render": False}, "browser_render"),
        ({"browser_available": False}, "browser provider"),
        ({"settings": replace(SETTINGS, auto_render=False)}, "retrieval.auto_render"),
    ],
)
def test_challenge_stays_when_render_gate_missing(overrides: dict[str, Any], needle: str) -> None:
    result = decide(challenge=MARKER, **overrides)
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.ACCESS_RESTRICTED
    assert needle in result.issue.message


@pytest.mark.parametrize(
    ("status", "issues"),
    [
        (403, (IssueCode.ACCESS_RESTRICTED, IssueCode.UNAUTHORIZED)),
        (403, (IssueCode.UNAUTHORIZED,)),
        (503, (IssueCode.RETRIEVAL_FAILED,)),
        (200, (IssueCode.RESOURCE_LIMIT,)),
    ],
)
def test_marked_403_with_extra_issue_does_not_escalate(status: int, issues: tuple[IssueCode, ...]) -> None:
    result = decide(status=status, issues=issues, challenge=MARKER)
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.ACCESS_RESTRICTED
    assert "access challenge" in result.issue.message


@pytest.mark.parametrize("status", [404, 500, 301])
def test_marked_other_status_keeps_result(status: int) -> None:
    assert decide(status=status, issues=(IssueCode.RETRIEVAL_FAILED,), challenge=MARKER) == Stay(None)
