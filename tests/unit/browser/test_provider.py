"""The browser provider runs one confined worker per session and probes its profiles at startup.

These tests need no browser: a stand-in engine and controller with the shapes
of ``ChromiumEngine`` and ``PlaywrightController`` record what the provider
asks of them.
"""

from __future__ import annotations

import asyncio
import dataclasses
import stat
import time
from collections.abc import Callable, Coroutine, Mapping
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from retrieval_fixtures import Cancel, limits

from grenslan.browser import provider as browser_provider
from grenslan.browser.controller import SUPPORTED_PROFILE_PROPERTIES, ControllerEngine, PlaywrightController
from grenslan.browser.engine import ChromiumEngine
from grenslan.browser.profiles import ObservedIdentity, ProfileNotAllowed
from grenslan.browser.provider import BrowserProvider
from grenslan.config.secrets import SecretUnavailable
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import (
    BrowserPage,
    BrowserPersona,
    BrowserProfile,
    BrowserSession,
    BrowserSessionRequest,
    EngineHandle,
    EngineLaunch,
    InteractionRequest,
    InteractionResult,
    Issue,
    LifecycleContext,
    Navigation,
    Observation,
    ObservationRequest,
    ProviderExecutionContext,
    ProviderResult,
    Screenshot,
    ScreenshotRequest,
    Scroll,
    StagedResource,
)

VERSION = "141.0.7390.37"
HEADLESS_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/141.0.0.0 Safari/537.36"
)
CHROME_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
DEFAULT = BrowserProfile("default", "chromium", (1280, 800))
CHROME = BrowserProfile("chrome", "chromium", (1366, 768), user_agent=CHROME_UA, locale="en-US")
PROFILES = {"default": DEFAULT, "chrome": CHROME}

POLICY = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": True, "allow_outbound_http": False}, retrieval=True
)


def settings(**overrides: Any) -> dict[str, Any]:
    return {
        "engine": "chromium",
        "controller": "playwright",
        "max_sessions": 2,
        "session_lifetime_ms": 60_000,
        "max_interactions": 50,
        "max_pages": 10,
        "max_screenshot_pixels": 10_000_000,
        "profile_selection": "default",
        "allowed_profiles": ["default", "chrome"],
        "default_profile": "default",
        **overrides,
    }


async def first(*waits: Coroutine[Any, Any, Any]) -> None:
    tasks = [asyncio.ensure_future(wait) for wait in waits]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


class FakeEngine:
    """Launches succeed, fail with ``result``, or wait for ``gate``; terminating a waiting launch cancels it."""

    def __init__(self, *, gate: asyncio.Event | None = None, result: ProviderResult[Any] | None = None) -> None:
        self.on_lost: Callable[[str], None] | None = None
        self.gate = gate
        self.result = result
        self.launches: list[EngineLaunch] = []
        self.deadlines: list[float] = []
        self.launching = asyncio.Event()
        self.terminated: list[str] = []
        self.running: set[str] = set()
        self.closed = False
        self._stopping: dict[str, asyncio.Event] = {}
        self.trusted: list[tuple[Path, ...]] = []
        self.trust_files: list[tuple[str, int]] = []
        self.events: list[str] = []
        self.executable_changed: str | None = None

    async def executable_problem(self) -> str | None:
        return self.executable_changed

    def trust(self, anchors: tuple[Path, ...]) -> None:
        self.events.append("trust")
        self.trusted.append(anchors)
        self.trust_files.append((anchors[0].read_text(), stat.S_IMODE(anchors[0].stat().st_mode)))

    async def launch(self, request: EngineLaunch, context: ProviderExecutionContext) -> ProviderResult[EngineHandle]:
        return await self.launch_within(request, context.deadline_monotonic, context.cancellation)

    async def launch_within(
        self, request: EngineLaunch, deadline_monotonic: float, cancellation: Any
    ) -> ProviderResult[EngineHandle]:
        self.launches.append(request)
        self.events.append("launch")
        self.deadlines.append(deadline_monotonic)
        if self.closed:
            return ProviderResult("failed", None, (Issue("provider_unavailable", "shut down"),))
        if self.result is not None:
            return self.result
        handle = request.worker_handle
        stop = self._stopping[handle] = asyncio.Event()
        self.launching.set()
        try:
            if self.gate is not None:
                await first(self.gate.wait(), stop.wait(), cancellation.wait())
            if stop.is_set() or cancellation.requested():
                return ProviderResult("cancelled", None, (Issue("cancelled", "the launch was stopped"),))
            self.running.add(handle)
            return ProviderResult("completed", EngineHandle(handle))
        finally:
            del self._stopping[handle]

    async def terminate(self, handle: EngineHandle, context: ProviderExecutionContext | None) -> ProviderResult[None]:
        self.terminated.append(handle.handle)
        stopping = self._stopping.get(handle.handle)
        if stopping is not None:
            stopping.set()
        self.running.discard(handle.handle)
        return ProviderResult("completed", None)

    async def terminate_all(self) -> None:
        self.closed = True
        for stopping in self._stopping.values():
            stopping.set()
        self.running.clear()

    def version(self, handle: str) -> str:
        assert handle in self.running
        return VERSION

    def hold(self, gate: asyncio.Event) -> None:
        """Make later launches wait for ``gate``; ``launching`` is set again once one is waiting."""
        self.gate = gate
        self.launching.clear()

    def lose(self, handle: str) -> None:
        assert self.on_lost is not None
        self.on_lost(handle)


