"""The Chromium browser engine: one confined browser worker per engine handle (RETRIEVAL-VALIDATION §5).

Each launch starts a fresh ``BrowserWorker`` and keeps it under the handle the
caller chose; nothing is shared between handles and a lost browser is never
relaunched. A worker's own startup timeout is cut to what is left of the
caller's deadline, and the deadline and the caller's cancellation are also
enforced around the start, so a start that hangs or is cancelled is stopped
before ``launch`` returns.

Playwright and the worker module are imported only when a worker is
created, so this module imports without the optional ``browser`` extra.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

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

    from playwright.async_api import Browser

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
    async def start(self) -> Browser: ...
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
    """Run ``worker.stop()`` to completion even if this task is cancelled meanwhile; then re-raise that."""
    stopping = asyncio.ensure_future(worker.stop())
    cancelled = False
    while not stopping.done():
        try:
            await asyncio.shield(stopping)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            logger.exception("a browser worker failed to stop")
            break
    if cancelled:
        raise asyncio.CancelledError


@dataclass(eq=False)
class _Launch:
    """A start in progress: ``terminate`` asks it to stop and waits until it has ended."""

    terminate: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)
    ended: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)


@dataclass(eq=False)
class _Session:
    worker: WorkerLike
    browser: Browser
    lost: bool = False


class ChromiumEngine:
    """Launches and terminates confined Chromium workers, one per engine handle.

    ``on_lost`` is called once with the handle when a browser disconnects
    without being terminated; the worker stays registered until the handle is
    terminated, so its processes and directory are still cleaned up.
    """

    def __init__(
        self,
        settings: WorkerSettings,
        policy: NetworkPolicy,
        *,
        resolver: Resolver,
        on_lost: Callable[[str], None] | None = None,
        worker_factory: WorkerFactory | None = None,
    ) -> None:
        self._settings = settings
        self._policy = policy
        self._resolver = resolver
        self.on_lost = on_lost
        self._worker_factory: WorkerFactory = worker_factory or _browser_worker
        self._sessions: dict[str, _Session] = {}
        self._starting: dict[str, _Launch] = {}
        self._closed = False

    def trust(self, anchors: tuple[Path, ...]) -> None:
        """Replace the CA certificate files that workers launched from now on trust besides the public roots."""
        self._settings = dataclasses.replace(self._settings, trust_anchors=anchors)

    async def launch(self, request: EngineLaunch, context: ProviderExecutionContext) -> ProviderResult[EngineHandle]:
        return await self.launch_within(request, context.deadline_monotonic, context.cancellation)

    async def launch_within(
        self, request: EngineLaunch, deadline_monotonic: float, cancellation: Cancellation
    ) -> ProviderResult[EngineHandle]:
        """Start a worker for ``request.worker_handle`` before the deadline, unless cancelled first."""
        handle = request.worker_handle
        if self._closed:
            return _issue_result("failed", "provider_unavailable", "the browser engine has been shut down")
        if handle in self._sessions or handle in self._starting:
            return _issue_result("failed", "conflict", "the engine handle is already in use")
        if cancellation.requested():
            return _issue_result("cancelled", "cancelled", "the browser launch was cancelled")
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            return _issue_result("timed_out", "timeout", "the deadline passed before the browser worker was started")
        settings = dataclasses.replace(
            self._settings, startup_timeout_s=min(self._settings.startup_timeout_s, remaining)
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
        cancelled = asyncio.ensure_future(cancellation.wait())
        terminated = asyncio.ensure_future(terminate.wait())
        try:
            await asyncio.wait(
                {starting, cancelled, terminated},
                timeout=deadline - time.monotonic(),
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            cancelled.cancel()
            terminated.cancel()
            interrupted = not starting.done()
            if interrupted:
                starting.cancel()
            await asyncio.gather(starting, cancelled, terminated, return_exceptions=True)

        # A terminate request wins over everything else: the caller has already been promised the stop.
        if terminate.is_set():
            await _stop_shielded(worker)
            return _issue_result("cancelled", "cancelled", "the browser launch was terminated")
        if interrupted:
            await _stop_shielded(worker)
            if cancellation.requested():
                return _issue_result("cancelled", "cancelled", "the browser launch was cancelled")
            return _issue_result("timed_out", "timeout", "the browser worker did not start before the deadline")
        try:
            browser = starting.result()
        except BrowserWorkerUnavailable as error:
            await _stop_shielded(worker)
            if time.monotonic() >= deadline:
                return _issue_result("timed_out", "timeout", f"the browser worker did not start in time: {error}")
            return _issue_result("failed", "provider_unavailable", str(error))
        if cancellation.requested():
            await _stop_shielded(worker)
            return _issue_result("cancelled", "cancelled", "the browser launch was cancelled")

        session = _Session(worker, browser)
        self._sessions[handle] = session
        browser.on("disconnected", lambda _browser: self._disconnected(handle, session))
        if not browser.is_connected():
            del self._sessions[handle]
            await _stop_shielded(worker)
            return _issue_result("failed", "provider_unavailable", "the browser disconnected as it started")
        return ProviderResult("completed", EngineHandle(handle))

    def _disconnected(self, handle: str, session: _Session) -> None:
        if self._sessions.get(handle) is not session or session.lost:
            return
        session.lost = True
        logger.warning("the browser of engine handle %s disconnected unexpectedly", handle)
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
            await _stop_shielded(session.worker)
        return ProviderResult("completed", None)

    async def terminate_all(self) -> None:
        """Refuse further launches, stop every start in progress and every worker the engine holds."""
        self._closed = True
        launches = list(self._starting.values())
        for starting in launches:
            starting.terminate.set()
        sessions, self._sessions = self._sessions, {}
        # Every stop and every launch's end is started before anything is awaited, and the wait outlasts the
        # caller's cancellation, so a cancelled terminate_all still stops every worker before it re-raises.
        waits: list[asyncio.Future[Any]] = [
            asyncio.ensure_future(_stop_shielded(session.worker)) for session in sessions.values()
        ]
        waits += [asyncio.ensure_future(starting.ended.wait()) for starting in launches]
        cancelled = False
        while not all(wait.done() for wait in waits):
            try:
                await asyncio.shield(asyncio.gather(*waits, return_exceptions=True))
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    def browser(self, handle: str) -> Browser:
        """The connected browser of a launched handle; ``KeyError`` for an unknown or terminated one."""
        return self._sessions[handle].browser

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
        return self.browser(handle).version
