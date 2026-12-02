"""Public browser sessions of the core over the real confined Chromium (gates R-G06, R-G11, R-G22).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``). Each runs in the lab of
``test_browser_provider``: a private user and network namespace with an HTTPS
fixture and a sentinel at a private address that must stay untouched.

The browser provider is created from configuration through
``builtin_registry()`` and started by ``ProviderSet``, as the service does, and
the sessions are opened and closed through ``BrowserSessionStore``, the core's
owner of public session IDs. A test reads the provider's handle of a public
session from the store only to find that session's worker; consumers never see
it. No session navigates: these tests cover the lifecycle, not pages.
"""

from __future__ import annotations

import os
import secrets
import signal
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from test_browser_provider import (
    Lab,
    browser_settings,
    in_lab,
    live_members,
    namespace_members,
    registry_config,
    wait_until,
    worker_of,
)

from grenslan.browser.engine import ChromiumEngine
from grenslan.browser.provider import BrowserProvider
from grenslan.config.provider_config import validate_provider_config
from grenslan.providers import contract as pc
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.search.cursors import Owner
from grenslan.service.browser_sessions import BrowserSessionStore, SessionAnswer, browser_limits
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

from browser_fixtures import live_browsers

pytestmark = pytest.mark.browser

PROVIDER = "browser"
LIFETIME_MS = 600_000
# Long enough for the worker to start before the session expires, short enough to wait out.
EXPIRING_MS = 8_000
ENDING_SECONDS = 30.0
APP_A = InvocationContext("app-a", "user-1", "agent-1", "instance-1")
APP_B = InvocationContext("app-b", "user-1", "agent-1", "instance-1")


@dataclass
class Revocable:
    """A ``Reach`` under the test's control: a principal reaches its owners until it is revoked."""

    revoked: set[object] = field(default_factory=set)
    callbacks: list[Callable[[], None]] = field(default_factory=list)

    def still_reaches(self, principal: object, owner: Owner, tool: str) -> bool:
        return principal not in self.revoked

    def on_replace(self, callback: Callable[[], None]) -> None:
        self.callbacks.append(callback)

    def revoke(self, principal: object) -> None:
        self.revoked.add(principal)
        for callback in self.callbacks:
            callback()


@dataclass
class Service:
    """The started browser provider, the store over it and every engine launch made after startup."""

    providers: ProviderSet
    store: BrowserSessionStore
    provider: BrowserProvider
    launched: list[str]

    @property
    def engine(self) -> ChromiumEngine:
        return self.provider._engine

    async def create(self, context: InvocationContext, principal: object = None) -> SessionAnswer:
        request = pc.BrowserSessionRequest(self.provider.profile_selection(None), LIFETIME_MS, transient=False)
        return await self.store.create(invocation(context, "browser_session_create", principal), PROVIDER, request)

    async def open(self, context: InvocationContext, principal: object = None) -> str:
        answer = await self.create(context, principal)
        assert answer.outcome == "completed", answer.issues
        assert answer.session is not None
        assert answer.session.state == "open"
        return answer.session.session_id

    async def close(self, context: InvocationContext, session_id: str) -> dict[str, Any]:
        return wire(await self.store.close(invocation(context, "browser_session_close"), session_id))

    def handle(self, session_id: str) -> str:
        session = self.store._live.get(session_id)
        assert session is not None, "the session ended before its handle was read; it was opened too slowly"
        assert session.handle is not None
        return session.handle

    def worker(self, session_id: str) -> Worker:
        worker = worker_of(self.engine, self.handle(session_id))
        assert worker.pid_namespace is not None
        assert worker.process_group is not None
        assert worker.browser_process_group is not None
        return Worker(
            worker.worker_id,
            worker.pid_namespace,
            worker.process_group,
            worker.browser_process_group,
            str(worker.directory),
        )


@dataclass(frozen=True)
class Worker:
    """What identifies a session's worker from outside, recorded while it runs."""

    worker_id: str
    namespace: str
    process_group: int
    browser_process_group: int
    directory: str

    def running(self) -> bool:
        return bool(namespace_members(self.namespace))

    def gone(self) -> bool:
        return (
            not namespace_members(self.namespace)
            and not live_members(self.process_group)
            and not live_members(self.browser_process_group)
        )


def invocation(context: InvocationContext, tool: str, principal: object = None) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8), tool=tool, arguments={}, context=context, principal=principal
    )


def wire(answer: SessionAnswer) -> dict[str, Any]:
    """An answer as plain data that crosses the lab's process boundary."""
    return {
        "outcome": answer.outcome,
        "state": None if answer.session is None else answer.session.state,
        "issues": [issue.to_wire() for issue in answer.issues],
    }