def honest(profile: BrowserProfile) -> ObservedIdentity:
    """What Chromium reports when its brands follow the user agent's product token."""
    user_agent = profile.user_agent or HEADLESS_UA
    product = "HeadlessChrome" if "HeadlessChrome/" in user_agent else "Google Chrome"
    return ObservedIdentity(user_agent, (("Chromium", "141"), (product, "141"), ("Not?A_Brand", "99")), "Linux", False)


class FakeController:
    def __init__(self, identify: Callable[[BrowserProfile], ObservedIdentity] = honest) -> None:
        self.identify = identify
        self.attach_result: ProviderResult[BrowserSession] | None = None
        self.attach_error: Exception | None = None
        self.attached: dict[str, BrowserProfile] = {}
        self.attaches: list[str] = []
        self.detached: list[str] = []
        self.attach_gate: asyncio.Event | None = None
        self.attaching = asyncio.Event()
        self.detach_release: asyncio.Event | None = None
        self.detaching = asyncio.Event()
        self.navigations: list[Navigation] = []
        self.navigate_error: Exception | None = None
        self.observations: list[ObservationRequest] = []
        self.observe_error: Exception | None = None
        self.interactions: list[InteractionRequest] = []
        self.screenshots: list[ScreenshotRequest] = []
        # The handles detached before each wait for the controller's background releases.
        self.settles: list[list[str]] = []

    async def observe(
        self, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]:
        self.observations.append(request)
        if self.observe_error is not None:
            raise self.observe_error
        page = BrowserPage(request.session, "2", "https://example.test/", "2026-01-01T00:00:00Z", True)
        return ProviderResult("completed", Observation(page, text="hello"))

    async def interact(
        self, request: InteractionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[InteractionResult]:
        self.interactions.append(request)
        page = BrowserPage(request.session, request.page_state, "https://example.test/", "2026-01-01T00:00:00Z", True)
        return ProviderResult("completed", InteractionResult(page, "none", False))

    async def screenshot(
        self, request: ScreenshotRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Screenshot]:
        self.screenshots.append(request)
        page = BrowserPage(request.session, request.page_state, "https://example.test/", "2026-01-01T00:00:00Z", True)
        return ProviderResult("completed", Screenshot(page, StagedResource("stg_1", "image/png", 8, "0" * 64)))

    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]:
        self.navigations.append(request)
        if self.navigate_error is not None:
            raise self.navigate_error
        page = BrowserPage(request.session, "1", request.url, "2026-01-01T00:00:00Z", True)
        return ProviderResult("completed", page)

    async def attach(
        self, engine: EngineHandle, request: BrowserSessionRequest, context: ProviderExecutionContext | None
    ) -> ProviderResult[BrowserSession]:
        self.attaches.append(request.profile.profile_id)
        if self.attach_error is not None:
            raise self.attach_error
        if self.attach_result is not None:
            return self.attach_result
        if self.attach_gate is not None:
            self.attaching.set()
            await self.attach_gate.wait()
        self.attached[engine.handle] = request.profile
        return ProviderResult("completed", BrowserSession(engine.handle, "open", request.profile.profile_id))

    async def identity(self, handle: str) -> ObservedIdentity:
        return self.identify(self.attached[handle])

    async def settle(self) -> None:
        self.settles.append(list(self.detached))

    async def detach(self, session: str, context: ProviderExecutionContext | None) -> ProviderResult[None]:
        self.detached.append(session)
        if self.detach_release is not None:
            self.detaching.set()
            await self.detach_release.wait()
        self.attached.pop(session, None)
        return ProviderResult("completed", None)


def lifecycle(seconds: float = 30.0) -> LifecycleContext:
    return LifecycleContext("browser", time.monotonic() + seconds, Cancel())


def execution(cancellation: Any = None) -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="browser",
        deadline_monotonic=time.monotonic() + 30,
        limits=limits(),
        budget_handle="budget_test",
        resource_scope=(),
        resources=cast(Any, None),
        cancellation=Cancel() if cancellation is None else cancellation,
        network_scope_id="browser_web",
        disclosure_scope_id="browser_pages",
    )


def request(
    profile: BrowserProfile = DEFAULT, lifetime_ms: int = 60_000, transient: bool = False
) -> BrowserSessionRequest:
    return BrowserSessionRequest(profile, lifetime_ms, transient)


def build(
    engine: FakeEngine | None = None,
    controller: FakeController | None = None,
    profiles: Mapping[str, BrowserProfile] = PROFILES,
    private_ca: Callable[[], str] | None = None,
    **overrides: Any,
) -> tuple[BrowserProvider, FakeEngine, FakeController]:
    engine = engine or FakeEngine()
    controller = controller or FakeController()
    provider = BrowserProvider(
        settings=settings(**overrides),
        profiles=profiles,
        engine=cast(ChromiumEngine, engine),
        controller=cast(PlaywrightController, controller),
        private_ca=private_ca,
    )
    return provider, engine, controller


