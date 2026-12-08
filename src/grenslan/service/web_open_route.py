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
_CHALLENGE_STATUSES = frozenset({403, 503})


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


def image_render_issue(
    route: str,
    render: bool | None,
    representation: str,
    *,
    may_render: bool,
    browser_available: bool,
    auto_render: bool,
) -> Issue | None:
    """The issue for an ``auto`` image request that has to stay on direct HTTP.

    None when the request is not an ``auto`` image request or can render.
    """
    if route != "auto" or render or representation != "image":
        return None
    missing = _missing_render_conditions(
        auto_render=auto_render, may_render=may_render, browser_available=browser_available
    )
    if not missing:
        return None
    return Issue(
        IssueCode.UNSUPPORTED_CAPABILITY,
        "An image needs a rendered page, so the original was returned: " + "; ".join(missing) + ".",
    )


def initial_route(
    route: str,
    render: bool | None,
    representation: str,
    *,
    may_render: bool,
    browser_available: bool,
    auto_render: bool,
) -> Literal["http", "browser"] | Issue:
    """Resolve the route before fetching.

    An explicit browser route, or ``render: true``, needs ``browser_render``
    and a browser provider and fails otherwise. ``auto`` with
    ``representation: image`` renders when ``auto_render``, the permission and
    a provider all hold, and otherwise stays on HTTP (see ``image_render_issue``).
    ``route: http`` with ``render: true`` is rejected by request validation.
    """
    if route == "browser" or (route == "auto" and render):
        if not may_render:
            return Issue(IssueCode.UNAUTHORIZED, "Rendering in a browser needs the browser_render permission.")
        if not browser_available:
            return Issue(IssueCode.PROVIDER_UNAVAILABLE, "No browser provider is available to render this page.")
        return "browser"
    if route == "auto" and representation == "image" and may_render and browser_available and auto_render:
        return "browser"
    return "http"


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
    challenge_gate: str | None,
    *,
    settings: RetrievalSettings,
    may_render: bool,
    browser_available: bool,
) -> Escalate | Stay:
    """Decide whether an ``auto`` item's HTTP result escalates to a browser render.

    ``status`` is the HTTP status, or None when there was no response.
    ``issues`` holds the HTTP result's issue codes. ``challenge`` holds the
    detected challenge markers. ``challenge_gate`` is None when
    ``challenges: pass`` is honored, otherwise the reason it is not (the
    operator setting, a missing permission, or pass not requested); it is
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
        if status in _CHALLENGE_STATUSES or 200 <= status < 300:
            clean = issues == (IssueCode.ACCESS_RESTRICTED,) if status == 403 else not issues
            if not clean:
                return _challenge_refusal(["the HTTP result carried another issue"])
            if challenge_gate is not None:
                return _challenge_refusal([challenge_gate])
            if missing:
                return _challenge_refusal(missing)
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
