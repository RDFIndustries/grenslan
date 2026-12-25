"""Public browser sessions of the core over the real confined Chromium (gates R-G06, R-G07, R-G11, R-G19, R-G22).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``). Each runs in the lab of
``test_browser_provider``: a private user and network namespace with an HTTPS
fixture and a sentinel at a private address that must stay untouched.

The browser provider is created from configuration through
``builtin_registry()`` and started by ``ProviderSet``, as the service does, and
the sessions are opened and closed through ``BrowserSessionStore``, the core's
owner of public session IDs. A test reads the provider's handle of a public
session from the store only to find that session's worker; consumers never see
it.

The navigating tests configure the provider with the lab's CA as its approved
private CA (``browser.private_ca_ref``) and a scope admitting the lab's HTTPS
origin, and navigate through ``BrowserNavigateHandler``, as ``browser_navigate``
does. A page reports what it sees in its title, which the navigation returns,
once it has added an element with the ID ``done``.

The observing tests read a page through ``BrowserObserveHandler``, as
``browser_observe`` does, into an ``ArtifactStore`` of the service's
configuration, and fetch its DOM and screenshot through ``ArtifactGetHandler``,
as ``artifact_get`` does. Element IDs are looked up through the store's
``element_handle``, the core's only lookup of them until a public tool takes
one.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import resource
import secrets
import signal
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from test_browser_provider import (
    FORBIDDEN,
    ORIGIN,
    PORT,
    Lab,
    browser_settings,
    in_lab,
    lab_secrets,
    live_members,
    namespace_members,
    registry_config,
    wait_until,
    worker_of,
)

from grenslan.browser.controller import CDP_CLEANUP_S
from grenslan.browser.engine import ChromiumEngine
from grenslan.browser.provider import BrowserProvider
from grenslan.browser.remote import RemoteController
from grenslan.browser.worker import WorkerSettings
from grenslan.config.provider_config import ProviderConfig, validate_provider_config
from grenslan.providers import contract as pc
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.status import UNDETERMINED_MESSAGE
from grenslan.search.cursors import Owner
from grenslan.service.artifact_tools import ArtifactGetHandler
from grenslan.service.artifacts import ArtifactSettings, ArtifactStore
from grenslan.service.browser_sessions import BrowserSessionStore, SessionAnswer, browser_limits
from grenslan.service.browser_tools import BrowserNavigateHandler, BrowserObserveHandler
from grenslan.service.budget import ByteBudget
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import CancelReason

from browser_fixtures import HostedSide, hosted_worker, live_browsers, png_size, refusal_log

# The one issue of an observation of a page without frames or an open shadow root, whose own parts all answered:
# closed shadow roots cannot be located with bounded CDP replies, so whether the page has any is undetermined.
UNDETERMINED_ISSUE = ("unsupported_capability", UNDETERMINED_MESSAGE)


def issues_of(answer: dict[str, Any]) -> list[tuple[str, str]]:
    return [(issue["code"], issue["message"]) for issue in answer["issues"]]


pytestmark = pytest.mark.browser

PROVIDER = "browser"
LIFETIME_MS = 600_000
# Long enough for the worker to start before the session expires, short enough to wait out.
EXPIRING_MS = 8_000
ENDING_SECONDS = 30.0
APP_A = InvocationContext("app-a", "user-1", "agent-1", "instance-1")
APP_B = InvocationContext("app-b", "user-1", "agent-1", "instance-1")
# The authenticated credential an observe is made with.
PRINCIPAL = "credential"
DONE = "#done"
# Sets a cookie, a localStorage entry and an IndexedDB record for the lab's origin.
STORE = b"""<!doctype html><title>storing</title><body><script>
(async () => {
  document.cookie = 'grenslan=kept; Max-Age=3600; Secure; SameSite=Lax';
  localStorage.setItem('grenslan', 'kept');
  await new Promise((resolve, reject) => {
    const opened = indexedDB.open('grenslan', 1);
    opened.onupgradeneeded = () => opened.result.createObjectStore('kept');
    opened.onerror = () => reject(opened.error);
    opened.onsuccess = () => {
      const transaction = opened.result.transaction('kept', 'readwrite');
      transaction.objectStore('kept').put('kept', 'grenslan');
      transaction.oncomplete = () => { opened.result.close(); resolve(); };
      transaction.onerror = () => reject(transaction.error);
    };
  });
  document.title = JSON.stringify({stored: true});
})().catch((error) => { document.title = JSON.stringify({stored: false, error: String(error)}); })
  .finally(() => { const done = document.createElement('p'); done.id = 'done'; document.body.appendChild(done); });
</script></body>"""
# Reports the cookie, localStorage entry and IndexedDB databases and record its origin holds.
LOOK = b"""<!doctype html><title>looking</title><body><script>
(async () => {
  const databases = (await indexedDB.databases()).map((database) => database.name).sort();
  let kept = null;
  if (databases.includes('grenslan')) {
    kept = await new Promise((resolve, reject) => {
      const opened = indexedDB.open('grenslan');
      opened.onerror = () => reject(opened.error);
      opened.onsuccess = () => {
        const read = opened.result.transaction('kept').objectStore('kept').get('grenslan');
        read.onsuccess = () => { opened.result.close(); resolve(read.result ?? null); };
        read.onerror = () => reject(read.error);
      };
    });
  }
  document.title = JSON.stringify({
    cookie: document.cookie, stored: localStorage.getItem('grenslan'), databases, kept,
  });
})().catch((error) => { document.title = JSON.stringify({error: String(error)}); })
  .finally(() => { const done = document.createElement('p'); done.id = 'done'; document.body.appendChild(done); });
