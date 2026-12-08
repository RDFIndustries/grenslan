"""Route decisions for web_open: the initial route and auto escalation."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.retrieval.html_signals import HtmlSignals
from grenslan.service.web_open_route import (
    IMAGE_ESCALATION,
    ChallengeGate,
    Escalate,
    RouteChoice,
    Stay,
    escalation,
    initial_route,
)

SETTINGS = RetrievalSettings()
SHELL = HtmlSignals(script_elements=2, visible_text_chars=10, inspected_bytes=400, cut=False)
CONTENT = HtmlSignals(script_elements=2, visible_text_chars=5000, inspected_bytes=9000, cut=False)
NO_SCRIPT = HtmlSignals(script_elements=0, visible_text_chars=3, inspected_bytes=40, cut=False)
HTML = "text/html"
MARKER = ("cf-mitigated",)
HONORED = ChallengeGate.honored_gate()


def decide(**overrides: Any) -> Escalate | Stay:
    args: dict[str, Any] = {
        "status": 200,
        "issues": (),
        "media_type": HTML,
        "signals": SHELL,
        "challenge": (),
        "challenge_gate": HONORED,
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
        ("browser", True, "text", True, True, False, "browser"),
    ],
)
def test_initial_route(
    route: str,
    render: bool | None,
    representation: str,
    may_render: bool,
    available: bool,
    auto_render: bool,
    expected: str,
) -> None:
    result = initial_route(
        route,
        render,
        representation,
        may_render=may_render,
        browser_available=available,
        auto_render=auto_render,
    )
    assert isinstance(result, RouteChoice)
    assert result.route == expected


@pytest.mark.parametrize(
    ("route", "render", "may_render", "available", "code", "needle"),
    [
        ("browser", None, False, True, IssueCode.UNAUTHORIZED, "browser_render"),
        ("browser", None, False, False, IssueCode.UNAUTHORIZED, "browser_render"),
        ("auto", True, False, True, IssueCode.UNAUTHORIZED, "browser_render"),
        ("browser", None, True, False, IssueCode.PROVIDER_UNAVAILABLE, "browser provider"),
        ("auto", True, True, False, IssueCode.PROVIDER_UNAVAILABLE, "browser provider"),
    ],
)
def test_initial_route_fails_before_fetching(
    route: str, render: bool | None, may_render: bool, available: bool, code: IssueCode, needle: str
) -> None:
    result = initial_route(
        route, render, "original", may_render=may_render, browser_available=available, auto_render=True
    )
    assert isinstance(result, Issue)
    assert result.code is code
    assert needle in result.message


@pytest.mark.parametrize(("may_render", "available"), [(True, True), (False, False)])
def test_route_browser_with_render_false_is_invalid(may_render: bool, available: bool) -> None:
    result = initial_route(
        "browser", False, "original", may_render=may_render, browser_available=available, auto_render=True
    )
    assert isinstance(result, Issue)
    assert result.code is IssueCode.INVALID_REQUEST
    assert result.message == "render: false contradicts route: browser"


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"may_render": False}, "browser_render"),
        ({"auto_render": False}, "retrieval.auto_render"),
        ({"browser_available": False}, "browser provider"),
    ],
)
def test_image_on_http_carries_issue_naming_missing_condition(overrides: dict[str, bool], needle: str) -> None:
    flags: dict[str, bool] = {"may_render": True, "browser_available": True, "auto_render": True}
    flags.update(overrides)
    result = initial_route("auto", None, "image", **flags)
    assert isinstance(result, RouteChoice)
    assert result.route == "http"
    assert result.condition is None
    assert result.issue is not None
    assert result.issue.code is IssueCode.UNSUPPORTED_CAPABILITY
    assert needle in result.issue.message


def test_image_render_records_the_image_condition() -> None:
    result = initial_route("auto", None, "image", may_render=True, browser_available=True, auto_render=True)
    assert result == RouteChoice("browser", condition="auto_escalated:image_representation")
    assert IMAGE_ESCALATION.condition == "auto_escalated:image_representation"


@pytest.mark.parametrize(("route", "representation"), [("auto", "original"), ("http", "image"), ("auto", "text")])
def test_http_choice_has_no_issue_when_image_clause_does_not_apply(route: str, representation: str) -> None:
    result = initial_route(route, None, representation, may_render=False, browser_available=False, auto_render=False)
    assert result == RouteChoice("http")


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
    assert decide(status=503, issues=(IssueCode.RETRIEVAL_FAILED,), challenge=MARKER) == Escalate("challenge")


def test_plain_403_never_escalates() -> None:
    result = decide(status=403, issues=(IssueCode.ACCESS_RESTRICTED,), signals=SHELL)
    assert result == Stay(None)
    assert decide(status=503, issues=(IssueCode.RETRIEVAL_FAILED,), signals=SHELL) == Stay(None)


@pytest.mark.parametrize("status", [401, 407, 429])
def test_marked_401_407_429_keep_their_own_issue(status: int) -> None:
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
    result = decide(challenge=MARKER, challenge_gate=ChallengeGate.refused(gate))
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.ACCESS_RESTRICTED
    assert result.issue.message.startswith("The page presented an access challenge.")
    assert "not passed" in result.issue.message
    assert needle in result.issue.message


def test_refused_marked_403_and_503_fail_access_restricted() -> None:
    gate = "challenges: pass was not requested"
    for status, issues in ((403, (IssueCode.ACCESS_RESTRICTED,)), (503, (IssueCode.RETRIEVAL_FAILED,))):
        result = decide(status=status, issues=issues, challenge=MARKER, challenge_gate=ChallengeGate.refused(gate))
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
        (503, (IssueCode.RETRIEVAL_FAILED, IssueCode.RESOURCE_LIMIT)),
        (503, (IssueCode.ACCESS_RESTRICTED,)),
        (200, (IssueCode.RESOURCE_LIMIT,)),
    ],
)
def test_marked_response_with_extra_issue_is_refused(status: int, issues: tuple[IssueCode, ...]) -> None:
    result = decide(status=status, issues=issues, challenge=MARKER)
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.ACCESS_RESTRICTED
    assert "access challenge" in result.issue.message


@pytest.mark.parametrize("status", [404, 500, 301])
def test_marked_other_status_keeps_result(status: int) -> None:
    assert decide(status=status, issues=(IssueCode.RETRIEVAL_FAILED,), challenge=MARKER) == Stay(None)


def test_refused_gate_never_escalates_a_marked_2xx() -> None:
    result = decide(challenge=MARKER, challenge_gate=ChallengeGate.refused("challenges: pass was not requested"))
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.ACCESS_RESTRICTED


def test_refused_gate_with_extra_issue_still_names_the_gate() -> None:
    gate = ChallengeGate.refused("the browser_challenge permission is not held")
    result = decide(
        status=403, issues=(IssueCode.ACCESS_RESTRICTED, IssueCode.UNAUTHORIZED), challenge=MARKER, challenge_gate=gate
    )
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert "browser_challenge" in result.issue.message
    assert "another issue" in result.issue.message


def test_refused_gate_with_missing_render_conditions_names_both() -> None:
    gate = ChallengeGate.refused("the operator setting retrieval.challenges is refuse")
    result = decide(challenge=MARKER, challenge_gate=gate, browser_available=False)
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert "retrieval.challenges" in result.issue.message
    assert "browser provider" in result.issue.message


def test_marked_403_without_its_issue_is_refused_accurately() -> None:
    result = decide(status=403, issues=(), challenge=MARKER)
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.ACCESS_RESTRICTED
    assert "another issue" not in result.issue.message
    assert "access_restricted issue" in result.issue.message


def test_text_at_the_threshold_does_not_escalate() -> None:
    edge = HtmlSignals(
        script_elements=1, visible_text_chars=SETTINGS.auto_render_max_text_chars, inspected_bytes=500, cut=False
    )
    just_under = replace(edge, visible_text_chars=SETTINGS.auto_render_max_text_chars - 1)
    assert decide(signals=edge) == Stay(None)
    assert decide(signals=just_under) == Escalate("script_shell")


def test_marked_503_without_its_issue_is_refused_accurately() -> None:
    result = decide(status=503, issues=(), challenge=MARKER)
    assert isinstance(result, Stay)
    assert result.issue is not None
    assert result.issue.code is IssueCode.ACCESS_RESTRICTED
    assert "another issue" not in result.issue.message
    assert "retrieval_failed issue" in result.issue.message
