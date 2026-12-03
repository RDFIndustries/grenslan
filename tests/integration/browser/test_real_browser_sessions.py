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
it.

The navigating tests configure the provider with the lab's CA as its approved
private CA (``browser.private_ca_ref``) and a scope admitting the lab's HTTPS
origin, and navigate through ``BrowserNavigateHandler``, as ``browser_navigate``
does. A page reports what it sees in its title, which the navigation returns,
once it has added an element with the ID ``done``.
"""

from __future__ import annotations

import asyncio
import json
import os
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

from grenslan.browser.engine import ChromiumEngine
from grenslan.browser.provider import BrowserProvider
from grenslan.config.provider_config import ProviderConfig, validate_provider_config
from grenslan.providers import contract as pc
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.search.cursors import Owner
from grenslan.service.browser_sessions import BrowserSessionStore, SessionAnswer, browser_limits
from grenslan.service.browser_tools import BrowserNavigateHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import CancelReason

from browser_fixtures import live_browsers, refusal_log

pytestmark = pytest.mark.browser

PROVIDER = "browser"
LIFETIME_MS = 600_000
# Long enough for the worker to start before the session expires, short enough to wait out.
EXPIRING_MS = 8_000
ENDING_SECONDS = 30.0
APP_A = InvocationContext("app-a", "user-1", "agent-1", "instance-1")
APP_B = InvocationContext("app-b", "user-1", "agent-1", "instance-1")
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
) -> AsyncIterator[Service]:
    """The configured browser provider started by ``ProviderSet``, with a session store over it.

    The provider's scope admits the public web when ``public_web`` is set. A ``navigable`` provider also trusts the
    lab's CA through ``browser.private_ca_ref`` and its scope admits the lab's HTTPS origin. Every engine launch after
    startup is recorded by its handle, and every navigation the provider is asked for by its URL; the startup probe's
    own launch is not recorded.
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

        provider._engine.launch = counted  # type: ignore[method-assign]
        provider.navigate = recorded  # type: ignore[method-assign]
        store = BrowserSessionStore(providers, browser_limits(config), reach=reach)
        stack.push_async_callback(store.shutdown)
        yield Service(providers, store, provider, config, launched, navigated)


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
        {"code": "cancelled", "message": "the work was cancelled because the client disconnected", "retryable": True}
    ]
    assert result["seconds"] < 5
    assert (result["after"]["status"], result["after"]["issues"]) == ("completed", [])
