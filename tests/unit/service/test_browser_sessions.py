"""The core's browser session store: scope, limits, lifetime, expiry, revocation and shutdown (R-G06, R-G11, R-G22)."""

from __future__ import annotations

import asyncio
import gc
import logging
import secrets
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import anyio
import pytest
from browser_session_support import (
    LIFETIME_MS,
    OBSERVED_AT,
    OBSERVED_PAGE_STATE,
    PAGE_STATE,
    PROFILE,
    PROVIDER,
    WALL,
    FakeBrowser,
    browser_config,
    browser_settings,
    default_observation,
    registry,
    validated,
)

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.network.backend import system_resolver
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.status import UNDETERMINED_MESSAGE
from grenslan.server.auth import ApplicationCredential, CredentialStore, token_digest
from grenslan.server.authenticator import Authenticator
from grenslan.service.browser_sessions import (
    ENDED_KEPT,
    BrowserLimits,
    BrowserSessionStore,
    LoginAnswer,
    NavigateAnswer,
    NavigationRequest,
    ObserveAnswer,
    ObservedContent,
    ObserveRequest,
    SessionAnswer,
    browser_limits,
    limits_statement,
)
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import CancelReason

PAGE_URL = "https://example.test/page"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Harness:
    fake: FakeBrowser
    store: BrowserSessionStore
    clock: Clock = field(default_factory=Clock)

    async def create(
        self, context: InvocationContext | None = None, *, lifetime_ms: int = LIFETIME_MS, principal: object = None
    ) -> SessionAnswer:
        request = pc.BrowserSessionRequest(PROFILE, lifetime_ms, transient=False)
        return await self.store.create(invocation(context or caller(), principal), PROVIDER, request)

    async def open(self, context: InvocationContext | None = None, *, principal: object = None) -> str:
        answer = await self.create(context, principal=principal)
        assert answer.outcome == "completed", answer.issues
        assert answer.session is not None
        return answer.session.session_id

    async def close(self, session_id: str, context: InvocationContext | None = None) -> SessionAnswer:
        return await self.store.close(invocation(context or caller(), tool="browser_session_close"), session_id)

    async def navigate(
        self,
        session_id: str,
        context: InvocationContext | None = None,
        *,
        url: str = PAGE_URL,
        deadline: float | None = None,
    ) -> NavigateAnswer:
        navigation = NavigationRequest(url, "load", None)
        call = invocation(context or caller(), tool="browser_navigate", deadline=deadline)
        return await self.store.navigate(call, session_id, navigation)

    def navigating(self, session_id: str, context: InvocationContext | None = None) -> asyncio.Future[NavigateAnswer]:
        """Start a navigate the fake provider holds until ``fake.navigate_gate`` is set."""
        self.fake.navigate_gate = asyncio.Event()
        return asyncio.ensure_future(self.navigate(session_id, context))


def caller(
    application: str = "app-a", user: str | None = "user-1", agent: str | None = "agent-1", instance: str | None = "i-1"
) -> InvocationContext:
    return InvocationContext(application, user, agent, instance)


def invocation(
    context: InvocationContext,
    principal: object = None,
    *,
    tool: str = "browser_session_create",
    deadline: float | None = None,
) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8),
        tool=tool,
        arguments={},
        context=context,
        principal=principal,
        deadline=deadline,
    )


def limits(
    *,
    max_sessions: int = 8,
    per_application: int | None = None,
    per_context: int | None = None,
    lifetime_ms: int = LIFETIME_MS,
) -> dict[str, BrowserLimits]:
    return {PROVIDER: BrowserLimits(max_sessions, per_application, per_context, lifetime_ms)}


@pytest.fixture
async def providers_and_fake() -> AsyncIterator[tuple[ProviderSet, FakeBrowser]]:
    fake = FakeBrowser()
    config = validated(browser_config({PROVIDER: browser_settings(max_sessions=2000)}), fake)
    providers = await ProviderSet.start(config, registry(fake), resolver=system_resolver)
    try:
        yield providers, fake
    finally:
        await providers.shutdown()


def build(
    providers_and_fake: tuple[ProviderSet, FakeBrowser],
    browser: dict[str, BrowserLimits] | None = None,
    *,
    reach: Authenticator | None = None,
    real_clock: bool = False,
) -> Harness:
    providers, fake = providers_and_fake
    clock = Clock()
    if real_clock:
        store = BrowserSessionStore(providers, browser or limits(), reach=reach)
    else:
        store = BrowserSessionStore(providers, browser or limits(), reach=reach, clock=clock, wall=lambda: WALL)
    return Harness(fake, store, clock)


async def not_found_issues(h: Harness) -> tuple[Any, ...]:
    answer = await h.close("bs_" + secrets.token_urlsafe(32))
    assert answer.outcome == "failed"
    assert answer.session is None
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "not_found",
            "message": "no browser session with this ID is available to this context",
            "retryable": False,
        }
    ]
    assert answer.issues[0].retryable is False
    return answer.issues


async def until(condition: Any) -> None:
    with anyio.fail_after(5):
        while not condition():
            await asyncio.sleep(0.005)


def assert_resource_limit(answer: SessionAnswer) -> None:
    assert answer.outcome == "failed"
    assert answer.session is None
    assert [issue.code for issue in answer.issues] == [IssueCode.RESOURCE_LIMIT]
    assert answer.issues[0].retryable is True


# Creation