@asynccontextmanager
async def service(
    lab: Lab, *, lifetime_ms: int = LIFETIME_MS, max_sessions: int = 2, reach: Revocable | None = None
) -> AsyncIterator[Service]:
    """The configured browser provider started by ``ProviderSet``, with a session store over it.

    Every engine launch after startup is recorded by its handle; the startup probe's own launch is not.
    """
    data = registry_config()
    settings = browser_settings(allowed=["desktop"], max_sessions=max_sessions)
    data["providers"][PROVIDER]["browser"] = {**settings, "session_lifetime_ms": lifetime_ms}
    registry = builtin_registry()
    config = validate_provider_config(data, registry.specs())
    providers = await ProviderSet.start(config, registry, resolver=lab.resolver)
    try:
        assert providers.state(PROVIDER) == "ready", providers.health(PROVIDER).issues
        provider = providers.provider(PROVIDER)
        assert isinstance(provider, BrowserProvider)
        launched: list[str] = []
        launch = provider._engine.launch

        async def counted(request: Any, context: pc.ProviderExecutionContext) -> Any:
            launched.append(request.worker_handle)
            return await launch(request, context)

        provider._engine.launch = counted  # type: ignore[method-assign]
        store = BrowserSessionStore(providers, browser_limits(config), reach=reach)
        try:
            yield Service(providers, store, provider, launched)
        finally:
            await store.shutdown()
    finally:
        await providers.shutdown()


@pytest.mark.gate("R-G06")
def test_create_and_close_a_real_chromium_session() -> None:
    """A created session runs its own Chromium worker under an opaque public ID; closing it stops the worker.

    The public ID does not contain the provider's handle, the close is completed with state ``closed``, a repeated
    close answers the same, and the worker's processes and directory are gone.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab) as running:
            session_id = await running.open(APP_A)
            handle = running.handle(session_id)
            worker = running.worker(session_id)
            was_running = worker.running()
            closed = await running.close(APP_A, session_id)
            again = await running.close(APP_A, session_id)
            gone = await wait_until(worker.gone, ENDING_SECONDS)
            return {
                "session_id": session_id,
                "handle": handle,
                "was_running": was_running,
                "closed": closed,
                "again": again,
                "gone": gone,
                "directory_left": os.path.exists(worker.directory),
                "launched": list(running.launched),
                "provider_holds": list(running.provider._sessions),
            }

    result = in_lab(scenario)
    assert result["session_id"].startswith("bs_")
    assert result["handle"] not in result["session_id"]
    assert result["was_running"] is True
    assert result["closed"] == {"outcome": "completed", "state": "closed", "issues": []}
    assert result["again"] == result["closed"]
    assert result["gone"] is True
    assert result["directory_left"] is False
    assert result["launched"] == [result["handle"]]
    assert result["provider_holds"] == []


@pytest.mark.gate("R-G06", "R-G22")
def test_a_real_session_expires_and_its_worker_stops() -> None:
    """At its lifetime the core ends the session: its worker stops, and a later close reports ``expired``.

    The session is not relaunched.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, lifetime_ms=EXPIRING_MS) as running:
            session_id = await running.open(APP_A)
            # Read at once: the session may already be ending on a slow host.
            handle = running.handle(session_id)
            worker = running.worker(session_id)
            ended = await wait_until(lambda: session_id not in running.store._live, EXPIRING_MS / 1000 + ENDING_SECONDS)
            gone = await wait_until(worker.gone, ENDING_SECONDS)
            closed = await running.close(APP_A, session_id)
            return {
                "handle": handle,
                "ended": ended,
                "gone": gone,
                "directory_left": os.path.exists(worker.directory),
                "closed": closed,
                "launched": list(running.launched),
            }

    result = in_lab(scenario)
    assert result["ended"] is True
    assert result["gone"] is True
    assert result["directory_left"] is False
    assert result["closed"] == {"outcome": "completed", "state": "expired", "issues": []}
    assert result["launched"] == [result["handle"]]