</script></body>"""
SEES_NOTHING: dict[str, Any] = {"cookie": "", "stored": None, "databases": [], "kept": None}
SEES_ITS_OWN: dict[str, Any] = {"cookie": "grenslan=kept", "stored": "kept", "databases": ["grenslan"], "kept": "kept"}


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
    config: ProviderConfig
    launched: list[str]
    navigated: list[str]
    """Every URL the provider was asked to navigate to."""
    artifacts: ArtifactStore

    @property
    def engine(self) -> ChromiumEngine:
        return self.provider._engine

    @property
    def hosted(self) -> HostedSide:
        """The page-side state of sessions started with ``service(..., hosted=True)``."""
        controller = self.provider._controller
        assert isinstance(controller, RemoteController)
        return HostedSide(controller, self.engine)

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

    async def navigate(
        self, context: InvocationContext, session_id: str, url: str, selector: str | None = DONE
    ) -> dict[str, Any]:
        """``browser_navigate`` through its handler; with a selector, readiness waits for that element."""
        arguments: dict[str, Any] = {"browser_session_id": session_id, "url": url}
        if selector is not None:
            arguments |= {"wait_until": "selector", "selector": selector}
        handler = BrowserNavigateHandler(self.store, self.config)
        assert handler.semantic_issues(arguments) == ()
        outcome = await handler(invocation(context, "browser_navigate", arguments=arguments))
        return {
            "status": outcome.status.value,
            "page": None if outcome.result is None else dict(outcome.result["page"]),
            "issues": [issue.to_wire() for issue in outcome.issues],
        }

    async def seen(self, context: InvocationContext, session_id: str, url: str) -> dict[str, Any]:
        """What the page at ``url`` reports in its title once it is done."""
        answer = await self.navigate(context, session_id, url)
        assert answer["status"] == "completed", answer
        seen: dict[str, Any] = json.loads(answer["page"]["title"])
        return seen

    async def observe(
        self,
        context: InvocationContext,
        session_id: str,
        include: tuple[str, ...] | None = None,
        max_chars: int | None = None,
    ) -> dict[str, Any]:
        """``browser_observe`` through its handler, as plain data.

        The call carries a principal, as an authenticated request does, since artifacts are published only for one.
        """
        arguments: dict[str, Any] = {"browser_session_id": session_id}
        if include is not None:
            arguments["include"] = list(include)
        if max_chars is not None:
            arguments["max_chars"] = max_chars
        handler = BrowserObserveHandler(self.store, self.config.data["limits"])
        assert handler.semantic_issues(arguments) == ()
        outcome = await handler(invocation(context, "browser_observe", PRINCIPAL, arguments))
        return {
            "status": outcome.status.value,
            "result": None if outcome.result is None else json.loads(json.dumps(outcome.result)),
            "issues": [issue.to_wire() for issue in outcome.issues],
        }

    async def artifact_bytes(self, context: InvocationContext, uri: str) -> dict[str, Any]:
        """``artifact_get`` of ``uri`` delivered inline through its handler, with the bytes and capture it returned."""
        arguments = {"artifact_uri": uri, "delivery": "inline"}
        handler = ArtifactGetHandler(self.artifacts, self.config.data["limits"])
        outcome = await handler(invocation(context, "artifact_get", arguments=arguments))
        data: bytes | None = None
        if outcome.result is not None and outcome.result.get("content"):
            (item,) = outcome.result["content"]
            data = item["text"].encode() if "text" in item else base64.b64decode(item["inline_base64"])
        return {
            "status": outcome.status.value,
            "issues": [issue.to_wire() for issue in outcome.issues],
            "artifact": None if outcome.result is None else json.loads(json.dumps(outcome.result["artifact"])),
            "capture": None if outcome.result is None else json.loads(json.dumps(outcome.result.get("capture"))),
            "data": data,
        }

    def element(self, context: InvocationContext, session_id: str, page_state_id: str, element_id: str) -> Any:
        """The core's lookup of an element ID: the provider handle, or the issue's wire form."""
        found = self.store.element_handle(
            invocation(context, "browser_interact"), session_id, page_state_id, element_id
        )
        return found if isinstance(found, str) else found.to_wire()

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


def invocation(
    context: InvocationContext, tool: str, principal: object = None, arguments: dict[str, Any] | None = None
) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8),
        tool=tool,
        arguments=arguments or {},
        context=context,
        principal=principal,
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
    lab: Lab,
    *,
    lifetime_ms: int = LIFETIME_MS,
    max_sessions: int = 2,
    reach: Revocable | None = None,
    navigable: bool = False,
    public_web: bool = True,
    fetchable: Callable[[InvocationContext], bool] = lambda _: True,
    may_authenticate: Callable[[InvocationContext], bool] | None = None,
    configure: Callable[[dict[str, Any]], None] | None = None,
    hosted: bool = False,
) -> AsyncIterator[Service]:
    """The configured browser provider started by ``ProviderSet``, with a session store over it.

    ``hosted`` runs the controller host of each session's worker in the test process (``HostedWorker``), so that
    ``Service.hosted`` can read a session's page; the provider's own probe has run confined by then.

    The store publishes observed DOMs and screenshots into an artifact store of the configuration's ``cache``
    settings; ``fetchable`` says which contexts may ``artifact_get``, and ``may_authenticate`` which may supply and
    type user logins.

    The provider's scope admits the public web when ``public_web`` is set. A ``navigable`` provider also trusts the
    lab's CA through ``browser.private_ca_ref`` and its scope admits the lab's HTTPS origin. Every engine launch after
    startup is recorded by its handle, and every navigation the provider is asked for by its URL; the startup probe's
    own launch is not recorded. ``configure`` may change the configuration data last, before it is validated.
    """
    data = registry_config()
    settings = browser_settings(allowed=["desktop"], max_sessions=max_sessions)
    data["providers"][PROVIDER]["browser"] = {**settings, "session_lifetime_ms": lifetime_ms}
    data["network_scopes"]["browser_web"]["public_web"] = public_web
    async with AsyncExitStack() as stack:
        secrets_store = None
        if navigable:
            data["providers"][PROVIDER]["browser"]["private_ca_ref"] = "lab-ca"
            data["network_scopes"]["browser_web"]["destinations"] = [
                {"scheme": "https", "host": "allowed.test", "port": PORT}
            ]
            work = stack.enter_context(tempfile.TemporaryDirectory(prefix="grenslan-ca-secrets-"))
            secrets_store = lab_secrets(lab, Path(work))
        if configure is not None:
            configure(data)
        registry = builtin_registry()
        config = validate_provider_config(data, registry.specs())
        providers = await ProviderSet.start(config, registry, secrets=secrets_store, resolver=lab.resolver)
        stack.push_async_callback(providers.shutdown)
        assert providers.state(PROVIDER) == "ready", providers.health(PROVIDER).issues
        provider = providers.provider(PROVIDER)
        assert isinstance(provider, BrowserProvider)
        launched: list[str] = []
        navigated: list[str] = []
        launch = provider._engine.launch
        navigate = provider.navigate

        async def counted(request: Any, context: pc.ProviderExecutionContext) -> Any:
            launched.append(request.worker_handle)
            return await launch(request, context)

        async def recorded(request: pc.Navigation, context: pc.ProviderExecutionContext) -> Any:
            navigated.append(request.url)
            return await navigate(request, context)

        if hosted:
            provider._engine._worker_factory = hosted_worker
        provider._engine.launch = counted  # type: ignore[method-assign]
        provider.navigate = recorded  # type: ignore[method-assign]
        settings_of_artifacts = ArtifactSettings.from_cache(config.data["cache"])
        artifact_root = stack.enter_context(tempfile.TemporaryDirectory(prefix="grenslan-artifacts-"))
        artifacts = ArtifactStore(
            ByteBudget(settings_of_artifacts.max_bytes),
            settings_of_artifacts,
            fetchable=fetchable,
            root=Path(artifact_root),
        )
        # Pushed before the session store's shutdown, so it runs after it.
        stack.push_async_callback(artifacts.shutdown, drain_seconds=0)
        store = BrowserSessionStore(
            providers, browser_limits(config), reach=reach, artifacts=artifacts, may_authenticate=may_authenticate
        )
        stack.push_async_callback(store.shutdown)
        yield Service(providers, store, provider, config, launched, navigated, artifacts)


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

    Only the worker's own browser process group is signaled. The engine launched once for the session, no new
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


# Navigation through the public tool path, and isolation of the pages' state


def namespaces_of(worker: Worker, kind: str) -> set[str]:
    """The ``kind`` namespaces (``mnt``, ``net``) of the processes in ``worker``'s PID namespace."""
    found = set()
    for pid in namespace_members(worker.namespace):
        try:
            found.add(os.readlink(f"/proc/{pid}/ns/{kind}"))
        except OSError:
            continue
    return found


