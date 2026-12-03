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
timeout only for a provider that honours cancellation; a provider that finishes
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

Pages. A navigate mints a new opaque ``page_state_id`` on every answer that
carries a page; the provider's own page state is never exposed. A page title
longer than 1024 characters or containing a control character is omitted, as
is an empty one, so the page state then has no title. Only one
navigate runs on a session at a time: another arriving meanwhile is refused
with a retryable ``conflict`` issue, never queued. A close is never refused:
it ends the session and the navigate in flight answers ``interrupted``.
A caller that disconnects or cancels has that cancellation forwarded to the
provider; a provider that honours it answers at once, the navigate answers as
any cancelled invocation does (``cancellation_outcome``) and the session is
free for the next action. A provider that ignores it is bounded by its
timeout.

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
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
import urllib.parse
from collections import Counter, OrderedDict
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from typing import Any, Literal

import anyio

from grenslan.config.provider_config import ProviderConfig
from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.search.cursors import Owner, owner_of
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import CancelReason, InvocationCancellation, cancellation_outcome
from grenslan.service.operations import Reach

__all__ = [
    "ENDED_KEPT",
    "BrowserLimits",
    "BrowserSessionStore",
    "NavigateAnswer",
    "NavigationRequest",
    "PageView",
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
    Status.CANCELLED: "cancelled",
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
_REVOKED = Issue(
    IssueCode.UNAUTHORIZED, "the authenticated context may no longer create browser sessions", retryable=False
)


@dataclass(frozen=True, slots=True)
class BrowserLimits:
    max_sessions: int
    max_sessions_per_application: int | None
    max_sessions_per_context: int | None
    session_lifetime_ms: int


def browser_limits(config: ProviderConfig) -> dict[str, BrowserLimits]:
    """The session limits of every enabled provider whose settings carry a ``browser`` section."""
    found: dict[str, BrowserLimits] = {}
    for provider_id, settings in config.providers.items():
        browser = settings.get("browser")
        if not settings["enabled"] or browser is None:
            continue
        per_application = browser.get("max_sessions_per_application")
        per_context = browser.get("max_sessions_per_context")
        found[provider_id] = BrowserLimits(
            max_sessions=int(browser["max_sessions"]),
            max_sessions_per_application=None if per_application is None else int(per_application),
            max_sessions_per_context=None if per_context is None else int(per_context),
            session_lifetime_ms=int(browser["session_lifetime_ms"]),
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


@dataclass(frozen=True, slots=True)
class NavigateAnswer:
    outcome: PageOutcome
    page: PageView | None
    issues: tuple[Issue, ...]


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
    busy: asyncio.Task[Any] | None = None
    """The provider call of the action in progress on this session; a second action meanwhile is a conflict."""
    busy_cancellation: _Cancellation | None = None


def _failed(issue: Issue, outcome: AnswerOutcome = "failed") -> SessionAnswer:
    return SessionAnswer(outcome, None, (issue,))


def _stopped(reason: CancelReason) -> SessionAnswer:
    """The answer for a create stopped for ``reason`` before it could be handed to the caller."""
    status, issue = cancellation_outcome(reason)
    return _failed(issue, _STOPPED_OUTCOMES[status])


async def _outlast(
    future: asyncio.Future[Any], on_cancel: Callable[[], None] | None = None
) -> asyncio.CancelledError | None:
    """Wait for ``future`` to finish even if this task is cancelled meanwhile; returns that cancellation, if any.

    Once cancelled, the wait goes on in a shielded cancel scope: an anyio cancel
    scope re-delivers its cancellation on every event loop cycle, so catching it
    and waiting again would spin. The caller re-raises the returned cancellation
    itself, so the scope that sent it recognises it. ``future`` being cancelled
    itself only ends the wait: ``asyncio.wait`` does not re-raise it.
    """
    cancelled: asyncio.CancelledError | None = None
    while not future.done():
        try:
            if cancelled is None:
                await asyncio.wait((future,))
            else:
                with anyio.CancelScope(shield=True):
                    await asyncio.wait((future,))
        except asyncio.CancelledError as error:
            cancelled = cancelled or error
            if on_cancel is not None:
                on_cancel()
    return cancelled


def _no_page(issue: Issue, outcome: PageOutcome = "failed") -> NavigateAnswer:
    return NavigateAnswer(outcome, None, (issue,))


def _observed_at(text: str) -> datetime | None:
    """A provider's ISO-8601 observation time as an aware UTC datetime, or None when it is not one."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(UTC)


def _valid_page(page: object) -> bool:
    return (
        isinstance(page, pc.BrowserPage)
        and urllib.parse.urlsplit(page.url).scheme in ("http", "https")
        and _observed_at(page.observed_at) is not None
    )


def _page_title(title: str | None) -> str | None:
    """The provider's page title if it is fit to pass on: not empty, at most ``_TITLE_LIMIT`` long, no controls."""
    if not title or len(title) > _TITLE_LIMIT or _CONTROL.search(title):
        return None
    return title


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


class BrowserSessionStore:
    """The owner-scoped, in-memory registry of public browser sessions."""

    def __init__(
        self,
        providers: ProviderSet,
        limits: Mapping[str, BrowserLimits],
        *,
        reach: Reach | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        """``clock`` measures lifetimes and expiry; provider deadlines always use ``time.monotonic``."""
        self._providers = providers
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
        self.expire()
        context = invocation.context
        owner = owner_of(context)
        refusal = self._refusal(owner, provider_id)
        if refusal is not None:
            return _failed(refusal)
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
        )
        # The slot is reserved here, before the first await.
        self._live[session.session_id] = session

        seconds = self._providers.timeout_seconds(provider_id)
        if invocation.deadline is not None:
            seconds = min(seconds, invocation.deadline - time.monotonic())
        if seconds <= 0:
            del self._live[session.session_id]
            return _stopped(CancelReason.TIMEOUT)
        execution = self._context(invocation.request_id, provider_id, seconds, session.cancellation)
        call = asyncio.ensure_future(
            self._call_create(
                provider, replace(request, lifetime_ms=lifetime_ms), execution, session.cancellation, seconds
            )
        )
        outer_cancelled = await self._settle(call, invocation.cancellation, session.cancellation)
        result = call.result()
        reason = invocation.cancellation.reason

        if result.outcome != "completed" or not isinstance(result.value, pc.BrowserSession):
            del self._live[session.session_id]
            if outer_cancelled is not None:
                raise outer_cancelled
            if reason is not None or self._closed or session.discarded:
                return self._withheld(session, reason)
            issues = tuple(_public(issue, provider_id) for issue in result.issues)
            if not issues:
                issues = (Issue(IssueCode.INTERNAL_ERROR, "the provider failed", provider=provider_id),)
            outcome: AnswerOutcome = result.outcome if result.outcome != "partial" else "failed"
            return SessionAnswer(outcome, None, issues)

        session.handle = result.value.handle
        session.profile_id = result.value.profile_id
        if outer_cancelled is not None or reason is not None or self._closed or session.discarded:
            # Nobody will receive this session: close it at the provider and forget it.
            session.discarded = True
            await self._wait_out(self._end(session, "closed", request_id=invocation.request_id))
            if outer_cancelled is not None:
                raise outer_cancelled
            return self._withheld(session, reason)

        session.state = _OPEN
        self._schedule(session)
        return SessionAnswer("completed", self._view(session), ())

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
        if not isinstance(result, pc.ProviderResult) or (
            result.outcome == "completed"
            and not (isinstance(result.value, pc.BrowserSession) and result.value.state == "open")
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
        """Wait for ``task`` even if this task is cancelled meanwhile; then re-raise that cancellation."""
        cancelled = await _outlast(task)
        if cancelled is not None:
            raise cancelled

    # Navigation

    def provider_of(self, invocation: Invocation, session_id: str) -> str | None:
        """The provider instance of the caller's own open session, or None."""
        self.expire()
        session = self._find(session_id, owner_of(invocation.context))
        if session is None or session.state != _OPEN or session.ending is not None:
            return None
        return session.provider_id

    async def navigate(self, invocation: Invocation, session_id: str, navigation: NavigationRequest) -> NavigateAnswer:
        """Navigate the caller's own open session and return its new page state."""
        self.expire()
        session = self._find(session_id, owner_of(invocation.context))
        if session is None or session.state != _OPEN or session.ending is not None or session.handle is None:
            return _no_page(_NOT_FOUND)
        if session.busy is not None:
            return _no_page(_BUSY)
        provider_id = session.provider_id
        try:
            provider = self._providers.provider(provider_id)
        except LookupError:
            issue = Issue(IssueCode.PROVIDER_UNAVAILABLE, "the browser provider is not available", provider=provider_id)
            return _no_page(issue)
        seconds = self._providers.timeout_seconds(provider_id)
        if invocation.deadline is not None:
            seconds = min(seconds, invocation.deadline - time.monotonic())
        if seconds <= 0:
            status, issue = cancellation_outcome(CancelReason.TIMEOUT)
            return _no_page(issue, _STOPPED_OUTCOMES[status])
        request = pc.Navigation(session.handle, navigation.url, navigation.wait_until, navigation.selector)
        cancellation = _Cancellation()
        execution = self._context(invocation.request_id, provider_id, seconds, cancellation)
        # The session is marked busy here, before the first await.
        call = asyncio.ensure_future(self._call_navigate(provider, request, execution, cancellation, seconds))
        session.busy, session.busy_cancellation = call, cancellation
        try:
            outer_cancelled = await self._settle(call, invocation.cancellation, cancellation)
        finally:
            session.busy, session.busy_cancellation = None, None
        answer = await self._page_answer(session, call, invocation.cancellation.reason)
        if outer_cancelled is not None:
            raise outer_cancelled
        return answer

    async def _page_answer(
        self,
        session: _Session,
        call: asyncio.Future[pc.ProviderResult[pc.BrowserPage]],
        reason: CancelReason | None,
    ) -> NavigateAnswer:
        """Record the page a finished provider call reached and answer for it."""
        provider_id = session.provider_id
        if session.discarded:
            return _no_page(_NOT_FOUND)
        if session.ending is not None or call.cancelled():
            # Closed, expired or shut down while the provider was navigating.
            return _no_page(_INTERRUPTED, "interrupted")
        result = call.result()
        if result.outcome == "interrupted":
            # The browser was lost: close the session now so its slot is freed.
            session.interrupted = True
            await asyncio.shield(self._end(session, "closed"))
            return _no_page(_INTERRUPTED, "interrupted")
        issues = tuple(_public(issue, provider_id) for issue in result.issues)
        page = result.value
        if result.outcome not in ("completed", "partial") or page is None:
            if reason is not None:
                status, issue = cancellation_outcome(reason)
                return _no_page(issue, _STOPPED_OUTCOMES[status])
            if not issues:
                issues = (Issue(IssueCode.INTERNAL_ERROR, "the provider failed", provider=provider_id),)
            outcome: PageOutcome = result.outcome if result.outcome != "partial" else "failed"
            return NavigateAnswer(outcome, None, issues)
        outcome = result.outcome
        if outcome == "completed" and not page.complete:
            outcome = "partial"
            issues += (Issue(IssueCode.TIMEOUT, "the page was not completely rendered", provider=provider_id),)
        observed_at = _observed_at(page.observed_at)
        if observed_at is None:  # already refused by _call_navigate
            return _no_page(
                Issue(IssueCode.INTERNAL_ERROR, "the provider returned an invalid result", provider=provider_id)
            )
        session.page_state_id = "ps_" + secrets.token_hex(16)
        session.page_url = page.url
        view = PageView(
            session_id=session.session_id,
            page_state_id=session.page_state_id,
            url=page.url,
            title=_page_title(page.title),
            observed_at=observed_at,
            complete=page.complete,
        )
        return NavigateAnswer(outcome, view, issues)

    async def _call_navigate(
        self,
        provider: Any,
        request: pc.Navigation,
        context: pc.ProviderExecutionContext,
        cancellation: _Cancellation,
        seconds: float,
    ) -> pc.ProviderResult[pc.BrowserPage]:
        """The provider's navigate, bounded and contained; its exceptions and invalid answers become failures."""
        provider_id = context.provider_id
        try:
            async with asyncio.timeout(seconds):
                result = await provider.navigate(request, context)
        except TimeoutError:
            cancellation.cancel()
            issue = pc.Issue("timeout", "the provider did not answer in time", retryable=True)
            return pc.ProviderResult("timed_out", None, (issue,))
        except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
            _LOGGER.warning("provider %s: browser navigation failed (%s)", provider_id, type(error).__name__)
            return pc.ProviderResult("failed", None, (pc.Issue("internal_error", "the provider failed"),))
        if not isinstance(result, pc.ProviderResult) or (
            result.outcome in ("completed", "partial") and not _valid_page(result.value)
        ):
            _LOGGER.warning("provider %s: browser navigation returned an invalid result", provider_id)
            issue = pc.Issue("internal_error", "the provider returned an invalid result")
            return pc.ProviderResult("failed", None, (issue,))
        return result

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
        if session is None or session.owner != owner or session.discarded or session.state == _CREATING:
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
            if not session.discarded:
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
        context = self._context(request_id, provider_id, seconds, cancellation)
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
            if session.discarded or self._reach.still_reaches(session.principal, session.owner, SESSION_TOOL):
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
        self, request_id: str, provider_id: str, seconds: float, cancellation: _Cancellation
    ) -> pc.ProviderExecutionContext:
        effective = self._providers.limits(provider_id)
        return pc.ProviderExecutionContext(
            request_id=request_id,
            operation_id=None,
            provider_id=provider_id,
            deadline_monotonic=time.monotonic() + seconds,
            limits=pc.Limits(**{item.name: int(effective[item.name]) for item in fields(pc.Limits)}),
            budget_handle=request_id,
            resource_scope=(),
            resources=_NoResources(),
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