@pytest.mark.gate("R-G11")
def test_sessions_of_identical_agents_in_two_applications_use_separate_workers() -> None:
    """Two applications whose user, agent and instance names are identical get separate workers.

    The sessions have different public IDs, provider handles, workers, PID namespaces, process groups and
    directories. Neither application can close the other's session: the attempt is ``not_found`` and the other
    worker keeps running until its owner closes it.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab) as running:
            first = await running.open(APP_A)
            second = await running.open(APP_B)
            handles = [running.handle(first), running.handle(second)]
            workers = [running.worker(first), running.worker(second)]
            crossed = await running.close(APP_B, first)
            first_still_running = workers[0].running()
            closed = [await running.close(APP_A, first), await running.close(APP_B, second)]
            gone = await wait_until(lambda: all(worker.gone() for worker in workers), ENDING_SECONDS)
            return {
                "ids": [first, second],
                "handles": handles,
                "workers": workers,
                "crossed": crossed,
                "first_still_running": first_still_running,
                "closed": closed,
                "gone": gone,
            }

    result = in_lab(scenario)
    first, second = result["workers"]
    assert result["ids"][0] != result["ids"][1]
    assert result["handles"][0] != result["handles"][1]
    assert first.worker_id != second.worker_id
    assert first.namespace != second.namespace
    assert {first.process_group, first.browser_process_group}.isdisjoint(
        {second.process_group, second.browser_process_group}
    )
    assert first.directory != second.directory
    assert result["crossed"] == {
        "outcome": "failed",
        "state": None,
        "issues": [
            {
                "code": "not_found",
                "message": "no browser session with this ID is available to this context",
                "retryable": False,
            }
        ],
    }
    assert result["first_still_running"] is True
    assert result["closed"] == [{"outcome": "completed", "state": "closed", "issues": []}] * 2
    assert result["gone"] is True


@pytest.mark.gate("R-G22")
def test_a_killed_browser_is_reported_interrupted_and_not_recreated() -> None:
    """A session whose Chromium is killed from outside is closed with an ``interrupted`` issue, never relaunched.

    Only the worker's own browser process group is signalled. The engine launched once for the session, no new
    browser process appears, the worker's PID namespace empties and a repeated close answers the same.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab) as running:
            session_id = await running.open(APP_A)
            handle = running.handle(session_id)
            worker = running.worker(session_id)
            # Signal only the worker's own browser group: never group 0 or 1, the worker's group or the test's.
            assert worker.browser_process_group > 1
            assert worker.browser_process_group != worker.process_group
            assert worker.browser_process_group != os.getpgrp()
            before = set(live_browsers())
            os.killpg(worker.browser_process_group, signal.SIGKILL)
            lost = await wait_until(lambda: handle not in running.provider._sessions, ENDING_SECONDS)
            closed = await running.close(APP_A, session_id)
            again = await running.close(APP_A, session_id)
            gone = await wait_until(worker.gone, ENDING_SECONDS)
            return {
                "handle": handle,
                "lost": lost,
                "closed": closed,
                "again": again,
                "gone": gone,
                "relaunched": sorted(set(live_browsers()) - before),
                "launched": list(running.launched),
                "engine_holds": list(running.engine._sessions),
            }

    result = in_lab(scenario)
    assert result["lost"] is True
    assert result["closed"] == {
        "outcome": "completed",
        "state": "closed",
        "issues": [
            {
                "code": "interrupted",
                "message": "the session's browser had already ended; it was not replaced",
                "retryable": False,
            }
        ],
    }
    assert result["again"] == result["closed"]
    assert result["gone"] is True
    assert result["relaunched"] == []
    assert result["launched"] == [result["handle"]]
    assert result["engine_holds"] == []


@pytest.mark.gate("R-G22")
def test_store_shutdown_stops_every_worker() -> None:
    """Shutting the store down stops the worker of every open session and refuses new sessions.

    A create after shutdown is ``provider_unavailable`` and launches nothing; each owner's close then reports its
    session ``closed``.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab) as running:
            first = await running.open(APP_A)
            second = await running.open(APP_B)
            workers = [running.worker(first), running.worker(second)]
            launched_before = len(running.launched)
            await running.store.shutdown()
            stopped = [worker.gone() for worker in workers]
            refused = wire(await running.create(APP_A))
            closed = [await running.close(APP_A, first), await running.close(APP_B, second)]
            return {
                "stopped": stopped,
                "directories_left": [os.path.exists(worker.directory) for worker in workers],
                "live": list(running.store._live),
                "provider_holds": list(running.provider._sessions),
                "refused": refused,
                "launched_after": len(running.launched) - launched_before,
                "closed": closed,
            }

    result = in_lab(scenario)
    assert result["stopped"] == [True, True]
    assert result["directories_left"] == [False, False]
    assert result["live"] == []
    assert result["provider_holds"] == []
    assert result["refused"]["outcome"] == "failed"
    assert [issue["code"] for issue in result["refused"]["issues"]] == ["provider_unavailable"]
    assert result["launched_after"] == 0
    assert result["closed"] == [{"outcome": "completed", "state": "closed", "issues": []}] * 2


@pytest.mark.gate("R-G22")
def test_revoking_a_credential_stops_only_its_sessions_workers() -> None:
    """A session no current authority reaches is closed at once; its ID reads as ``not_found`` even to its owner.

    The session of a principal that still has authority keeps its worker running.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        reach = Revocable()
        async with service(lab, reach=reach) as running:
            revoked = await running.open(APP_A, principal="credential-a")
            kept = await running.open(APP_B, principal="credential-b")
            workers = [running.worker(revoked), running.worker(kept)]
            reach.revoke("credential-a")
            gone = await wait_until(workers[0].gone, ENDING_SECONDS)
            kept_running = workers[1].running()
            closed = [await running.close(APP_A, revoked), await running.close(APP_B, kept)]
            return {"gone": gone, "kept_running": kept_running, "closed": closed}

    result = in_lab(scenario)
    assert result["gone"] is True
    assert result["kept_running"] is True
    assert result["closed"][0]["outcome"] == "failed"
    assert [issue["code"] for issue in result["closed"][0]["issues"]] == ["not_found"]
    assert result["closed"][1] == {"outcome": "completed", "state": "closed", "issues": []}