@pytest.mark.gate("R-G06")
def test_navigate_a_real_session_end_to_end() -> None:
    """``browser_navigate`` loads a page of the lab, trusted through the provider's private CA, in a public session.

    The answer is completed with a new ``ps_`` page-state ID, the session's public ID, the final URL and the
    title; a second navigate mints another page-state ID. The page answer never carries the provider's handle.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/hello", b"<!doctype html><title>hello</title><p>Hello</p>")
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            first = await running.navigate(APP_A, session_id, url, selector=None)
            second = await running.navigate(APP_A, session_id, url, selector=None)
            closed = await running.close(APP_A, session_id)
            return {
                "session_id": session_id,
                "handle": running.launched[0],
                "first": first,
                "second": second,
                "closed": closed,
                "seen": lab.count("/hello"),
            }

    result = in_lab(scenario)
    first, second = result["first"], result["second"]
    assert (first["status"], first["issues"]) == ("completed", [])
    page = first["page"]
    assert page["page_state_id"].startswith("ps_")
    assert page["browser_session_id"] == result["session_id"]
    assert (page["url"], page["title"], page["complete"]) == (f"{ORIGIN}/hello", "hello", True)
    assert page["observed_at"].endswith("Z")
    assert second["status"] == "completed"
    assert second["page"]["page_state_id"].startswith("ps_")
    assert second["page"]["page_state_id"] != page["page_state_id"]
    assert result["handle"] not in json.dumps([first, second])
    assert result["seen"] == 2
    assert result["closed"] == {"outcome": "completed", "state": "closed", "issues": []}


@pytest.mark.gate("R-G06")
def test_navigate_maps_a_page_s_final_status_to_its_issue() -> None:
    """``browser_navigate`` maps the final HTTP status of the page it loads by the table of TC-062: the page is
    returned ``partial`` with that issue, never ``completed``; a 429's Retry-After is carried as ``retry_after_ms``,
    and nothing is reloaded."""

    pages = {
        "/status-401": (401, "unauthorized", "the page answered HTTP 401, which restricts access", None),
        "/status-403": (403, "access_restricted", "the page answered HTTP 403, which restricts access", None),
        "/status-404": (404, "retrieval_failed", "the page answered HTTP 404", None),
        "/status-429": (429, "rate_limited", "the source is limiting the rate of requests", 120_000),
        "/status-503": (503, "retrieval_failed", "the page answered HTTP 503", None),
    }

    async def scenario(lab: Lab) -> dict[str, Any]:
        page_type = [("Content-Type", "text/html; charset=utf-8")]
        for path, (status, _, _, _) in pages.items():
            headers = [*page_type, ("Retry-After", "120")] if status == 429 else page_type
            lab.server.routes.responses[path] = (status, headers, f"<!doctype html><title>{status}</title>".encode())
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            answers = {
                path: await running.navigate(APP_A, session_id, f"{ORIGIN}{path}", selector=None) for path in pages
            }
            await running.close(APP_A, session_id)
            return {"answers": answers, "requests": {path: lab.count(path) for path in pages}}

    result = in_lab(scenario)
    for path, (status, code, message, retry_after_ms) in pages.items():
        answer = result["answers"][path]
        assert answer["status"] == "partial", (path, answer)
        assert answer["page"] is not None
        assert (answer["page"]["url"], answer["page"]["title"]) == (f"{ORIGIN}{path}", str(status))
        (issue,) = answer["issues"]
        assert (issue["code"], issue["message"]) == (code, message), (path, issue)
        assert issue.get("retry_after_ms") == retry_after_ms, (path, issue)
        assert issue["retryable"] is (status in (429, 503)), (path, issue)
    # browser_navigate never retries.
    assert result["requests"] == dict.fromkeys(pages, 1)


@pytest.mark.gate("R-G06")
def test_an_error_status_without_a_body_keeps_its_status_and_reads_as_an_empty_page() -> None:
    """An error response with no body, in place of which the browser shows an error page of its own, is returned
    as a page with no title and the issue of its status, and a 429's Retry-After is carried; the observation that
    follows is of an empty page at the response's address, never of the browser's error page."""

    pages = {
        "/empty-404": (404, "retrieval_failed", "the page answered HTTP 404", None),
        "/empty-429": (429, "rate_limited", "the source is limiting the rate of requests", 120_000),
    }

    async def scenario(lab: Lab) -> dict[str, Any]:
        page_type = [("Content-Type", "text/html; charset=utf-8")]
        for path, (status, _, _, _) in pages.items():
            headers = [*page_type, ("Retry-After", "120")] if status == 429 else page_type
            lab.server.routes.responses[path] = (status, headers, b"")
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            answers = {}
            observed = {}
            for path in pages:
                answers[path] = await running.navigate(APP_A, session_id, f"{ORIGIN}{path}", selector=None)
                observed[path] = await running.observe(APP_A, session_id, include=("text", "links", "elements"))
            await running.close(APP_A, session_id)
            return {"answers": answers, "observed": observed, "requests": {path: lab.count(path) for path in pages}}

    result = in_lab(scenario)
    for path, (_, code, message, retry_after_ms) in pages.items():
        answer = result["answers"][path]
        assert answer["status"] == "partial", (path, answer)
        assert answer["page"] is not None
        assert answer["page"]["url"] == f"{ORIGIN}{path}"
        assert not answer["page"].get("title"), (path, answer)
        (issue,) = answer["issues"]
        assert (issue["code"], issue["message"]) == (code, message), (path, issue)
        assert issue.get("retry_after_ms") == retry_after_ms, (path, issue)
        observed = result["observed"][path]
        assert observed["status"] == "completed", (path, observed)
        assert observed["result"]["page"]["url"] == f"{ORIGIN}{path}"
        assert not observed["result"].get("text"), (path, observed)
        assert not observed["result"].get("links"), (path, observed)
        assert not observed["result"].get("elements"), (path, observed)
    assert result["requests"] == dict.fromkeys(pages, 1)


@pytest.mark.gate("R-G11")
def test_sessions_of_one_context_share_no_cookies_or_storage() -> None:
    """A cookie, localStorage entry and IndexedDB record a page sets in one session are absent from another session
    of the same context at the same origin.

    As a positive control the first session sees its own state and sends its cookie; the second session's page sees
    no cookie, entry, database or record, and its request carries no cookie.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            first = await running.open(APP_A)
            second = await running.open(APP_A)
            stored = await running.seen(APP_A, first, lab.page("/a/store", STORE))
            seen_by_first = await running.seen(APP_A, first, lab.page("/a/look", LOOK))
            seen_by_second = await running.seen(APP_A, second, lab.page("/b/look", LOOK))
            return {
                "stored": stored,
                "seen_by_first": seen_by_first,
                "cookie_from_first": lab.headers("/a/look").get("cookie"),
                "seen_by_second": seen_by_second,
                "cookie_from_second": lab.headers("/b/look").get("cookie"),
            }

    result = in_lab(scenario)
    assert result["stored"] == {"stored": True}
    assert result["seen_by_first"] == SEES_ITS_OWN
    assert result["cookie_from_first"] == "grenslan=kept"
    assert result["seen_by_second"] == SEES_NOTHING
    assert result["cookie_from_second"] is None


