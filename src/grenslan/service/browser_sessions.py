"""Public browser sessions, owned by the core (PROVIDER_CONTRACT browser sessions; R-G06, R-G11, R-G22).

The core issues every public ``browser_session_id``: an opaque random token
unrelated to the provider's own handle. The provider never sees the public ID
and the consumer never sees the handle.

Scope. A session is visible only to the exact trusted context that created it
(application, user, agent and instance, as in ``owner_of``). Every other
lookup, like an unknown, forged or forgotten ID, gets the same ``not_found``
answer, so the cases cannot be told apart (AD-397). Whether the caller may use
the tool at all is decided by the dispatcher before the store is reached.

Limits. Each browser provider instance has its own ``max_sessions``, optional
``max_sessions_per_application`` and optional ``max_sessions_per_context``.
All three are checked, and the slot reserved, before the provider is called
and before the first ``await``, so racing creates cannot overshoot them. A
refusal is ``resource_limit`` and retryable. A session holds its slot from
reservation until its ending finishes; a create that does not complete
releases it. The ending finishes when the provider's close answers, fails or
raises, or when the provider's timeout passes. The core stops waiting at that
timeout only for a provider that honors cancellation; a provider that finishes
its own bounded ending first (the built-in browser provider's close bound plus
its terminate step) is waited for until it does. In every case the session
reads as ended (``closed``, or ``expired`` for an expiry whose provider close
failed) and its slot is released, so after a close that did not complete the
browser may live on until the provider's own lifetime backstop; the provider's
``max_sessions`` still bounds how many browsers it runs.

Lifetime. The effective lifetime is the requested one capped at the
provider's ``session_lifetime_ms``; the provider receives the capped value for
its own backstop. At expiry the core closes the provider session and the
session reads as ``expired``. Close, expiry, revocation and shutdown share one
ending per session, so a session is closed at the provider at most once.

Ended records. The final state of up to ``ENDED_KEPT`` ended sessions is
kept so a repeated close answers correctly. When the bound is reached, the
oldest record of the application holding the most is forgotten, so one
application ending many sessions cannot evict another's. Each record is
forgotten at the latest one session lifetime cap after it ended; it then reads
as ``not_found``.

Revocation. With a ``Reach``, every credential or token replacement re-checks
each session for ``browser_session_create``. A session no current authority
reaches is closed and forgotten at once, so its ID reads as ``not_found`` to
everyone, including a navigate in progress on it; one a rotated credential
still reaches carries on. A create in progress for a context no authority
reaches any more answers ``unauthorized``, whatever the provider answers.

Pages. A navigate or observe mints a new opaque ``page_state_id`` on every
answer that carries a page; the provider's own page state is never exposed. A
page title longer than 1024 characters or containing a control character is
omitted, as is an empty one, so the page state then has no title. Only one
action (navigate or observe) runs on a session at a time: another arriving
meanwhile is refused with a retryable ``conflict`` issue, never queued. A
close is never refused: it ends the session and the action in flight answers
``interrupted``. A caller that disconnects or cancels has that cancellation
forwarded to the provider; a provider that honors it answers at once, the
action answers as any canceled invocation does (``cancellation_outcome``) and
the session is free for the next action. A provider that ignores it is bounded
by its timeout. An observe of a session that has never reached a page is
``invalid_request``, and the provider is not called.

Elements. An observe re-checks the provider's answer with the rules of
``browser_observation`` and issues an opaque ``element_id`` for each element it
keeps. The session maps those IDs to the provider's element handles for its
current page state only: every navigate or observe that starts drops the map,
and an observe that answers with a page replaces it, so no handle outlives the
page state it was issued for. The provider's handles never leave the store.
``element_handle`` resolves an ID only within the caller's own session: another
context's session, or an unknown one, is ``not_found`` exactly as an unknown
ID; any element ID not in the session's current map, whether forged, from an
older page state or from another of the caller's sessions, is ``stale_handle``
with one message (AD-397).

Artifacts. An observe that asks for ``dom`` or ``screenshot`` hands the
provider a per-call ``CaptureStaging``, which publishes what the provider
stages as originals of one browser capture (``browser_capture``). The capture's
``final_url`` is the page URL the core last recorded. An observe that does not
complete, or whose page is found at another address, releases everything it
published: artifacts that cannot be attributed to the capture's URL are never
kept, and the next observe, made from the recorded new address, keeps them.
The release also runs when the observe itself is canceled, so a close while
the provider stages leaves nothing behind. Artifacts that were kept outlive the
session.

Downloads. A navigate or interact hands the provider a per-call
``DownloadStaging`` (``browser_downloads``), whose allowance is the effective
``max_download_bytes``: the lower of the request's and the provider's, or the
provider's alone. Each file the provider lists is answered as an ``{artifact,
capture}`` pair; one that was not kept is reported and makes the answer
partial. A navigation whose target was a download leaves the session's
document and requested URL as they were; in a session without a page it
answers without one, and the session still has none. A call that does not
complete, or whose task is canceled, releases everything it downloaded.

Crash. A lost browser is never replaced. The core learns of the loss when it
next acts on the session, from the provider's answer, and reports an
``interrupted`` issue. A navigate that finds the browser lost closes the
session at once, which frees its slot; the session then reads as ``closed``
and ``interrupted``. A lost session the core has not acted on keeps its slot
until it is closed or expires; the core does not poll providers.

Shutdown refuses new sessions with ``provider_unavailable`` and closes every
open session, within a bound derived from the providers' timeouts. A create in
progress answers ``interrupted``, whatever the provider answers, and a session
the provider still opens is closed.

Renders. ``render`` gives ``web_open`` a one-shot page render (TC-061, TC-062,
TC-063). It opens a transient session with the provider's default identity
profile, which takes a slot under the same limits as any other session but is
never found by a browser tool: every lookup of its ID answers ``not_found``,
and its final state is not kept. It navigates with the same request, network
scope and download handling as ``navigate``, then observes the page with the
provider's DOM and screenshot held in memory, not published. The rendered DOM
is checked for a bot-detection challenge (``detect_challenge``); a challenge is
waited out by re-observing the page, without interacting with it, only when
the caller allows a wait, and never past the invocation's deadline. A page
that is still a challenge is never published: the answer carries a capture
record with no artifacts. Otherwise the held bytes are charged to the call's
download allowance and published as originals of one browser capture. The
session is closed before ``render`` returns or raises, cancellation included.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import logging
import re
import secrets
import time
import urllib.parse
from collections import Counter, OrderedDict
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from typing import Any, Literal, cast

import anyio

from grenslan.browser.controller import DEFAULT_MAX_DOWNLOADS_PER_ACTION
from grenslan.browser.profiles import profile_from_config
from grenslan.config.provider_config import ProviderConfig
from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.providers import contract as pc
from grenslan.providers.effects import encode_effect_handle
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.challenges import detect_challenge
from grenslan.retrieval.holds import ORIGIN_HOLD_MESSAGE, ORIGIN_HOLD_WAITED
from grenslan.retrieval.status import (
    HOLD_STATUSES,
    MIN_RETRY_RESERVE_S,
    RETRYABLE_STATUSES,
    UNDETERMINED_MESSAGE,
    page_status_issue,
    retried_condition,
    retry_delay_s,
)
from grenslan.search.cursors import Owner, owner_of
from grenslan.service.artifacts import ArtifactStore, CaptureFacts
from grenslan.service.browser_capture import (
    MAX_FRAME_DOMS,
    OUTPUT_MEDIA_TYPES,
    OUTPUT_ORDER,
    CaptureStaging,
    StagingRefused,
)
from grenslan.service.browser_downloads import DownloadStaging
from grenslan.service.browser_observation import (
    Cleaned,
    ElementView,
    FrameView,
    HeadingView,
    LinkView,
    clean,
    without_surrogates,
)
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import (
    BudgetExhausted,
    CancelReason,
    InvocationBudget,
    InvocationCancellation,
    cancellation_outcome,
)
from grenslan.service.interaction_policy import Denied, classify, https_origin
from grenslan.service.logins import Login, LoginRefused, LoginVault
from grenslan.service.operations import Reach
from grenslan.service.profiles import AUTHENTICATE_PERMISSION, RENDER_PERMISSION

__all__ = [
    "ENDED_KEPT",
    "BrowserLimits",
    "BrowserSessionStore",
    "LoginAnswer",
    "NavigateAnswer",
    "NavigationRequest",
    "ObserveAnswer",
    "ObserveRequest",
    "ObservedContent",
    "PageView",
    "RenderAnswer",
    "RenderWants",
    "ScreenshotAnswer",
    "ScreenshotOrder",
    "SessionAnswer",
    "SessionView",
    "browser_limits",
    "session_limits_note",
]

_LOGGER = logging.getLogger(__name__)

ENDED_KEPT = 1024
"""Ended sessions whose final state is kept for repeated closes, across all applications."""

SESSION_TOOL = "browser_session_create"
"""The tool whose reach keeps a session alive across credential replacements."""

_SHUTDOWN_POLL_SECONDS = 0.01
# A page title is page-controlled text: like the response metadata of the direct retrieval provider
# (grenslan.retrieval.http, _METADATA_TEXT_LIMIT and _CONTROL), one longer than this or carrying a control
# character is omitted rather than passed on.
_TITLE_LIMIT = 1024
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

AnswerOutcome = Literal["completed", "failed", "timed_out", "cancelled", "interrupted"]
PageOutcome = Literal["completed", "partial", "failed", "timed_out", "cancelled", "interrupted"]
"""A page answer's outcome: a page that was not completely reached is ``partial``."""
_STOPPED_OUTCOMES: dict[Status, AnswerOutcome] = {
    Status.CANCELED: "cancelled",
    Status.TIMED_OUT: "timed_out",
    Status.INTERRUPTED: "interrupted",
}
_CREATING = "creating"
_OPEN = "open"

_NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no browser session with this ID is available to this context", retryable=False)
_INTERRUPTED = Issue(
    IssueCode.INTERRUPTED, "the session's browser had already ended; it was not replaced", retryable=False
)
_BUSY = Issue(IssueCode.CONFLICT, "another action is in progress on this browser session", retryable=True)
_STALE = Issue(
    IssueCode.STALE_HANDLE,
    "the element handle is not valid for the session's current page state; observe the page again",
    retryable=False,
)
_SCOPE_REFUSED = Issue(
    IssueCode.ACCESS_RESTRICTED, "the destination is not permitted by the browser's network scope", retryable=False
)
# A screenshot reaching beyond the viewport enlarges it for the capture; a page that changed meanwhile is a new page
# state, whose element IDs the client reads with a new observation.
PAGE_CHANGED_MESSAGE = (
    "the page changed while it was captured; page state {page_state} and its element IDs are no longer current"
)
_NO_PAGE = Issue(IssueCode.INVALID_REQUEST, "the session has no page", retryable=False)
# Provider issues meaning part of the page was not observed or reported.
_OMITTING_CODES = frozenset({IssueCode.RESOURCE_LIMIT, IssueCode.UNSUPPORTED_CAPABILITY, IssueCode.EXTRACTION_FAILED})
_REVOKED = Issue(
    IssueCode.UNAUTHORIZED, "the authenticated context may no longer create browser sessions", retryable=False
)

CHALLENGE_POLL_SECONDS = 0.5
"""How often a render waiting for a challenge to clear observes the page again."""
CHALLENGE_ENCOUNTERED = "challenge_encountered"
CHALLENGE_CLEARED = "challenge_cleared"
CHALLENGE_NOT_CLEARED = "challenge_not_cleared"
REDIRECTED = "redirected"
_CHALLENGE_REFUSED = Issue(
    IssueCode.ACCESS_RESTRICTED,
    "the page presented an access challenge, and this request does not wait for one to clear",
    retryable=False,
)
_CHALLENGE_NOT_CLEARED = Issue(
    IssueCode.ACCESS_RESTRICTED,
    "the page presented an access challenge that did not clear within the wait",
    retryable=False,
)
_CHALLENGE_WAIT_CUT = Issue(
    IssueCode.TIMEOUT, "the call's deadline ended the wait for the access challenge to clear", retryable=True
)
SHADOW_ROOTS_UNDETERMINED = "shadow_roots_undetermined"
BACKGROUND_WRITES_REFUSED = "background_writes_refused"


def background_condition(count: int) -> tuple[str, ...]:
    """The capture condition for ``count`` refused background writes (TC-059); none for 0."""
    return (f"{BACKGROUND_WRITES_REFUSED}:{count}",) if count > 0 else ()


FRAMES_NOT_LOADED = "frames_not_loaded"


def frames_not_loaded_condition(count: int) -> tuple[str, ...]:
    """The capture condition for ``count`` content frames whose document did not load (TC-020); none for 0."""
    return (f"{FRAMES_NOT_LOADED}:{count}",) if count > 0 else ()


_OVER_ALLOWANCE = Issue(
    IssueCode.RESOURCE_LIMIT,
    "the rendered page is larger than the call's remaining download allowance; nothing was published",
    retryable=False,
)
_RENDER_REVOKED = Issue(IssueCode.UNAUTHORIZED, "the authenticated context may no longer render pages", retryable=False)
_NO_DEFAULT_PROFILE = "the browser provider has no default identity profile"


@dataclass(frozen=True, slots=True)
class BrowserLimits:
    max_sessions: int
    max_sessions_per_application: int | None
    max_sessions_per_context: int | None
    session_lifetime_ms: int
    max_downloads_per_action: int = DEFAULT_MAX_DOWNLOADS_PER_ACTION
    """How many files one navigate or action may download and keep."""
    default_profile: pc.BrowserProfile | None = None
    """The operator's default identity profile of the provider, which a render's transient session uses."""


