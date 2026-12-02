"""The core's browser session store: scope, limits, lifetime, expiry, revocation and shutdown (R-G06, R-G11, R-G22)."""

from __future__ import annotations

import asyncio
import copy
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest

from grenslan.config.provider_config import ProviderConfig, validate_provider_config
from grenslan.contracts.envelope import IssueCode
from grenslan.network.backend import system_resolver
from grenslan.providers import contract as pc
from grenslan.providers.registry import Implementation, ImplementationRegistry, InstanceSettings
from grenslan.providers.runtime import ProviderSet
from grenslan.server.auth import ApplicationCredential, CredentialStore, token_digest
from grenslan.server.authenticator import Authenticator
from grenslan.service.browser_sessions import (
    ENDED_KEPT,
    BrowserLimits,
    BrowserSessionStore,
    SessionAnswer,
    browser_limits,
)
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

from config_fixtures import connected_config

FIXTURE_BROWSER = "fixture_browser"
FIXTURE_BROWSER_MANIFEST = Path(__file__).parents[2] / "support" / "manifests" / "fixture_browser.json"
PROVIDER = "browser_a"
PROFILE = pc.BrowserProfile("desktop", "chromium", (1280, 800))
LIFETIME_MS = 300_000
WALL = 1_800_000_000.0


class FakeBrowser:
    """A browser provider that records its calls and can be held, failed or made to report a lost browser."""

    def __init__(self) -> None:
        self.created: list[tuple[pc.BrowserSessionRequest, pc.ProviderExecutionContext]] = []
        self.closed: list[str] = []
        self.handles: list[str] = []
        self.lost: set[str] = set()
        self.create_gate: asyncio.Event | None = None
        self.close_gate: asyncio.Event | None = None
        self.fail_create = False

    def describe(self) -> pc.ProviderDescription:
        return pc.ProviderDescription(
            implementation_id=FIXTURE_BROWSER,
            family="browser",
            contract_version="1.0",
            implementation_version="0-test",
            capabilities=(pc.CapabilityDeclaration(capability="browser.session"),),
            supported_platforms=("any",),
            dependency_manifest_id=FIXTURE_BROWSER,
        )

    async def initialize(self, context: pc.LifecycleContext) -> pc.ProviderResult[pc.Health]:
        return pc.ProviderResult("completed", pc.Health(state="ready"))

    async def health(self, context: pc.LifecycleContext) -> pc.Health:
        return pc.Health(state="ready")

    async def shutdown(self, context: pc.LifecycleContext) -> pc.ProviderResult[None]:
        return pc.ProviderResult("completed", None)

    async def create_session(
        self, request: pc.BrowserSessionRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.BrowserSession]:
        self.created.append((request, context))
        if self.create_gate is not None:
            await self.create_gate.wait()
        if self.fail_create:
            return pc.ProviderResult("failed", None, (pc.Issue("internal_error", "the fake browser failed"),))
        handle = secrets.token_hex(16)
        self.handles.append(handle)
        return pc.ProviderResult("completed", pc.BrowserSession(handle, "open", request.profile.profile_id))

    async def close_session(
        self, session: str, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.BrowserSession]:
        self.closed.append(session)
        if self.close_gate is not None:
            await self.close_gate.wait()
        state = "interrupted" if session in self.lost else "closed"
        return pc.ProviderResult("completed", pc.BrowserSession(session, state, PROFILE.profile_id))


def browser_settings(**overrides: Any) -> dict[str, Any]:
    return {
        "engine": "chromium",
        "controller": "playwright",
        "max_sessions": 8,
        "session_lifetime_ms": LIFETIME_MS,
        "max_interactions": 50,
        "max_pages": 10,
        "max_screenshot_pixels": 8_000_000,
        "profile_selection": "default",
        "allowed_profiles": ["desktop"],
        "default_profile": "desktop",
        **overrides,
    }


def browser_config(browsers: dict[str, dict[str, Any]], *, disabled: tuple[str, ...] = ()) -> dict[str, Any]:
    config = copy.deepcopy(connected_config())
    config["browser_profiles"]["desktop"] = {"engine": "chromium", "viewport": {"width": 1280, "height": 800}}
    config["providers"] = {}
    config["routing"] = {family: [] for family in config["routing"]}
    for provider_id, settings in browsers.items():
        config["providers"][provider_id] = {
            "family": "browser",
            "implementation": FIXTURE_BROWSER,
            "enabled": provider_id not in disabled,
            "network_scope": "public_web",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": 2000},
            "browser": settings,
        }
    config["routing"]["browser"] = list(browsers)
    return config


def registry(fake: FakeBrowser) -> ImplementationRegistry:
    def create(settings: InstanceSettings) -> FakeBrowser:
        return fake

    return ImplementationRegistry(
        [
            Implementation(
                implementation_id=FIXTURE_BROWSER, family="browser", factory=create, manifest=FIXTURE_BROWSER_MANIFEST
            )
        ]
    )


def validated(config: dict[str, Any], fake: FakeBrowser) -> ProviderConfig:
    return validate_provider_config(config, registry(fake).specs())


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


def caller(
    application: str = "app-a", user: str | None = "user-1", agent: str | None = "agent-1", instance: str | None = "i-1"
) -> InvocationContext:
    return InvocationContext(application, user, agent, instance)


def invocation(
    context: InvocationContext, principal: object = None, *, tool: str = "browser_session_create"
) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8), tool=tool, arguments={}, context=context, principal=principal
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


async def test_per_context_limit_refuses_before_the_provider_is_called(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(per_application=4, per_context=1))
    await h.open()
    assert_resource_limit(await h.create())
    assert len(h.fake.created) == 1
    await h.open(caller(agent="agent-2"))
    assert len(h.fake.created) == 2


async def test_per_application_limit_counts_every_context_of_the_application(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(per_application=2))
    await h.open(caller(agent="agent-1"))
    await h.open(caller(agent="agent-2"))
    assert_resource_limit(await h.create(caller(user="user-3")))
    assert len(h.fake.created) == 2
    await h.open(caller(application="app-b"))


async def test_provider_limit_counts_every_application(providers_and_fake: Any) -> None:
    h = build(providers_and_fake, limits(max_sessions=2))
    await h.open(caller(application="app-a"))
    await h.open(caller(application="app-b"))
    assert_resource_limit(await h.create(caller(application="app-c")))
    assert len(h.fake.created) == 2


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


async def test_a_cancelled_create_closes_the_provider_session_and_releases_the_slot(providers_and_fake: Any) -> None:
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
        "browser_a": BrowserLimits(6, 4, 2, LIFETIME_MS),
        "browser_b": BrowserLimits(3, None, None, 60_000),
    }