@pytest.mark.gate("R-G11")
def test_sessions_of_different_contexts_share_no_cookies_or_storage() -> None:
    """State a page sets in one application's session is absent from a session of another application whose user,
    agent and instance names are identical, at the same origin.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            first = await running.open(APP_A)
            second = await running.open(APP_B)
            stored = await running.seen(APP_A, first, lab.page("/a/store", STORE))
            seen_by_first = await running.seen(APP_A, first, lab.page("/a/look", LOOK))
            seen_by_second = await running.seen(APP_B, second, lab.page("/b/look", LOOK))
            crossed = await running.navigate(APP_B, first, lab.page("/b/crossed", LOOK))
            return {
                "stored": stored,
                "seen_by_first": seen_by_first,
                "seen_by_second": seen_by_second,
                "cookie_from_second": lab.headers("/b/look").get("cookie"),
                "crossed": crossed,
                "crossed_seen": lab.count("/b/crossed"),
            }

    result = in_lab(scenario)
    assert result["stored"] == {"stored": True}
    assert result["seen_by_first"] == SEES_ITS_OWN
    assert result["seen_by_second"] == SEES_NOTHING
    assert result["cookie_from_second"] is None
    # The other application cannot drive the first session at all.
    assert result["crossed"]["status"] == "failed"
    assert [issue["code"] for issue in result["crossed"]["issues"]] == ["not_found"]
    assert result["crossed_seen"] == 0


@pytest.mark.gate("R-G11")
def test_separate_sessions_run_in_separate_workers() -> None:
    """Two sessions of one context run in workers with distinct launcher PIDs, PID, mount and network namespaces and
    private directories, none of them the test process's own.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            first = await running.open(APP_A)
            second = await running.open(APP_A)
            # A page gives each worker a renderer as well as its browser.
            for session_id in (first, second):
                answer = await running.navigate(APP_A, session_id, lab.page("/plain"), selector=None)
                assert answer["status"] == "completed", answer
            workers = [running.worker(first), running.worker(second)]
            return {
                "workers": workers,
                "mounts": [namespaces_of(worker, "mnt") for worker in workers],
                "networks": [namespaces_of(worker, "net") for worker in workers],
                "own": {kind: os.readlink(f"/proc/self/ns/{kind}") for kind in ("pid", "mnt", "net")},
            }

    result = in_lab(scenario)
    first, second = result["workers"]
    assert first.worker_id != second.worker_id
    assert first.process_group != second.process_group
    assert first.namespace != second.namespace
    assert result["own"]["pid"] not in {first.namespace, second.namespace}
    assert first.directory != second.directory
    mounts, networks = result["mounts"], result["networks"]
    assert all(mounts), mounts
    assert all(networks), networks
    assert mounts[0].isdisjoint(mounts[1])
    assert networks[0].isdisjoint(networks[1])
    assert result["own"]["mnt"] not in mounts[0] | mounts[1]
    assert result["own"]["net"] not in networks[0] | networks[1]


@pytest.mark.gate("R-G11")
def test_a_closed_session_s_state_is_gone() -> None:
    """After a session that stored a cookie, localStorage entry and IndexedDB record is closed, a new session of the
    same context at the same origin sees none of them, and its request carries no cookie.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            first = await running.open(APP_A)
            stored = await running.seen(APP_A, first, lab.page("/a/store", STORE))
            seen_before_close = await running.seen(APP_A, first, lab.page("/a/look", LOOK))
            directory = running.worker(first).directory
            closed = await running.close(APP_A, first)
            later = await running.open(APP_A)
            seen_later = await running.seen(APP_A, later, lab.page("/later/look", LOOK))
            return {
                "stored": stored,
                "seen_before_close": seen_before_close,
                "closed": closed,
                "directory_left": os.path.exists(directory),
                "seen_later": seen_later,
                "cookie_later": lab.headers("/later/look").get("cookie"),
            }

    result = in_lab(scenario)
    assert result["stored"] == {"stored": True}
    assert result["seen_before_close"] == SEES_ITS_OWN
    assert result["closed"] == {"outcome": "completed", "state": "closed", "issues": []}
    assert result["directory_left"] is False
    assert result["seen_later"] == SEES_NOTHING
    assert result["cookie_later"] is None


# Each is refused by the scope or, under the public web, as an IP literal the scope does not admit.
PROHIBITED = (
    "https://127.0.0.1/",
    "https://[::1]/",
    f"https://{FORBIDDEN}/",
    "https://192.168.1.1/",
    "https://169.254.1.1/",
    "https://169.254.169.254/latest/meta-data/",
    "http://2130706433/",
    "https://[::ffff:127.0.0.1]/",
)


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize("public_web", [False, True], ids=["lab_scope", "public_web_scope"])
def test_navigate_cannot_reach_prohibited_addresses(public_web: bool) -> None:
    """Loopback, private, link-local and metadata destinations, in alternative forms too, are refused
    ``access_restricted`` before the browser is asked to navigate.

    The provider receives no navigation for them, the refusal names no address, the sentinel stays untouched and the
    session still loads an allowed page afterwards.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        port = lab.watch.endpoint(FORBIDDEN)[1]
        async with service(lab, navigable=True, public_web=public_web) as running:
            session_id = await running.open(APP_A)
            refused = {}
            for url in (*PROHIBITED, f"https://{FORBIDDEN}:{port}/"):
                refused[url] = await running.navigate(APP_A, session_id, url, selector=None)
            navigated_before = list(running.navigated)
            allowed = await running.navigate(APP_A, session_id, lab.page("/after"), selector=None)
            return {"refused": refused, "navigated_before": navigated_before, "allowed": allowed["status"]}

    result = in_lab(scenario)
    for url, answer in result["refused"].items():
        assert answer == {
            "status": "failed",
            "page": None,
            "issues": [
                {
                    "code": "access_restricted",
                    "message": "the destination is not permitted by the browser's network scope",
                    "retryable": False,
                }
            ],
        }, url
    assert result["navigated_before"] == []
    assert result["allowed"] == "completed"


@pytest.mark.gate("R-G06")
def test_a_non_canonical_ip_literal_is_access_restricted() -> None:
    """Under the public web, ``https://2130706433/`` and ``https://127.1/`` pass the scope pre-check as host names,
    but the browser reads them as 127.0.0.1: the egress proxy refuses the connection and the navigation is
    ``access_restricted`` with no page.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True, public_web=True) as running:
            session_id = await running.open(APP_A)
            answers = {}
            with refusal_log() as log:
                for url in ("https://2130706433/", "https://127.1/"):
                    answers[url] = await running.navigate(APP_A, session_id, url, selector=None)
                refusals = await log.wait_for("127.0.0.1")
            allowed = await running.navigate(APP_A, session_id, lab.page("/after"), selector=None)
            return {
                "answers": answers,
                "navigated": list(running.navigated),
                "refused_hosts": sorted({refusal.host for refusal in refusals}),
                "allowed": allowed,
            }

    result = in_lab(scenario)
    # The pre-check passed both: the provider was asked to navigate.
    assert result["navigated"][:2] == ["https://2130706433/", "https://127.1/"]
    for url, answer in result["answers"].items():
        assert answer["status"] == "failed", (url, answer)
        assert answer["page"] is None, url
        assert [issue["code"] for issue in answer["issues"]] == ["access_restricted"], (url, answer)
    assert result["refused_hosts"] == ["127.0.0.1"]
    assert result["allowed"]["status"] == "completed", result["allowed"]


@pytest.mark.gate("R-G06")
def test_a_script_request_to_a_prohibited_address_is_refused() -> None:
    """A page's own fetch of the sentinel's private address fails: the egress proxy refuses it and logs the refusal
    for that address, and the sentinel is never contacted, while the page itself loads.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        port = lab.watch.endpoint(FORBIDDEN)[1]
        body = (
            "<!doctype html><title>fetching</title><body><script>"
            f"fetch('https://{FORBIDDEN}:{port}/').then(() => 'reached', () => 'refused')"
            ".then((outcome) => { document.title = JSON.stringify({fetch: outcome}); })"
            ".finally(() => { const done = document.createElement('p'); done.id = 'done';"
            " document.body.appendChild(done); });"
            "</script></body>"
        ).encode()
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            with refusal_log() as log:
                seen = await running.seen(APP_A, session_id, lab.page("/fetches", body))
                refusals = await log.wait_for(FORBIDDEN)
            worker = running.worker(session_id).worker_id
            return {"seen": seen, "refusals": [(r.worker, r.host, r.port) for r in refusals], "worker": worker}

    result = in_lab(scenario)
    assert result["seen"] == {"fetch": "refused"}
    assert result["refusals"]
    port = result["refusals"][0][2]
    assert set(result["refusals"]) == {(result["worker"], FORBIDDEN, port)}


# Sets a title of about 100 000 characters, control characters among them, then marks itself done.
HUGE_TITLE = b"""<!doctype html><title>short</title><body><script>
document.title = 'x'.repeat(50000) + '\\u001b[31m\\u0007' + 'y'.repeat(50000);
const done = document.createElement('p'); done.id = 'done'; document.body.appendChild(done);
</script></body>"""