async def test_create_returns_an_open_session_with_an_opaque_id_and_utc_expiry(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    answer = await h.create()
    assert answer.outcome == "completed"
    assert answer.issues == ()
    session = answer.session
    assert session is not None
    assert session.state == "open"
    assert session.profile_id == "desktop"
    assert not session.interrupted
    handle = h.fake.handles[0]
    assert session.session_id != handle
    assert handle not in session.session_id
    assert len(session.session_id) >= 32
    assert session.expires_at == datetime.fromtimestamp(WALL + LIFETIME_MS / 1000, UTC)
    assert session.expires_at.tzinfo is UTC


async def test_requested_lifetime_is_capped_at_the_configured_lifetime(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    long = await h.create(lifetime_ms=LIFETIME_MS * 3)
    short = await h.create(lifetime_ms=60_000)
    assert [request.lifetime_ms for request, _ in h.fake.created] == [LIFETIME_MS, 60_000]
    assert long.session is not None
    assert short.session is not None
    assert long.session.expires_at == datetime.fromtimestamp(WALL + LIFETIME_MS / 1000, UTC)
    assert short.session.expires_at == datetime.fromtimestamp(WALL + 60, UTC)


async def test_the_execution_context_carries_the_request_and_a_bounded_deadline(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    request = pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, transient=False)
    call = invocation(caller())
    await h.store.create(call, PROVIDER, request)
    _, context = h.fake.created[0]
    assert context.request_id == call.request_id
    assert context.budget_handle == call.request_id
    assert context.provider_id == PROVIDER
    assert context.operation_id is None
    assert context.deadline_monotonic <= anyio.current_time() + 2.0 + 0.5


# Scope


async def test_another_context_cannot_see_or_close_the_session(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    unknown = await not_found_issues(h)
    others = [
        caller(application="app-b"),
        caller(user="user-2"),
        caller(instance="i-2"),
        caller(instance=None),
    ]
    for other in others:
        answer = await h.close(session_id, other)
        assert answer.outcome == "failed"
        assert answer.session is None
        assert answer.issues == unknown
    assert h.fake.closed == []
    assert (await h.close(session_id)).session is not None


async def test_the_provider_handle_is_not_a_session_id(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    unknown = await not_found_issues(h)
    handle = h.fake.handles[0]
    answer = await h.close(handle)
    assert answer.session is None
    assert answer.issues == unknown
    assert h.fake.closed == []
    await h.close(session_id)
    assert h.fake.closed == [handle]


# Limits


@pytest.mark.gate("I-G02")
async def test_per_context_limit_refuses_before_the_provider_is_called(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(per_application=4, per_context=1))
    await h.open()
    assert_resource_limit(await h.create())
    assert len(h.fake.created) == 1
    await h.open(caller(agent="agent-2"))
    assert len(h.fake.created) == 2


@pytest.mark.gate("I-G02")
async def test_per_application_limit_counts_every_context_of_the_application(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(per_application=2))
    await h.open(caller(agent="agent-1"))
    await h.open(caller(agent="agent-2"))
    assert_resource_limit(await h.create(caller(user="user-3")))
    assert len(h.fake.created) == 2
    await h.open(caller(application="app-b"))


@pytest.mark.gate("I-G02")
async def test_provider_limit_counts_every_application(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(max_sessions=2))
    await h.open(caller(application="app-a"))
    await h.open(caller(application="app-b"))
    assert_resource_limit(await h.create(caller(application="app-c")))
    assert len(h.fake.created) == 2


@pytest.mark.gate("I-G02")
async def test_concurrent_creates_for_the_last_slot_admit_exactly_one(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(max_sessions=1))
    h.fake.create_gate = asyncio.Event()
    creates = [asyncio.ensure_future(h.create(caller(agent=f"agent-{n}"))) for n in range(5)]
    await until(lambda: sum(task.done() for task in creates) == 4)
    h.fake.create_gate.set()
    answers = await asyncio.gather(*creates)
    assert [answer.outcome for answer in answers].count("completed") == 1
    for answer in answers:
        if answer.outcome != "completed":
            assert_resource_limit(answer)
    assert len(h.fake.created) == 1


async def test_concurrent_creates_for_the_last_slot_of_one_context_admit_exactly_one(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(per_context=1))
    h.fake.create_gate = asyncio.Event()
    creates = [asyncio.ensure_future(h.create()) for _ in range(2)]
    await until(lambda: sum(task.done() for task in creates) == 1)
    h.fake.create_gate.set()
    answers = await asyncio.gather(*creates)
    assert sorted(answer.outcome for answer in answers) == ["completed", "failed"]
    for answer in answers:
        if answer.outcome != "completed":
            assert_resource_limit(answer)
    assert len(h.fake.created) == 1


async def test_a_failed_provider_create_releases_the_slot(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(max_sessions=1))
    h.fake.fail_create = True
    failed = await h.create()
    assert failed.outcome == "failed"
    assert failed.session is None
    assert [issue.code for issue in failed.issues] == [IssueCode.INTERNAL_ERROR]
    assert failed.issues[0].provider == PROVIDER
    h.fake.fail_create = False
    await h.open()


async def test_a_canceled_create_closes_the_provider_session_and_releases_the_slot(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(max_sessions=1))
    h.fake.create_gate = asyncio.Event()
    task = asyncio.ensure_future(h.create())
    await until(lambda: len(h.fake.created) == 1)
    task.cancel()
    _, context = h.fake.created[0]
    await until(context.cancellation.requested)
    h.fake.create_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert h.fake.closed == h.fake.handles
    assert len(h.fake.handles) == 1
    h.fake.create_gate = None
    await h.open()


async def test_a_create_canceled_by_a_cancel_scope_waits_out_the_provider_without_spinning(
    providers_and_fake: Any,
) -> None:
    held_seconds = 0.5
    h = build(providers_and_fake, limits(per_context=1))
    h.fake.create_gate = asyncio.Event()
    asyncio.get_running_loop().call_later(held_seconds, h.fake.create_gate.set)
    escaped = False
    started = time.process_time()
    try:
        with anyio.move_on_after(0.01) as scope:
            await h.create()
    except asyncio.CancelledError:
        escaped = True
    used = time.process_time() - started
    # A cancel scope re-delivers its cancellation on every loop cycle; waiting must not turn that into a busy loop.
    assert used < held_seconds / 5
    # The scope's own cancellation is re-raised, so the scope recognizes and absorbs it.
    assert not escaped
    assert scope.cancelled_caught
    _, context = h.fake.created[0]
    assert context.cancellation.requested()
    assert h.fake.closed == h.fake.handles
    assert len(h.fake.handles) == 1
    h.fake.create_gate = None
    await h.open()


# Close and expiry


async def test_close_is_idempotent_and_reports_closed(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    for _ in range(2):
        answer = await h.close(session_id)
        assert answer.outcome == "completed"
        assert answer.issues == ()
        assert answer.session is not None
        assert answer.session.state == "closed"
        assert answer.session.session_id == session_id
        assert not answer.session.interrupted
    assert h.fake.closed == h.fake.handles


async def test_close_after_expiry_reports_expired(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.clock.now += LIFETIME_MS / 1000
    for _ in range(2):
        answer = await h.close(session_id)
        assert answer.outcome == "completed"
        assert answer.issues == ()
        assert answer.session is not None
        assert answer.session.state == "expired"
    assert h.fake.closed == h.fake.handles


async def test_expiry_closes_the_provider_session(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(lifetime_ms=50), real_clock=True)
    session_id = await h.open()
    await until(lambda: h.fake.closed == h.fake.handles)
    answer = await h.close(session_id)
    assert answer.session is not None
    assert answer.session.state == "expired"
    assert len(h.fake.closed) == 1


async def test_close_of_a_lost_session_reports_closed_with_an_interrupted_issue_and_no_new_session(
    providers_and_fake: Any,
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.lost.add(h.fake.handles[0])
    for _ in range(2):
        answer = await h.close(session_id)
        assert answer.outcome == "completed"
        assert answer.session is not None
        assert answer.session.state == "closed"
        assert answer.session.interrupted
        assert [issue.code for issue in answer.issues] == [IssueCode.INTERRUPTED]
    assert len(h.fake.created) == 1
    assert len(h.fake.closed) == 1


async def test_expiry_racing_a_close_ends_the_session_once(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.close_gate = asyncio.Event()
    closing = asyncio.ensure_future(h.close(session_id))
    await until(lambda: len(h.fake.closed) == 1)
    h.clock.now += LIFETIME_MS / 1000
    h.store.expire()
    second = asyncio.ensure_future(h.close(session_id))
    await asyncio.sleep(0.01)
    h.fake.close_gate.set()
    first, again = await asyncio.gather(closing, second)
    assert first.session is not None
    assert again.session is not None
    assert first.session.state == again.session.state == "closed"
    assert len(h.fake.closed) == 1


async def test_a_close_during_an_expiry_joins_it_and_reports_expired(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.close_gate = asyncio.Event()
    h.clock.now += LIFETIME_MS / 1000
    h.store.expire()
    await until(lambda: len(h.fake.closed) == 1)
    closing = asyncio.ensure_future(h.close(session_id))
    await asyncio.sleep(0.01)
    assert not closing.done()
    h.fake.close_gate.set()
    answer = await closing
    assert answer.outcome == "completed"
    assert answer.session is not None
    assert answer.session.state == "expired"
    assert h.fake.closed == h.fake.handles
    assert len(h.fake.closed) == 1


async def test_a_failed_provider_close_reports_closed_and_releases_the_slot(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(per_context=1))
    session_id = await h.open()
    h.fake.fail_close = True
    answer = await h.close(session_id)
    assert answer.outcome == "completed"
    assert answer.session is not None
    assert answer.session.state == "closed"
    assert answer.issues == ()
    # The provider was asked to close but did not confirm it; the slot is released all the same.
    assert h.fake.closed == h.fake.handles
    h.fake.fail_close = False
    await h.open()
    assert len(h.fake.handles) == 2


async def test_ended_records_are_bounded_and_forgotten_after_the_lifetime_cap(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(max_sessions=2000))
    ended = []
    for _ in range(ENDED_KEPT + 1):
        session_id = await h.open()
        await h.close(session_id)
        ended.append(session_id)
    unknown = await not_found_issues(h)
    assert (await h.close(ended[0])).issues == unknown
    kept = await h.close(ended[1])
    assert kept.session is not None
    assert kept.session.state == "closed"
    h.clock.now += LIFETIME_MS / 1000 + 1
    assert (await h.close(ended[-1])).issues == unknown
    assert len(h.fake.closed) == ENDED_KEPT + 1


async def test_one_application_closing_many_sessions_keeps_another_applications_ended_record(
    providers_and_fake: Any,
) -> None:
    h = build(providers_and_fake, limits(max_sessions=2000))
    other = caller(application="app-b")
    theirs = await h.open(other)
    await h.close(theirs, other)
    mine = []
    for _ in range(ENDED_KEPT + 1):
        session_id = await h.open()
        await h.close(session_id)
        mine.append(session_id)
    assert len(h.store._ended) == ENDED_KEPT
    again = await h.close(theirs, other)
    assert again.outcome == "completed"
    assert again.session is not None
    assert again.session.state == "closed"
    # The application holding the most ended records loses its oldest ones first.
    unknown = await not_found_issues(h)
    assert (await h.close(mine[0])).issues == unknown
    assert (await h.close(mine[1])).issues == unknown
    kept = await h.close(mine[2])
    assert kept.session is not None
    assert kept.session.state == "closed"


class UnexpectedEndingError(Exception):
    pass


async def test_an_unexpected_failure_while_ending_is_logged_and_retrieved(
    providers_and_fake: Any, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = build(providers_and_fake, limits(per_context=1))
    session_id = await h.open()
    unretrieved: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _, context: unretrieved.append(context))
    try:

        async def broken(*args: Any) -> str:
            raise UnexpectedEndingError("secret detail " + h.fake.handles[0])

        monkeypatch.setattr(h.store, "_close_at_provider", broken)
        h.clock.now += LIFETIME_MS / 1000
        with caplog.at_level(logging.WARNING, logger="grenslan.service.browser_sessions"):
            h.store.expire()
            await until(lambda: session_id not in h.store._live)
            await asyncio.sleep(0)
        records = [record for record in caplog.records if "UnexpectedEndingError" in record.getMessage()]
        assert len(records) == 1
        assert records[0].levelno == logging.WARNING
        assert "secret detail" not in caplog.text
        assert h.fake.handles[0] not in caplog.text
        assert records[0].exc_info is None
        assert h.store._ended[session_id].state == "expired"
        h.store._ended.clear()
        gc.collect()
        await asyncio.sleep(0)
        assert unretrieved == []
    finally:
        loop.set_exception_handler(None)
    await h.open()


def test_limits_statement_builds_each_clause() -> None:
    assert limits_statement([BrowserLimits(16, 8, 4, 600_000)]) == (
        "sessions last at most 600000 ms; at most 4 open sessions per context, 8 per application, 16 in all"
    )
    assert limits_statement([BrowserLimits(6, 3, None, 300_000)]) == (
        "sessions last at most 300000 ms; at most 3 open sessions per application, 6 in all"
    )
    assert limits_statement([BrowserLimits(6, None, 2, 300_000)]) == (
        "sessions last at most 300000 ms; at most 2 open sessions per context, 6 in all"
    )
    assert limits_statement([BrowserLimits(2, None, None, 300_000)]) == (
        "sessions last at most 300000 ms; at most 2 open sessions in all"
    )


def test_limits_statement_of_no_providers_is_empty() -> None:
    assert limits_statement([]) == ""


# Revocation and shutdown


def credential(name: str, *, delegation: bool = False) -> ApplicationCredential:
    return ApplicationCredential(
        credential_id=name,
        application_id="app-a",
        token_sha256=token_digest(f"token-{name}-" + "x" * 32),
        permissions=frozenset({"browser_session_create", "browser_session_close"}),
        delegation=delegation,
        user_id=None if delegation else "user-1",
        agent_id=None if delegation else "agent-1",
        instance_id=None,
    )


async def test_recheck_closes_sessions_no_authority_reaches(providers_and_fake: Any) -> None:
    original = credential("a")
    credentials = CredentialStore([original])
    h = build(providers_and_fake, reach=Authenticator(credentials))
    context = caller(instance=None)
    session_id = await h.open(context, principal=original)
    unknown = await not_found_issues(h)
    credentials.replace([])
    assert (await h.close(session_id, context)).issues == unknown
    await until(lambda: h.fake.closed == h.fake.handles)
    assert (await h.close(session_id, context)).issues == unknown


async def test_recheck_keeps_sessions_a_rotated_credential_still_reaches(providers_and_fake: Any) -> None:
    original = credential("a")
    credentials = CredentialStore([original])
    h = build(providers_and_fake, reach=Authenticator(credentials))
    context = caller(instance=None)
    session_id = await h.open(context, principal=original)
    credentials.replace([credential("b", delegation=True)])
    await asyncio.sleep(0.01)
    assert h.fake.closed == []
    answer = await h.close(session_id, context)
    assert answer.session is not None
    assert answer.session.state == "closed"


async def test_shutdown_closes_every_open_session_and_refuses_new_ones(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    await h.open(caller(application="app-a"))
    await h.open(caller(application="app-b"))
    await h.store.shutdown()
    assert sorted(h.fake.closed) == sorted(h.fake.handles)
    assert len(h.fake.closed) == 2
    refused = await h.create()
    assert refused.outcome == "failed"
    assert refused.session is None
    assert [issue.code for issue in refused.issues] == [IssueCode.PROVIDER_UNAVAILABLE]
    assert len(h.fake.created) == 2


# Creates stopped while the provider is creating

HONORING = pytest.mark.parametrize("honor", [False, True], ids=["provider_finishes", "provider_stops"])


async def start_held_create(h: Harness, invocation_: Invocation, *, honor: bool) -> asyncio.Future[SessionAnswer]:
    h.fake.create_gate = asyncio.Event()
    h.fake.honor_cancellation = honor
    request = pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, transient=False)
    creating = asyncio.ensure_future(h.store.create(invocation_, PROVIDER, request))
    await until(lambda: len(h.fake.created) == 1)
    return creating


async def finish_held_create(h: Harness, creating: asyncio.Future[SessionAnswer]) -> SessionAnswer:
    _, context = h.fake.created[0]
    await until(context.cancellation.requested)
    assert h.fake.create_gate is not None
    h.fake.create_gate.set()
    answer = await creating
    assert answer.session is None
    assert h.fake.closed == h.fake.handles
    assert h.store._live == {}
    h.fake.create_gate = None
    h.fake.honor_cancellation = False
    return answer


@HONORING
async def test_a_disconnect_during_create_answers_canceled_and_releases_the_slot(
    providers_and_fake: Any, honor: bool
) -> None:
    h = build(providers_and_fake, limits(per_context=1))
    disconnecting = invocation(caller())
    creating = await start_held_create(h, disconnecting, honor=honor)
    disconnecting.cancellation.cancel(CancelReason.DISCONNECTED)
    answer = await finish_held_create(h, creating)
    assert answer.outcome == "cancelled"
    assert [issue.code for issue in answer.issues] == [IssueCode.CANCELED]
    assert "disconnected" in answer.issues[0].message
    await h.open()


async def test_a_deadline_passing_during_create_answers_timed_out_and_releases_the_slot(
    providers_and_fake: Any,
) -> None:
    h = build(providers_and_fake, limits(per_context=1))
    h.fake.create_gate = asyncio.Event()
    request = pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, transient=False)
    answer = await h.store.create(invocation(caller(), deadline=time.monotonic() + 0.05), PROVIDER, request)
    assert answer.outcome == "timed_out"
    assert answer.session is None
    assert [issue.code for issue in answer.issues] == [IssueCode.TIMEOUT]
    _, context = h.fake.created[0]
    assert context.cancellation.requested()
    assert h.fake.closed == h.fake.handles == []
    assert h.store._live == {}
    h.fake.create_gate = None
    await h.open()


@HONORING
async def test_revocation_during_create_answers_unauthorized_and_releases_the_slot(
    providers_and_fake: Any, honor: bool
) -> None:
    original = credential("a")
    credentials = CredentialStore([original])
    h = build(providers_and_fake, limits(per_context=1), reach=Authenticator(credentials))
    context = caller(instance=None)
    creating = await start_held_create(h, invocation(context, original), honor=honor)
    credentials.replace([])
    answer = await finish_held_create(h, creating)
    assert answer.outcome == "failed"
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "unauthorized",
            "message": "the authenticated context may no longer create browser sessions",
            "retryable": False,
        }
    ]
    await h.open(context)


@HONORING
async def test_shutdown_during_create_answers_interrupted_and_closes_the_provider_session(
    providers_and_fake: Any, honor: bool
) -> None:
    h = build(providers_and_fake)
    creating = await start_held_create(h, invocation(caller()), honor=honor)
    stopping = asyncio.ensure_future(h.store.shutdown())
    answer = await finish_held_create(h, creating)
    await stopping
    assert answer.outcome == "interrupted"
    assert [issue.code for issue in answer.issues] == [IssueCode.INTERRUPTED]
    assert len(h.fake.handles) == (0 if honor else 1)


async def test_unavailable_provider_is_reported_as_provider_unavailable(providers_and_fake: Any) -> None:
    providers, fake = providers_and_fake
    store = BrowserSessionStore(providers, {**limits(), "browser_gone": BrowserLimits(8, None, None, LIFETIME_MS)})
    request = pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, transient=False)
    for provider_id in ("browser_gone", "browser_unconfigured"):
        answer = await store.create(invocation(caller()), provider_id, request)
        assert answer.outcome == "failed"
        assert answer.session is None
        assert [issue.code for issue in answer.issues] == [IssueCode.PROVIDER_UNAVAILABLE]
    assert fake.created == []


def test_browser_limits_reads_each_browser_provider() -> None:
    fake = FakeBrowser()
    config = browser_config(
        {
            "browser_a": browser_settings(max_sessions=6, max_sessions_per_application=4, max_sessions_per_context=2),
            "browser_b": browser_settings(max_sessions=3, session_lifetime_ms=60_000),
            "browser_off": browser_settings(),
        },
        disabled=("browser_off",),
    )
    assert browser_limits(validated(config, fake)) == {
        "browser_a": BrowserLimits(6, 4, 2, LIFETIME_MS, default_profile=PROFILE),
        "browser_b": BrowserLimits(3, None, None, 60_000, default_profile=PROFILE),
    }


# Navigation


def assert_page(answer: NavigateAnswer, session_id: str, url: str = PAGE_URL) -> str:
    """Check a completed navigate's page and return its page state ID."""
    assert answer.outcome == "completed", answer.issues
    assert answer.issues == ()
    page = answer.page
    assert page is not None
    assert page.session_id == session_id
    assert page.url == url
    assert page.title == "Fixture page"
    assert page.complete is True
    assert page.observed_at == datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    return page.page_state_id


def assert_only_issue(answer: NavigateAnswer, outcome: str, code: IssueCode) -> None:
    assert answer.outcome == outcome
    assert answer.page is None
    assert [issue.code for issue in answer.issues] == [code]


async def test_navigate_returns_a_core_page_state_not_the_provider_s(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    page_state_id = assert_page(await h.navigate(session_id), session_id)
    assert page_state_id.startswith("ps_")
    assert page_state_id != PAGE_STATE
    assert PAGE_STATE not in page_state_id[3:]
    [(request, _)] = h.fake.navigations
    assert request.session == h.fake.handles[0]
    assert (request.url, request.wait_until, request.selector) == (PAGE_URL, "load", None)


@pytest.mark.parametrize(
    ("status", "wire"),
    [
        (
            404,
            {"code": "retrieval_failed", "message": "the page answered HTTP 404", "retryable": False},
        ),
        (
            503,
            {"code": "retrieval_failed", "message": "the page answered HTTP 503", "retryable": True},
        ),
        (
            401,
            {
                "code": "unauthorized",
                "message": "the page answered HTTP 401, which restricts access",
                "retryable": False,
            },
        ),
        (
            403,
            {
                "code": "access_restricted",
                "message": "the page answered HTTP 403, which restricts access",
                "retryable": False,
            },
        ),
        (
            407,
            {
                "code": "access_restricted",
                "message": "the page answered HTTP 407, which restricts access",
                "retryable": False,
            },
        ),
    ],
)
async def test_store_navigate_builds_the_status_issue(
    providers_and_fake: Any, status: int, wire: dict[str, Any]
) -> None:
    """The provider reports the page's final status as a fact; the core maps it to the navigate's issue (TC-062)."""
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.http_status = status
    answer = await h.navigate(session_id)
    assert answer.outcome == "partial"
    assert answer.page is not None
    assert answer.page.url == PAGE_URL
    assert [issue.to_wire() for issue in answer.issues] == [{**wire, "provider": PROVIDER}]


async def test_navigate_429_is_rate_limited_with_retry_after(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.http_status = 429
    h.fake.retry_after_ms = 30_000
    answer = await h.navigate(session_id)
    assert answer.outcome == "partial"
    assert answer.page is not None
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "rate_limited",
            "message": "the source is limiting the rate of requests",
            "retryable": True,
            "provider": PROVIDER,
            "retry_after_ms": 30_000,
        }
    ]


async def test_navigate_answer_carries_the_page_s_signal_headers(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert (await h.navigate(session_id)).signal_headers == ()
    h.fake.signal_headers = (("cf-mitigated", "challenge"),)
    answer = await h.navigate(session_id)
    assert answer.signal_headers == (("cf-mitigated", "challenge"),)


@pytest.mark.parametrize("status", [200, 204, 304, None])
async def test_navigate_with_a_status_below_400_has_no_status_issue(
    providers_and_fake: Any, status: int | None
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.http_status = status
    assert_page(await h.navigate(session_id), session_id)


@pytest.mark.gate("R-G07")
async def test_every_navigate_mints_a_new_page_state(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    first = assert_page(await h.navigate(session_id), session_id)
    second = assert_page(await h.navigate(session_id), session_id)
    assert first != second


@pytest.mark.gate("R-G07")
async def test_navigate_on_another_context_s_session_is_not_found(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open(caller(application="app-a"))
    unknown = await not_found_issues(h)
    for context in (caller(application="app-b"), caller(agent="agent-2"), caller(instance="i-2")):
        answer = await h.navigate(session_id, context)
        assert answer.outcome == "failed"
        assert answer.page is None
        assert answer.issues == unknown
        assert h.store.provider_of(invocation(context), session_id) is None
    assert (await h.navigate("bs_" + secrets.token_urlsafe(32))).issues == unknown
    assert h.fake.navigations == []
    assert h.store.provider_of(invocation(caller(application="app-a")), session_id) == PROVIDER


async def test_navigate_on_a_closed_session_is_not_found(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    unknown = await not_found_issues(h)
    await h.close(session_id)
    assert (await h.navigate(session_id)).issues == unknown
    assert h.store.provider_of(invocation(caller()), session_id) is None
    assert h.fake.navigations == []


@pytest.mark.gate("R-G07")
async def test_a_second_action_during_navigate_is_a_conflict(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    first = h.navigating(session_id)
    await until(lambda: len(h.fake.navigations) == 1)
    second = await h.navigate(session_id)
    assert_only_issue(second, "failed", IssueCode.CONFLICT)
    assert [issue.to_wire() for issue in second.issues] == [
        {"code": "conflict", "message": "another action is in progress on this browser session", "retryable": True}
    ]
    assert len(h.fake.navigations) == 1
    assert h.fake.navigate_gate is not None
    h.fake.navigate_gate.set()
    assert_page(await first, session_id)


async def test_the_conflict_clears_when_the_first_navigate_ends(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    first = h.navigating(session_id)
    await until(lambda: len(h.fake.navigations) == 1)
    assert_only_issue(await h.navigate(session_id), "failed", IssueCode.CONFLICT)
    assert h.fake.navigate_gate is not None
    h.fake.navigate_gate.set()
    await first
    assert_page(await h.navigate(session_id), session_id)
    assert len(h.fake.navigations) == 2


@pytest.mark.gate("R-G07")
async def test_close_during_navigate_interrupts_it(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    navigating = h.navigating(session_id)
    await until(lambda: len(h.fake.navigations) == 1)
    closed = await h.close(session_id)
    assert closed.outcome == "completed"
    assert closed.issues == ()
    assert closed.session is not None
    assert closed.session.state == "closed"
    assert not closed.session.interrupted
    answer = await navigating
    assert_only_issue(answer, "interrupted", IssueCode.INTERRUPTED)
    [(_, context)] = h.fake.navigations
    assert context.cancellation.requested()
    assert h.fake.closed == h.fake.handles
    assert len(h.fake.closed) == 1


async def test_a_lost_browser_frees_the_session_slot(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(max_sessions=1))
    session_id = await h.open()
    h.fake.lost.add(h.fake.handles[0])
    answer = await h.navigate(session_id)
    assert_only_issue(answer, "interrupted", IssueCode.INTERRUPTED)
    assert answer.issues[0].message == "the session's browser had already ended; it was not replaced"
    assert h.fake.closed == [h.fake.handles[0]]
    closed = await h.close(session_id)
    assert closed.session is not None
    assert closed.session.state == "closed"
    assert closed.session.interrupted
    assert len(h.fake.closed) == 1
    await h.open()


async def test_a_navigate_past_the_provider_timeout_is_timed_out(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.navigate_gate = asyncio.Event()
    answer = await h.navigate(session_id, deadline=time.monotonic() + 0.05)
    assert_only_issue(answer, "timed_out", IssueCode.TIMEOUT)
    [(_, context)] = h.fake.navigations
    assert context.cancellation.requested()
    assert context.deadline_monotonic <= time.monotonic()
    h.fake.navigate_gate = None
    assert_page(await h.navigate(session_id), session_id)
    assert h.fake.closed == []


async def test_an_incomplete_completed_page_is_reported_partial(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.incomplete_pages = True
    answer = await h.navigate(session_id)
    assert answer.outcome == "partial"
    assert answer.page is not None
    assert answer.page.complete is False
    assert answer.page.page_state_id.startswith("ps_")
    assert [issue.to_wire() for issue in answer.issues] == [
        {"code": "timeout", "message": "the page was not completely rendered", "provider": PROVIDER}
    ]


async def test_a_revoked_caller_s_navigate_is_not_found(providers_and_fake: Any) -> None:
    original = credential("a")
    credentials = CredentialStore([original])
    h = build(providers_and_fake, reach=Authenticator(credentials))
    context = caller(instance=None)
    session_id = await h.open(context, principal=original)
    unknown = await not_found_issues(h)
    navigating = h.navigating(session_id, context)
    await until(lambda: len(h.fake.navigations) == 1)
    credentials.replace([])
    assert (await navigating).issues == unknown
    assert (await h.navigate(session_id, context)).issues == unknown
    await until(lambda: h.fake.closed == h.fake.handles)
    assert len(h.fake.navigations) == 1


async def test_a_disconnect_during_navigate_is_forwarded_to_the_provider(providers_and_fake: Any) -> None:
    """A provider that honors the forwarded cancellation answers at once; the session is free again."""
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.honor_cancellation = True
    h.fake.navigate_gate = asyncio.Event()
    disconnecting = invocation(caller(), tool="browser_navigate")
    navigating = asyncio.ensure_future(
        h.store.navigate(disconnecting, session_id, NavigationRequest(PAGE_URL, "load", None))
    )
    await until(lambda: len(h.fake.navigations) == 1)
    disconnecting.cancellation.cancel(CancelReason.DISCONNECTED)
    [(_, context)] = h.fake.navigations
    answer = await asyncio.wait_for(navigating, 5)
    assert context.cancellation.requested()
    assert (answer.outcome, answer.page) == ("cancelled", None)
    assert [issue.to_wire() for issue in answer.issues] == [
        {"code": "cancelled", "message": "the work was canceled because the client disconnected", "retryable": True}
    ]
    # The gate was never opened: the session is no longer busy, so the next navigate is no conflict.
    h.fake.navigate_gate = None
    assert_page(await h.navigate(session_id), session_id)
    assert h.fake.closed == []


async def test_a_disconnect_reaching_a_provider_that_ignores_it_is_bounded_by_the_timeout(
    providers_and_fake: Any,
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.navigate_gate = asyncio.Event()
    disconnecting = invocation(caller(), tool="browser_navigate", deadline=time.monotonic() + 0.2)
    navigating = asyncio.ensure_future(
        h.store.navigate(disconnecting, session_id, NavigationRequest(PAGE_URL, "load", None))
    )
    await until(lambda: len(h.fake.navigations) == 1)
    disconnecting.cancellation.cancel(CancelReason.DISCONNECTED)
    [(_, context)] = h.fake.navigations
    await until(context.cancellation.requested)
    answer = await asyncio.wait_for(navigating, 5)
    assert (answer.outcome, answer.page) == ("cancelled", None)
    assert [issue.code for issue in answer.issues] == [IssueCode.CANCELED]
    h.fake.navigate_gate = None
    assert_page(await h.navigate(session_id), session_id)


@pytest.mark.gate("R-G06")
async def test_a_long_page_title_is_omitted(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.page_title = "t" * 100_000
    answer = await h.navigate(session_id)
    assert answer.outcome == "completed"
    assert answer.page is not None
    assert answer.page.title is None


@pytest.mark.gate("R-G06")
async def test_a_page_title_with_a_control_character_is_omitted(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.page_title = "Fixture \x1b[31mpage"
    answer = await h.navigate(session_id)
    assert answer.page is not None
    assert answer.page.title is None


async def test_a_page_title_of_the_limit_is_kept(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    h.fake.page_title = "t" * 1024
    answer = await h.navigate(session_id)
    assert answer.page is not None
    assert answer.page.title == "t" * 1024


@pytest.mark.parametrize(
    "page",
    [
        pc.BrowserPage("h", PAGE_STATE, "about:blank", "2026-12-02T10:00:00Z", True),
        pc.BrowserPage("h", PAGE_STATE, PAGE_URL, "not a time", True),
        pc.BrowserPage("h", PAGE_STATE, PAGE_URL, "2026-12-02T10:00:00", True),
    ],
    ids=["not_http", "unparsable_time", "naive_time"],
)
async def test_an_invalid_provider_page_is_an_internal_error(
    providers_and_fake: Any, monkeypatch: pytest.MonkeyPatch, page: pc.BrowserPage
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()

    async def answer(request: pc.Navigation, context: pc.ProviderExecutionContext) -> Any:
        return pc.ProviderResult("completed", page)

    monkeypatch.setattr(h.fake, "navigate", answer)
    result = await h.navigate(session_id)
    assert_only_issue(result, "failed", IssueCode.INTERNAL_ERROR)
    assert result.issues[0].message == "the provider returned an invalid result"


async def test_a_raising_provider_navigate_is_an_internal_error(
    providers_and_fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()

    async def explode(request: pc.Navigation, context: pc.ProviderExecutionContext) -> Any:
        raise RuntimeError("secret playwright detail at 10.0.0.1")

    monkeypatch.setattr(h.fake, "navigate", explode)
    result = await h.navigate(session_id)
    assert_only_issue(result, "failed", IssueCode.INTERNAL_ERROR)
    assert result.issues[0].message == "the provider failed"
    monkeypatch.undo()
    assert_page(await h.navigate(session_id), session_id)


# Observation

EVERYTHING = ("text", "headings", "links", "elements")


def got[T](part: T | None) -> T:
    """A requested part, which is never None."""
    assert part is not None
    return part


async def observe(
    h: Harness,
    session_id: str,
    context: InvocationContext | None = None,
    *,
    include: tuple[str, ...] = EVERYTHING,
    max_chars: int = 16_000,
) -> ObserveAnswer:
    call = invocation(context or caller(), tool="browser_observe")
    return await h.store.observe(call, session_id, ObserveRequest(include, max_chars))


def observing(h: Harness, session_id: str) -> asyncio.Future[ObserveAnswer]:
    """Start an observe the fake provider holds until ``fake.observe_gate`` is set."""
    h.fake.observe_gate = asyncio.Event()
    return asyncio.ensure_future(observe(h, session_id))


def assert_observation(answer: ObserveAnswer, session_id: str) -> ObservedContent:
    assert answer.outcome == "completed", answer.issues
    assert answer.issues == ()
    assert answer.page is not None
    assert answer.page.session_id == session_id
    assert answer.page.complete is True
    assert answer.omitted is False
    assert answer.content is not None
    return answer.content


def assert_no_observation(answer: ObserveAnswer, outcome: str, code: IssueCode) -> None:
    assert answer.outcome == outcome
    assert (answer.page, answer.content) == (None, None)
    assert [issue.code for issue in answer.issues] == [code]


@pytest.mark.gate("R-G07")
async def test_observe_mints_a_new_page_state_and_new_element_ids(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    navigated = assert_page(await h.navigate(session_id), session_id)
    first = await observe(h, session_id)
    content = assert_observation(first, session_id)
    assert first.page is not None
    assert first.page.page_state_id.startswith("ps_")
    assert first.page.page_state_id != navigated
    assert first.page.url == PAGE_URL
    assert content.text == "Fixture text"
    assert [(item.text, item.level) for item in got(content.headings)] == [("Fixture heading", 1)]
    assert [(item.original_url, item.relation) for item in got(content.links)] == [
        ("/next", "internal"),
        ("https://other.test/", "external"),
    ]
    ids = [element.element_id for element in got(content.elements)]
    assert [element.role for element in got(content.elements)] == ["link", "textbox"]
    assert all(element_id.startswith("el_") for element_id in ids)
    assert len(set(ids)) == 2
    assert OBSERVED_PAGE_STATE not in str(content)
    [(request, _)] = h.fake.observations
    assert (request.session, request.include, request.max_chars) == (h.fake.handles[0], EVERYTHING, 16_000)

    second = await observe(h, session_id)
    second_content = assert_observation(second, session_id)
    assert second.page is not None
    assert second.page.page_state_id not in (navigated, first.page.page_state_id)
    assert not {element.element_id for element in got(second_content.elements)} & set(ids)


@pytest.mark.gate("R-G06")
async def test_observe_before_any_navigate_is_invalid_request(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    answer = await observe(h, session_id)
    assert_no_observation(answer, "failed", IssueCode.INVALID_REQUEST)
    assert answer.issues[0].message == "the session has no page"
    assert h.fake.observations == []


@pytest.mark.gate("R-G07", "R-G11")
async def test_observe_on_another_context_s_session_is_not_found(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open(caller(application="app-a"))
    assert_page(await h.navigate(session_id), session_id)
    unknown = await not_found_issues(h)
    for context in (caller(application="app-b"), caller(agent="agent-2"), caller(instance="i-2")):
        answer = await observe(h, session_id, context)
        assert_no_observation(answer, "failed", IssueCode.NOT_FOUND)
        assert answer.issues == unknown
    assert (await observe(h, "bs_" + secrets.token_urlsafe(32))).issues == unknown
    assert h.fake.observations == []


@pytest.mark.gate("R-G07")
async def test_a_second_action_during_observe_is_a_conflict(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    first = observing(h, session_id)
    await until(lambda: len(h.fake.observations) == 1)
    for second in (await h.navigate(session_id), await observe(h, session_id)):
        assert second.outcome == "failed"
        assert second.page is None
        assert [issue.to_wire() for issue in second.issues] == [
            {"code": "conflict", "message": "another action is in progress on this browser session", "retryable": True}
        ]
    assert h.fake.observe_gate is not None
    h.fake.observe_gate.set()
    assert_observation(await first, session_id)
    assert len(h.fake.observations) == 1
    assert len(h.fake.navigations) == 1

    navigating = h.navigating(session_id)
    await until(lambda: len(h.fake.navigations) == 2)
    during = await observe(h, session_id)
    assert_no_observation(during, "failed", IssueCode.CONFLICT)
    assert h.fake.navigate_gate is not None
    h.fake.navigate_gate.set()
    assert_page(await navigating, session_id)
    assert len(h.fake.observations) == 1


@pytest.mark.gate("R-G07")
async def test_close_during_observe_interrupts_it(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    observation = observing(h, session_id)
    await until(lambda: len(h.fake.observations) == 1)
    closed = await h.close(session_id)
    assert closed.outcome == "completed"
    assert closed.session is not None
    assert closed.session.state == "closed"
    assert_no_observation(await observation, "interrupted", IssueCode.INTERRUPTED)
    [(_, context)] = h.fake.observations
    assert context.cancellation.requested()
    assert h.fake.closed == h.fake.handles


@pytest.mark.gate("R-G06")
async def test_a_lost_browser_during_observe_frees_the_session_slot(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(max_sessions=1))
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    h.fake.lost.add(h.fake.handles[0])
    answer = await observe(h, session_id)
    assert_no_observation(answer, "interrupted", IssueCode.INTERRUPTED)
    assert answer.issues[0].message == "the session's browser had already ended; it was not replaced"
    assert h.fake.closed == [h.fake.handles[0]]
    closed = await h.close(session_id)
    assert closed.session is not None
    assert closed.session.interrupted
    await h.open()


@pytest.mark.gate("R-G07")
async def test_element_lookup_rejects_stale_forged_and_foreign_handles(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    mine = await h.open()
    other = await h.open()
    for session_id in (mine, other):
        assert_page(await h.navigate(session_id), session_id)
    previous = await observe(h, mine)
    assert previous.content is not None
    stale_id = got(previous.content.elements)[0].element_id
    other_answer = await observe(h, other)
    assert other_answer.content is not None
    foreign_id = got(other_answer.content.elements)[0].element_id
    current = await observe(h, mine)
    assert current.page is not None
    assert current.content is not None
    page_state_id = current.page.page_state_id
    current_id = got(current.content.elements)[0].element_id

    call = invocation(caller(), tool="browser_interact")
    assert h.store.element_handle(call, mine, page_state_id, current_id) == f"{OBSERVED_PAGE_STATE}:e1"
    rejections = [
        h.store.element_handle(call, mine, page_state_id, element_id) for element_id in (stale_id, "el_x", foreign_id)
    ]
    assert previous.page is not None
    rejections.append(h.store.element_handle(call, mine, previous.page.page_state_id, current_id))
    for rejection in rejections:
        assert isinstance(rejection, Issue)
        assert rejection.to_wire() == {
            "code": "stale_handle",
            "message": "the element handle is not valid for the session's current page state; observe the page again",
            "retryable": False,
        }

    unknown = await not_found_issues(h)
    foreign_context = invocation(caller(application="app-b"), tool="browser_interact")
    assert (h.store.element_handle(foreign_context, mine, page_state_id, current_id),) == unknown
    assert (h.store.element_handle(call, "bs_" + secrets.token_urlsafe(32), page_state_id, current_id),) == unknown


@pytest.mark.gate("R-G07")
async def test_navigate_invalidates_the_element_map(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    observed = await observe(h, session_id)
    assert observed.content is not None
    element_id = got(observed.content.elements)[0].element_id
    page_state_id = assert_page(await h.navigate(session_id), session_id)
    call = invocation(caller(), tool="browser_interact")
    rejection = h.store.element_handle(call, session_id, page_state_id, element_id)
    assert isinstance(rejection, Issue)
    assert rejection.code is IssueCode.STALE_HANDLE


@pytest.mark.gate("R-G06")
async def test_a_provider_frames_issue_sets_omitted_and_incomplete(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    h.fake.observation = default_observation(PAGE_URL, complete=False)
    frames = pc.Issue("unsupported_capability", "content in frames was not observed: https://consent.example")
    h.fake.observation_issues = (frames,)
    answer = await observe(h, session_id)
    assert answer.outcome == "partial"
    assert answer.omitted is True
    assert answer.page is not None
    assert answer.page.complete is False
    assert answer.content is not None
    assert answer.content.text == "Fixture text"
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "unsupported_capability",
            "message": "content in frames was not observed: https://consent.example",
            "retryable": False,
            "provider": PROVIDER,
        }
    ]


async def test_observe_undetermined_is_a_flag_and_observe_still_reports_the_issue(providers_and_fake: Any) -> None:
    """The provider reports undetermined shadow roots only as a fact; ``browser_observe`` answers it as the
    ``unsupported_capability`` issue it always has, with the observation omitted and incomplete (PC-067)."""
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    h.fake.observation = replace(default_observation(PAGE_URL), shadow_roots_undetermined=True)
    answer = await observe(h, session_id)
    assert answer.outcome == "partial"
    assert answer.omitted is True
    assert answer.page is not None
    assert answer.page.complete is False
    assert answer.content is not None
    assert answer.content.text == "Fixture text"
    assert [issue.to_wire() for issue in answer.issues] == [
        {"code": "unsupported_capability", "message": UNDETERMINED_MESSAGE, "retryable": False, "provider": PROVIDER}
    ]


async def test_observe_without_the_flag_adds_no_undetermined_issue(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    answer = await observe(h, session_id)
    assert (answer.outcome, answer.issues, answer.omitted) == ("completed", (), False)


@pytest.mark.gate("R-G06")
async def test_a_requested_dom_that_is_not_produced_is_reported(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    answer = await observe(h, session_id, include=("text", "dom"))
    assert answer.outcome == "partial"
    assert answer.page is not None
    assert answer.page.complete is False
    assert answer.omitted is False
    assert answer.artifacts == ()
    assert answer.content is not None
    assert answer.content.text == "Fixture text"
    assert answer.content.links is None
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "extraction_failed",
            "message": "the dom was requested but the browser did not produce it",
            "provider": PROVIDER,
        }
    ]


@pytest.mark.gate("R-G06")
async def test_an_observation_over_its_bounds_is_cut_and_reported(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    links = tuple(pc.Link(f"/l{i}", f"https://example.test/l{i}", "unknown", "l") for i in range(201))
    h.fake.observation = replace(default_observation(PAGE_URL), text="x" * 11, links=links)
    answer = await observe(h, session_id, max_chars=10)
    assert answer.outcome == "partial"
    assert answer.omitted is True
    assert answer.page is not None
    assert answer.page.complete is False
    assert answer.content is not None
    assert (answer.content.text, len(got(answer.content.links))) == ("x" * 10, 200)
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "resource_limit",
            "message": "the observation was cut to stay within its limits: text beyond 10 characters; links beyond 200",
            "retryable": False,
        }
    ]


@pytest.mark.gate("R-G06")
async def test_an_invalid_provider_observation_is_an_internal_error(
    providers_and_fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)

    async def answer(request: pc.ObservationRequest, context: pc.ProviderExecutionContext) -> Any:
        return pc.ProviderResult("completed", default_observation("about:blank"))

    monkeypatch.setattr(h.fake, "observe", answer)
    result = await observe(h, session_id)
    assert_no_observation(result, "failed", IssueCode.INTERNAL_ERROR)
    assert result.issues[0].message == "the provider returned an invalid result"


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize("action", ["navigate", "observe"])
async def test_an_action_past_its_deadline_before_it_starts_names_no_provider(
    providers_and_fake: Any, action: str
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    call = invocation(caller(), tool=f"browser_{action}", deadline=time.monotonic() - 1)
    if action == "navigate":
        answer: Any = await h.store.navigate(call, session_id, NavigationRequest(PAGE_URL, "load", None))
    else:
        answer = await h.store.observe(call, session_id, ObserveRequest(EVERYTHING, 16_000))
    assert answer.outcome == "timed_out"
    assert [issue.to_wire() for issue in answer.issues] == [
        {"code": "timeout", "message": "the work did not finish before its deadline", "retryable": True}
    ]
    assert len(h.fake.navigations) == 1
    assert h.fake.observations == []


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize("action", ["navigate", "observe"])
async def test_an_action_on_an_unavailable_provider_keeps_its_wire_shape(
    providers_and_fake: Any, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    providers, _ = providers_and_fake
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)

    def gone(provider_id: str) -> Any:
        raise LookupError(provider_id)

    monkeypatch.setattr(providers, "provider", gone)
    if action == "navigate":
        answer: Any = await h.navigate(session_id)
    else:
        answer = await observe(h, session_id)
    assert answer.outcome == "failed"
    assert [issue.to_wire() for issue in answer.issues] == [
        {"code": "provider_unavailable", "message": "the browser provider is not available", "provider": PROVIDER}
    ]


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize("outputs", [("screenshot",), ("cookies",)], ids=["not-requested", "unknown"])
async def test_attribution_to_an_output_not_requested_is_an_invalid_result(
    providers_and_fake: Any, outputs: tuple[str, ...]
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    h.fake.observation_issues = (pc.Issue("resource_limit", "m", outputs=outputs),)
    result = await observe(h, session_id, include=("text",))
    assert_no_observation(result, "failed", IssueCode.INTERNAL_ERROR)
    assert result.issues[0].message == "the provider returned an invalid result"


@pytest.mark.gate("R-G06")
async def test_attribution_outside_observe_is_an_invalid_result(
    providers_and_fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()

    async def answer(request: pc.Navigation, context: pc.ProviderExecutionContext) -> Any:
        page = pc.BrowserPage(request.session, PAGE_STATE, request.url, OBSERVED_AT, True, "Fixture page")
        return pc.ProviderResult("partial", page, (pc.Issue("timeout", "m", outputs=("dom",)),))

    monkeypatch.setattr(h.fake, "navigate", answer)
    result = await h.navigate(session_id)
    assert_only_issue(result, "failed", IssueCode.INTERNAL_ERROR)
    assert result.issues[0].message == "the provider returned an invalid result"


@pytest.mark.gate("R-G06")
async def test_attribution_is_ignored_on_an_observe_that_reached_no_page(
    providers_and_fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)

    async def answer(request: pc.ObservationRequest, context: pc.ProviderExecutionContext) -> Any:
        return pc.ProviderResult("failed", None, (pc.Issue("extraction_failed", "no DOM", outputs=("dom",)),))

    monkeypatch.setattr(h.fake, "observe", answer)
    result = await observe(h, session_id, include=("dom",))
    assert result.outcome == "failed"
    assert [issue.to_wire() for issue in result.issues] == [
        {"code": "extraction_failed", "message": "no DOM", "retryable": False, "provider": PROVIDER}
    ]


@pytest.mark.gate("R-G06")
async def test_a_provider_issue_for_an_unproduced_dom_replaces_the_core_s_fallback(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    h.fake.observation_issues = (
        pc.Issue("resource_limit", "the rendered DOM exceeds the staging limit", outputs=("dom",)),
    )
    answer = await observe(h, session_id, include=("text", "dom"))
    assert answer.outcome == "partial"
    assert answer.page is not None
    assert answer.page.complete is False
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "resource_limit",
            "message": "the rendered DOM exceeds the staging limit",
            "retryable": False,
            "provider": PROVIDER,
        }
    ]


@pytest.mark.gate("R-G06")
async def test_a_provider_issue_for_missing_parts_replaces_the_core_s_fallbacks(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    h.fake.observation = replace(default_observation(PAGE_URL), text=None, links=None)  # type: ignore[arg-type]
    h.fake.observation_issues = (
        pc.Issue("extraction_failed", "the page's contents could not be extracted", outputs=("text", "links")),
    )
    answer = await observe(h, session_id, include=("text", "links"))
    assert answer.outcome == "partial"
    assert answer.page is not None
    assert answer.page.complete is False
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "extraction_failed",
            "message": "the page's contents could not be extracted",
            "retryable": False,
            "provider": PROVIDER,
        }
    ]


@pytest.mark.gate("R-G06")
async def test_an_unattributed_issue_leaves_the_core_s_fallback_for_a_missing_part(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    h.fake.observation = replace(default_observation(PAGE_URL), text=None)
    h.fake.observation_issues = (pc.Issue("extraction_failed", "the page's contents could not be extracted"),)
    answer = await observe(h, session_id, include=("text",))
    assert [(issue.code.value, issue.message) for issue in answer.issues] == [
        ("extraction_failed", "the page's contents could not be extracted"),
        ("extraction_failed", "the text was requested but the browser did not return it"),
    ]


@pytest.mark.gate("R-G06")
async def test_two_provider_issues_for_one_output_add_no_fallback(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    assert_page(await h.navigate(session_id), session_id)
    h.fake.observation_issues = (
        pc.Issue("extraction_failed", "the DOM could not be serialized", outputs=("dom",)),
        pc.Issue("timeout", "the DOM transfer reached the deadline", outputs=("dom",)),
    )
    answer = await observe(h, session_id, include=("text", "dom"))
    assert [(issue.code.value, issue.message) for issue in answer.issues] == [
        ("extraction_failed", "the DOM could not be serialized"),
        ("timeout", "the DOM transfer reached the deadline"),
    ]


@pytest.mark.gate("R-G06")
async def test_attribution_on_a_created_session_is_an_invalid_result(
    providers_and_fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = build(providers_and_fake)

    async def answer(request: pc.BrowserSessionRequest, context: pc.ProviderExecutionContext) -> Any:
        session = pc.BrowserSession("handle", "open", request.profile.profile_id)
        return pc.ProviderResult("completed", session, (pc.Issue("timeout", "m", outputs=("dom",)),))

    monkeypatch.setattr(h.fake, "create_session", answer)
    created = await h.create()
    assert created.session is None
    assert [(issue.code, issue.message) for issue in created.issues] == [
        (IssueCode.INTERNAL_ERROR, "the provider returned an invalid result")
    ]


# User logins (TC-059)

LOGIN_PASSWORD = "s3ntinel-Passw0rd"  # noqa: S105 - a sentinel, not a credential


def may_authenticate(context: InvocationContext) -> bool:
    return context.user_id != "no-logins"


def login_harness(providers_and_fake: Any, *, reach: Authenticator | None = None) -> Harness:
    h = build(providers_and_fake, reach=reach)
    h.store = BrowserSessionStore(
        providers_and_fake[0],
        limits(),
        reach=reach,
        clock=h.clock,
        wall=lambda: WALL,
        may_authenticate=may_authenticate,
    )
    return h


def add_login(h: Harness, session_id: str, context: InvocationContext | None = None) -> LoginAnswer:
    call = invocation(context or caller(), tool="browser_interact")
    return h.store.add_login(call, session_id, "https://example.org", "alice", LOGIN_PASSWORD)


async def test_the_owner_adds_a_login_and_it_is_found_by_its_id(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id = await h.open()
    answer = add_login(h, session_id)
    assert answer.issue is None
    assert answer.login is not None
    assert answer.login.origin == "https://example.org"
    found = h.store.login(invocation(caller(), tool="browser_interact"), session_id, answer.login.login_id)
    assert found is answer.login


async def test_another_context_s_login_request_answers_not_found(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id = await h.open()
    unknown = add_login(h, "bs_" + secrets.token_urlsafe(32))
    other = add_login(h, session_id, caller(agent="agent-2"))
    assert unknown.login is None
    assert other.login is None
    assert unknown.issue == other.issue
    assert other.issue is not None
    assert other.issue.code == IssueCode.NOT_FOUND


async def test_a_context_that_may_not_authenticate_answers_not_found(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    context = caller(user="no-logins")
    session_id = await h.open(context)
    answer = add_login(h, session_id, context)
    assert answer.login is None
    assert answer.issue == add_login(h, "bs_" + secrets.token_urlsafe(32), context).issue


async def test_a_store_without_an_authentication_policy_accepts_no_login(providers_and_fake: Any) -> None:
    h = build(providers_and_fake)
    session_id = await h.open()
    answer = add_login(h, session_id)
    assert answer.login is None
    assert answer.issue is not None
    assert answer.issue.code == IssueCode.NOT_FOUND


async def test_another_context_cannot_look_up_a_login(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id = await h.open()
    login = add_login(h, session_id).login
    assert login is not None
    other = invocation(caller(agent="agent-2"), tool="browser_interact")
    assert h.store.login(other, session_id, login.login_id) is None


async def test_an_invalid_login_names_its_field(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id = await h.open()
    call = invocation(caller(), tool="browser_interact")
    answer = h.store.add_login(call, session_id, "http://example.org", "alice", LOGIN_PASSWORD)
    assert answer.login is None
    assert answer.field == "origin"
    assert answer.issue is not None
    assert answer.issue.code == IssueCode.INVALID_REQUEST
    assert LOGIN_PASSWORD not in answer.issue.message


async def test_closing_the_session_discards_its_logins(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id = await h.open()
    login = add_login(h, session_id).login
    assert login is not None
    await h.close(session_id)
    assert h.store.login(invocation(caller(), tool="browser_interact"), session_id, login.login_id) is None
    assert add_login(h, session_id).login is None


async def test_expiry_discards_the_session_s_logins(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id = await h.open()
    login = add_login(h, session_id).login
    assert login is not None
    h.clock.now += LIFETIME_MS / 1000
    h.store.expire()
    assert h.store.login(invocation(caller(), tool="browser_interact"), session_id, login.login_id) is None


async def test_revocation_discards_the_session_s_logins(providers_and_fake: Any) -> None:
    original = credential("a")
    credentials = CredentialStore([original])
    h = login_harness(providers_and_fake, reach=Authenticator(credentials))
    context = caller(instance=None)
    session_id = await h.open(context, principal=original)
    login = h.store.add_login(
        invocation(context, original, tool="browser_interact"), session_id, "https://example.org", "a", "b"
    ).login
    assert login is not None
    credentials.replace([])
    assert h.store.login(invocation(context, original, tool="browser_interact"), session_id, login.login_id) is None


async def test_shutdown_discards_every_session_s_logins(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id = await h.open()
    login = add_login(h, session_id).login
    assert login is not None
    await h.store.shutdown()
    assert h.store.login(invocation(caller(), tool="browser_interact"), session_id, login.login_id) is None


async def test_losing_browser_authenticate_discards_logins_but_keeps_the_session(providers_and_fake: Any) -> None:
    permissions = frozenset({"browser_session_create", "browser_session_close", "browser_authenticate"})
    original = replace(credential("a"), permissions=permissions)
    credentials = CredentialStore([original])
    h = login_harness(providers_and_fake, reach=Authenticator(credentials))
    context = caller(instance=None)
    session_id = await h.open(context, principal=original)
    call = invocation(context, original, tool="browser_interact")
    login = h.store.add_login(call, session_id, "https://example.org", "a", "b").login
    assert login is not None
    credentials.replace([credential("a")])
    assert h.store.login(call, session_id, login.login_id) is None
    answer = await h.close(session_id, context)
    assert answer.session is not None
    assert answer.session.state == "closed"