def browser_limits(config: ProviderConfig) -> dict[str, BrowserLimits]:
    """The session limits of every enabled provider whose settings carry a ``browser`` section."""
    found: dict[str, BrowserLimits] = {}
    profiles: Mapping[str, Any] = config.data.get("browser_profiles", {})
    for provider_id, settings in config.providers.items():
        browser = settings.get("browser")
        if not settings["enabled"] or browser is None:
            continue
        per_application = browser.get("max_sessions_per_application")
        per_context = browser.get("max_sessions_per_context")
        default = browser.get("default_profile")
        default_data = None if default is None else profiles.get(default)
        found[provider_id] = BrowserLimits(
            max_sessions=int(browser["max_sessions"]),
            max_sessions_per_application=None if per_application is None else int(per_application),
            max_sessions_per_context=None if per_context is None else int(per_context),
            session_lifetime_ms=int(browser["session_lifetime_ms"]),
            max_downloads_per_action=int(browser.get("max_downloads_per_action", DEFAULT_MAX_DOWNLOADS_PER_ACTION)),
            default_profile=None if default_data is None else profile_from_config(default, default_data),
        )
    return found


def _limits_statement(limits: BrowserLimits) -> str:
    bounds = (
        (limits.max_sessions_per_context, "per context"),
        (limits.max_sessions_per_application, "per application"),
        (limits.max_sessions, "in all"),
    )
    clauses: list[str] = []
    for count, scope in bounds:
        if count is None:
            continue
        # The first clause names what is counted: "at most 4 open sessions per context, 8 per application".
        clauses.append(f"{count} open sessions {scope}" if not clauses else f"{count} {scope}")
    return f"sessions last at most {limits.session_lifetime_ms} ms; at most {', '.join(clauses)}"


def limits_statement(limits: Iterable[BrowserLimits]) -> str:
    """The lifetime cap and session limits as text, without naming any provider instance; empty for none."""
    statements = list(dict.fromkeys(_limits_statement(item) for item in limits))
    if not statements:
        return ""
    if len(statements) == 1:
        return statements[0]
    return "depending on the browser provider: " + "; or ".join(statements)


def session_limits_note(providers: ProviderSet, limits: Mapping[str, BrowserLimits]) -> Callable[[], str]:
    """A capabilities note stating the limits of the browser providers eligible at each call.

    The public ``limits`` object has no fields for browser sessions, so the
    limits are reported as a limitation of the session tools.
    """

    def note() -> str:
        eligible = [limits[p] for p in providers.eligible("browser", "browser.session") if p in limits]
        return limits_statement(eligible or limits.values())

    return note


@dataclass(frozen=True, slots=True)
class SessionView:
    session_id: str
    state: Literal["open", "closed", "expired"]
    expires_at: datetime
    """Aware, UTC."""
    profile_id: str
    interrupted: bool
    """The browser was lost before this answer."""


@dataclass(frozen=True, slots=True)
class SessionAnswer:
    outcome: AnswerOutcome
    session: SessionView | None
    issues: tuple[Issue, ...]


@dataclass(frozen=True, slots=True)
class NavigationRequest:
    url: str
    wait_until: Literal["dom_ready", "load", "selector"]
    selector: str | None


@dataclass(frozen=True, slots=True)
class PageView:
    session_id: str
    page_state_id: str
    """Minted by the core for this answer; the provider's own page state is never exposed."""
    url: str
    title: str | None
    observed_at: datetime
    """Aware, UTC."""
    complete: bool
    capture: Mapping[str, Any] | None = None
    """The public ``Capture`` the page state's artifacts belong to, if any."""


# How the issue of a render whose text was cut at the requested length begins; the cut repeats on every render
# with the same allowance, so such an answer may be reused (TC-062 Freshness).
RENDERED_TEXT_CUT = "the rendered text was cut at"


@dataclass(frozen=True, slots=True)
class NavigateAnswer:
    outcome: PageOutcome
    page: PageView | None
    """None also for a first navigation that only downloaded: the session still has no page."""
    issues: tuple[Issue, ...]
    downloads: tuple[dict[str, Any], ...] = ()
    """The public ``{artifact, capture}`` pair of each file the navigation downloaded and kept, in order."""
    status_issue: Issue | None = None
    """The issue the core built from the page's final HTTP status, when it has one; this object is also in
    ``issues``, so it can be told apart from a provider issue with the same words."""
    http_status: int | None = None
    """The final HTTP status of the page's own document response, when the provider reported one."""
    retry_after_ms: int | None = None
    """That response's Retry-After in milliseconds, when the provider reported one."""
    signal_headers: tuple[tuple[str, str], ...] = ()
    """That response's challenge signal headers, as sorted lower-case pairs, when the provider reported any."""
    no_store: bool = False
    """Whether that response's ``Cache-Control`` carried ``no-store``."""
    private_response: bool = True
    """Whether that response is private to its visitor, as the provider reported it (PC-067); without a page it
    cannot be told, so it counts as private."""


@dataclass(frozen=True, slots=True)
class ObserveRequest:
    include: tuple[str, ...]
    """Without duplicates."""
    max_chars: int
    """The caller's text limit; the core cuts the text to it."""
    provider_max_chars: int | None = None
    """The text limit the provider is asked for, when lower than ``max_chars``."""


@dataclass(frozen=True, slots=True)
class ObservedContent:
    """What an observe reports of the page; elements carry the core's IDs, never the provider's handles.

    A part that was not requested is None; a requested part is present, and empty when there was none of it.
    """

    text: str | None
    headings: tuple[HeadingView, ...] | None
    links: tuple[LinkView, ...] | None
    elements: tuple[ElementView, ...] | None
    frames: tuple[FrameView, ...] | None = None
    """The page's content frames; None when none of their parts was requested."""


@dataclass(frozen=True, slots=True)
class ObserveAnswer:
    outcome: PageOutcome
    page: PageView | None
    content: ObservedContent | None
    artifacts: tuple[dict[str, Any], ...]
    """Public ``Artifact`` objects of the observation's capture."""
    issues: tuple[Issue, ...]
    omitted: bool
    """Something the page held was not reported: cut by a bound, or not observed by the provider."""


@dataclass(frozen=True, slots=True)
class InteractRequest:
    page_state_id: str
    action: Mapping[str, Any]
    """One ``browser_interact_input`` action, as validated against the wire schema."""
    refused: Callable[[str], bool] | None = None
    """Whether the session's network scope refuses a destination; a link to one is not clicked."""


@dataclass(frozen=True, slots=True)
class InteractAnswer:
    outcome: PageOutcome
    page: PageView | None
    effect: Literal["observed", "uncertain", "none"] | None
    irreversible: bool
    issues: tuple[Issue, ...]
    downloads: tuple[dict[str, Any], ...] = ()
    """The public ``{artifact, capture}`` pair of each file the action downloaded and kept, in order."""


@dataclass(frozen=True, slots=True)
class ScreenshotOrder:
    page_state_id: str
    target: Literal["viewport", "full_page", "region", "element"]
    region: Mapping[str, Any] | None = None
    """A ``Region`` as validated against the wire schema, without ``reference_artifact_uri``."""
    element_id: str | None = None


@dataclass(frozen=True, slots=True)
class ScreenshotAnswer:
    outcome: PageOutcome
    page: PageView | None
    artifact: dict[str, Any] | None
    """The public ``Artifact`` of the screenshot."""
    issues: tuple[Issue, ...]


@dataclass(frozen=True)
class RenderWants:
    """What a render captures besides its rendered DOM's challenge check.

    ``dom`` publishes the rendered DOM; ``text_chars``, when set, returns the page's rendered text cut to that many
    characters; ``screenshot`` publishes a full-page PNG of the page as part of the same capture.
    """

    dom: bool = True
    text_chars: int | None = None
    screenshot: bool = False


@dataclass(frozen=True)
class RenderAnswer:
    """A render's outcome, its capture and published artifacts, its text and the capture's conditions.

    ``capture`` is the public ``Capture`` of the rendered page, also when a challenge kept anything from being
    published; it is None when no page was reached. ``artifacts`` are public ``Artifact`` objects in output order.
    ``text_cut`` is true when ``text`` is only the beginning of the page's text, cut at the requested length.
    ``length_cut`` is true when ``issues`` hold the ``resource_limit`` saying that the page's or a frame's text was
    cut at the requested length.
    ``frames`` are the page's content frames with their text, sharing the requested length with the page's own
    text, the page's first; there are none when no text was requested. ``no_store`` is whether the document
    response of the navigation that loaded the page carried ``no-store`` in its ``Cache-Control``, and
    ``private_response`` whether that response is private to its visitor. ``unopened`` is true when the provider
    failed to open the render's session, the one failure after which another browser instance may be tried
    (TC-062 Provider fallback).
    """

    outcome: PageOutcome
    capture: dict[str, Any] | None
    artifacts: tuple[dict[str, Any], ...]
    text: str | None
    issues: tuple[Issue, ...]
    conditions: tuple[str, ...]
    text_cut: bool = False
    length_cut: bool = False
    frames: tuple[FrameView, ...] = ()
    no_store: bool = False
    private_response: bool = True
    unopened: bool = False


def _no_render(issue: Issue, outcome: PageOutcome = "failed") -> RenderAnswer:
    return RenderAnswer(outcome, None, (), None, (issue,), ())


def _held(admission: pc.HoldAdmission) -> Issue:
    """The issue of a retrieval an origin hold stopped (TC-062)."""
    return Issue(IssueCode.RATE_LIMITED, ORIGIN_HOLD_MESSAGE, retryable=True, retry_after_ms=admission.retry_after_ms)


def _redirected(requested_url: str, final_url: str) -> tuple[str, ...]:
    return (REDIRECTED,) if final_url != requested_url else ()


# The refusal of an action on a session whose browser does not declare interaction.
NO_INTERACTION_MESSAGE = "this browser session's browser does not support interaction"

# How each screenshot target is named in its artifact's description.
_SHOT_WORDS = {"viewport": "viewport", "full_page": "full-page", "region": "region", "element": "element"}