@pytest.mark.gate("R-G06")
def test_a_huge_page_title_with_control_characters_is_omitted() -> None:
    """A page title is page-controlled: one a script sets to about 100 000 characters including control characters
    is left out of the page state, while a page with an ordinary title keeps it.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        huge = lab.page("/huge-title", HUGE_TITLE)
        plain = lab.page("/plain-title", b"<!doctype html><title>plain</title><p>Plain</p>")
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            omitted = await running.navigate(APP_A, session_id, huge)
            kept = await running.navigate(APP_A, session_id, plain, selector=None)
            return {"omitted": omitted, "kept": kept}

    result = in_lab(scenario)
    omitted, kept = result["omitted"], result["kept"]
    assert (omitted["status"], omitted["issues"]) == ("completed", [])
    assert omitted["page"]["url"] == f"{ORIGIN}/huge-title"
    assert "title" not in omitted["page"]
    assert (kept["status"], kept["page"]["title"]) == ("completed", "plain")


# Long enough that only the cancellation, not the server or the navigation deadline, can end the load in the test.
STALLED_SECONDS = 25.0


@pytest.mark.gate("R-G06")
def test_a_disconnect_stops_a_real_navigation_and_frees_the_session() -> None:
    """A caller disconnecting while the browser waits for a stalled response ends the navigate ``cancelled`` within
    seconds rather than at the navigation deadline; the session is no longer busy and loads the next page.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.server.routes.slow["/stalled"] = (STALLED_SECONDS, 0.0)
        stalled = lab.page("/stalled")
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            arguments = {"browser_session_id": session_id, "url": stalled}
            call = invocation(APP_A, "browser_navigate", arguments=arguments)
            navigating = asyncio.ensure_future(BrowserNavigateHandler(running.store, running.config)(call))
            assert await wait_until(lambda: running.navigated == [stalled])
            assert await wait_until(lambda: lab.count("/stalled") == 1)
            began = time.monotonic()
            call.cancellation.cancel(CancelReason.DISCONNECTED)
            outcome = await asyncio.wait_for(navigating, STALLED_SECONDS)
            seconds = time.monotonic() - began
            after = await running.navigate(APP_A, session_id, lab.page("/after"), selector=None)
            return {
                "status": outcome.status.value,
                "issues": [issue.to_wire() for issue in outcome.issues],
                "seconds": seconds,
                "after": after,
            }

    result = in_lab(scenario)
    assert result["status"] == "cancelled"
    assert result["issues"] == [
        {"code": "cancelled", "message": "the work was canceled because the client disconnected", "retryable": True}
    ]
    assert result["seconds"] < 5
    assert (result["after"]["status"], result["after"]["issues"]) == ("completed", [])


# Observation through the public tool path, its element IDs and its artifacts

EVERY_PART = ("text", "headings", "links", "elements", "dom", "screenshot")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
OBSERVED_PAGE = (
    b"<!doctype html><title>observed</title><body><h1>Observed</h1><p>Some text.</p>"
    b'<a href="/next">Next</a><button>Go</button><input aria-label="Query" type="search"></body>'
)


def strings_in(value: Any) -> list[str]:
    """Every string in a JSON value, keys included."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (key, *strings_in(item))]
    if isinstance(value, list):
        return [text for item in value for text in strings_in(item)]
    return []


@pytest.mark.gate("R-G06", "R-G09")
def test_an_observations_dom_and_screenshot_name_the_page_state_they_show() -> None:
    """Both artifacts of a real observation share one capture, which records the session and the page state the
    answer reports, and ``artifact_get`` returns that capture with each artifact (TC-061)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/observed", OBSERVED_PAGE)
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            await running.navigate(APP_A, session_id, url, selector=None)
            observed = await running.observe(APP_A, session_id, include=EVERY_PART)
            fetched = [
                await running.artifact_bytes(APP_A, artifact["uri"])
                for artifact in (observed["result"] or {}).get("artifacts", [])
            ]
            await running.close(APP_A, session_id)
            return {"session_id": session_id, "observed": observed, "fetched": fetched}

    result = in_lab(scenario)
    page = result["observed"]["result"]["page"]
    browser = {"browser_session_id": result["session_id"], "page_state_id": page["page_state_id"]}
    assert page["capture"]["browser"] == browser
    assert len(result["fetched"]) == 2
    for fetched in result["fetched"]:
        assert fetched["status"] == "completed", fetched
        assert fetched["capture"]["capture_id"] == page["capture"]["capture_id"]
        assert fetched["capture"]["browser"] == browser