async def ready(
    engine: FakeEngine | None = None, controller: FakeController | None = None, **overrides: Any
) -> tuple[BrowserProvider, FakeEngine, FakeController]:
    provider, engine, controller = build(engine, controller, **overrides)
    result = await provider.initialize(lifecycle())
    assert result.value is not None, result
    assert result.value.state == "ready", result
    return provider, engine, controller


async def open_session(provider: BrowserProvider, **options: Any) -> str:
    result = await provider.create_session(request(**options), execution())
    assert result.outcome == "completed", result
    assert result.value is not None
    return result.value.handle


# Description


def test_describes_the_browser_session_capability_with_its_limitations() -> None:
    provider, engine, _ = build()
    description = provider.describe()
    assert description.family == "browser"
    assert description.capabilities[0].capability == "browser.session"
    limitations = " ".join(description.capabilities[0].limitations)
    assert all(name in limitations for name in SUPPORTED_PROFILE_PROPERTIES)
    assert "private" in limitations
    assert "max_memory_bytes" in limitations
    assert engine.on_lost is not None


def test_describe_declares_navigation() -> None:
    provider, _, _ = build()
    capabilities = {item.capability: item for item in provider.describe().capabilities}
    assert list(capabilities) == [
        "browser.session",
        "browser.navigate",
        "browser.observe",
        "browser.interact",
        "browser.screenshot",
    ]
    limitations = " ".join(capabilities["browser.navigate"].limitations)
    assert "one page" in limitations
    assert "popup" in limitations
    assert "main frame" in limitations


def navigation(handle: str) -> Navigation:
    return Navigation(handle, "https://example.test/", "load")


async def test_navigate_forwards_to_the_controller_for_an_open_session() -> None:
    provider, _, controller = await ready()
    handle = await open_session(provider)
    result = await provider.navigate(navigation(handle), execution())
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.session == handle
    assert controller.navigations == [navigation(handle)]


