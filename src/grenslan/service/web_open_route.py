"""Route decisions for ``web_open`` (TC-062, TC-063).

``initial_route`` decides before anything is fetched whether an item uses
direct HTTP or a browser. ``escalation`` decides after a direct HTTP result
whether an ``auto`` item switches to a browser render. Both are pure: the
caller supplies the permissions, provider availability, settings and the
result of the challenge policy, and charges the call budget itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.retrieval.html_signals import HtmlSignals

_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
# The issue each non-2xx status that may carry a passable challenge maps to (TC-062 HTTP statuses).
_CHALLENGE_STATUS_ISSUES: dict[int, IssueCode] = {
    403: IssueCode.ACCESS_RESTRICTED,
    503: IssueCode.RETRIEVAL_FAILED,
}
_INVALID_RENDER = "render: false contradicts route: browser"


@dataclass(frozen=True, slots=True)
class Escalate:
    """Switch the item to a browser render.

    ``clause`` is the recorded clause name: ``script_shell`` or ``challenge``.
    ``condition`` is the ``retrieval_conditions`` value the capture records.
    """

    clause: str

    @property
    def condition(self) -> str:
        return f"auto_escalated:{self.clause}"


IMAGE_ESCALATION = Escalate("image_representation")
"""The clause of an ``auto`` image item sent to the browser by ``initial_route``."""


@dataclass(frozen=True, slots=True)
class ChallengeGate:
    """Whether ``challenges: pass`` is honored. Honoring must be stated explicitly."""

    honored: bool
    reason: str | None = None

    @classmethod
    def honored_gate(cls) -> ChallengeGate:
        return cls(True)

    @classmethod
    def refused(cls, reason: str) -> ChallengeGate:
        """``reason`` names the missing layer: the operator setting, ``browser_challenge``,
        ``browser_render``, or that pass was not requested."""
        return cls(False, reason)


@dataclass(frozen=True, slots=True)
class Stay:
    """Keep the HTTP result. ``issue`` is the issue to report, or None to keep it as is."""

    issue: Issue | None = None


def _missing_render_conditions(*, auto_render: bool, may_render: bool, browser_available: bool) -> list[str]:
    missing: list[str] = []
    if not may_render:
        missing.append("the caller does not hold browser_render")
    if not auto_render:
        missing.append("the operator setting retrieval.auto_render is off")
    if not browser_available:
        missing.append("no browser provider is available")
    return missing


@dataclass(frozen=True, slots=True)
class RouteChoice:
    """The route an item starts on.

    ``issue`` is set when an ``auto`` image item stays on HTTP because it
    cannot render; the original is returned with that issue. ``condition`` is
    the recorded ``retrieval_conditions`` value when an ``auto`` item was
    sent to the browser by the image clause.
    """

    route: Literal["http", "browser"]
    issue: Issue | None = None
    condition: str | None = None


def initial_route(
    route: str,
    render: bool | None,
    representation: str,
    *,
    may_render: bool,
    browser_available: bool,
    auto_render: bool,
) -> RouteChoice | Issue:
    """Resolve the route before fetching.

    An explicit browser route, or ``render: true``, needs ``browser_render``
    and a browser provider and fails otherwise. ``auto`` with
    ``representation: image`` renders when ``auto_render``, the permission and
    a provider all hold, and otherwise stays on HTTP with an
    ``unsupported_capability`` issue naming what is missing.
    ``route: http`` with ``render: true``, and ``route: browser`` with
    ``render: false``, are rejected by request validation; the latter is also
    answered here as ``invalid_request`` before any permission is considered.
    """
    if route == "browser" and render is False:
        return Issue(IssueCode.INVALID_REQUEST, _INVALID_RENDER)
    if route == "browser" or (route == "auto" and render):
        if not may_render:
            return Issue(IssueCode.UNAUTHORIZED, "Rendering in a browser needs the browser_render permission.")
        if not browser_available:
            return Issue(IssueCode.PROVIDER_UNAVAILABLE, "No browser provider is available to render this page.")
        return RouteChoice("browser")
    if route == "auto" and representation == "image":
        missing = _missing_render_conditions(
            auto_render=auto_render, may_render=may_render, browser_available=browser_available
        )
        if not missing:
            return RouteChoice("browser", condition=IMAGE_ESCALATION.condition)
        return RouteChoice(
            "http",
            issue=Issue(
                IssueCode.UNSUPPORTED_CAPABILITY,
                "An image needs a rendered page, so the original was returned: " + "; ".join(missing) + ".",
            ),
        )
    return RouteChoice("http")


def _challenge_refusal(reasons: list[str]) -> Stay:
    message = "The page presented an access challenge."
    if reasons:
        message += " It was not passed: " + "; ".join(reasons) + "."
    return Stay(Issue(IssueCode.ACCESS_RESTRICTED, message))


def escalation(
    status: int | None,
    issues: tuple[IssueCode, ...],
    media_type: str | None,
    signals: HtmlSignals | None,
    challenge: tuple[str, ...],
    challenge_gate: ChallengeGate,
    *,
    settings: RetrievalSettings,
    may_render: bool,
    browser_available: bool,
) -> Escalate | Stay:
    """Decide whether an ``auto`` item's HTTP result escalates to a browser render.

    ``status`` is the HTTP status, or None when there was no response.
    ``issues`` holds the HTTP result's issue codes, including the one its
    status maps to: a marked 403 or 503 escalates only when that is its one
    issue (``access_restricted`` or ``retrieval_failed``), and a marked 2xx
    only without any issue. ``challenge`` holds the
    detected challenge markers. ``challenge_gate`` states whether
    ``challenges: pass`` is honored and, when it is not, why; the reason is
    named in the refusal.

    ``Escalate`` carries only the clause; ``Escalate.condition`` gives the
    recorded ``auto_escalated:<clause>`` value. ``Stay(None)`` keeps the HTTP
    result unchanged, and the caller records any challenge conditions.
    The call budget is not considered here.
    """
    if status is None:
        return Stay()
    missing = _missing_render_conditions(
        auto_render=settings.auto_render, may_render=may_render, browser_available=browser_available
    )

    if challenge:
        if status in _CHALLENGE_STATUS_ISSUES or 200 <= status < 300:
            reasons: list[str] = []
            if not challenge_gate.honored:
                reasons.append(challenge_gate.reason or "challenges: pass was not honored")
            expected = _CHALLENGE_STATUS_ISSUES.get(status)
            if any(code is not expected for code in issues):
                reasons.append("the HTTP result carried another issue")
            elif expected is not None and expected not in issues:
                reasons.append(f"the {status} response did not carry its {expected.value} issue")
            reasons.extend(missing)
            if reasons:
                return _challenge_refusal(reasons)
            return Escalate("challenge")
        return Stay()

    if issues or not 200 <= status < 300:
        return Stay()
    if media_type is None or media_type.split(";", 1)[0].strip().lower() not in _HTML_TYPES:
        return Stay()
    if signals is None or signals.script_elements < 1:
        return Stay()
    if signals.visible_text_chars >= settings.auto_render_max_text_chars:
        return Stay()
    if missing:
        return Stay(
            Issue(
                IssueCode.UNSUPPORTED_CAPABILITY,
                "The page appears to need rendering, but " + "; ".join(missing) + ".",
            )
        )
    return Escalate("script_shell")
