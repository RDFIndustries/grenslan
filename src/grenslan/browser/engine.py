"""The Chromium browser engine: one confined browser worker per engine handle (RETRIEVAL-VALIDATION §5).

Each launch starts a fresh ``BrowserWorker`` and keeps it under the handle the
caller chose; nothing is shared between handles and a lost browser is never
relaunched. A worker's own startup timeout is cut to what is left of the
caller's deadline, and the deadline and the caller's cancellation are also
enforced around the start, so a start that hangs or is canceled is stopped
before ``launch`` returns.

Each worker's controller host speaks to the service over one connection
(``WorkerConnection``, AD-437). ``lose`` is how the service's side of that
connection reports a worker that broke the protocol, missed a deadline or
ended: the worker is stopped at once and ``on_lost`` is called once.

The worker module is imported only when a worker is created, so this module
imports without the optional ``browser`` extra.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from grenslan.browser.executable import PinnedExecutable
from grenslan.browser.profiles import identity_arguments, is_desktop, presented_processors
from grenslan.providers.contract import (
    MAX_ISSUE_MESSAGE_CHARS,
    Cancellation,
    EngineHandle,
    EngineLaunch,
    Issue,
    IssueCode,
    Outcome,
    ProviderExecutionContext,
    ProviderResult,
)

if TYPE_CHECKING:
    from pathlib import Path

    from grenslan.browser.protocol import WorkerConnection
    from grenslan.browser.worker import WorkerSettings
    from grenslan.network.backend import Resolver
    from grenslan.network.policy import NetworkPolicy

ENGINE_ID = "chromium"

logger = logging.getLogger(__name__)


class WorkerLike(Protocol):
    """What the engine needs of a browser worker: start it once, stop it any number of times.

    Between the two, its egress allowance can be renewed and what is left of it read, and
    ``downloads_directory`` says where its browser writes downloads, for the service to watch;
    it is never part of an answer.
    """

    @property
    def downloads_directory(self) -> Path: ...
    async def start(self) -> WorkerConnection: ...
    async def stop(self) -> None: ...
    def renew_egress(self, allowance: int) -> None: ...
    @property
    def egress_remaining(self) -> int: ...


WorkerFactory = Callable[["WorkerSettings", "NetworkPolicy", "Resolver"], WorkerLike]


def _browser_worker(settings: WorkerSettings, policy: NetworkPolicy, resolver: Resolver) -> WorkerLike:
    from grenslan.browser.worker import BrowserWorker

    return BrowserWorker(settings, policy, resolver=resolver)


def _issue_result(outcome: Outcome, code: IssueCode, message: str) -> ProviderResult[Any]:
    return ProviderResult(outcome, None, (Issue(code, message[:MAX_ISSUE_MESSAGE_CHARS] or code),))


async def _stop_shielded(worker: WorkerLike) -> None:
    """Run ``worker.stop()`` to completion even if this task is canceled meanwhile; then re-raise that."""
    stopping = asyncio.ensure_future(worker.stop())
    canceled = False
    while not stopping.done():
        try:
            await asyncio.shield(stopping)
        except asyncio.CancelledError:
            canceled = True
        except Exception:
            logger.exception("a browser worker failed to stop")
            break
    if canceled:
        raise asyncio.CancelledError


async def _stopped(session: _Session) -> None:
    """Stop the session's worker, or wait for the stop its loss started, even if this task is canceled meanwhile."""
    if session.stopping is None:
        await _stop_shielded(session.worker)
        return
    canceled = False
    while not session.stopping.done():
        try:
            await asyncio.shield(session.stopping)
        except asyncio.CancelledError:
            canceled = True
    if canceled:
        raise asyncio.CancelledError


@dataclass(eq=False)
class _Launch:
    """A start in progress: ``terminate`` asks it to stop and waits until it has ended."""

    terminate: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)
    ended: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)


@dataclass(eq=False)
class _Session:
    worker: WorkerLike
    connection: WorkerConnection
    lost: bool = False
    # The stop a loss started; terminating waits for it rather than stopping the worker again.
    stopping: asyncio.Future[None] | None = None