class _Cancellation:
    """A provider call's cancellation signal."""

    def __init__(self) -> None:
        self._event = anyio.Event()

    def requested(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def cancel(self) -> None:
        self._event.set()


class _NoResources:
    """Browser sessions take no input resources and stage nothing."""

    def read(self, resource: pc.InputResource) -> AsyncIterator[bytes]:
        raise PermissionError("browser sessions have no input resources")

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> pc.StagedResource:
        raise PermissionError("browser sessions do not stage resources")


@dataclass(eq=False)
class _Session:
    session_id: str
    owner: Owner
    principal: object
    provider_id: str
    profile_id: str
    expires_at: float
    expires_wall: float
    keep_seconds: float
    """How long the final state is kept after the session ends: the provider's lifetime cap."""
    cancellation: _Cancellation = field(default_factory=_Cancellation)
    handle: str | None = None
    state: str = _CREATING
    interrupted: bool = False
    discarded: bool = False
    """Revoked or abandoned: never found again, and forgotten once its provider session is closed."""
    timer: asyncio.TimerHandle | None = None
    ending: asyncio.Task[None] | None = None
    forget_at: float | None = None
    page_state_id: str | None = None
    page_url: str | None = None
    navigated_url: str | None = None
    """The URL the last navigate that reached a page requested."""
    elements: dict[str, str] = field(default_factory=dict)
    """Element ID to provider element handle, for the current page state only."""
    element_facts: dict[str, pc.ElementFacts | None] = field(default_factory=dict)
    """Element ID to the facts the provider observed for it, for the current page state only."""
    provider_page_state: str | None = None
    """The provider's own page state behind ``page_state_id``; never exposed."""
    typed_logins: dict[str, str] = field(default_factory=dict)
    """A form's key to the ID of the login fill_login typed into it, until the form is submitted or the page state
    changes."""
    busy: asyncio.Task[Any] | None = None
    """The provider call of the action in progress on this session; a second action meanwhile is a conflict."""
    busy_cancellation: _Cancellation | None = None
    logins: LoginVault = field(default_factory=LoginVault)
    """User logins supplied for this session (TC-059); discarded when it ends or loses its authority."""
    transient: bool = False
    """A render's session: never found by a browser tool, and its final state is not kept."""
    reach_tools: tuple[str, ...] = (SESSION_TOOL,)
    """The tools and permissions whose reach keeps the session alive across credential replacements."""


@dataclass(frozen=True)
class LoginAnswer:
    """A supplied login, or why it was refused: ``field`` names an invalid part of the login."""

    login: Login | None = None
    issue: Issue | None = None
    field: str | None = None


def _failed(issue: Issue, outcome: AnswerOutcome = "failed") -> SessionAnswer:
    return SessionAnswer(outcome, None, (issue,))


def _stopped(reason: CancelReason) -> SessionAnswer:
    """The answer for a create stopped for ``reason`` before it could be handed to the caller."""
    status, issue = cancellation_outcome(reason)
    return _failed(issue, _STOPPED_OUTCOMES[status])


async def _outlast(
    future: asyncio.Future[Any], on_cancel: Callable[[], None] | None = None
) -> asyncio.CancelledError | None:
    """Wait for ``future`` to finish even if this task is canceled meanwhile; returns that cancellation, if any.

    Once canceled, the wait goes on in a shielded cancel scope: an anyio cancel
    scope re-delivers its cancellation on every event loop cycle, so catching it
    and waiting again would spin. The caller re-raises the returned cancellation
    itself, so the scope that sent it recognizes it. ``future`` being canceled
    itself only ends the wait: ``asyncio.wait`` does not re-raise it.
    """
    canceled: asyncio.CancelledError | None = None
    while not future.done():
        try:
            if canceled is None:
                await asyncio.wait((future,))
            else:
                with anyio.CancelScope(shield=True):
                    await asyncio.wait((future,))
        except asyncio.CancelledError as error:
            canceled = canceled or error
            if on_cancel is not None:
                on_cancel()
    return canceled


class _Held:
    """The ``ResourceAccess`` of a render's observe: it holds the DOM and screenshot in memory, unpublished.

    Each output is accepted once, under its own media type, except that each ``text/html`` after the first is the
    DOM of one of the page's frames, at most ``MAX_FRAME_DOMS`` of them. The outputs of the ``counted`` media types,
    the ones the render will publish and charge, are accepted only while they stay within ``allowance`` bytes
    together; a larger one is refused and sets ``over``, except a frame's DOM, which is refused alone and counted in
    ``frames_over``. The provider's chunks are always closed.
    """

    def __init__(self, allowance: int, counted: frozenset[str]) -> None:
        self._allowance = allowance
        self._counted = counted
        self._held: dict[str, tuple[str, bytes]] = {}
        self._seen: set[str] = set()
        self._frames = 0
        self._size = 0
        self.over = False
        self.frames_over = 0

    def read(self, resource: pc.InputResource) -> AsyncIterator[bytes]:
        raise PermissionError("renders have no input resources")

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> pc.StagedResource:
        pieces: list[bytes] = []
        size = self._size
        try:
            frame = media_type == "text/html" and media_type in self._seen
            if frame and self._frames < MAX_FRAME_DOMS:
                self._frames += 1
            elif media_type not in OUTPUT_MEDIA_TYPES or media_type in self._seen:
                raise StagingRefused("this output is not accepted for this render")
            self._seen.add(media_type)
            counted = media_type in self._counted
            async for chunk in chunks:
                if counted:
                    size += len(chunk)
                if size > self._allowance:
                    if frame:
                        self.frames_over += 1
                    else:
                        self.over = True
                    raise StagingRefused("the output is larger than the call's remaining download allowance")
                pieces.append(chunk)
        finally:
            aclose = getattr(chunks, "aclose", None)
            if aclose is not None:
                await aclose()
        data = b"".join(pieces)
        self._size = size
        handle = "held_" + secrets.token_hex(8)
        self._held[handle] = (media_type, data)
        return pc.StagedResource(handle, media_type, len(data), hashlib.sha256(data).hexdigest())

    def output(self, staged: tuple[pc.BrowserRepresentation, ...], media_type: str) -> bytes | None:
        """The bytes held for ``media_type`` when the provider listed them in ``staged`` under the page's own
        representation of it; None otherwise."""
        wanted = _PAGE_REPRESENTATIONS.get(media_type)
        for item in staged:
            if (
                isinstance(item, pc.BrowserRepresentation)
                and isinstance(item.staged, pc.StagedResource)
                and item.representation == wanted
            ):
                held = self._held.get(item.staged.handle)
                if held is not None and held[0] == media_type:
                    return held[1]
        return None

    def frame_outputs(
        self, staged: tuple[pc.BrowserRepresentation, ...]
    ) -> tuple[tuple[pc.BrowserRepresentation, bytes], ...]:
        """Each frame DOM the provider listed in ``staged`` as ``frame_html``, in order, with its held bytes."""
        found: list[tuple[pc.BrowserRepresentation, bytes]] = []
        for item in staged:
            if (
                isinstance(item, pc.BrowserRepresentation)
                and isinstance(item.staged, pc.StagedResource)
                and item.representation == "frame_html"
            ):
                held = self._held.get(item.staged.handle)
                if held is not None and held[0] == "text/html":
                    found.append((item, held[1]))
        return tuple(found)


_PAGE_REPRESENTATIONS = {"text/html": "html", "image/png": "image"}
"""The representation a provider lists the page's own output of each media type under."""


async def _replayed(data: bytes) -> AsyncIterator[bytes]:
    yield data


@dataclass(frozen=True)
class _Seen:
    """One observation of a render: the page state recorded for it and what the provider held and reported."""

    view: PageView
    observed: pc.Observation
    issues: tuple[Issue, ...]
    explained: frozenset[str]
    """The outputs the provider's issues name."""
    dom_issues: tuple[Issue, ...]
    """The provider's issues that name the DOM."""
    held: _Held
    captured_at: float
    """Wall-clock seconds when the observation began."""


def _no_page(issue: Issue, outcome: PageOutcome = "failed") -> NavigateAnswer:
    return NavigateAnswer(outcome, None, (issue,))


def _no_interaction(issue: Issue, outcome: PageOutcome = "failed") -> InteractAnswer:
    return InteractAnswer(outcome, None, None, False, (issue,))


def _valid_interaction(value: object) -> bool:
    return (
        isinstance(value, pc.InteractionResult)
        and _valid_page(value.page)
        and value.effect in ("observed", "uncertain", "none")
        and type(value.irreversible) is bool
    )


def _provider_action(session: _Session, action: Mapping[str, Any]) -> tuple[pc.Action, pc.ElementFacts | None] | Issue:
    """The provider's form of a wire action, with the element's facts; an element ID that is not one of the current
    page state's is stale."""
    kind = action.get("type")
    element_id = action.get("element_id")
    handle: str | None = None
    facts: pc.ElementFacts | None = None
    if element_id is not None:
        handle = session.elements.get(str(element_id))
        if handle is None:
            return _STALE
        facts = session.element_facts.get(str(element_id))
    if kind == "scroll":
        return pc.Scroll(action["direction"], int(action["pixels"])), None
    if kind == "press":
        return pc.Press(str(action["key"]), handle), facts
    if handle is None:
        return Issue(IssueCode.INVALID_REQUEST, "the action needs an element", retryable=False)
    if kind == "click":
        return pc.Click(handle), facts
    if kind == "fill":
        return pc.Fill(handle, str(action["value"])), facts
    if kind == "select":
        return pc.Select(handle, str(action["value"])), facts
    if kind == "fill_login":
        return pc.FillLogin(handle, str(action["login_id"]), action["field"]), facts
    return Issue(IssueCode.INVALID_REQUEST, "unknown action", retryable=False)


def _no_observation(issue: Issue, outcome: PageOutcome = "failed") -> ObserveAnswer:
    return ObserveAnswer(outcome, None, None, (), (issue,), omitted=False)


@dataclass(frozen=True, slots=True)
class _Refused:
    """The core's own answer for an action whose provider was never called."""

    outcome: PageOutcome
    issue: Issue


def _refused(outcome: PageOutcome, issue: Issue) -> asyncio.Future[pc.ProviderResult[Any] | _Refused]:
    """A provider call that was never started, already answered by the core."""
    future: asyncio.Future[pc.ProviderResult[Any] | _Refused] = asyncio.get_running_loop().create_future()
    future.set_result(_Refused(outcome, issue))
    return future


def _observed_at(text: str) -> datetime | None:
    """A provider's ISO-8601 observation time as an aware UTC datetime, or None when it is not one."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(UTC)


def _valid_page(page: object, *, page_less: bool = False) -> bool:
    """A provider page at an http(s) URL, with well-formed downloads.

    With ``page_less`` the page may also be the answer of a navigation that only downloaded in a session without a
    page: another URL, such as ``about:blank``, under an empty page state.
    """
    return (
        isinstance(page, pc.BrowserPage)
        and isinstance(page.url, str)
        and without_surrogates(page.url) == page.url
        and (_web_url(page.url) or (page_less and page.page_state == ""))
        and isinstance(page.observed_at, str)
        and _observed_at(page.observed_at) is not None
        and isinstance(page.downloads, tuple)
        and all(
            isinstance(download, pc.BrowserDownload) and isinstance(download.original, pc.StagedResource)
            for download in page.downloads
        )
    )


def _web_url(url: str) -> bool:
    return urllib.parse.urlsplit(url).scheme in ("http", "https")


def _download_issues(session: _Session, staging: DownloadStaging) -> tuple[Issue, ...]:
    """The issues of the downloads an action that reached no page did not keep; none for a session that must read
    as unknown."""
    return () if session.discarded else staging.issues


def _valid_screenshot(value: object) -> bool:
    return (
        isinstance(value, pc.Screenshot)
        and _valid_page(value.page)
        and isinstance(value.image, pc.StagedResource)
        and value.image.media_type == "image/png"
    )


def _no_screenshot(issue: Issue, outcome: PageOutcome = "failed") -> ScreenshotAnswer:
    return ScreenshotAnswer(outcome, None, None, (issue,))


def _valid_observation(observation: object) -> bool:
    return isinstance(observation, pc.Observation) and _valid_page(observation.page)


def _page_title(title: str | None) -> str | None:
    """The provider's page title if it is fit to pass on: not empty, at most ``_TITLE_LIMIT`` long, no controls.
    A lone surrogate, which has no UTF-8 encoding, is passed on as U+FFFD."""
    if not title or len(title) > _TITLE_LIMIT or _CONTROL.search(title):
        return None
    return without_surrogates(title)


def _report_ending(task: asyncio.Task[None], provider_id: str) -> None:
    """Log an ending that raised unexpectedly; retrieving its exception here means it is never reported unretrieved.

    Expiry, revocation and shutdown start endings that nobody awaits. Only the
    exception's type is logged: its text may carry provider details.
    """
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        _LOGGER.warning("provider %s: ending a browser session failed (%s)", provider_id, type(error).__name__)


def _public(issue: pc.Issue, provider_id: str) -> Issue:
    return Issue(
        IssueCode(issue.code),
        issue.message,
        retryable=issue.retryable,
        provider=provider_id,
        retry_after_ms=issue.retry_after_ms,
    )


def _status_issue(page: pc.BrowserPage, provider_id: str) -> Issue | None:
    """The issue the page's final HTTP status maps to under the shared mapping (TC-062, PC-067), or None."""
    if page.http_status is None:
        return None
    found = page_status_issue(page.http_status, retry_after_ms=page.retry_after_ms)
    return None if found is None else _public(found, provider_id)


def _undetermined(observed: pc.Observation, provider_id: str) -> tuple[Issue, ...]:
    """The issue for shadow roots the provider could not examine, which it reports only as a fact (PC-067)."""
    if not observed.shadow_roots_undetermined:
        return ()
    return (Issue(IssueCode.UNSUPPORTED_CAPABILITY, UNDETERMINED_MESSAGE, retryable=False, provider=provider_id),)


class BrowserSessionStore:
    """The owner-scoped, in-memory registry of public browser sessions."""

    def __init__(
        self,
        providers: ProviderSet,
        limits: Mapping[str, BrowserLimits],
        *,
        reach: Reach | None = None,
        artifacts: ArtifactStore | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        may_authenticate: Callable[[InvocationContext], bool] | None = None,
    ) -> None:
        """``clock`` measures lifetimes and expiry; provider deadlines always use ``time.monotonic``.

        ``artifacts`` publishes observed DOMs and screenshots; without it they are refused as unavailable.
        ``may_authenticate`` says whether a context may supply and type user logins (TC-059); without it, none may.
        """
        self._may_authenticate = may_authenticate
        self._providers = providers
        self._artifacts = artifacts
        self._limits = dict(limits)
        self._reach = reach
        self._clock = clock
        self._wall = wall
        self._live: dict[str, _Session] = {}
        self._ended: OrderedDict[str, _Session] = OrderedDict()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False
        if reach is not None:
            reach.on_replace(self.recheck)

    # Creation

    async def create(
        self, invocation: Invocation, provider_id: str, request: pc.BrowserSessionRequest
    ) -> SessionAnswer:
        """Open a provider session for ``invocation``'s context and return its public view."""
        answer, _ = await self._create(invocation, provider_id, request)
        return answer

    async def _create(
        self, invocation: Invocation, provider_id: str, request: pc.BrowserSessionRequest
    ) -> tuple[SessionAnswer, _Session | None]:
        """Open a provider session and return its answer and, when it opened, the session itself.

        A ``transient`` request opens a render's session: it holds a slot like any other, but no browser tool finds
        it, and it stays alive across credential replacements only while ``invocation``'s own tool and
        ``browser_render`` both still reach its context.
        """
        self.expire()
        context = invocation.context
        owner = owner_of(context)
        refusal = self._refusal(owner, provider_id)
        if refusal is not None:
            return _failed(refusal), None
        provider = self._providers.provider(provider_id)
        cap = self._limits[provider_id].session_lifetime_ms
        lifetime_ms = min(request.lifetime_ms, cap)
        now, wall = self._clock(), self._wall()
        session = _Session(
            session_id="bs_" + secrets.token_urlsafe(32),
            owner=owner,
            principal=invocation.principal,
            provider_id=provider_id,
            profile_id=request.profile.profile_id,
            expires_at=now + lifetime_ms / 1000,
            expires_wall=wall + lifetime_ms / 1000,
            keep_seconds=cap / 1000,
            transient=request.transient,
            reach_tools=(invocation.tool, RENDER_PERMISSION) if request.transient else (SESSION_TOOL,),
        )
        # The slot is reserved here, before the first await.
        self._live[session.session_id] = session

        seconds = self._providers.timeout_seconds(provider_id)
        if invocation.deadline is not None:
            seconds = min(seconds, invocation.deadline - time.monotonic())
        if seconds <= 0:
            del self._live[session.session_id]
            return _stopped(CancelReason.TIMEOUT), None
        execution = self._context(invocation.request_id, provider_id, seconds, session.cancellation, _NoResources())
        call = asyncio.ensure_future(
            self._call_create(
                provider, replace(request, lifetime_ms=lifetime_ms), execution, session.cancellation, seconds
            )
        )
        outer_canceled = await self._settle(call, invocation.cancellation, session.cancellation)
        result = call.result()
        reason = invocation.cancellation.reason

        if result.outcome != "completed" or not isinstance(result.value, pc.BrowserSession):
            del self._live[session.session_id]
            if outer_canceled is not None:
                raise outer_canceled
            if reason is not None or self._closed or session.discarded:
                return self._withheld(session, reason), None
            issues = tuple(_public(issue, provider_id) for issue in result.issues)
            if not issues:
                issues = (Issue(IssueCode.INTERNAL_ERROR, "the provider failed", provider=provider_id),)
            outcome: AnswerOutcome = result.outcome if result.outcome != "partial" else "failed"
            return SessionAnswer(outcome, None, issues), None

        session.handle = result.value.handle
        session.profile_id = result.value.profile_id
        if outer_canceled is not None or reason is not None or self._closed or session.discarded:
            # Nobody will receive this session: close it at the provider and forget it.
            session.discarded = True
            await self._wait_out(self._end(session, "closed", request_id=invocation.request_id))
            if outer_canceled is not None:
                raise outer_canceled
            return self._withheld(session, reason), None

        session.state = _OPEN
        self._schedule(session)
        return SessionAnswer("completed", self._view(session), ()), session

    def _withheld(self, session: _Session, reason: CancelReason | None) -> SessionAnswer:
        """The answer for a create stopped by its caller (``reason``), the service's shutdown or revocation.

        It takes precedence over the provider's own answer, which only reflects
        the cancellation the provider was sent.
        """
        if reason is not None:
            return _stopped(reason)
        if self._closed:
            return _stopped(CancelReason.SHUTDOWN)
        return _failed(_REVOKED)

    def _declares_interaction(self, provider_id: str) -> bool:
        description = self._providers.description(provider_id)
        return description is not None and any(
            declaration.capability == "browser.interact" for declaration in description.capabilities
        )

    def _refusal(self, owner: Owner, provider_id: str) -> Issue | None:
        if self._closed:
            return Issue(IssueCode.PROVIDER_UNAVAILABLE, "the service is stopping and accepts no new browser sessions")
        limits = self._limits.get(provider_id)
        try:
            self._providers.provider(provider_id)
        except LookupError:
            limits = None
        if limits is None:
            return Issue(IssueCode.PROVIDER_UNAVAILABLE, "the browser provider is not available", provider=provider_id)
        holding = [session for session in self._live.values() if session.provider_id == provider_id]
        mine = sum(1 for session in holding if session.owner == owner)
        application = sum(1 for session in holding if session.owner[0] == owner[0])
        if (
            len(holding) >= limits.max_sessions
            or (limits.max_sessions_per_application is not None and application >= limits.max_sessions_per_application)
            or (limits.max_sessions_per_context is not None and mine >= limits.max_sessions_per_context)
        ):
            return Issue(
                IssueCode.RESOURCE_LIMIT,
                "the browser session limit is reached; close a session or retry later",
                retryable=True,
                provider=provider_id,
            )
        return None

    async def _call_create(
        self,
        provider: Any,
        request: pc.BrowserSessionRequest,
        context: pc.ProviderExecutionContext,
        cancellation: _Cancellation,
        seconds: float,
    ) -> pc.ProviderResult[pc.BrowserSession]:
        """The provider's create, bounded and contained; its exceptions and invalid answers become failures."""
        provider_id = context.provider_id
        try:
            async with asyncio.timeout(seconds):
                result = await provider.create_session(request, context)
        except TimeoutError:
            cancellation.cancel()
            issue = pc.Issue("timeout", "the provider did not answer in time", retryable=True)
            return pc.ProviderResult("timed_out", None, (issue,))
        except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
            _LOGGER.warning("provider %s: browser session creation failed (%s)", provider_id, type(error).__name__)
            return pc.ProviderResult("failed", None, (pc.Issue("internal_error", "the provider failed"),))
        if (
            not isinstance(result, pc.ProviderResult)
            or (
                result.outcome == "completed"
                and not (isinstance(result.value, pc.BrowserSession) and result.value.state == "open")
            )
            or pc.names_outputs_outside(result.issues)
        ):
            _LOGGER.warning("provider %s: browser session creation returned an invalid result", provider_id)
            issue = pc.Issue("internal_error", "the provider returned an invalid result")
            return pc.ProviderResult("failed", None, (issue,))
        return result

    async def _settle(
        self,
        call: asyncio.Future[Any],
        source: InvocationCancellation,
        target: _Cancellation,
    ) -> asyncio.CancelledError | None:
        """Wait for ``call`` to finish, forwarding cancellation to the provider; returns this task's cancellation.

        The call is never abandoned: a session it opens after a cancellation
        must still be closed, so the wait continues until it answers.
        """
        forward = asyncio.ensure_future(self._forward(source, target))
        try:
            return await _outlast(call, target.cancel)
        finally:
            forward.cancel()

    @staticmethod
    async def _forward(source: InvocationCancellation, target: _Cancellation) -> None:
        await source.wait()
        target.cancel()

    @staticmethod
    async def _wait_out(task: asyncio.Task[None]) -> None:
        """Wait for ``task`` even if this task is canceled meanwhile; then re-raise that cancellation."""
        canceled = await _outlast(task)
        if canceled is not None:
            raise canceled

    # Navigation

    def provider_of(self, invocation: Invocation, session_id: str) -> str | None:
        """The provider instance of the caller's own open session, or None."""
        self.expire()
        session = self._find(session_id, owner_of(invocation.context))
        if session is None or session.state != _OPEN or session.ending is not None:
            return None
        return session.provider_id

    async def navigate(self, invocation: Invocation, session_id: str, navigation: NavigationRequest) -> NavigateAnswer:
        """Navigate the caller's own open session and return its new page state and the files it downloaded.

        A navigation whose target is a download leaves the session's document as it was: the answer has a new page
        state for it, and the session's requested URL is not changed. When the session has no page yet, such a
        navigation answers with its downloads and no page, and the session still has none; when none of its
        downloads was kept, it fails with their issues. A navigate that does not complete keeps nothing it
        downloaded.
        """
        session = self._acting_session(invocation, session_id)
        if isinstance(session, Issue):
            return _no_page(session)
        return await self._navigate(invocation, session, navigation)

    async def _navigate(
        self,
        invocation: Invocation,
        session: _Session,
        navigation: NavigationRequest,
        budget: InvocationBudget | None = None,
    ) -> NavigateAnswer:
        """Navigate ``session``, which is free for an action, as ``navigate`` describes; with ``budget``, what it
        downloads is charged to that call's shared allowance."""
        request = pc.Navigation(session.handle or "", navigation.url, navigation.wait_until, navigation.selector)
        staging = self._download_staging(
            invocation, session, f"a file downloaded in browser session {session.session_id} by a navigation", budget
        )
        had_page = session.page_state_id is not None

        def valid(page: object) -> bool:
            # Only a session without a page may be answered without one: its navigation's target was a download,
            # whether or not the download was kept.
            return _valid_page(page, page_less=not had_page)

        listed: tuple[dict[str, Any], ...] = ()
        kept = False
        try:
            call, outer_canceled = await self._run_action(
                invocation,
                session,
                lambda context, cancellation, seconds: self._call(
                    "navigate", request, context, cancellation, seconds, valid
                ),
                staging,
            )
            answer = self._page_answer(session, call, invocation.cancellation.reason, navigation.url, staging)
            listed = answer.downloads
            kept = outer_canceled is None
        finally:
            # Whatever stops the navigate before it answers, this task's own cancellation included, nothing it
            # downloaded is left behind.
            if not kept:
                self._release_downloads(invocation, staging, listed)
        if outer_canceled is not None:
            raise outer_canceled
        return answer

    def _download_staging(
        self, invocation: Invocation, session: _Session, description: str, budget: InvocationBudget | None = None
    ) -> DownloadStaging:
        """The staging of one navigate or action's downloads, under the effective ``max_download_bytes``.

        The effective limit is the lower of the request's ``execution.max_download_bytes`` and the provider's, or
        the provider's alone when the request gives none; it caps each file and the call's total together. A
        ``budget`` given instead is the call's own, shared with the rest of the call: the downloads are charged to
        it, and the provider is bounded by the lower of its limit and what remains of the allowance.
        """
        provider_id = session.provider_id
        if budget is None:
            allowance = int(self._providers.limits(provider_id)["max_download_bytes"])
            requested = invocation.arguments.get("execution", {}).get("max_download_bytes")
            if requested is not None:
                allowance = min(allowance, int(requested))
            deadline = invocation.deadline
            if deadline is None:
                deadline = time.monotonic() + self._timeout(provider_id)
            budget = InvocationBudget(deadline=deadline, download_bytes=allowance, output_bytes=1)
        return DownloadStaging(
            self._artifacts,
            invocation,
            budget=budget,
            max_files=self._limits[provider_id].max_downloads_per_action,
            page_url=session.page_url or "",
            description=description,
            browser_session_id=session.session_id,
            provider=session.provider_id,
            page_state_id=session.page_state_id,
            wall=self._wall,
        )

    def _release_downloads(
        self, invocation: Invocation, staging: DownloadStaging, listed: Iterable[Mapping[str, Any]]
    ) -> None:
        """Release everything a call published: what it still holds and what its answer listed."""
        staging.release_all()
        self.release_artifacts(invocation, (item["artifact"] for item in listed))

    def _acting_session(self, invocation: Invocation, session_id: str) -> _Session | Issue:
        """The caller's own open session, free for an action; or the issue refusing one."""
        self.expire()
        session = self._find(session_id, owner_of(invocation.context))
        if session is None or session.state != _OPEN or session.ending is not None or session.handle is None:
            return _NOT_FOUND
        if session.busy is not None:
            return _BUSY
        return session

    async def _run_action(
        self,
        invocation: Invocation,
        session: _Session,
        start: Callable[
            [pc.ProviderExecutionContext, _Cancellation, float], Coroutine[Any, Any, pc.ProviderResult[Any]]
        ],
        resources: pc.ResourceAccess,
    ) -> tuple[asyncio.Future[pc.ProviderResult[Any] | _Refused], asyncio.CancelledError | None]:
        """Run one provider action on ``session`` and return its finished call and this task's cancellation.

        The session's element map is dropped and the session marked busy before
        the first await, so a second action meanwhile is a conflict and no
        element ID survives into the next page state. Cancellation is forwarded
        to the provider. A provider answering ``interrupted`` has lost the
        browser: the session is closed at once, which frees its slot. A provider
        that is not available, or a deadline already past, answers without the
        provider being called.
        """
        provider_id = session.provider_id
        session.elements = {}
        try:
            self._providers.provider(provider_id)
        except LookupError:
            issue = Issue(IssueCode.PROVIDER_UNAVAILABLE, "the browser provider is not available", provider=provider_id)
            return _refused("failed", issue), None
        seconds = self._providers.timeout_seconds(provider_id)
        if invocation.deadline is not None:
            seconds = min(seconds, invocation.deadline - time.monotonic())
        if seconds <= 0:
            status, stopped = cancellation_outcome(CancelReason.TIMEOUT)
            return _refused(_STOPPED_OUTCOMES[status], stopped), None
        cancellation = _Cancellation()
        context = self._context(invocation.request_id, provider_id, seconds, cancellation, resources)
        call = asyncio.ensure_future(start(context, cancellation, seconds))
        session.busy, session.busy_cancellation = call, cancellation
        try:
            outer_canceled = await self._settle(call, invocation.cancellation, cancellation)
        finally:
            session.busy, session.busy_cancellation = None, None
        if (
            not session.discarded
            and session.ending is None
            and not call.cancelled()
            and isinstance(call.result(), pc.ProviderResult)
            and call.result().outcome == "interrupted"
        ):
            session.interrupted = True
            await asyncio.shield(self._end(session, "closed"))
        return cast("asyncio.Future[pc.ProviderResult[Any] | _Refused]", call), outer_canceled

    def _stopped_answer(
        self, session: _Session, call: asyncio.Future[pc.ProviderResult[Any] | _Refused], reason: CancelReason | None
    ) -> tuple[PageOutcome, tuple[Issue, ...]] | None:
        """The outcome and issues of an action that reached no page, or None when its provider answered one."""
        provider_id = session.provider_id
        if session.discarded:
            return "failed", (_NOT_FOUND,)
        if session.ending is not None or call.cancelled():
            # Closed, expired, shut down or lost while the provider was acting.
            return "interrupted", (_INTERRUPTED,)
        result = call.result()
        if isinstance(result, _Refused):
            return result.outcome, (result.issue,)
        if result.outcome in ("completed", "partial") and result.value is not None:
            return None
        if reason is not None:
            status, issue = cancellation_outcome(reason)
            return _STOPPED_OUTCOMES[status], (issue,)
        issues = tuple(_public(issue, provider_id) for issue in result.issues)
        if not issues:
            issues = (Issue(IssueCode.INTERNAL_ERROR, "the provider failed", provider=provider_id),)
        outcome: PageOutcome = result.outcome if result.outcome != "partial" else "failed"
        return outcome, issues

    def _page_answer(
        self,
        session: _Session,
        call: asyncio.Future[pc.ProviderResult[Any] | _Refused],
        reason: CancelReason | None,
        requested_url: str,
        staging: DownloadStaging,
    ) -> NavigateAnswer:
        """Record the page a finished navigate reached and answer for it, with the files it downloaded.

        A download that was not kept makes the answer partial. A navigation that only downloaded, in a session
        without a page, answers with no page, or fails when it kept nothing.
        """
        stopped = self._stopped_answer(session, call, reason)
        if stopped is not None:
            staging.release_all()
            return NavigateAnswer(stopped[0], None, stopped[1] + _download_issues(session, staging))
        result = call.result()
        if isinstance(result, _Refused):  # _stopped_answer answers every refusal
            raise ValueError("a refused navigate has no page answer")
        provider_id = session.provider_id
        provider_issues = tuple(_public(issue, provider_id) for issue in result.issues)
        page = result.value
        if page is None:  # _stopped_answer answers every call without a page
            raise ValueError("a navigate that reached no page has no page answer")
        downloads, unkept = staging.reconcile(page.downloads, provider_id=provider_id)
        issues = provider_issues + unkept
        outcome: PageOutcome = result.outcome
        if not _web_url(page.url):
            # The page-less answer _call accepts only for a session without a page: the session still has none.
            if not downloads:
                not_kept = Issue(IssueCode.RETRIEVAL_FAILED, "the download was not kept", provider=provider_id)
                return NavigateAnswer("failed", None, issues or (not_kept,))
            return NavigateAnswer("partial" if unkept else outcome, None, issues, downloads)
        status = _status_issue(page, provider_id)
        if status is not None:
            issues = (*provider_issues, status, *unkept)
            if outcome == "completed":
                outcome = "partial"
        if outcome == "completed" and not page.complete:
            outcome = "partial"
            issues += (Issue(IssueCode.TIMEOUT, "the page was not completely rendered", provider=provider_id),)
        if outcome == "completed" and unkept:
            outcome = "partial"
        # The browser provider answers with the session's own page state only for a navigation whose target was a
        # download, kept or not; every navigation that loads a document gets a new one.
        downloaded_only = page.page_state == session.provider_page_state
        if not downloaded_only:
            # A navigation whose target was a download leaves the session's document, and its URL, as they were.
            session.navigated_url = requested_url
        session.typed_logins.clear()
        return NavigateAnswer(
            outcome,
            self._record_page(session, page),
            issues,
            downloads,
            status,
            page.http_status,
            page.retry_after_ms,
            page.signal_headers,
            page.no_store,
            page.private_response,
        )

    @staticmethod
    def _record_page(session: _Session, page: pc.BrowserPage) -> PageView:
        """Mint a new page state for ``page``, whose observation time was checked, and drop the element map."""
        observed_at = _observed_at(page.observed_at)
        if observed_at is None:  # refused by _call before an answer gets here
            raise ValueError("the page's observation time is not an aware ISO-8601 time")
        session.page_state_id = "ps_" + secrets.token_hex(16)
        session.provider_page_state = page.page_state
        session.page_url = page.url
        session.elements = {}
        session.element_facts = {}
        # The controller's form keys belong to one page state, so what was typed is forgotten with it.
        session.typed_logins.clear()
        return PageView(
            session_id=session.session_id,
            page_state_id=session.page_state_id,
            url=page.url,
            title=_page_title(page.title),
            observed_at=observed_at,
            complete=page.complete,
        )

    async def _call(
        self,
        action: Literal["navigate", "observe", "interact", "screenshot"],
        request: Any,
        context: pc.ProviderExecutionContext,
        cancellation: _Cancellation,
        seconds: float,
        valid: Callable[[object], bool],
        *,
        outputs: frozenset[str] = frozenset(),
    ) -> pc.ProviderResult[Any]:
        """The provider's ``action``, bounded and contained; its exceptions and invalid answers become failures.

        ``outputs`` are the names the result's issues may attribute (PC-058): the outputs an observe requested,
        none for any other action. An issue naming anything else makes the result invalid, whatever its outcome.
        """
        provider_id = context.provider_id
        try:
            provider = self._providers.provider(provider_id)
            async with asyncio.timeout(seconds):
                result = await getattr(provider, action)(request, context)
        except TimeoutError:
            cancellation.cancel()
            issue = pc.Issue("timeout", "the provider did not answer in time", retryable=True)
            return pc.ProviderResult("timed_out", None, (issue,))
        except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
            _LOGGER.warning("provider %s: browser %s failed (%s)", provider_id, action, type(error).__name__)
            return pc.ProviderResult("failed", None, (pc.Issue("internal_error", "the provider failed"),))
        if (
            not isinstance(result, pc.ProviderResult)
            or (result.outcome in ("completed", "partial") and not valid(result.value))
            or pc.names_outputs_outside(result.issues, outputs)
        ):
            _LOGGER.warning("provider %s: browser %s returned an invalid result", provider_id, action)
            issue = pc.Issue("internal_error", "the provider returned an invalid result")
            return pc.ProviderResult("failed", None, (issue,))
        return result

    # Observation

    async def observe(self, invocation: Invocation, session_id: str, request: ObserveRequest) -> ObserveAnswer:
        """Observe the caller's own open session's page, issuing element IDs for its current page state."""
        session = self._acting_session(invocation, session_id)
        if isinstance(session, Issue):
            return _no_observation(session)
        if session.page_state_id is None:
            return _no_observation(_NO_PAGE)
        include = tuple(dict.fromkeys(request.include))
        asked = request.max_chars if request.provider_max_chars is None else request.provider_max_chars
        observation = pc.ObservationRequest(session.handle or "", cast("Any", include), min(request.max_chars, asked))
        outputs = frozenset(output for output in OUTPUT_ORDER if output in include)
        staging: CaptureStaging | None = None
        if outputs:
            staging = CaptureStaging(
                self._artifacts,
                invocation,
                requested_url=session.navigated_url or session.page_url or "",
                final_url=session.page_url or "",
                browser_session_id=session.session_id,
                provider=session.provider_id,
                outputs=outputs,
                wall=self._wall,
            )
        kept = False
        try:
            call, outer_canceled = await self._run_action(
                invocation,
                session,
                lambda context, cancellation, seconds: self._call(
                    "observe",
                    observation,
                    context,
                    cancellation,
                    seconds,
                    _valid_observation,
                    outputs=frozenset(include),
                ),
                _NoResources() if staging is None else staging,
            )
            answer = self._observe_answer(
                session, call, invocation.cancellation.reason, include, request.max_chars, staging
            )
            kept = outer_canceled is None
        finally:
            # Whatever stops the observe before it answers, this task's own cancellation included, nothing it
            # published is left behind.
            if staging is not None and not kept:
                staging.release_all()
        if outer_canceled is not None:
            raise outer_canceled
        return answer

    def _observe_answer(
        self,
        session: _Session,
        call: asyncio.Future[pc.ProviderResult[Any] | _Refused],
        reason: CancelReason | None,
        include: tuple[str, ...],
        max_chars: int,
        staging: CaptureStaging | None,
    ) -> ObserveAnswer:
        """Check, record and answer for the observation a finished provider call returned.

        Artifacts are kept only for an observation the provider answered with a
        page at the address the capture was opened for; otherwise ``staging``
        releases everything it published.

        Each requested output that is not delivered is explained (PC-058), with at most one issue of the core's own:
        by the core's own refusal of it at staging, else by the provider issues
        that name it, else by the core's issue that it was not produced. A
        provider issue whose named outputs the core all refused is not reported.
        """
        stopped = self._stopped_answer(session, call, reason)
        if stopped is not None:
            if staging is not None:
                staging.release_all()
            return ObserveAnswer(stopped[0], None, None, (), stopped[1], omitted=False)
        result = call.result()
        if isinstance(result, _Refused):  # _stopped_answer answers every refusal
            raise ValueError("a refused observe has no observation answer")
        provider_id = session.provider_id
        observed = result.value
        if observed is None:  # _stopped_answer answers every call without an observation
            raise ValueError("an observe that reached no page has no observation answer")
        provider_issues = tuple(_public(issue, provider_id) for issue in result.issues)
        explained = frozenset(output for issue in result.issues for output in issue.outputs)
        # It names no output, so no refusal of an output supersedes it.
        undetermined = _undetermined(observed, provider_id)
        issues = undetermined + provider_issues
        cleaned: Cleaned = clean(observed, page_url=observed.page.url, include=frozenset(include), max_chars=max_chars)
        view = self._record_page(session, observed.page)
        elements: list[ElementView] | None = None
        if cleaned.elements is not None:
            elements = []
            facts = {element.handle: element.facts for element in observed.elements}
            for handle, element in cleaned.elements:
                element_id = "el_" + secrets.token_urlsafe(16)
                session.elements[element_id] = handle
                session.element_facts[element_id] = facts.get(handle)
                elements.append(replace(element, element_id=element_id))

        omitted = bool(cleaned.cut)
        if cleaned.cut:
            issues += (
                Issue(
                    IssueCode.RESOURCE_LIMIT,
                    "the observation was cut to stay within its limits: " + "; ".join(cleaned.cut),
                    retryable=False,
                ),
            )
        for part in cleaned.missing:
            if part in explained:
                continue
            issues += (
                Issue(
                    IssueCode.EXTRACTION_FAILED,
                    f"the {part} was requested but the browser did not return it",
                    provider=provider_id,
                ),
            )
        artifacts: tuple[dict[str, Any], ...] = ()
        capture: dict[str, Any] | None = None
        unkept = False
        kept_provider_issues = provider_issues
        if staging is not None:
            if observed.page.url != staging.final_url:
                unkept_issues = staging.moved(provider_id=provider_id, explained=explained)
            else:
                artifacts, unkept_issues = staging.reconcile(
                    observed.staged, provider_id=provider_id, explained=explained
                )
                capture = staging.capture_wire(
                    view.page_state_id,
                    background_condition(observed.page.background_writes_refused)
                    + frames_not_loaded_condition(observed.frames_not_loaded),
                )
            issues += unkept_issues
            unkept = bool(staging.unkept_outputs)
            refused = staging.refused_outputs
            if refused:
                superseded = {
                    index
                    for index, issue in enumerate(result.issues)
                    if issue.outputs and set(issue.outputs) <= refused
                }
                kept_provider_issues = tuple(
                    issue for index, issue in enumerate(provider_issues) if index not in superseded
                )
                issues = undetermined + kept_provider_issues + issues[len(undetermined) + len(provider_issues) :]
            # An output the core refused for a limit or a failed transfer was not reported, as when the provider
            # refuses it.
            omitted = omitted or any(issue.code in _OMITTING_CODES for issue in staging.refusals)
        # Only a provider issue still reported marks the answer omitted: one the core's own refusal replaced says
        # nothing about what the caller receives.
        omitted = omitted or any(issue.code in _OMITTING_CODES for issue in undetermined + kept_provider_issues)
        complete = observed.page.complete and not omitted and not cleaned.missing and not unkept
        if not complete and not issues:
            issues = (Issue(IssueCode.EXTRACTION_FAILED, "the page was not completely observed", provider=provider_id),)
        content = ObservedContent(
            cleaned.text, cleaned.headings, cleaned.links, None if elements is None else tuple(elements), cleaned.frames
        )
        return ObserveAnswer(
            "partial" if issues else "completed",
            replace(view, complete=complete, capture=capture),
            content,
            artifacts,
            issues,
            omitted=omitted,
        )

    # Interaction

    async def interact(self, invocation: Invocation, session_id: str, request: InteractRequest) -> InteractAnswer:
        """Perform one typed action on the caller's own open session's current page state (TC-021, TC-059).

        The action is classified from the element's observed facts before the provider is called, and a denied
        one never reaches it. ``fill_login`` takes the login from the session's own logins; the login form's
        submission is allowed only after ``fill_login`` typed into that form since the page last navigated. An
        action that keeps the provider's page state keeps the public page state and its element IDs; one that
        navigates gives a new page state, and the old element IDs become stale. A session whose provider instance
        does not declare ``browser.interact`` refuses every action as unsupported.
        """
        session = self._acting_session(invocation, session_id)
        if isinstance(session, Issue):
            return _no_interaction(session)
        if not self._declares_interaction(session.provider_id):
            return _no_interaction(
                Issue(
                    IssueCode.UNSUPPORTED_CAPABILITY,
                    NO_INTERACTION_MESSAGE,
                    retryable=False,
                    provider=session.provider_id,
                )
            )
        if session.page_state_id is None or session.provider_page_state is None:
            return _no_interaction(_NO_PAGE)
        if request.page_state_id != session.page_state_id:
            return _no_interaction(_STALE)
        parsed = _provider_action(session, request.action)
        if isinstance(parsed, Issue):
            return _no_interaction(parsed)
        action, facts = parsed
        may_authenticate = self._may_authenticate is not None and self._may_authenticate(invocation.context)
        # Typed logins are tracked by the controller's key for the form element; a form without one is never
        # submitted with a login.
        form_key = None if facts is None or facts.form is None or not facts.form.form_key else facts.form.form_key
        login: Login | None = None
        if may_authenticate:
            if isinstance(action, pc.FillLogin):
                login = session.logins.get(action.login)
            elif form_key is not None and form_key in session.typed_logins:
                login = session.logins.get(session.typed_logins[form_key])
        verdict = classify(
            action,
            facts,
            page_origin=https_origin(session.page_url or "") or "",
            login=login,
            may_authenticate=may_authenticate,
            filled_login_in_form=form_key is not None and form_key in session.typed_logins,
        )
        if isinstance(verdict, Denied):
            return _no_interaction(Issue(verdict.code, verdict.message, retryable=False))
        if (
            verdict.effect_class == "navigate"
            and verdict.action_url is not None
            and request.refused is not None
            and request.refused(verdict.action_url)
        ):
            return _no_interaction(_SCOPE_REFUSED)
        secret: str | None = None
        if isinstance(action, pc.FillLogin) and login is not None:
            secret = login.username if action.field == "username" else login.password
        provider_request = pc.InteractionRequest(
            session.handle or "", session.provider_page_state, action, encode_effect_handle(verdict), secret
        )
        kept = (dict(session.elements), dict(session.element_facts))
        staging = self._download_staging(
            invocation,
            session,
            f"a file downloaded in browser session {session_id} by an action on page state {request.page_state_id}",
        )
        listed: tuple[dict[str, Any], ...] = ()
        answered = False
        try:
            call, outer_canceled = await self._run_action(
                invocation,
                session,
                lambda context, cancellation, seconds: self._call(
                    "interact", provider_request, context, cancellation, seconds, _valid_interaction
                ),
                staging,
            )
            answer = self._interaction_answer(session, call, invocation.cancellation.reason, kept, staging)
            listed = answer.downloads
            answered = outer_canceled is None
        finally:
            # Whatever stops the action before it answers, this task's own cancellation included, nothing it
            # downloaded is left behind.
            if not answered:
                self._release_downloads(invocation, staging, listed)
        if verdict.effect_class == "authenticate" and not isinstance(action, pc.FillLogin) and form_key is not None:
            # A login form is submitted once per typing, whatever the submission's outcome.
            session.typed_logins.pop(form_key, None)
        if (
            answer.outcome in ("completed", "partial")
            and isinstance(action, pc.FillLogin)
            and login is not None
            and form_key is not None
            and answer.page is not None
            and answer.page.page_state_id == request.page_state_id
        ):
            session.typed_logins[form_key] = login.login_id
        if outer_canceled is not None:
            raise outer_canceled
        return answer

    def _interaction_answer(
        self,
        session: _Session,
        call: asyncio.Future[pc.ProviderResult[Any] | _Refused],
        reason: CancelReason | None,
        kept: tuple[dict[str, str], dict[str, pc.ElementFacts | None]],
        staging: DownloadStaging,
    ) -> InteractAnswer:
        """Record the page a finished action left and answer for it, with the files it downloaded.

        A provider that lost the browser answers ``interrupted`` with its own issues, which say the effect is
        uncertain. An action the provider refused, without a page, keeps the page state and its element IDs. An
        action that reached no page keeps nothing it downloaded; a download that was not kept makes the answer
        partial.
        """
        provider_id = session.provider_id
        if not call.cancelled():
            result = call.result()
            if isinstance(result, pc.ProviderResult) and result.outcome == "interrupted" and not session.discarded:
                staging.release_all()
                issues = tuple(_public(issue, provider_id) for issue in result.issues) or (_INTERRUPTED,)
                return InteractAnswer("interrupted", None, None, False, issues + staging.issues)
        stopped = self._stopped_answer(session, call, reason)
        if stopped is not None:
            staging.release_all()
            refused = None if call.cancelled() else call.result()
            if isinstance(refused, pc.ProviderResult) and refused.outcome == "failed" and session.ending is None:
                session.elements, session.element_facts = dict(kept[0]), dict(kept[1])
            return InteractAnswer(stopped[0], None, None, False, stopped[1] + _download_issues(session, staging))
        result = call.result()
        if isinstance(result, _Refused) or result.value is None:  # _stopped_answer answers these
            raise ValueError("an action that reached no page has no interaction answer")
        interaction: pc.InteractionResult = result.value
        issues = tuple(_public(issue, provider_id) for issue in result.issues)
        page = interaction.page
        downloads, unkept = staging.reconcile(
            page.downloads, provider_id=provider_id, conditions=background_condition(page.background_writes_refused)
        )
        issues += unkept
        if page.page_state == session.provider_page_state and session.page_state_id is not None:
            session.elements, session.element_facts = dict(kept[0]), dict(kept[1])
            session.page_url = page.url
            observed_at = _observed_at(page.observed_at)
            if observed_at is None:  # refused by _call before an answer gets here
                raise ValueError("the page's observation time is not an aware ISO-8601 time")
            view = PageView(
                session_id=session.session_id,
                page_state_id=session.page_state_id,
                url=page.url,
                title=_page_title(page.title),
                observed_at=observed_at,
                complete=page.complete,
            )
        else:
            session.typed_logins.clear()
            view = self._record_page(session, page)
        outcome: PageOutcome = "partial" if result.outcome == "completed" and unkept else result.outcome
        return InteractAnswer(outcome, view, interaction.effect, interaction.irreversible, issues, downloads)

    # Screenshots

    async def screenshot(self, invocation: Invocation, session_id: str, order: ScreenshotOrder) -> ScreenshotAnswer:
        """Capture the caller's own open session's current page state and publish it (TC-022).

        The screenshot is the original of a capture of its own, made from the page URL the core last recorded; the
        page state and its element IDs stay current. A page the provider reports in another page state changed while
        it was captured: the screenshot is kept, the session moves to a new page state and the answer is partial with
        a ``stale_handle`` issue. A page the provider reports at another address keeps nothing. A screenshot that
        does not complete, this task's cancellation included, releases what it published.
        """
        session = self._acting_session(invocation, session_id)
        if isinstance(session, Issue):
            return _no_screenshot(session)
        if session.page_state_id is None or session.provider_page_state is None:
            return _no_screenshot(_NO_PAGE)
        if order.page_state_id != session.page_state_id:
            return _no_screenshot(_STALE)
        element: str | None = None
        if order.element_id is not None:
            element = session.elements.get(order.element_id)
            if element is None:
                return _no_screenshot(_STALE)
        region: pc.Region | None = None
        if order.region is not None:
            area = order.region
            region = pc.Region(area["coordinate_space"], area["x"], area["y"], area["width"], area["height"])
        request = pc.ScreenshotRequest(session.handle or "", session.provider_page_state, order.target, region, element)
        description = (
            f"a {_SHOT_WORDS[order.target]} screenshot of the rendered page in browser session {session_id}, "
            f"requested for page state {order.page_state_id}"
        )
        staging = CaptureStaging(
            self._artifacts,
            invocation,
            requested_url=session.navigated_url or session.page_url or "",
            final_url=session.page_url or "",
            browser_session_id=session.session_id,
            provider=session.provider_id,
            outputs=frozenset({"screenshot"}),
            wall=self._wall,
            descriptions={"screenshot": description},
        )
        kept_elements = (dict(session.elements), dict(session.element_facts))
        kept = False
        try:
            call, outer_canceled = await self._run_action(
                invocation,
                session,
                lambda context, cancellation, seconds: self._call(
                    "screenshot", request, context, cancellation, seconds, _valid_screenshot
                ),
                staging,
            )
            if (
                session.ending is None
                and not session.discarded
                and session.page_state_id == order.page_state_id
                and not session.elements
            ):
                # A screenshot leaves the page state as it was, so its element IDs stay current.
                session.elements, session.element_facts = kept_elements
            answer = self._screenshot_answer(session, call, invocation.cancellation.reason, staging)
            kept = outer_canceled is None and answer.artifact is not None
        finally:
            if not kept:
                staging.release_all()
        if outer_canceled is not None:
            raise outer_canceled
        return answer

    def _screenshot_answer(
        self,
        session: _Session,
        call: asyncio.Future[pc.ProviderResult[Any] | _Refused],
        reason: CancelReason | None,
        staging: CaptureStaging,
    ) -> ScreenshotAnswer:
        """Check and answer for the screenshot a finished provider call returned, keeping its artifact."""
        provider_id = session.provider_id
        stopped = self._stopped_answer(session, call, reason)
        if stopped is not None:
            outcome, issues = stopped
            if outcome == "failed":
                # The core's own refusal of the image at staging explains the failure better than the provider's.
                _, unkept = staging.reconcile((), provider_id=provider_id)
                if "screenshot" in staging.refused_outputs:
                    issues = unkept
            return ScreenshotAnswer(outcome, None, None, issues)
        result = call.result()
        if isinstance(result, _Refused) or result.value is None:  # _stopped_answer answers these
            raise ValueError("a screenshot that reached no page has no screenshot answer")
        shot: pc.Screenshot = result.value
        issues = tuple(_public(issue, provider_id) for issue in result.issues)
        page = shot.page
        if page.url != staging.final_url:
            moved = staging.moved(provider_id=provider_id)
            return ScreenshotAnswer("failed", None, None, moved or issues)
        artifacts, unkept = staging.reconcile((pc.BrowserRepresentation("image", shot.image),), provider_id=provider_id)
        if not artifacts:
            return ScreenshotAnswer("failed", None, None, unkept or issues)
        observed_at = _observed_at(page.observed_at)
        if observed_at is None or session.page_state_id is None:  # refused by _call before an answer gets here
            raise ValueError("the page's observation time is not an aware ISO-8601 time")
        if page.page_state != session.provider_page_state:
            # The page changed while it was captured: it is a new page state, and the old one's element IDs are gone.
            changed = Issue(
                IssueCode.STALE_HANDLE, PAGE_CHANGED_MESSAGE.format(page_state=session.page_state_id), retryable=False
            )
            recorded = self._record_page(session, page)
            view = replace(
                recorded,
                capture=staging.capture_wire(
                    recorded.page_state_id, background_condition(page.background_writes_refused)
                ),
            )
            return ScreenshotAnswer("partial", view, artifacts[0], (changed, *issues))
        view = PageView(
            session_id=session.session_id,
            page_state_id=session.page_state_id,
            url=page.url,
            title=_page_title(page.title),
            observed_at=observed_at,
            complete=page.complete,
            capture=staging.capture_wire(session.page_state_id, background_condition(page.background_writes_refused)),
        )
        return ScreenshotAnswer("partial" if issues else "completed", view, artifacts[0], issues)

    # Renders

    async def render(
        self,
        invocation: Invocation,
        provider_id: str,
        url: str,
        *,
        wants: RenderWants,
        challenge_wait_ms: int | None,
        budget: InvocationBudget,
        conditions: tuple[str, ...] = (),
        challenge_seen: bool = False,
        origin_gate: pc.OriginGate | None = None,
    ) -> RenderAnswer:
        """Render ``url`` once in a transient session of ``provider_id`` and publish what ``wants`` asks for.

        ``challenge_wait_ms`` is how long a challenge may take to clear itself; None refuses one at once. ``budget``
        is the call's: its deadline bounds the render together with the invocation's, and both the bytes to be
        published and anything the navigation downloads are charged to its download allowance. ``conditions`` lead
        the capture's ``retrieval_conditions``, followed by ``retried:<n>`` when the page was reloaded, ``redirected``,
        ``shadow_roots_undetermined`` when the browser could not tell whether the page has closed shadow roots, and
        the challenge conditions.

        ``origin_gate`` is the service's origin holds (TC-062), which ``web_open`` gives and the browser session tools
        never do. With it, the origin of ``url`` is checked before the session starts and before each reload: a held
        origin is waited out, recording ``origin_hold_waited`` after ``retried:<n>``, or, when the hold outlasts the
        deadline less the reserve, the render answers ``rate_limited`` without navigating again or publishing
        anything; a render refused before its session starts starts none. A page whose own document response
        answered 429 or 503 with a Retry-After holds the origin of its URL once an observation shows it is not a
        challenge.

        The render records every challenge condition itself, so ``conditions`` may hold none. ``challenge_seen`` says
        a challenge was already detected before the render, in the response that led to it: the answer then records
        ``challenge_encountered`` even when the browser never shows a marker, with ``challenge_cleared`` when the
        page it captures has none. A challenge is recorded once, however often it is seen.

        The session is closed before this returns or raises. When this task is canceled while the session closes,
        the answer is never delivered, so what it published is released.
        """
        if any(condition.startswith("challenge_") for condition in conditions):
            raise ValueError("a render records the challenge conditions itself; pass challenge_seen instead")
        not_cleared = (CHALLENGE_ENCOUNTERED, CHALLENGE_NOT_CLEARED) if challenge_seen else ()
        if not _web_url(url):
            issue = Issue(IssueCode.INVALID_REQUEST, "only http and https pages can be rendered", retryable=False)
            return replace(_no_render(issue), conditions=conditions + not_cleared)
        if budget.remaining_download < 1:
            issue = Issue(IssueCode.RESOURCE_LIMIT, "the call's download allowance is exhausted", retryable=False)
            return replace(_no_render(issue), conditions=conditions + not_cleared)
        limits = self._limits.get(provider_id)
        if limits is None or limits.default_profile is None:
            message = "the browser provider is not available" if limits is None else _NO_DEFAULT_PROFILE
            issue = Issue(IssueCode.PROVIDER_UNAVAILABLE, message, provider=provider_id)
            return replace(_no_render(issue), conditions=conditions + not_cleared, unopened=limits is None)
        deadline = budget.deadline if invocation.deadline is None else min(invocation.deadline, budget.deadline)
        bounded = replace(invocation, deadline=deadline)
        hold_waited = False
        if origin_gate is not None:
            # Checked before a session starts, so that a render waiting out a hold or refused by one holds no browser
            # worker and no session slot.
            admission = await self._admit(bounded, origin_gate, url, MIN_RETRY_RESERVE_S)
            reason = bounded.cancellation.reason
            if admission is None and reason is not None:
                status, issue = cancellation_outcome(reason)
                return replace(_no_render(issue, _STOPPED_OUTCOMES[status]), conditions=conditions + not_cleared)
            if admission is None:
                raise ValueError("an origin hold check ended early without a cancellation")
            if not admission.admitted:
                return replace(_no_render(_held(admission)), conditions=conditions + not_cleared)
            hold_waited = admission.waited
        request = pc.BrowserSessionRequest(limits.default_profile, limits.session_lifetime_ms, transient=True)
        created, session = await self._create(bounded, provider_id, request)
        if session is None:
            outcome: PageOutcome = "failed" if created.outcome == "completed" else created.outcome
            return RenderAnswer(outcome, None, (), None, created.issues, conditions + not_cleared, unopened=True)
        answer: RenderAnswer | None = None
        try:
            answer = await self._render_in(
                bounded,
                session,
                url,
                wants,
                challenge_wait_ms,
                budget,
                conditions,
                challenge_seen,
                origin_gate,
                hold_waited,
            )
        finally:
            try:
                await self._wait_out(self._end(session, "closed", request_id=invocation.request_id))
            except BaseException:
                if answer is not None:
                    self.release_artifacts(invocation, answer.artifacts)
                raise
        return answer

    async def _render_in(
        self,
        invocation: Invocation,
        session: _Session,
        url: str,
        wants: RenderWants,
        challenge_wait_ms: int | None,
        budget: InvocationBudget,
        conditions: tuple[str, ...],
        challenge_seen: bool,
        origin_gate: pc.OriginGate | None,
        hold_waited: bool,
    ) -> RenderAnswer:
        """Navigate the open transient ``session`` to ``url``, wait out or refuse a challenge, and publish.

        The first observation takes everything ``wants`` asks for. While the page is a challenge, it is observed
        again for its DOM only; once a DOM shows no marker, the page is observed in full once more, and that
        observation is captured only when it shows none either.

        A page without a marker whose navigation answered a retried status (TC-062) is reloaded in the same session
        after a backoff, within the provider instance's ``max_retries`` and the deadline, and only when the time
        left after the pause is at least the last navigation's duration and ``MIN_RETRY_RESERVE_S``; the
        observation held from before the reload is discarded, neither published nor charged. A page with a marker
        is never reloaded. When no reload is left or fits, the last page is the answer.

        A marker in the challenge signal headers of the page's own document response makes the page a challenge
        from its first observation, so it is never reloaded either. While its DOM also shows a marker, the wait
        above runs and clearing is judged on the DOM. When its DOM shows none, the challenge cannot be seen to
        clear, since those headers change only when the page navigates: the render answers at once as a challenge
        that did not clear, refused when ``challenge_wait_ms`` is None, and publishes nothing (TC-063, PC-067).

        ``render`` checks the origin holds of TC-062 before the first navigation, before the session starts;
        ``hold_waited`` says that check waited. With ``origin_gate``, each reload first passes the same check, with
        the reserve a reload needs. After the page is observed and found free of
        any marker, a 429 or 503 with a Retry-After holds the origin of the page's URL after redirects; the pause
        before a reload already waits that long, so the hold does not delay the reload further. A challenge page,
        including one that clears, holds nothing.
        """
        provider_id = session.provider_id
        encountered = challenge_seen
        max_retries = int(self._providers.limits(provider_id)["max_retries"])
        retries = 0
        # The background writes (TC-059) the browser refused during the render, over every observation and reload.
        background_writes = 0
        # The content frames whose document did not load (TC-020), over every observation and reload.
        frames_not_loaded = 0
        # The time a reload must have left before the deadline once a hold is waited out.
        reserve = MIN_RETRY_RESERVE_S

        def leading() -> tuple[str, ...]:
            return (
                conditions
                + ((retried_condition(retries),) if retries else ())
                + ((ORIGIN_HOLD_WAITED,) if hold_waited else ())
                + background_condition(background_writes)
                + frames_not_loaded_condition(frames_not_loaded)
            )

        def unobserved(outcome: PageOutcome, issues: tuple[Issue, ...]) -> RenderAnswer:
            # No page was observed, so there is no capture; a challenge seen before the render is still recorded.
            found = leading() + ((CHALLENGE_ENCOUNTERED, CHALLENGE_NOT_CLEARED) if encountered else ())
            return RenderAnswer(outcome, None, (), None, issues, found)

        def stopped(reason: CancelReason | None) -> tuple[PageOutcome, Issue]:
            if reason is None:  # _pause answers True only for a stopped invocation
                raise ValueError("a pause ended early without a cancellation")
            status, issue = cancellation_outcome(reason)
            return _STOPPED_OUTCOMES[status], issue

        full: tuple[Literal["text", "headings", "links", "elements", "dom", "screenshot"], ...] = ("dom",)
        if wants.text_chars is not None:
            full += ("text",)
        if wants.screenshot:
            full += ("screenshot",)
        counted = frozenset(
            media_type for media_type, wanted in (("text/html", wants.dom), ("image/png", wants.screenshot)) if wanted
        )
        # One character more than the text wanted, so that a longer text is seen to be cut.
        max_chars = 1 if wants.text_chars is None else wants.text_chars + 1
        while True:
            if origin_gate is not None and retries:
                admission = await self._admit(invocation, origin_gate, url, reserve)
                if admission is None:
                    outcome, issue = stopped(invocation.cancellation.reason)
                    return unobserved(outcome, (issue,))
                if not admission.admitted:
                    # No reload is sent, and the page held from before it is not used.
                    return unobserved("failed", (_held(admission),))
                hold_waited = hold_waited or admission.waited
            navigation_started = time.monotonic()
            navigated = await self._navigate(invocation, session, NavigationRequest(url, "load", None), budget)
            navigation_took = time.monotonic() - navigation_started
            # A render keeps no download: what it delivers is the page it captures.
            self.release_artifacts(invocation, (item["artifact"] for item in navigated.downloads))
            if session.discarded:
                return unobserved("failed", (_RENDER_REVOKED,))
            if navigated.page is None:
                if navigated.outcome in ("completed", "partial"):
                    issue = Issue(
                        IssueCode.RETRIEVAL_FAILED,
                        "the address served a download, not a page to render",
                        provider=provider_id,
                    )
                    return unobserved("failed", (issue,))
                return unobserved(navigated.outcome, navigated.issues)

            # The document response's headers are those of this navigation; they cannot change while it is observed.
            header_markers = detect_challenge(dict(navigated.signal_headers), None, limit=0)
            include = full
            wait_ends: float | None = None
            # Whether the call's deadline, not ``challenge_wait_ms``, bounds the wait for a challenge to clear.
            wait_cut = False
            last: _Seen | None = None
            # Whether the browser itself saw a marker on the page or its document response, so that the navigated
            # document served a challenge.
            challenged_here = bool(header_markers)
            encountered = encountered or challenged_here
            # Whether a DOM of this navigation showed a marker; without one, a header marker cannot be seen to clear.
            dom_marked = False
            while True:
                if (
                    encountered
                    and last is not None
                    and invocation.deadline is not None
                    and time.monotonic() >= invocation.deadline
                ):
                    # Only a page found to be a challenge is observed again; the deadline ends its wait.
                    issue = _CHALLENGE_WAIT_CUT if wait_cut else _CHALLENGE_NOT_CLEARED
                    return self._challenged(invocation, session, url, last, leading(), "failed", (issue,))
                request = pc.ObservationRequest(session.handle or "", include, max_chars)
                # Whether the call's deadline, rather than the provider's own timeout, bounds this observation.
                deadline_bounds = (
                    invocation.deadline is not None
                    and invocation.deadline - time.monotonic() <= self._timeout(provider_id)
                )
                seen = await self._observe_held(invocation, session, request, budget, counted)
                if not isinstance(seen, _Seen):
                    if wait_cut and last is not None and seen[0] == "timed_out" and deadline_bounds:
                        # The deadline ended a re-observation during a wait it cut short: that is the deadline
                        # ending the wait (TC-063), not the provider failing to answer.
                        return self._challenged(
                            invocation, session, url, last, leading(), "failed", (_CHALLENGE_WAIT_CUT,)
                        )
                    if encountered and last is not None:
                        return self._challenged(invocation, session, url, last, leading(), seen[0], seen[1])
                    return unobserved(seen[0], seen[1])
                last = seen
                background_writes += seen.observed.page.background_writes_refused
                frames_not_loaded += seen.observed.frames_not_loaded
                if seen.held.over:
                    if encountered:
                        return self._challenged(invocation, session, url, seen, leading(), "failed", (_OVER_ALLOWANCE,))
                    return unobserved("failed", (_OVER_ALLOWANCE,))
                dom = seen.held.output(seen.observed.staged, "text/html")
                if dom is None:
                    # A page whose DOM could not be checked is never delivered: it might be a challenge.
                    issues = seen.dom_issues
                    if not issues:
                        issues = (
                            Issue(
                                IssueCode.EXTRACTION_FAILED,
                                "the rendered DOM was not captured, so the page could not be checked",
                                provider=provider_id,
                            ),
                        )
                    if encountered:
                        return self._challenged(invocation, session, url, seen, leading(), "failed", issues)
                    return unobserved("failed", issues)
                # Parsing a large DOM takes long enough to stall every other request, so it runs in a worker thread.
                markers = await anyio.to_thread.run_sync(functools.partial(detect_challenge, {}, dom, limit=len(dom)))
                if not markers:
                    if header_markers and not dom_marked:
                        issue = _CHALLENGE_REFUSED if challenge_wait_ms is None else _CHALLENGE_NOT_CLEARED
                        return self._challenged(invocation, session, url, seen, leading(), "failed", (issue,))
                    if include == full:
                        break
                    # The challenge cleared in a DOM-only observation: the page is observed in full and checked again.
                    include = full
                    continue
                encountered = True
                challenged_here = True
                dom_marked = True
                include = ("dom",)
                if challenge_wait_ms is None:
                    return self._challenged(invocation, session, url, seen, leading(), "failed", (_CHALLENGE_REFUSED,))
                now = time.monotonic()
                if wait_ends is None:
                    wait_ends = now + challenge_wait_ms / 1000
                    if invocation.deadline is not None and invocation.deadline < wait_ends:
                        wait_ends = invocation.deadline
                        wait_cut = True
                if now >= wait_ends:
                    issue = _CHALLENGE_WAIT_CUT if wait_cut else _CHALLENGE_NOT_CLEARED
                    return self._challenged(invocation, session, url, seen, leading(), "failed", (issue,))
                if await self._pause(invocation, min(CHALLENGE_POLL_SECONDS, wait_ends - now)):
                    outcome, issue = stopped(invocation.cancellation.reason)
                    return self._challenged(invocation, session, url, seen, leading(), outcome, (issue,))

            if (
                origin_gate is not None
                and not challenged_here
                and navigated.http_status in HOLD_STATUSES
                and navigated.retry_after_ms is not None
            ):
                origin_gate.hold(navigated.page.url, navigated.retry_after_ms)
            if challenged_here or navigated.http_status not in RETRYABLE_STATUSES or retries >= max_retries:
                break
            deadline = invocation.deadline
            remaining = float("inf") if deadline is None else deadline - time.monotonic()
            # A reload needs room after its pause for a navigation as long as the last one, and never under the minimum.
            reserve = max(MIN_RETRY_RESERVE_S, navigation_took)
            pause = retry_delay_s(
                retries, retry_after_ms=navigated.retry_after_ms, remaining_s=remaining, reserve_s=reserve
            )
            if pause is None or remaining - pause < reserve:
                # No room to reload before the deadline: the page observed is the answer.
                break
            # A reload is a retry of the call's, from the retries its requests share (AD-412).
            if not budget.take_retry():
                break
            if await self._pause(invocation, pause):
                outcome, issue = stopped(invocation.cancellation.reason)
                return unobserved(outcome, (issue,))
            if deadline is not None and time.monotonic() >= deadline:
                # No reload starts at or after the deadline: the page already observed is the answer.
                break
            retries += 1

        found = (
            leading()
            + _redirected(url, last.view.url)
            + ((SHADOW_ROOTS_UNDETERMINED,) if last.observed.shadow_roots_undetermined else ())
            + ((CHALLENGE_ENCOUNTERED, CHALLENGE_CLEARED) if encountered else ())
        )
        navigation_issues = navigated.issues
        if challenged_here and navigated.status_issue is not None:
            # The navigation's final status was the challenge page's (TC-063: a challenge page is never the
            # item's content), so its issue does not describe the page captured once the challenge cleared. The
            # status of a page the challenge's script loaded afterwards is not known and is not reported. Only the
            # issue the core built from that status is dropped, by identity (PC-067): a provider issue with the
            # same words is not the status's.
            dropped = navigated.status_issue
            navigation_issues = tuple(issue for issue in navigation_issues if issue is not dropped)
        answer = await self._publish_render(invocation, session, url, wants, budget, last, found, navigation_issues)
        return replace(answer, no_store=navigated.no_store, private_response=navigated.private_response)

    async def _observe_held(
        self,
        invocation: Invocation,
        session: _Session,
        request: pc.ObservationRequest,
        budget: InvocationBudget,
        counted: frozenset[str],
    ) -> _Seen | tuple[PageOutcome, tuple[Issue, ...]]:
        """Observe the render's page with its outputs held, not published; or the outcome and issues of a failure."""
        if session.discarded:
            return "failed", (_RENDER_REVOKED,)
        if session.ending is not None:
            return "interrupted", (_INTERRUPTED,)
        held = _Held(budget.remaining_download, counted)
        captured_at = self._wall()
        call, outer_canceled = await self._run_action(
            invocation,
            session,
            lambda context, cancellation, seconds: self._call(
                "observe",
                request,
                context,
                cancellation,
                seconds,
                _valid_observation,
                outputs=frozenset(request.include),
            ),
            held,
        )
        if outer_canceled is not None:
            raise outer_canceled
        if session.discarded:
            return "failed", (_RENDER_REVOKED,)
        stopped = self._stopped_answer(session, call, invocation.cancellation.reason)
        if stopped is not None:
            return stopped
        result = call.result()
        if isinstance(result, _Refused) or result.value is None:  # _stopped_answer answers these
            raise ValueError("an observe that reached no page has no observation")
        observed: pc.Observation = result.value
        view = self._record_page(session, observed.page)
        # Undetermined shadow roots are a capture condition of a render, not an issue (TC-062, PC-067).
        return _Seen(
            view,
            observed,
            tuple(_public(issue, session.provider_id) for issue in result.issues),
            frozenset(output for issue in result.issues for output in issue.outputs),
            tuple(_public(issue, session.provider_id) for issue in result.issues if "dom" in issue.outputs),
            held,
            captured_at,
        )

    async def _publish_render(
        self,
        invocation: Invocation,
        session: _Session,
        url: str,
        wants: RenderWants,
        budget: InvocationBudget,
        seen: _Seen,
        conditions: tuple[str, ...],
        navigation_issues: tuple[Issue, ...],
    ) -> RenderAnswer:
        """Charge and publish the held outputs ``wants`` asks for as one capture, and answer with the page's text."""
        provider_id = session.provider_id
        outputs = frozenset(
            output for output, wanted in (("dom", wants.dom), ("screenshot", wants.screenshot)) if wanted
        )
        held = [
            (output, media_type, data)
            for media_type, output in OUTPUT_MEDIA_TYPES.items()
            if output in outputs and (data := seen.held.output(seen.observed.staged, media_type)) is not None
        ]
        # The frames' DOMs are published with the page's, after it, and only with it.
        page_dom = any(item[0] == "dom" for item in held)
        frame_doms = seen.held.frame_outputs(seen.observed.staged) if page_dom else ()
        try:
            budget.charge_download(sum(len(data) for _, _, data in held) + sum(len(data) for _, data in frame_doms))
        except BudgetExhausted:
            if CHALLENGE_ENCOUNTERED in conditions:
                capture = self._bare_capture(invocation, session, url, seen, conditions)
                return RenderAnswer("failed", capture, (), None, (_OVER_ALLOWANCE,), conditions)
            return _no_render(_OVER_ALLOWANCE)
        staging = CaptureStaging(
            self._artifacts,
            invocation,
            requested_url=url,
            final_url=seen.view.url,
            browser_session_id=session.session_id,
            provider=session.provider_id,
            outputs=outputs,
            wall=self._wall,
            conditions=conditions,
            captured_at=seen.captured_at,
        )
        settled = False
        try:
            staged: list[pc.BrowserRepresentation] = []
            for output, media_type, data in held:
                try:
                    resource = await staging.stage(_replayed(data), media_type)
                except Exception:  # noqa: BLE001, S112 - the staging records why the output was not kept
                    continue
                staged.append(pc.BrowserRepresentation("html" if output == "dom" else "image", resource))
                if output != "dom":
                    continue
                for item, frame_data in frame_doms:
                    try:
                        resource = await staging.stage(_replayed(frame_data), "text/html")
                    except Exception:  # noqa: BLE001, S112 - the staging records why the frame's DOM was not kept
                        continue
                    staged.append(pc.BrowserRepresentation("frame_html", resource, item.frame_url, item.frame_inline))
            artifacts, unkept = staging.reconcile(tuple(staged), provider_id=provider_id, explained=seen.explained)
            capture = staging.capture_wire(seen.view.page_state_id)
            settled = True
        finally:
            # Whatever stops the publication, this task's own cancellation included, nothing it published is kept.
            if not settled:
                staging.release_all()
        if capture is None:
            # Nothing was published; the capture still records the observation any text comes from.
            capture = self._bare_capture(invocation, session, url, seen, conditions)
        issues = navigation_issues + seen.issues + unkept
        if page_dom and seen.held.frames_over:
            over = seen.held.frames_over
            words = "the DOM of 1 frame was" if over == 1 else f"the DOMs of {over} frames were"
            issues += (
                Issue(
                    IssueCode.RESOURCE_LIMIT,
                    f"{words} larger than the call's remaining download allowance",
                    retryable=False,
                ),
            )
        text: str | None = None
        text_cut = False
        length_cut = False
        frames: tuple[FrameView, ...] = ()
        if wants.text_chars is not None:
            cleaned = clean(
                seen.observed, page_url=seen.view.url, include=frozenset({"text"}), max_chars=wants.text_chars
            )
            text = cleaned.text
            frames = cleaned.frames or ()
            if cleaned.missing:
                text = None
                if "text" not in seen.explained:
                    issues += (
                        Issue(
                            IssueCode.EXTRACTION_FAILED,
                            "the text was requested but the browser did not return it",
                            provider=provider_id,
                        ),
                    )
            else:
                text_cut = f"text beyond {wants.text_chars} characters" in cleaned.cut
                length_cut = text_cut or f"frame text beyond {wants.text_chars} characters" in cleaned.cut
                if length_cut:
                    issues += (
                        Issue(
                            IssueCode.RESOURCE_LIMIT,
                            f"{RENDERED_TEXT_CUT} {wants.text_chars} characters",
                            retryable=False,
                        ),
                    )
                others = [cut for cut in cleaned.cut if "text beyond" not in cut]
                if others:
                    issues += (
                        Issue(
                            IssueCode.RESOURCE_LIMIT,
                            "the rendered frames were cut to stay within their limits: " + "; ".join(others),
                            retryable=False,
                        ),
                    )
        wanted = bool(outputs) or wants.text_chars is not None
        outcome: PageOutcome = "partial" if issues else "completed"
        if wanted and not artifacts and text is None:
            outcome = "failed"
        return RenderAnswer(
            outcome,
            capture,
            artifacts,
            text,
            issues,
            conditions,
            text_cut=text_cut,
            length_cut=length_cut,
            frames=frames,
        )

    def _challenged(
        self,
        invocation: Invocation,
        session: _Session,
        url: str,
        seen: _Seen,
        conditions: tuple[str, ...],
        outcome: PageOutcome,
        issues: tuple[Issue, ...],
    ) -> RenderAnswer:
        """The answer for a challenge page that is not delivered: a capture record of it, with nothing published."""
        found = conditions + _redirected(url, seen.view.url) + (CHALLENGE_ENCOUNTERED, CHALLENGE_NOT_CLEARED)
        return RenderAnswer(outcome, self._bare_capture(invocation, session, url, seen, found), (), None, issues, found)

    def _bare_capture(
        self, invocation: Invocation, session: _Session, url: str, seen: _Seen, conditions: tuple[str, ...]
    ) -> dict[str, Any] | None:
        """The public ``Capture`` of an observation that published nothing; None without an artifact store.

        Opening it records no artifact, so nothing becomes resolvable through it.
        """
        if self._artifacts is None:
            return None
        facts = CaptureFacts(
            "browser",
            url,
            seen.view.url,
            seen.captured_at,
            retrieval_conditions=conditions,
            browser_session_id=session.session_id,
            provider=session.provider_id,
            page_state_id=seen.view.page_state_id,
        )
        return self._artifacts.open_capture(invocation.context, facts).to_wire()

    @staticmethod
    async def _admit(
        invocation: Invocation, gate: pc.OriginGate, url: str, reserve_s: float
    ) -> pc.HoldAdmission | None:
        """``gate``'s admission of a navigation to ``url``, or None when ``invocation`` is stopped first."""
        if invocation.cancellation.requested():
            return None
        deadline = float("inf") if invocation.deadline is None else invocation.deadline
        admission: pc.HoldAdmission | None = None
        async with anyio.create_task_group() as group:

            async def stop() -> None:
                await invocation.cancellation.wait()
                group.cancel_scope.cancel()

            group.start_soon(stop)
            admission = await gate.admit(url, deadline_monotonic=deadline, reserve_s=reserve_s)
            group.cancel_scope.cancel()
        return admission

    @staticmethod
    async def _pause(invocation: Invocation, seconds: float) -> bool:
        """Wait ``seconds`` unless ``invocation`` is stopped first; True when it was stopped."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(max(0.0, seconds)):
                await invocation.cancellation.wait()
        return invocation.cancellation.reason is not None

    def release_artifacts(self, invocation: Invocation, artifacts: Iterable[Mapping[str, Any]]) -> None:
        """Release the artifacts a call answered with that cannot be delivered to ``invocation``'s caller.

        They are an observation's or a screenshot's outputs, or the files a navigate or action downloaded. Each is
        released as its owner, the caller's context; one not found is already gone.
        """
        if self._artifacts is None:
            return
        for artifact in artifacts:
            self._artifacts.release(invocation.context, str(artifact["artifact_id"]))

    def element_handle(
        self, invocation: Invocation, session_id: str, page_state_id: str, element_id: str
    ) -> str | Issue:
        """The provider handle of ``element_id`` in the caller's own open session's current page state.

        Another context's or an unknown session is ``not_found``, identical to
        an unknown ID; an element ID or page state that is not the session's
        current one is ``stale_handle``, the same for every such case.
        """
        self.expire()
        session = self._find(session_id, owner_of(invocation.context))
        if session is None or session.state != _OPEN or session.ending is not None:
            return _NOT_FOUND
        handle = session.elements.get(element_id)
        if handle is None or page_state_id != session.page_state_id:
            return _STALE
        return handle

    # User logins

    def add_login(
        self, invocation: Invocation, session_id: str, origin: str, username: str, password: str
    ) -> LoginAnswer:
        """Hold a user's login for the caller's own open session (TC-059).

        Every caller that may not supply one gets the same answer as for an unknown session.
        """
        self.expire()
        session = self._login_session(invocation, session_id)
        if session is None:
            return LoginAnswer(issue=_NOT_FOUND)
        try:
            login = session.logins.add(origin, username, password)
        except LoginRefused as refused:
            code = IssueCode.RESOURCE_LIMIT if refused.field is None else IssueCode.INVALID_REQUEST
            return LoginAnswer(issue=Issue(code, str(refused), retryable=False), field=refused.field)
        return LoginAnswer(login=login)

    def login(self, invocation: Invocation, session_id: str, login_id: str) -> Login | None:
        """The login ``login_id`` of the caller's own open session, if the caller may still use logins."""
        self.expire()
        session = self._login_session(invocation, session_id)
        return None if session is None else session.logins.get(login_id)

    def _login_session(self, invocation: Invocation, session_id: str) -> _Session | None:
        context = invocation.context
        if self._may_authenticate is None or not self._may_authenticate(context):
            return None
        session = self._find(session_id, owner_of(context))
        if session is None or session.state != _OPEN or session.ending is not None:
            return None
        return session

    # Close and expiry

    async def close(self, invocation: Invocation, session_id: str) -> SessionAnswer:
        """Close the caller's own session; repeated closes return its final state."""
        self.expire()
        session = self._find(session_id, owner_of(invocation.context))
        if session is None:
            return _failed(_NOT_FOUND)
        ending = self._end(session, "closed", request_id=invocation.request_id)
        await asyncio.shield(ending)
        if session.discarded:
            return _failed(_NOT_FOUND)
        return SessionAnswer("completed", self._view(session), (_INTERRUPTED,) if session.interrupted else ())

    def _find(self, session_id: str, owner: Owner) -> _Session | None:
        """The caller's own session, or None for every case that must look the same as an unknown ID."""
        session = self._live.get(session_id) or self._ended.get(session_id)
        if (
            session is None
            or session.owner != owner
            or session.discarded
            or session.transient
            or session.state == _CREATING
        ):
            return None
        return session

    def expire(self) -> None:
        """End open sessions past their lifetime and forget ended records past their keeping time."""
        now = self._clock()
        for session in list(self._live.values()):
            if session.state == _OPEN and session.ending is None and now >= session.expires_at:
                self._end(session, "expired")
        for session_id, session in list(self._ended.items()):
            if session.forget_at is not None and now >= session.forget_at:
                del self._ended[session_id]

    def _schedule(self, session: _Session) -> None:
        delay = max(0.0, session.expires_at - self._clock())
        session.timer = asyncio.get_running_loop().call_later(delay, self._on_timer, session)

    def _on_timer(self, session: _Session) -> None:
        session.timer = None
        if session.ending is not None or session.state != _OPEN:
            return
        if self._clock() >= session.expires_at:
            self._end(session, "expired")
        else:
            self._schedule(session)

    def _end(
        self, session: _Session, state: Literal["closed", "expired"], *, request_id: str | None = None
    ) -> asyncio.Task[None]:
        """Start ending ``session`` once; later calls return the same ending."""
        session.logins.clear()
        session.typed_logins.clear()
        if session.ending is None:
            if session.timer is not None:
                session.timer.cancel()
                session.timer = None
            if session.busy is not None:
                # The action in progress answers interrupted; the provider is told to stop it.
                if session.busy_cancellation is not None:
                    session.busy_cancellation.cancel()
                session.busy.cancel()
            session.ending = self._track(self._finish(session, state, request_id or "req_" + secrets.token_hex(16)))
            session.ending.add_done_callback(lambda task: _report_ending(task, session.provider_id))
        return session.ending

    async def _finish(self, session: _Session, state: Literal["closed", "expired"], request_id: str) -> None:
        final: str = state
        try:
            final = await self._close_at_provider(session, state, request_id)
        finally:
            session.state = final
            self._live.pop(session.session_id, None)
            if not session.discarded and not session.transient:
                session.forget_at = self._clock() + session.keep_seconds
                self._ended[session.session_id] = session
                while len(self._ended) > ENDED_KEPT:
                    self._forget_one_ended()

    def _forget_one_ended(self) -> None:
        """Forget the oldest ended record of the application holding the most, so no application evicts another's.

        Between applications holding equally many, the one with the oldest record loses it.
        """
        held = Counter(session.owner[0] for session in self._ended.values())
        application = max(held, key=held.__getitem__)
        for session_id, session in self._ended.items():
            if session.owner[0] == application:
                del self._ended[session_id]
                return

    async def _close_at_provider(self, session: _Session, state: str, request_id: str) -> str:
        """Close the provider session; returns the final public state and records a lost browser."""
        provider_id = session.provider_id
        if session.handle is None:
            return state
        try:
            provider = self._providers.provider(provider_id)
        except LookupError:
            _LOGGER.warning("provider %s: unavailable while ending a browser session", provider_id)
            return state
        seconds = self._providers.timeout_seconds(provider_id)
        cancellation = _Cancellation()
        context = self._context(request_id, provider_id, seconds, cancellation, _NoResources())
        try:
            async with asyncio.timeout(seconds):
                result = await provider.close_session(session.handle, context)
        except TimeoutError:
            cancellation.cancel()
            _LOGGER.warning("provider %s: closing a browser session timed out", provider_id)
            return state
        except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
            _LOGGER.warning("provider %s: closing a browser session failed (%s)", provider_id, type(error).__name__)
            return state
        if (
            not isinstance(result, pc.ProviderResult)
            or result.outcome != "completed"
            or not isinstance(result.value, pc.BrowserSession)
        ):
            _LOGGER.warning("provider %s: closing a browser session did not complete", provider_id)
            return state
        if result.value.state == "interrupted":
            session.interrupted = True
        elif result.value.state == "expired":
            return "expired"
        return state

    # Revocation and shutdown

    def recheck(self) -> None:
        """Close and forget every session that no current authority can reach any more."""
        if self._reach is None:
            return
        for session in [*self._live.values(), *self._ended.values()]:
            if not self._reach.still_reaches(session.principal, session.owner, AUTHENTICATE_PERMISSION):
                session.logins.clear()
            if session.discarded or all(
                self._reach.still_reaches(session.principal, session.owner, tool) for tool in session.reach_tools
            ):
                continue
            session.discarded = True
            if session.state == _CREATING:
                session.cancellation.cancel()
            elif session.session_id in self._ended:
                del self._ended[session.session_id]
            else:
                self._end(session, "closed")

    async def shutdown(self) -> None:
        """Refuse new sessions, then close every open one, within the providers' timeouts."""
        self._closed = True
        for session in list(self._live.values()):
            if session.state == _CREATING:
                session.cancellation.cancel()
            else:
                self._end(session, "closed")
        # A create still running needs up to one provider timeout to answer and another to close.
        bound = 2 * max((self._timeout(session.provider_id) for session in self._live.values()), default=0.0)
        try:
            async with asyncio.timeout(bound):
                while self._live:
                    await asyncio.sleep(_SHUTDOWN_POLL_SECONDS)
        except TimeoutError:
            _LOGGER.warning("%d browser sessions did not end before the shutdown bound", len(self._live))

    def _timeout(self, provider_id: str) -> float:
        try:
            return self._providers.timeout_seconds(provider_id)
        except KeyError:
            return 0.0

    # Helpers

    def _context(
        self,
        request_id: str,
        provider_id: str,
        seconds: float,
        cancellation: _Cancellation,
        resources: pc.ResourceAccess,
    ) -> pc.ProviderExecutionContext:
        effective = self._providers.limits(provider_id)
        if isinstance(resources, DownloadStaging):
            # The provider bounds the call's downloads by the call's own allowance, which a request may lower.
            effective["max_download_bytes"] = min(int(effective["max_download_bytes"]), resources.download_bytes)
        return pc.ProviderExecutionContext(
            request_id=request_id,
            operation_id=None,
            provider_id=provider_id,
            deadline_monotonic=time.monotonic() + seconds,
            limits=pc.Limits(**{item.name: int(effective[item.name]) for item in fields(pc.Limits)}),
            budget_handle=request_id,
            resource_scope=(),
            resources=resources,
            cancellation=cancellation,
            network_scope_id=provider_id,
            disclosure_scope_id=provider_id,
        )

    def _view(self, session: _Session) -> SessionView:
        state: Literal["open", "closed", "expired"]
        if session.state == "expired":
            state = "expired"
        elif session.state == _OPEN:
            state = "open"
        else:
            state = "closed"
        return SessionView(
            session_id=session.session_id,
            state=state,
            expires_at=datetime.fromtimestamp(session.expires_wall, UTC),
            profile_id=session.profile_id,
            interrupted=session.interrupted,
        )

    def _track(self, coroutine: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task