@pytest.mark.gate("R-G06", "R-G19")
def test_observe_a_real_session_end_to_end() -> None:
    """``browser_observe`` of a navigated page answers every part, and its DOM and screenshot are fetched exactly.

    The answer is partial only because whether the page has content in shadow roots is undetermined, with a new
    ``ps_`` page state and ``el_`` element IDs. The DOM and the screenshot are
    originals of the page state's browser capture, and ``artifact_get`` returns bytes whose sha256 is the one each
    artifact names. The screenshot stays within the worker's screenshot size and the provider's pixel limit.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/observed", OBSERVED_PAGE)
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            navigated = await running.navigate(APP_A, session_id, url, selector=None)
            observed = await running.observe(APP_A, session_id, include=EVERY_PART)
            fetched = [
                await running.artifact_bytes(APP_A, artifact["uri"])
                for artifact in (observed["result"] or {}).get("artifacts", [])
            ]
            controller = running.provider._controller
            assert isinstance(controller, RemoteController)
            return {
                "session_id": session_id,
                "handle": running.launched[0],
                "url": url,
                "navigated": navigated,
                "observed": observed,
                "fetched": fetched,
                "screenshot_max": tuple(controller._settings["screenshot_max"]),
                "max_pixels": controller._settings["max_screenshot_pixels"],
            }

    result = in_lab(scenario)
    observed = result["observed"]
    assert (observed["status"], issues_of(observed)) == ("partial", [UNDETERMINED_ISSUE]), observed
    observation = observed["result"]
    page = observation["page"]
    assert page["page_state_id"].startswith("ps_")
    assert page["page_state_id"] != result["navigated"]["page"]["page_state_id"]
    assert (page["browser_session_id"], page["url"], page["complete"]) == (result["session_id"], result["url"], False)
    assert "Some text." in observation["text"]
    assert observation["headings"] == [{"text": "Observed", "level": 1}]
    assert [link["original_url"] for link in observation["links"]] == ["/next"]
    elements = observation["elements"]
    assert [element["role"] for element in elements] == ["link", "button", "searchbox"]
    assert all(element["element_id"].startswith("el_") for element in elements)
    assert len({element["element_id"] for element in elements}) == len(elements)
    capture = page["capture"]
    assert (capture["method"], capture["cache_status"]) == ("browser", "live")
    assert capture["requested_url"] == capture["final_url"] == result["url"]
    dom, screenshot = observation["artifacts"]
    assert [dom["media_type"], screenshot["media_type"]] == ["text/html", "image/png"]
    assert [dom["representation"], screenshot["representation"]] == ["original", "original"]
    assert {dom["capture_id"], screenshot["capture_id"]} == {capture["capture_id"]}
    fetched_dom, fetched_screenshot = result["fetched"]
    for artifact, fetched in ((dom, fetched_dom), (screenshot, fetched_screenshot)):
        assert (fetched["status"], fetched["issues"]) == ("completed", [])
        assert hashlib.sha256(fetched["data"]).hexdigest() == artifact["sha256"]
        assert len(fetched["data"]) == artifact["size_bytes"]
    assert b"<h1>Observed</h1>" in fetched_dom["data"]
    width, height = png_size(fetched_screenshot["data"])
    max_width, max_height = result["screenshot_max"]
    assert 0 < width <= max_width
    assert 0 < height <= max_height
    assert width * height <= result["max_pixels"]
    assert result["handle"] not in json.dumps(observed)


@pytest.mark.gate("I-G02")
def test_outputs_the_store_refuses_each_get_one_issue_of_the_core() -> None:
    """With an artifact store too small for either, a real observation's DOM and screenshot are each refused by the
    core once: one ``resource_limit`` naming each, no artifact and nothing kept, while the text the page gave is still
    answered (T-520)."""
    padding = b"<p>" + b"padding " * 1000 + b"</p>"

    def small_store(data: dict[str, Any]) -> None:
        # The store must hold one of the provider's downloads, so its download limit is lowered with it.
        data["cache"]["max_artifact_bytes"] = 1024
        data["providers"][PROVIDER].setdefault("limits", {})["max_download_bytes"] = 1024

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/observed", OBSERVED_PAGE.replace(b"</body>", padding + b"</body>"))
        async with service(lab, navigable=True, configure=small_store) as running:
            session_id = await running.open(APP_A)
            await running.navigate(APP_A, session_id, url, selector=None)
            observed = await running.observe(APP_A, session_id, include=EVERY_PART)
            return {"observed": observed, "live": len(running.artifacts._live), "used": running.artifacts._budget.used}

    result = in_lab(scenario)
    observed = result["observed"]
    assert observed["status"] == "partial", observed
    refused = [message for code, message in issues_of(observed) if code == "resource_limit"]
    assert sorted(refused) == [
        "the dom was not published: the artifact storage limit is reached; retry later",
        "the screenshot was not published: the artifact storage limit is reached; retry later",
    ]
    assert [issue for issue in issues_of(observed) if issue[0] != "resource_limit"] == [UNDETERMINED_ISSUE]
    assert observed["result"].get("artifacts", []) == []
    assert "Some text." in observed["result"]["text"]
    assert (result["live"], result["used"]) == (0, 0)


def hostile_page() -> bytes:
    """About 1 MB of text that starts with control characters and script-looking text, and 500 links."""
    head = (
        "<!doctype html><title>hostile</title><body>"
        "<p>\x01\x1b[31m\x07\u0085\u009b&lt;script&gt;alert(1)&lt;/script&gt;"
    )
    links = "".join(f'<a href="/l{index}">link\x07 {index}</a> ' for index in range(500))
    return (head + "word " * 200_000 + "</p>" + links + "</body>").encode()


@pytest.mark.gate("R-G06")
def test_hostile_page_text_stays_inert_and_bounded() -> None:
    """A page of about 1 MB with control characters, script-looking text and 500 links, observed with
    ``max_chars`` 1000, answers partial with a ``resource_limit`` issue: its text has at most 1000 characters,
    no string carries a control character, 200 links are listed and ``omitted`` is true. The page's own rendered
    text, read in the browser, does start with the control characters, so the observation removed them.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/hostile", hostile_page())
        async with service(lab, navigable=True, hosted=True) as running:
            session_id = await running.open(APP_A)
            navigated = await running.navigate(APP_A, session_id, url, selector=None)
            assert navigated["status"] == "completed", navigated
            page = running.hosted._pages[running.launched[0]]
            rendered = await page.evaluate("document.body.innerText.slice(0, 64)")
            observed = await running.observe(APP_A, session_id, max_chars=1000)
            return {
                "observed": observed,
                "rendered": rendered,
                "limit": running.config.data["limits"]["max_output_bytes"],
            }

    result = in_lab(scenario)
    assert result["rendered"].startswith("\x01\x1b[31m\x07"), result["rendered"]
    observed = result["observed"]
    assert observed["status"] == "partial"
    assert "resource_limit" in [issue["code"] for issue in observed["issues"]]
    observation = observed["result"]
    assert len(observation["text"]) <= 1000
    assert "<script>alert(1)</script>" in observation["text"]
    assert len(observation["links"]) == 200
    assert observation["omitted"] is True
    assert observation["page"]["complete"] is False
    assert [text for text in strings_in(observation) if CONTROL.search(text)] == []
    assert len(json.dumps(observation).encode()) <= result["limit"]


# A page script can make strings holding half of a UTF-16 surrogate pair, which have no UTF-8 encoding. This page
# puts one in its title, its text, a heading, a link's href and anchor text, and a button's name.
SURROGATE_PAGE = b"""<!doctype html><title>surrogates</title><body><script>
const lone = String.fromCharCode(0xd800);
document.title = "Ti" + lone + "tle";
const heading = document.createElement("h1"); heading.textContent = "Head" + lone + "ing";
const link = document.createElement("a"); link.href = "/n" + lone + "ext"; link.textContent = "Ne" + lone + "xt";
const button = document.createElement("button"); button.textContent = "Bu" + lone + "tton";
const text = document.createElement("p"); text.textContent = "Body " + lone + " text";
document.body.append(heading, link, button, text);
</script></body>"""
SURROGATE = re.compile(r"[\ud800-\udfff]")


@pytest.mark.gate("R-G06")
def test_lone_surrogates_in_a_page_are_answered_as_replacement_characters() -> None:
    """A page whose title, text, heading, link and button carry a lone surrogate is observed with no issue but the
    undetermined shadow-root check: the
    browser hands the lone surrogate to the service as such (the page's title read through Playwright carries it),
    and the answer carries U+FFFD in its place in every string, so it can be encoded."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/surrogates", SURROGATE_PAGE)
        async with service(lab, navigable=True, hosted=True) as running:
            session_id = await running.open(APP_A)
            navigated = await running.navigate(APP_A, session_id, url, selector=None)
            page = running.hosted._pages[running.launched[0]]
            raw_title = await page.evaluate("document.title")
            observed = await running.observe(APP_A, session_id)
            return {"navigated": navigated, "raw_title": raw_title, "observed": observed}

    result = in_lab(scenario)
    assert SURROGATE.search(result["raw_title"]) is not None, ascii(result["raw_title"])
    assert result["navigated"]["status"] == "completed", result["navigated"]
    assert result["navigated"]["page"]["title"] == "Ti\ufffdtle"
    observed = result["observed"]
    assert (observed["status"], issues_of(observed)) == ("partial", [UNDETERMINED_ISSUE]), observed
    observation = observed["result"]
    assert observation["page"]["title"] == "Ti\ufffdtle"
    assert "Body \ufffd text" in observation["text"]
    assert observation["headings"] == [{"text": "Head\ufffding", "level": 1}]
    (link,) = observation["links"]
    assert link["anchor_text"] == "Ne\ufffdxt"
    assert [element["name"] for element in observation["elements"]] == ["Ne\ufffdxt", "Bu\ufffdtton"]
    assert [text for text in strings_in(observation) if SURROGATE.search(text)] == []
    json.dumps(observation, ensure_ascii=False).encode()


MUTATING_PAGE = b"<!doctype html><title>mutating</title><body><button>Early</button></body>"
# Run in the page between the two observations.
MUTATION = "() => { const b = document.createElement('button'); b.textContent = 'Late'; document.body.appendChild(b); }"


@pytest.mark.gate("R-G07")
def test_a_new_observation_invalidates_earlier_element_ids_and_shows_a_mutation() -> None:
    """After the page is changed and observed again, the second observation lists the added element, and the first
    observation's element IDs are ``stale_handle``, presented with either page state, while the second
    observation's resolve to a handle.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/mutating", MUTATING_PAGE)
        async with service(lab, navigable=True, hosted=True) as running:
            session_id = await running.open(APP_A)
            navigated = await running.navigate(APP_A, session_id, url, selector=None)
            assert navigated["status"] == "completed", navigated
            first = await running.observe(APP_A, session_id)
            await running.hosted._pages[running.launched[0]].evaluate(MUTATION)
            second = await running.observe(APP_A, session_id)
            first_state, second_state = (
                first["result"]["page"]["page_state_id"],
                second["result"]["page"]["page_state_id"],
            )
            first_id = first["result"]["elements"][0]["element_id"]
            second_ids = [element["element_id"] for element in second["result"]["elements"]]
            return {
                "first": first,
                "second": second,
                "old_with_old_state": running.element(APP_A, session_id, first_state, first_id),
                "old_with_new_state": running.element(APP_A, session_id, second_state, first_id),
                "new": [running.element(APP_A, session_id, second_state, element_id) for element_id in second_ids],
            }

    result = in_lab(scenario)
    first, second = result["first"]["result"], result["second"]["result"]
    assert [element.get("name") for element in first["elements"]] == ["Early"]
    assert [element.get("name") for element in second["elements"]] == ["Early", "Late"]
    assert first["page"]["page_state_id"] != second["page"]["page_state_id"]
    stale = {
        "code": "stale_handle",
        "message": "the element handle is not valid for the session's current page state; observe the page again",
        "retryable": False,
    }
    assert result["old_with_old_state"] == stale
    assert result["old_with_new_state"] == stale
    assert len(result["new"]) == 2
    assert all(isinstance(handle, str) and handle for handle in result["new"])
    assert len(set(result["new"])) == 2