class ChromiumEngine:
    """Launches and terminates confined Chromium workers, one per engine handle.

    ``on_lost`` is called once with the handle when a worker is lost without
    being terminated (``lose``); the worker is stopped then, and stays
    registered until the handle is terminated.
    """

    def __init__(
        self,
        settings: WorkerSettings,
        policy: NetworkPolicy,
        *,
        resolver: Resolver,
        on_lost: Callable[[str], None] | None = None,
        worker_factory: WorkerFactory | None = None,
        executable: PinnedExecutable | None = None,
    ) -> None:
        self._settings = settings
        self._executable = executable
        self._policy = policy
        self._resolver = resolver
        self.on_lost = on_lost
        self._worker_factory: WorkerFactory = worker_factory or _browser_worker
        self._sessions: dict[str, _Session] = {}
        self._starting: dict[str, _Launch] = {}
        # The browser's version, known once a worker has started; the executable is pinned, so it does not change.
        self._browser_version: str | None = None
        # What the browser reports of itself when started with no identity, read once for desktop profiles.
        self._native_identity: Mapping[str, Any] | None = None
        self._closed = False

    def trust(self, anchors: tuple[Path, ...]) -> None:
        """Replace the CA certificate files that workers launched from now on trust besides the public roots."""
        self._settings = dataclasses.replace(self._settings, trust_anchors=anchors)

    async def executable_problem(self) -> str | None:
        """Why the configured executable cannot be launched, or None; always None for the pinned shell."""
        if self._executable is None:
            return None
        return await asyncio.to_thread(self._executable.verify)

    async def launch(self, request: EngineLaunch, context: ProviderExecutionContext) -> ProviderResult[EngineHandle]:
        return await self.launch_within(request, context.deadline_monotonic, context.cancellation)

    async def launch_within(
        self, request: EngineLaunch, deadline_monotonic: float, cancellation: Cancellation
    ) -> ProviderResult[EngineHandle]:
        """Start a worker for ``request.worker_handle`` before the deadline, unless canceled first."""
        handle = request.worker_handle
        if self._closed:
            return _issue_result("failed", "provider_unavailable", "the browser engine has been shut down")
        if handle in self._sessions or handle in self._starting:
            return _issue_result("failed", "conflict", "the engine handle is already in use")
        if cancellation.requested():
            return _issue_result("cancelled", "cancelled", "the browser launch was canceled")
        if (changed := await self.executable_problem()) is not None:
            return _issue_result("failed", "provider_unavailable", changed)
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            return _issue_result("timed_out", "timeout", "the deadline passed before the browser worker was started")
        profile = request.validated_profile
        desktop = is_desktop(profile)
        if desktop and self._native_identity is None:
            # The desktop user agent names the browser's version, and the client hints that go with it are the
            # browser's own; both are read from a browser started with no identity.
            refused = await self._learn_identity(deadline_monotonic, cancellation)
            if refused is not None:
                return refused
            remaining = deadline_monotonic - time.monotonic()
            if remaining <= 0:
                return _issue_result(
                    "timed_out", "timeout", "the deadline passed before the browser worker was started"
                )
        # An identity is partly fixed at launch, so each launch carries its own profile's switches and processors.
        settings = dataclasses.replace(
            self._settings,
            startup_timeout_s=min(self._settings.startup_timeout_s, remaining),
            extra_arguments=identity_arguments(profile, self._browser_version if desktop else None),
            native_identity=self._native_identity if desktop else None,
            cpu_count=presented_processors(profile),
        )
        worker = self._worker_factory(settings, self._policy, self._resolver)
        starting = self._starting[handle] = _Launch()
        try:
            return await self._start(handle, worker, deadline_monotonic, cancellation, starting.terminate)
        except BaseException:
            await _stop_shielded(worker)
            raise
        finally:
            del self._starting[handle]
            starting.ended.set()

    async def _start(
        self,
        handle: str,
        worker: WorkerLike,
        deadline: float,
        cancellation: Cancellation,
        terminate: asyncio.Event,
    ) -> ProviderResult[EngineHandle]:
        from grenslan.browser.worker import BrowserWorkerUnavailable

        starting = asyncio.ensure_future(worker.start())
        canceled = asyncio.ensure_future(cancellation.wait())
        terminated = asyncio.ensure_future(terminate.wait())
        try:
            await asyncio.wait(
                {starting, canceled, terminated},
                timeout=deadline - time.monotonic(),
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            canceled.cancel()
            terminated.cancel()
            interrupted = not starting.done()
            if interrupted:
                starting.cancel()
            await asyncio.gather(starting, canceled, terminated, return_exceptions=True)

        # A terminate request wins over everything else: the caller has already been promised the stop.
        if terminate.is_set():
            await _stop_shielded(worker)
            return _issue_result("cancelled", "cancelled", "the browser launch was terminated")
        if interrupted:
            await _stop_shielded(worker)
            if cancellation.requested():
                return _issue_result("cancelled", "cancelled", "the browser launch was canceled")
            return _issue_result("timed_out", "timeout", "the browser worker did not start before the deadline")
        try:
            connection = starting.result()
        except BrowserWorkerUnavailable as error:
            await _stop_shielded(worker)
            if time.monotonic() >= deadline:
                return _issue_result("timed_out", "timeout", f"the browser worker did not start in time: {error}")
            return _issue_result("failed", "provider_unavailable", str(error))
        if cancellation.requested():
            await _stop_shielded(worker)
            return _issue_result("cancelled", "cancelled", "the browser launch was canceled")

        self._browser_version = connection.browser_version
        self._sessions[handle] = _Session(worker, connection)
        return ProviderResult("completed", EngineHandle(handle))

    async def _learn_identity(self, deadline: float, cancellation: Cancellation) -> ProviderResult[EngineHandle] | None:
        """Start a browser only to read its version and what it reports of itself, and stop it.

        That browser opens no page but the one it serves itself. Returns why the start failed, or None.
        """
        handle = secrets.token_hex(16)
        settings = dataclasses.replace(
            self._settings,
            startup_timeout_s=min(self._settings.startup_timeout_s, deadline - time.monotonic()),
            report_identity=True,
        )
        worker = self._worker_factory(settings, self._policy, self._resolver)
        starting = self._starting[handle] = _Launch()
        try:
            started = await self._start(handle, worker, deadline, cancellation, starting.terminate)
        except BaseException:
            await _stop_shielded(worker)
            raise
        finally:
            del self._starting[handle]
            starting.ended.set()
        if started.outcome != "completed":
            return started
        session = self._sessions.pop(handle)
        await _stop_shielded(session.worker)
        native = getattr(session.connection, "native_identity", None)
        if native is None:
            return _issue_result("failed", "provider_unavailable", "the browser did not report its identity")
        self._native_identity = native
        return None

    def lose(self, handle: str, kind: str) -> None:
        """Stop the handle's worker, which ended or broke the protocol (``kind``), and call ``on_lost`` once.

        An unknown, terminated or already lost handle is left as it is.
        """
        session = self._sessions.get(handle)
        if session is None or session.lost:
            return
        session.lost = True
        logger.warning("the browser worker of engine handle %s was lost (%s)", handle, kind)
        session.stopping = asyncio.ensure_future(_stop_shielded(session.worker))
        if self.on_lost is not None:
            self.on_lost(handle)

    async def terminate(self, handle: EngineHandle, context: ProviderExecutionContext | None) -> ProviderResult[None]:
        """Stop the handle's worker. An unknown or already terminated handle completes as well.

        A handle whose worker is still starting has that start stopped, and
        ``terminate`` returns only once the launch has ended without a session.
        """
        starting = self._starting.get(handle.handle)
        if starting is not None:
            starting.terminate.set()
            await starting.ended.wait()
        session = self._sessions.pop(handle.handle, None)
        if session is not None:
            await _stopped(session)
        return ProviderResult("completed", None)

    async def terminate_all(self) -> None:
        """Refuse further launches, stop every start in progress and every worker the engine holds."""
        self._closed = True
        launches = list(self._starting.values())
        for starting in launches:
            starting.terminate.set()
        sessions, self._sessions = self._sessions, {}
        # Every stop and every launch's end is started before anything is awaited, and the wait outlasts the
        # caller's cancellation, so a canceled terminate_all still stops every worker before it re-raises.
        waits: list[asyncio.Future[Any]] = [asyncio.ensure_future(_stopped(session)) for session in sessions.values()]
        waits += [asyncio.ensure_future(starting.ended.wait()) for starting in launches]
        canceled = False
        while not all(wait.done() for wait in waits):
            try:
                await asyncio.shield(asyncio.gather(*waits, return_exceptions=True))
            except asyncio.CancelledError:
                canceled = True
        if canceled:
            raise asyncio.CancelledError

    def connection(self, handle: str) -> WorkerConnection:
        """The connection to a launched handle's controller host; ``KeyError`` for an unknown or terminated one."""
        return self._sessions[handle].connection

    def renew_egress(self, handle: str, allowance: int) -> None:
        """Make what is left of the handle's egress allowance exactly ``allowance``; ``KeyError`` for an unknown one."""
        self._sessions[handle].worker.renew_egress(allowance)

    def egress_remaining(self, handle: str) -> int:
        """What is left of the handle's egress allowance, in bytes; ``KeyError`` for an unknown one."""
        return self._sessions[handle].worker.egress_remaining

    def downloads_directory(self, handle: str) -> Path:
        """Where the handle's browser writes downloads; ``KeyError`` for an unknown or terminated handle."""
        return self._sessions[handle].worker.downloads_directory

    def version(self, handle: str) -> str:
        """The browser version reported by the handle's engine, such as ``141.0.7390.37``."""
        return self._sessions[handle].connection.browser_version