async def test_navigate_on_an_unknown_handle_is_not_found() -> None:
    provider, _, controller = await ready()
    result = await provider.navigate(navigation("0" * 32), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "not_found"
    assert controller.navigations == []


async def test_navigate_after_the_browser_was_lost_is_interrupted() -> None:
    provider, engine, controller = await ready()
    handle = await open_session(provider)
    engine.lose(handle)
    during = await provider.navigate(navigation(handle), execution())
    await provider.close_session(handle, execution())
    after = await provider.navigate(navigation(handle), execution())
    for result in (during, after):
        assert result.outcome == "interrupted"
        assert result.issues[0].code == "interrupted"
    assert controller.navigations == []


async def test_navigate_on_a_closed_session_is_not_found() -> None:
    provider, _, controller = await ready()
    handle = await open_session(provider)
    await provider.close_session(handle, execution())
    result = await provider.navigate(navigation(handle), execution())
    assert result.issues[0].code == "not_found"
    assert controller.navigations == []


async def test_a_controller_exception_is_internal_error_without_its_text() -> None:
    controller = FakeController()
    controller.navigate_error = RuntimeError("secret proxy 10.0.0.1")
    provider, _, _ = await ready(controller=controller)
    handle = await open_session(provider)
    result = await provider.navigate(navigation(handle), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "internal_error"
    assert "secret" not in result.issues[0].message
    assert handle not in result.issues[0].message


def test_describe_declares_observation() -> None:
    provider, _, _ = build()
    capabilities = {item.capability: item for item in provider.describe().capabilities}
    assert list(capabilities) == [
        "browser.session",
        "browser.navigate",
        "browser.observe",
        "browser.interact",
        "browser.screenshot",
    ]
    assert capabilities["browser.observe"].limitations == browser_provider.OBSERVATION_LIMITATIONS
    limitations = " ".join(capabilities["browser.observe"].limitations)
    assert "Open shadow roots are read as part of the page" in limitations
    assert "Rendered child frames are read" in limitations
    assert "Password fields" in limitations
    assert "isolated JavaScript world" in limitations


def observation_of(handle: str) -> ObservationRequest:
    return ObservationRequest(handle, ("text",), 16000)


async def test_observe_forwards_for_an_open_session_and_refuses_unknown_and_ended_ones() -> None:
    provider, engine, controller = await ready()
    handle = await open_session(provider)
    forwarded = await provider.observe(observation_of(handle), execution())
    assert forwarded.outcome == "completed"
    assert forwarded.value is not None
    assert forwarded.value.text == "hello"
    assert controller.observations == [observation_of(handle)]

    unknown = await provider.observe(observation_of("0" * 32), execution())
    assert (unknown.outcome, unknown.issues[0].code) == ("failed", "not_found")

    await provider.close_session(handle, execution())
    closed = await provider.observe(observation_of(handle), execution())
    assert (closed.outcome, closed.issues[0].code) == ("failed", "not_found")

    lost = await open_session(provider)
    engine.lose(lost)
    during = await provider.observe(observation_of(lost), execution())
    await provider.close_session(lost, execution())
    after = await provider.observe(observation_of(lost), execution())
    for result in (during, after):
        assert (result.outcome, result.issues[0].code) == ("interrupted", "interrupted")
    assert controller.observations == [observation_of(handle)]


def test_describe_declares_interaction() -> None:
    provider, _, _ = build()
    capabilities = {item.capability: item for item in provider.describe().capabilities}
    assert capabilities["browser.interact"].limitations == browser_provider.INTERACTION_LIMITATIONS
    limitations = " ".join(capabilities["browser.interact"].limitations)
    assert "change data on a server" in limitations
    assert "plain GET" in limitations
    assert "HTTP cache" in limitations


async def test_interact_forwards_for_an_open_session_and_refuses_unknown_ones() -> None:
    provider, _, controller = await ready()
    handle = await open_session(provider)
    request = InteractionRequest(handle, "1", Scroll("down", 10), "{}")
    forwarded = await provider.interact(request, execution())
    assert forwarded.outcome == "completed"
    assert controller.interactions == [request]

    unknown = await provider.interact(InteractionRequest("0" * 32, "1", Scroll("down", 10), "{}"), execution())
    assert (unknown.outcome, unknown.issues[0].code) == ("failed", "not_found")
    assert controller.interactions == [request]


async def test_an_observe_exception_is_internal_error_without_its_text() -> None:
    controller = FakeController()
    controller.observe_error = RuntimeError("secret proxy 10.0.0.1")
    provider, _, _ = await ready(controller=controller)
    handle = await open_session(provider)
    result = await provider.observe(observation_of(handle), execution())
    assert (result.outcome, result.issues[0].code) == ("failed", "internal_error")
    assert result.issues[0].message == "the browser observation failed unexpectedly"


def test_profile_selection_follows_the_instance_settings() -> None:
    provider, _, _ = build()
    assert provider.profile_selection(None) == DEFAULT
    assert provider.profile_selection("chrome") == CHROME
    randomized, _, _ = build(profile_selection="randomized", allowed_profiles=["chrome"])
    assert randomized.profile_selection(None) == CHROME
    with pytest.raises(ProfileNotAllowed):
        randomized.profile_selection("default")


# Sessions


async def test_create_then_close_returns_open_then_closed() -> None:
    provider, engine, controller = await ready()
    created = await provider.create_session(request(CHROME, transient=True), execution())
    assert created.outcome == "completed"
    assert created.value is not None
    handle = created.value.handle
    assert created.value == BrowserSession(handle, "open", "chrome")
    assert len(handle) == 32
    assert engine.launches[-1] == EngineLaunch("chromium", handle, CHROME)
    assert controller.attached[handle] == CHROME
    closed = await provider.close_session(handle, execution())
    assert closed == ProviderResult("completed", BrowserSession(handle, "closed", "chrome"))
    assert handle in controller.detached
    assert handle in engine.terminated
    assert handle not in engine.running


async def test_closing_twice_returns_the_same_final_state() -> None:
    provider, engine, _ = await ready()
    handle = await open_session(provider)
    first_close = await provider.close_session(handle, execution())
    second_close = await provider.close_session(handle, execution())
    assert first_close == second_close
    assert engine.terminated.count(handle) == 1


async def test_closing_an_unknown_handle_is_not_found() -> None:
    provider, _, _ = await ready()
    result = await provider.close_session("0" * 32, execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "not_found"


async def test_final_states_are_kept_only_for_the_most_recent_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_provider, "FINAL_STATES_KEPT", 2)
    provider, _, _ = await ready()
    handles = []
    for _ in range(3):
        handle = await open_session(provider)
        await provider.close_session(handle, execution())
        handles.append(handle)
    assert (await provider.close_session(handles[0], execution())).issues[0].code == "not_found"
    for handle in handles[1:]:
        assert (await provider.close_session(handle, execution())).value == BrowserSession(handle, "closed", "default")


async def test_a_profile_outside_the_allowed_set_launches_nothing() -> None:
    provider, engine, _ = await ready(allowed_profiles=["default"])
    launched = len(engine.launches)
    for profile in (CHROME, BrowserProfile("default", "chromium", (10, 10), user_agent=CHROME_UA)):
        result = await provider.create_session(request(profile), execution())
        assert result.outcome == "failed"
        assert result.issues[0].code == "invalid_request"
    assert len(engine.launches) == launched


async def test_racing_creates_at_capacity_admit_exactly_one() -> None:
    gate = asyncio.Event()
    provider, engine, _ = await ready(FakeEngine(), max_sessions=1)
    engine.hold(gate)
    creates = [asyncio.ensure_future(provider.create_session(request(), execution())) for _ in range(3)]
    await engine.launching.wait()
    gate.set()
    results = await asyncio.gather(*creates)
    assert sorted(result.outcome for result in results) == ["completed", "failed", "failed"]
    refusals = [result.issues[0] for result in results if result.outcome == "failed"]
    assert {issue.code for issue in refusals} == {"resource_limit"}
    assert len(engine.launches) == 2  # the probe and the one admitted session


async def test_canceled_create_terminates_the_worker_and_frees_the_slot() -> None:
    gate = asyncio.Event()
    provider, engine, _ = await ready(FakeEngine(), max_sessions=1)
    engine.hold(gate)
    creating = asyncio.ensure_future(provider.create_session(request(), execution()))
    await engine.launching.wait()
    handle = engine.launches[-1].worker_handle
    creating.cancel()
    with pytest.raises(asyncio.CancelledError):
        await creating
    assert handle in engine.terminated
    gate.set()
    await open_session(provider)


async def test_a_requested_cancellation_ends_the_create_as_canceled() -> None:
    gate = asyncio.Event()
    provider, engine, _ = await ready(FakeEngine(), max_sessions=1)
    engine.hold(gate)
    cancellation = Cancel()
    creating = asyncio.ensure_future(provider.create_session(request(), execution(cancellation)))
    await engine.launching.wait()
    cancellation.cancel()
    result = await creating
    assert result.outcome == "cancelled"
    assert result.issues[0].code == "cancelled"
    gate.set()
    await open_session(provider)


async def test_attach_failure_terminates_the_worker_and_records_no_open_session() -> None:
    provider, engine, controller = await ready(max_sessions=1)
    controller.attach_result = ProviderResult("failed", None, (Issue("provider_unavailable", "no context"),))
    result = await provider.create_session(request(), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "provider_unavailable"
    handle = engine.launches[-1].worker_handle
    assert handle in engine.terminated
    assert not engine.running
    assert (await provider.close_session(handle, execution())).issues[0].code == "not_found"
    assert (await provider.health(lifecycle())).state == "ready"


async def test_an_unexpected_attach_error_is_contained_without_its_text() -> None:
    provider, engine, controller = await ready(max_sessions=1)
    controller.attach_error = RuntimeError("secret-token-in-message")
    result = await provider.create_session(request(), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "internal_error"
    assert "secret-token" not in result.issues[0].message
    assert "RuntimeError" in result.issues[0].message
    assert engine.launches[-1].worker_handle in engine.terminated
    controller.attach_error = None
    await open_session(provider)


async def test_a_failed_launch_is_reported_and_frees_the_slot() -> None:
    provider, engine, _ = await ready(max_sessions=1)
    engine.result = ProviderResult("timed_out", None, (Issue("timeout", "the worker did not start"),))
    result = await provider.create_session(request(), execution())
    assert result.outcome == "timed_out"
    assert result.issues[0].code == "timeout"
    engine.result = None
    await open_session(provider)


async def test_lost_worker_marks_the_session_interrupted_and_never_relaunches() -> None:
    provider, engine, controller = await ready(max_sessions=1)
    launches = len(engine.launches)
    handle = await open_session(provider)
    engine.lose(handle)
    closed = await provider.close_session(handle, execution())
    assert closed == ProviderResult("completed", BrowserSession(handle, "interrupted", "default"))
    assert handle in engine.terminated
    assert handle in controller.detached
    assert len(engine.launches) == launches + 1
    await open_session(provider)  # the slot was released


async def test_lifetime_backstop_expires_the_session_and_close_reports_expired() -> None:
    provider, engine, _ = await ready(max_sessions=1)
    handle = await open_session(provider, lifetime_ms=50)
    await asyncio.sleep(0.3)
    assert handle in engine.terminated
    closed = await provider.close_session(handle, execution())
    assert closed == ProviderResult("completed", BrowserSession(handle, "expired", "default"))


async def test_shutdown_terminates_open_and_launching_sessions_and_refuses_new_ones() -> None:
    gate = asyncio.Event()
    provider, engine, controller = await ready()
    opened = await open_session(provider)
    engine.hold(gate)
    launching = asyncio.ensure_future(provider.create_session(request(), execution()))
    await engine.launching.wait()
    pending = engine.launches[-1].worker_handle
    stopped = await provider.shutdown(lifecycle())
    assert stopped.outcome == "completed"
    assert {opened, pending} <= set(engine.terminated)
    assert opened in controller.detached
    assert not engine.running
    assert (await launching).outcome == "cancelled"
    refused = await provider.create_session(request(), execution())
    assert refused.outcome == "failed"
    assert refused.issues[0].code == "provider_unavailable"
    assert (await provider.close_session(opened, execution())).value == BrowserSession(opened, "closed", "default")


async def test_shutdown_waits_for_the_controller_s_background_releases_after_every_session_ended() -> None:
    """Ending a session releases its page state's CDP session in the background; shutdown waits for those releases
    once every session has ended, so none is left pending."""
    provider, _, controller = await ready()
    first_handle = await open_session(provider)
    second_handle = await open_session(provider)
    await provider.shutdown(lifecycle())
    assert len(controller.settles) == 1
    assert {first_handle, second_handle} <= set(controller.settles[0])


async def test_browser_lost_during_attach_interrupts_the_create_and_cleans_up() -> None:
    provider, engine, controller = await ready(max_sessions=1)
    controller.attach_gate = asyncio.Event()
    creating = asyncio.ensure_future(provider.create_session(request(), execution()))
    await controller.attaching.wait()
    handle = engine.launches[-1].worker_handle
    engine.lose(handle)
    await asyncio.sleep(0)
    controller.attach_gate.set()
    result = await asyncio.wait_for(creating, 5)
    assert result.outcome == "interrupted"
    assert result.issues[0].code == "interrupted"
    # Once by the loss's cleanup, and again for the context the attach created after it.
    assert controller.detached.count(handle) == 2
    assert handle not in controller.attached
    assert handle in engine.terminated
    assert handle not in engine.running
    # The session never opened, so no final state is kept for it.
    assert (await provider.close_session(handle, execution())).issues[0].code == "not_found"
    controller.attach_gate = None
    await open_session(provider)  # the slot was released


async def test_a_close_canceled_by_a_cancel_scope_waits_out_the_ending_without_spinning() -> None:
    held_seconds = 0.5
    provider, engine, controller = await ready()
    handle = await open_session(provider)
    controller.detach_release = asyncio.Event()
    asyncio.get_running_loop().call_later(held_seconds, controller.detach_release.set)
    escaped = False
    started = time.process_time()
    try:
        with anyio.move_on_after(0.01) as scope:
            await provider.close_session(handle, execution())
    except asyncio.CancelledError:
        escaped = True
    used = time.process_time() - started
    # A cancel scope re-delivers its cancellation on every loop cycle; waiting must not turn that into a busy loop.
    assert used < held_seconds / 5
    # The scope's own cancellation is re-raised, so the scope recognizes and absorbs it.
    assert not escaped
    assert scope.cancelled_caught
    assert handle in engine.terminated


async def test_shutdown_cut_off_by_its_deadline_still_stops_every_worker() -> None:
    provider, engine, controller = await ready()
    handle = await open_session(provider)
    controller.detach_release = asyncio.Event()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(provider.shutdown(lifecycle()), 0.2)
    assert controller.detaching.is_set()
    assert engine.closed
    assert handle not in engine.running
    controller.detach_release.set()
    await asyncio.wait_for(provider.shutdown(lifecycle()), 5)
    assert handle in engine.terminated


class StubPage:
    """A page that reports the engine's own headless identity."""

    async def route(self, url: str, handler: Any) -> None:
        pass

    async def goto(self, url: str) -> None:
        pass

    async def evaluate(self, script: str) -> object:
        brands = [{"brand": "Chromium", "version": "141"}, {"brand": "HeadlessChrome", "version": "141"}]
        reading = {
            "ua": HEADLESS_UA,
            "data": {"brands": brands, "platform": "Linux", "mobile": False},
            "navigator_platform": "Linux x86_64",
            "languages": ["en-US"],
            "time_zone": "UTC",
        }
        return {**reading, "worker": dict(reading)}

    async def close(self) -> None:
        pass


class StubContext:
    def __init__(self, hang: asyncio.Event) -> None:
        self.hang = hang
        self.guard_routes: list[Any] = []

    def on(self, event: str, listener: Any) -> None:
        pass

    async def route(self, url: object, handler: Any) -> None:
        self.guard_routes.append(handler)

    async def route_web_socket(self, url: object, handler: Any) -> None:
        pass

    async def new_page(self) -> StubPage:
        return StubPage()

    async def close(self) -> None:
        if self.hang.is_set():
            await asyncio.Event().wait()


class StubBrowser:
    def __init__(self, hang: asyncio.Event) -> None:
        self.hang = hang

    async def new_context(self, **options: Any) -> StubContext:
        return StubContext(self.hang)

    async def new_browser_cdp_session(self) -> StubCdp:
        return StubCdp()


class StubCdp:
    def on(self, event: str, listener: Any) -> None:
        pass

    async def send(self, method: str, params: Any = None) -> dict[str, Any]:
        return {}

    async def detach(self) -> None:
        pass


class BrowsingEngine(FakeEngine):
    """A stand-in engine that also hands out browsers, for the real ``PlaywrightController``."""

    def __init__(self) -> None:
        super().__init__()
        self.hang = asyncio.Event()

    def browser(self, handle: str) -> StubBrowser:
        assert handle in self.running
        return StubBrowser(self.hang)

    def downloads_directory(self, handle: str) -> Path:
        assert handle in self.running
        return Path("/nonexistent/downloads")


async def test_a_close_whose_context_close_hangs_ends_within_the_bound_and_terminates_the_worker() -> None:
    engine = BrowsingEngine()
    controller = PlaywrightController(
        cast(ControllerEngine, engine),
        policy=POLICY,
        navigation_timeout_s=30,
        screenshot_max=(1280, 16384),
        max_screenshot_pixels=10_000_000,
    )
    controller.close_seconds = 0.1
    provider = BrowserProvider(
        settings=settings(allowed_profiles=["default"], max_sessions=1),
        profiles=PROFILES,
        engine=cast(ChromiumEngine, engine),
        controller=controller,
    )
    assert (await provider.initialize(lifecycle())).outcome == "completed"
    handle = await open_session(provider)
    engine.hang.set()
    started = time.monotonic()
    closed = await asyncio.wait_for(provider.close_session(handle, execution()), 5)
    assert time.monotonic() - started < 2
    assert closed == ProviderResult("completed", BrowserSession(handle, "closed", "default"))
    assert handle in engine.terminated
    assert handle not in engine.running
    engine.hang.clear()
    await open_session(provider)  # the slot was released
    await provider.shutdown(lifecycle())


# Probe and health


async def test_probe_success_is_ready_and_stops_its_worker_in_the_background() -> None:
    provider, engine, controller = build()
    result = await provider.initialize(lifecycle())
    assert result == ProviderResult("completed", result.value)
    assert result.value is not None
    assert result.value.state == "ready"
    probe = engine.launches[0]
    assert probe.validated_profile == DEFAULT
    assert controller.attaches == ["default", "chrome"]
    assert controller.detached == [probe.worker_handle, probe.worker_handle]
    assert provider.probe_startup_seconds is not None
    assert provider.probe_startup_seconds >= 0
    await provider.shutdown(lifecycle())
    assert probe.worker_handle in engine.terminated


WIN = BrowserProfile("win", "chromium", (1280, 800), timezone="UTC", persona=BrowserPersona(1001, "windows"))
WIN_AGAIN = BrowserProfile("win-again", "chromium", (800, 600), timezone="UTC", persona=BrowserPersona(1001, "windows"))
WINDOWS_UA = CHROME_UA.replace("X11; Linux x86_64", "Windows NT 10.0; Win64; x64")


def persona_aware(profile: BrowserProfile) -> ObservedIdentity:
    """What a persona-capable engine reports: the persona's identity for a persona profile, Chromium's otherwise."""
    if profile.persona is None:
        return honest(profile)
    return ObservedIdentity(
        WINDOWS_UA,
        (("Chromium", "141"), ("Google Chrome", "141"), ("Not?A_Brand", "99")),
        "Windows",
        False,
        navigator_platform="Win32",
        languages=("en-US",),
        time_zone="UTC",
        worker_agrees=True,
    )


async def test_the_probe_launches_once_per_distinct_persona() -> None:
    profiles = {**PROFILES, "win": WIN, "win-again": WIN_AGAIN}
    provider, engine, controller = build(
        controller=FakeController(persona_aware), profiles=profiles, allowed_profiles=list(profiles)
    )
    result = await provider.initialize(lifecycle())
    assert result.value is not None
    assert result.value.state == "ready", result.value.issues
    assert [launch.validated_profile.profile_id for launch in engine.launches] == ["default", "win"]
    default_handle, persona_handle = (launch.worker_handle for launch in engine.launches)
    assert controller.detached == [default_handle, default_handle, persona_handle, persona_handle]
    # The persona's worker is stopped once checked; the default's in the background, as before.
    assert persona_handle in engine.terminated
    await provider.shutdown(lifecycle())
    assert default_handle in engine.terminated


async def test_a_persona_profile_is_checked_by_the_persona_rule() -> None:
    def linux_everywhere(profile: BrowserProfile) -> ObservedIdentity:
        return dataclasses.replace(persona_aware(profile), user_agent=CHROME_UA, platform="Linux")

    profiles = {**PROFILES, "win": WIN}
    provider, engine, _ = build(
        controller=FakeController(linux_everywhere), profiles=profiles, allowed_profiles=list(profiles)
    )
    result = await provider.initialize(lifecycle())
    assert result.value is not None
    assert result.value.state == "unavailable"
    (issue,) = result.value.issues
    assert "win:" in issue.message
    assert "Windows" in issue.message
    await provider.shutdown(lifecycle())
    assert all(launch.worker_handle in engine.terminated for launch in engine.launches)


async def test_probe_launch_deadline_keeps_a_reserve_for_stopping() -> None:
    provider, engine, _ = build()
    context = lifecycle(10)
    await provider.initialize(context)
    assert engine.deadlines[0] == pytest.approx(context.deadline_monotonic - 1.0)
    await provider.shutdown(lifecycle())


async def test_probe_with_no_time_left_is_unavailable_naming_the_deadline() -> None:
    provider, engine, _ = build()
    result = await provider.initialize(lifecycle(0.5))
    assert result.outcome == "failed"
    assert result.value is not None
    assert result.value.state == "unavailable"
    assert len(result.value.issues) == 1
    assert "deadline" in result.value.issues[0].message
    assert not engine.launches


async def test_probe_rejects_a_profile_whose_brands_do_not_follow_its_user_agent() -> None:
    def headless_brands(profile: BrowserProfile) -> ObservedIdentity:
        return ObservedIdentity(
            profile.user_agent or HEADLESS_UA, (("Chromium", "141"), ("HeadlessChrome", "141")), "Linux", False
        )

    provider, engine, _ = build(controller=FakeController(headless_brands))
    result = await provider.initialize(lifecycle())
    assert result.value is not None
    assert result.value.state == "unavailable"
    (issue,) = result.value.issues
    assert "chrome" in issue.message
    assert "HeadlessChrome brand" in issue.message
    assert "default:" not in issue.message
    assert (await provider.health(lifecycle())).state == "unavailable"
    refused = await provider.create_session(request(), execution())
    assert refused.outcome == "failed"
    assert refused.issues[0].code == "provider_unavailable"
    await provider.shutdown(lifecycle())
    assert engine.launches[0].worker_handle in engine.terminated


async def test_probe_rejects_a_user_agent_for_another_engine_version() -> None:
    older = BrowserProfile("chrome", "chromium", (800, 600), user_agent=CHROME_UA.replace("141", "140"))
    provider, _, _ = build(profiles={**PROFILES, "chrome": older})
    result = await provider.initialize(lifecycle())
    assert result.value is not None
    assert result.value.state == "unavailable"
    assert "chrome" in result.value.issues[0].message
    assert "140" in result.value.issues[0].message
    await provider.shutdown(lifecycle())


async def test_probe_launch_failure_is_unavailable_naming_the_step() -> None:
    engine = FakeEngine(result=ProviderResult("failed", None, (Issue("provider_unavailable", "sandbox off"),)))
    provider, _, _ = build(engine)
    result = await provider.initialize(lifecycle())
    assert result.value is not None
    assert result.value.state == "unavailable"
    (issue,) = result.value.issues
    assert "launch" in issue.message
    assert "sandbox off" in issue.message
    await provider.shutdown(lifecycle())


async def test_health_at_capacity_is_degraded() -> None:
    provider, _, _ = await ready(max_sessions=1)
    assert (await provider.health(lifecycle())).state == "ready"
    handle = await open_session(provider)
    health = await provider.health(lifecycle())
    assert health.state == "degraded"
    assert health.issues[0].code == "resource_limit"
    await provider.close_session(handle, execution())
    assert (await provider.health(lifecycle())).state == "ready"


async def test_health_is_unavailable_while_the_executable_does_not_match_its_pin() -> None:
    provider, engine, _ = await ready()
    engine.executable_changed = "the browser executable no longer matches its configured SHA-256"
    health = await provider.health(lifecycle())
    assert health.state == "unavailable"
    assert [(issue.code, issue.message) for issue in health.issues] == [
        ("provider_unavailable", "the browser executable no longer matches its configured SHA-256")
    ]
    engine.executable_changed = None
    assert (await provider.health(lifecycle())).state == "ready"
    await provider.shutdown(lifecycle())


# Private CA

CA_PEM = "-----BEGIN CERTIFICATE-----\nMIIBprivate\n-----END CERTIFICATE-----\n"


async def test_initialize_trusts_the_private_ca_for_every_worker() -> None:
    provider, engine, _ = build(private_ca=lambda: CA_PEM)
    result = await provider.initialize(lifecycle())
    assert result.value is not None
    assert result.value.state == "ready"
    (anchors,) = engine.trusted
    assert len(anchors) == 1
    assert engine.trust_files == [(CA_PEM, 0o600)]
    assert stat.S_IMODE(anchors[0].parent.stat().st_mode) == 0o700
    assert engine.events[:2] == ["trust", "launch"]
    await provider.shutdown(lifecycle())


async def test_without_a_private_ca_nothing_is_trusted_beyond_the_defaults() -> None:
    provider, engine, _ = await ready()
    assert engine.trusted == []
    await provider.shutdown(lifecycle())


@pytest.mark.gate("R-G06")
async def test_an_unusable_private_ca_leaves_the_provider_unavailable() -> None:
    def unreadable() -> str:
        raise SecretUnavailable("the CA bundle 'lab-ca' is not PEM CA certificates")

    provider, engine, _ = build(private_ca=unreadable)
    result = await provider.initialize(lifecycle())
    assert result.outcome == "failed"
    assert result.value is not None
    assert result.value.state == "unavailable"
    (issue,) = result.value.issues
    assert issue.code == "provider_unavailable"
    assert "/browser/private_ca_ref" in issue.message
    assert "'lab-ca'" in issue.message
    assert not engine.launches
    assert engine.trusted == []
    refused = await provider.create_session(request(), execution())
    assert refused.issues[0].code == "provider_unavailable"
    await provider.shutdown(lifecycle())


async def test_shutdown_removes_the_private_ca_file() -> None:
    provider, engine, _ = await ready(private_ca=lambda: CA_PEM)
    (anchors,) = engine.trusted
    assert anchors[0].is_file()
    await provider.shutdown(lifecycle())
    assert not anchors[0].parent.exists()


async def test_shutdown_removes_the_private_ca_file_after_a_failed_probe() -> None:
    engine = FakeEngine(result=ProviderResult("failed", None, (Issue("provider_unavailable", "no launch"),)))
    provider, engine, _ = build(engine, private_ca=lambda: CA_PEM)
    result = await provider.initialize(lifecycle())
    assert result.outcome == "failed"
    (anchors,) = engine.trusted
    assert anchors[0].is_file()
    await provider.shutdown(lifecycle())
    assert not anchors[0].parent.exists()


def test_describe_declares_screenshots() -> None:
    provider, _, _ = build()
    capabilities = {item.capability: item for item in provider.describe().capabilities}
    assert capabilities["browser.screenshot"].limitations == browser_provider.SCREENSHOT_LIMITATIONS
    limitations = " ".join(capabilities["browser.screenshot"].limitations)
    assert "scroll" in limitations
    assert "PNG" in limitations


async def test_screenshot_forwards_for_an_open_session_and_refuses_unknown_ones() -> None:
    provider, _, controller = await ready()
    handle = await open_session(provider)
    request = ScreenshotRequest(handle, "1", "viewport")
    forwarded = await provider.screenshot(request, execution())
    assert forwarded.outcome == "completed"
    assert controller.screenshots == [request]
    unknown = await provider.screenshot(ScreenshotRequest("0" * 32, "1", "viewport"), execution())
    assert (unknown.outcome, unknown.issues[0].code) == ("failed", "not_found")
    assert controller.screenshots == [request]