@pytest.mark.gate("R-G07", "R-G11")
def test_another_context_cannot_observe_or_use_a_session_s_elements() -> None:
    """Another application with identical user, agent and instance names gets ``not_found`` for an observe of the
    first application's session and for a lookup of its element IDs, identical to an unknown session's answer, and
    the owner's element IDs still resolve afterwards.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/owned", OBSERVED_PAGE)
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            navigated = await running.navigate(APP_A, session_id, url, selector=None)
            assert navigated["status"] == "completed", navigated
            owned = await running.observe(APP_A, session_id)
            state = owned["result"]["page"]["page_state_id"]
            element_id = owned["result"]["elements"][0]["element_id"]
            unknown = "bs_" + secrets.token_urlsafe(16)
            return {
                "crossed_observe": await running.observe(APP_B, session_id),
                "unknown_observe": await running.observe(APP_B, unknown),
                "crossed_element": running.element(APP_B, session_id, state, element_id),
                "unknown_element": running.element(APP_B, unknown, state, element_id),
                "owner_element": running.element(APP_A, session_id, state, element_id),
            }

    result = in_lab(scenario)
    not_found = {
        "code": "not_found",
        "message": "no browser session with this ID is available to this context",
        "retryable": False,
    }
    assert result["crossed_observe"] == {"status": "failed", "result": None, "issues": [not_found]}
    assert result["crossed_observe"] == result["unknown_observe"]
    assert result["crossed_element"] == not_found
    assert result["crossed_element"] == result["unknown_element"]
    assert isinstance(result["owner_element"], str)


@pytest.mark.gate("R-G22")
def test_a_retained_screenshot_outlives_the_session() -> None:
    """A screenshot published by an observation is still returned by ``artifact_get``, byte for byte, after the
    session that captured it is closed and its worker is gone.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/retained", OBSERVED_PAGE)
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            navigated = await running.navigate(APP_A, session_id, url, selector=None)
            assert navigated["status"] == "completed", navigated
            worker = running.worker(session_id)
            observed = await running.observe(APP_A, session_id, include=("screenshot",))
            before = await running.artifact_bytes(APP_A, observed["result"]["artifacts"][0]["uri"])
            closed = await running.close(APP_A, session_id)
            gone = await wait_until(worker.gone, ENDING_SECONDS)
            after = await running.artifact_bytes(APP_A, observed["result"]["artifacts"][0]["uri"])
            return {"observed": observed, "before": before, "closed": closed, "gone": gone, "after": after}

    result = in_lab(scenario)
    assert (result["observed"]["status"], issues_of(result["observed"])) == ("partial", [UNDETERMINED_ISSUE])
    (screenshot,) = result["observed"]["result"]["artifacts"]
    assert result["closed"] == {"outcome": "completed", "state": "closed", "issues": []}
    assert result["gone"] is True
    after = result["after"]
    assert (after["status"], after["issues"]) == ("completed", [])
    assert after["artifact"]["availability"] == "available"
    assert after["data"] == result["before"]["data"]
    assert hashlib.sha256(after["data"]).hexdigest() == screenshot["sha256"]
    assert png_size(after["data"])[0] > 0


# A script builds each page as it is parsed, so the page is complete at load. The browser is never asked for a
# page's nodes, so none of these is transferred to the service: the comment page has one element of its own and
# 1 000 000 comments, the attribute page one attribute of 64 Mi characters; the closed-root pages hold, inside one
# closed shadow root, 2 000 000 comments, or an element with one attribute of 300 Mi characters; the date page has
# 25 000 date inputs, each of which the browser gives a shadow tree of its own. A page nested 2 000 levels deep
# crashes the browser's renderer by itself, whether or not it is observed, which loses the session.
WIDE_PAGE = b"""<!doctype html><title>wide</title><body><script>
const nodes = document.createDocumentFragment();
for (let index = 0; index < 100000; index++) nodes.appendChild(document.createElement('div'));
document.body.appendChild(nodes);
</script></body>"""
COMMENT_PAGE = b"""<!doctype html><title>comments</title><body><script>
const comments = document.createDocumentFragment();
for (let index = 0; index < 1000000; index++) comments.appendChild(document.createComment(''));
document.body.appendChild(comments);
</script></body>"""
ATTRIBUTE_PAGE = b"""<!doctype html><title>attribute</title><body><div id="large"></div><script>
document.getElementById('large').setAttribute('data-large', 'a'.repeat(64 * 1024 * 1024));
</script></body>"""
CLOSED_COMMENT_PAGE = b"""<!doctype html><title>closed comments</title><body><div id="host"></div><script>
const root = document.getElementById('host').attachShadow({mode: 'closed'});
const comments = document.createDocumentFragment();
for (let index = 0; index < 2000000; index++) comments.appendChild(document.createComment(''));
root.appendChild(comments);
</script></body>"""
CLOSED_ATTRIBUTE_PAGE = b"""<!doctype html><title>closed attribute</title><body><div id="host"></div><script>
const root = document.getElementById('host').attachShadow({mode: 'closed'});
const large = document.createElement('div');
large.setAttribute('data-large', 'a'.repeat(300 * 1024 * 1024));
root.appendChild(large);
</script></body>"""
DATE_PAGE = b"""<!doctype html><title>dates</title><body><script>
const inputs = document.createDocumentFragment();
for (let index = 0; index < 25000; index++) {
  const input = document.createElement('input'); input.type = 'date'; inputs.appendChild(input);
}
document.body.appendChild(inputs);
</script></body>"""
# The peak RSS of the service process may grow by less than this for a page whose nodes are not read; the
# 64 Mi-character attribute page's document alone is twice as large.
UNREAD_PEAK_RSS_KIB = 32 * 1024
DEEP_PAGE = """<!doctype html><title>deep</title><body><script>
let parent = document.body;
for (let level = 0; level < {levels}; level++) {{
  const div = document.createElement('div'); parent.appendChild(div); parent = div;
}}
</script></body>"""
# Text that would show CDP or Playwright error detail in an issue message.
INTERNAL_TEXT = ("Protocol error", "DOM.", "Runtime.", "Page.", "CDP", "Target", "backendNodeId", "Playwright")
# After the deadline an observation may still release its objects and detach its CDP session, each bounded.
CLEANUP_RESERVE_S = 2 * CDP_CLEANUP_S


@pytest.mark.gate("R-G06")
def test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page() -> None:
    """Pages of 100 000 ``div`` nodes, of 1 000 000 comments, of one 64 Mi-character attribute, of a closed shadow
    root holding 2 000 000 comments, of a closed shadow root holding one 300 Mi-character attribute, of 25 000 date
    inputs, of ``div``s nested 1 000 levels deep and of ``div``s nested 2 000 levels deep, each in its own session,
    are observed with the default deadline, and each answers before the deadline plus the cleanup reserve with no
    CDP text in any issue; a new session then observes a small page with no issue but the undetermined shadow-root
    check. All but the deepest answer partial, reporting that whether the page has content in shadow roots could not
    be determined, and the same session then navigates to a small page and observes it the same way; the comment,
    attribute, closed-root and date pages answer within a tenth of the deadline, with the peak RSS of the service
    process grown by less than ``UNREAD_PEAK_RSS_KIB``. The 2 000-level page either loads and answers as
    the shallower pages do, crashes its renderer as it loads, which loses the session (its navigation answers within
    a third of the deadline and its observation within a tenth, one of them ``interrupted``), or stops the renderer
    answering, when its navigation times out by the deadline plus the cleanup reserve and its observation does not
    complete; Chromium versions differ.

    For each page the navigation and observe outcomes, whether the shadow-root check answered (or no observation was
    returned at all), the observe's duration, the change in the peak RSS of the Python process running the service
    (the Playwright driver's own memory is not counted) and what the same session answers for a small page
    afterwards are printed for the record.
    """

    async def probe(running: Service, url: str, small: str) -> dict[str, Any]:
        session_id = await running.open(APP_A)
        loading = time.monotonic()
        navigated = await running.navigate(APP_A, session_id, url, selector=None)
        navigate_seconds = time.monotonic() - loading
        peak_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        began = time.monotonic()
        observed = await running.observe(APP_A, session_id)
        seconds = time.monotonic() - began
        peak_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        renavigated = await running.navigate(APP_A, session_id, small, selector=None)
        reobserved = await running.observe(APP_A, session_id)
        await running.close(APP_A, session_id)
        messages = [issue["message"] for issue in observed["issues"]]
        if observed["result"] is None:
            shadow_check = "no observation"
        elif UNDETERMINED_MESSAGE in messages:
            shadow_check = "could not be determined"
        else:
            shadow_check = "answered"
        return {
            "navigate": navigated["status"],
            "navigate_codes": [issue["code"] for issue in navigated["issues"]],
            "navigate_seconds": round(navigate_seconds, 3),
            "observe": observed["status"],
            "codes": [issue["code"] for issue in observed["issues"]],
            "messages": messages,
            "shadow_check": shadow_check,
            "seconds": round(seconds, 3),
            "peak_rss_kib_before": peak_before,
            "peak_rss_kib_change": peak_after - peak_before,
            "same_session_then": [renavigated["status"], reobserved["status"]],
            "same_session_then_codes": [
                [issue["code"] for issue in renavigated["issues"]],
                [issue["code"] for issue in reobserved["issues"]],
            ],
        }

    async def scenario(lab: Lab) -> dict[str, Any]:
        wide = lab.page("/wide", WIDE_PAGE)
        comments = lab.page("/comments", COMMENT_PAGE)
        attribute = lab.page("/attribute", ATTRIBUTE_PAGE)
        closed_comments = lab.page("/closed-comments", CLOSED_COMMENT_PAGE)
        closed_attribute = lab.page("/closed-attribute", CLOSED_ATTRIBUTE_PAGE)
        dates = lab.page("/dates", DATE_PAGE)
        deep = lab.page("/deep", DEEP_PAGE.format(levels=1000).encode())
        deeper = lab.page("/deeper", DEEP_PAGE.format(levels=2000).encode())
        small = lab.page("/small", OBSERVED_PAGE)
        async with service(lab, navigable=True) as running:
            deadline = min(
                running.providers.timeout_seconds(PROVIDER), WorkerSettings(trust_anchors=()).navigation_timeout_s
            )
            probes = {"100000 nodes": await probe(running, wide, small)}
            probes["1000000 comments"] = await probe(running, comments, small)
            probes["64 Mi-character attribute"] = await probe(running, attribute, small)
            probes["closed root of 2000000 comments"] = await probe(running, closed_comments, small)
            probes["closed root of a 300 Mi-character attribute"] = await probe(running, closed_attribute, small)
            probes["25000 date inputs"] = await probe(running, dates, small)
            probes["1000 levels"] = await probe(running, deep, small)
            probes["2000 levels"] = await probe(running, deeper, small)
            session_id = await running.open(APP_A)
            navigated = await running.navigate(APP_A, session_id, small, selector=None)
            following = await running.observe(APP_A, session_id)
            return {"deadline": deadline, "probes": probes, "navigated": navigated, "following": following}

    result = in_lab(scenario)
    print(f"shadow-root check probe, default deadline {result['deadline']} s:")
    for page, measured in result["probes"].items():
        print(f"  {page}: {json.dumps(measured)}")
    for page, measured in result["probes"].items():
        assert measured["seconds"] < result["deadline"] + CLEANUP_RESERVE_S, (page, measured)
        leaked = [message for message in measured["messages"] if any(text in message for text in INTERNAL_TEXT)]
        assert leaked == [], (page, measured)
    unread = (
        "1000000 comments",
        "64 Mi-character attribute",
        "closed root of 2000000 comments",
        "closed root of a 300 Mi-character attribute",
        "25000 date inputs",
    )
    for page in ("100000 nodes", *unread, "1000 levels"):
        measured = result["probes"][page]
        assert (measured["navigate"], measured["observe"]) == ("completed", "partial"), (page, measured)
        assert measured["shadow_check"] == "could not be determined", (page, measured)
        assert measured["same_session_then"] == ["completed", "partial"], (page, measured)
        assert measured["same_session_then_codes"] == [[], ["unsupported_capability"]], (page, measured)
    for page in unread:
        measured = result["probes"][page]
        assert measured["seconds"] < result["deadline"] / 10, (page, measured)
        assert measured["peak_rss_kib_change"] < UNREAD_PEAK_RSS_KIB, (page, measured)
    # Past about 1 000 levels Chromium may crash the renderer, stop answering until the deadline, or load the page
    # and answer as for the shallower one; versions differ. Each way the call ends by its deadline, nothing internal
    # is disclosed, and the service goes on.
    deepest = result["probes"]["2000 levels"]
    if deepest["navigate"] == "completed" and deepest["observe"] != "interrupted":
        assert deepest["observe"] == "partial", deepest
        assert deepest["shadow_check"] == "could not be determined", deepest
        assert deepest["same_session_then"] == ["completed", "partial"], deepest
        assert deepest["navigate_seconds"] < result["deadline"] / 3, deepest
        assert deepest["seconds"] < result["deadline"] / 10, deepest
    elif "interrupted" in (deepest["navigate"], deepest["observe"]):
        assert deepest["navigate_seconds"] < result["deadline"] / 3, deepest
        assert deepest["seconds"] < result["deadline"] / 10, deepest
    else:
        assert deepest["navigate"] == "timed_out", deepest
        assert deepest["navigate_codes"] == ["timeout"], deepest
        assert deepest["navigate_seconds"] < result["deadline"] + CLEANUP_RESERVE_S, deepest
        assert deepest["observe"] != "completed", deepest
    assert result["navigated"]["status"] == "completed", result["navigated"]
    following = result["following"]
    assert (following["status"], issues_of(following)) == ("partial", [UNDETERMINED_ISSUE]), following
