"""The service's side of each browser worker's controller (AD-437).

``RemoteController`` has the methods the browser provider calls on a
controller, and answers them through the worker's controller host
(``grenslan.browser.host``) over the bounded protocol
(``grenslan.browser.protocol``). It holds no Playwright object; every value
the host returns is untrusted and is decoded strictly and checked against the
controller's bounds before it is used.

Each worker has one connection, read by one task. On it the service sends one
``configure`` with the controller's settings, then requests, each with its
context's remaining seconds, limits and whether it may stage downloads, and a
``cancel`` when the call's cancellation is requested. The host's queries are
answered here: staging through the call's own ``context.resources``, fed by
the ``chunk`` frames that follow the query, and the worker's egress allowance
through the engine.

A reply is waited for until the call's deadline plus ``REPLY_RESERVE_S``, or
for a call without a context until ``close_seconds`` plus that reserve.
Anything else from the host — a frame it may not send, a malformed or
oversized one, more than ``MAX_FRAMES_PER_CALL`` frames other than chunks
while a call runs, a result over its bounds, a late reply or the connection's
end — loses the worker: the engine stops it, and every call on it answers
``interrupted``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import os
import time
import weakref
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from grenslan.browser.host import METHODS, RAISED
from grenslan.browser.profiles import ObservedIdentity
from grenslan.browser.protocol import (
    MAX_FRAMES_PER_CALL,
    ProtocolViolation,
    ReplyAssembler,
    WorkerConnection,
    check_bounds,
    decode,
    encode,
    read_frame,
    write_frame,
)
from grenslan.browser.write_guard import Refusal
from grenslan.providers.contract import (
    BrowserPage,
    BrowserSession,
    BrowserSessionRequest,
    DownloadAccess,
    EngineHandle,
    Identifier,
    InteractionRequest,
    InteractionResult,
    Issue,
    Navigation,
    Observation,
    ObservationRequest,
    ProviderExecutionContext,
    ProviderResult,
    Screenshot,
    ScreenshotRequest,
    StagedResource,
)

logger = logging.getLogger(__name__)

# How long past a call's deadline its reply may come: the controller's shielded cleanup and a context's close.
REPLY_RESERVE_S = 5.0
# The close bound of a call without a context when none is configured.
DEFAULT_CLOSE_SECONDS = 5.0
LOST_MESSAGE = "the browser session's browser was lost"
# Staged chunks queued between the connection's reader and a stage before the reader waits.
STAGE_QUEUE = 4
# How often the service measures a worker's downloads directory while a call may download.
BACKSTOP_INTERVAL_S = 0.25
# What the directory may hold past the action's limits before the worker is lost: the host's own watch polls,
# and a fast writer can pass a limit by what it writes between two of its polls.
BACKSTOP_MARGIN_BYTES = 64 * 1024 * 1024
# How long the service waits to write a cancel or a query's reply; a host that stops reading is lost.
SEND_BOUND_S = 5.0

RESULTS: dict[str, Any] = {
    "attach": ProviderResult[BrowserSession],
    "detach": ProviderResult[None],
    "identity": ObservedIdentity,
    "refusals": tuple[tuple[Refusal, ...], int],
    "navigate": ProviderResult[BrowserPage],
    "observe": ProviderResult[Observation],
    "interact": ProviderResult[InteractionResult],
    "screenshot": ProviderResult[Screenshot],
}
_EXCEPTIONS: dict[str, type[Exception]] = {
    "KeyError": KeyError,
    "ValueError": ValueError,
    "TimeoutError": TimeoutError,
    "RuntimeError": RuntimeError,
}
assert set(_EXCEPTIONS) == set(RAISED)  # noqa: S101 - the two sides name the same exceptions
assert set(RESULTS) == set(METHODS)  # noqa: S101 - and the same methods


class RemoteEngine(Protocol):
    """What ``RemoteController`` needs of the engine: each handle's connection, and its worker's egress and loss."""

    def connection(self, handle: str) -> WorkerConnection: ...
    def lose(self, handle: str, kind: str) -> None: ...
    def downloads_directory(self, handle: str) -> Path: ...
    def renew_egress(self, handle: str, allowance: int) -> None: ...
    def egress_remaining(self, handle: str) -> int: ...


class WorkerLost(Exception):
    """The worker's connection ended or broke the protocol; every call on it answers ``interrupted``."""


@dataclass
class _Call:
    context: ProviderExecutionContext | None
    reply: asyncio.Future[Any]
    assembler: ReplyAssembler = field(default_factory=ReplyAssembler)
    renewed: bool = False
    # The frames the host sent for this call: its reply, its stages' queries, chunks and ends.
    frames: int = 0


@dataclass
class _Stage:
    call: int
    queue: asyncio.Queue[bytes | None]
    task: asyncio.Task[None] | None = None
    open: bool = True


class _Connection:
    """One worker's connection: its writer, the calls in flight, and the task that reads every frame."""

    def __init__(
        self,
        handle: str,
        connection: WorkerConnection,
        engine: RemoteEngine,
        downloads_per_action: int,
        action_bytes: int,
        on_end: Callable[[_Connection], None],
    ) -> None:
        self.handle = handle
        self._on_end = on_end
        self.source = connection
        self._downloads_per_action = downloads_per_action
        self._action_bytes = action_bytes
        self._reader = connection.reader
        self._writer = connection.writer
        self._engine = engine
        self._write_lock = asyncio.Lock()
        self._next = 1
        self._calls: dict[int, _Call] = {}
        self._stages: dict[int, _Stage] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._frames = 0
        self.lost: str | None = None
        self._read_task = asyncio.create_task(self._read())

    async def send(self, message: Mapping[str, Any], bound: float) -> None:
        """Write ``message`` by ``bound`` (a monotonic time); a host that has not read it by then is lost."""
        if self.lost is not None:
            raise WorkerLost(self.lost)

        async def write() -> None:
            async with self._write_lock:
                await write_frame(self._writer, message)

        try:
            await asyncio.wait_for(write(), max(bound - time.monotonic(), 0.0))
        except TimeoutError:
            self._lose("timeout")
            raise WorkerLost("timeout") from None
        except ConnectionError, OSError:
            self._lose("truncated")
            raise WorkerLost(self.lost or "truncated") from None

    async def call(self, method: str, args: list[Any], context: ProviderExecutionContext | None, bound: float) -> Any:
        """Send a request and wait for its decoded reply payload until ``bound`` (a monotonic time)."""
        request_id = self._next
        self._next += 1
        call = _Call(context, asyncio.get_running_loop().create_future())
        if not self._calls:
            # Frames that belong to no one call (egress queries) are counted while the connection is busy.
            self._frames = 0
        self._calls[request_id] = call
        watcher: asyncio.Task[None] | None = None
        try:
            await self.send(
                {"kind": "request", "id": request_id, "method": method, "args": args, "context": _context(context)},
                bound,
            )
            if context is not None:
                watcher = asyncio.create_task(self._watch(request_id, context))
            remaining = bound - time.monotonic()
            try:
                return await asyncio.wait_for(asyncio.shield(call.reply), max(remaining, 0.0))
            except TimeoutError:
                self._lose("timeout")
                raise WorkerLost("timeout") from None
        finally:
            self._calls.pop(request_id, None)
            if call.reply.done() and not call.reply.cancelled():
                # A loss recorded on the reply after its waiter gave up is read here, so it is not reported as an
                # exception never retrieved.
                call.reply.exception()
            if watcher is not None:
                watcher.cancel()
            # The call's stages end with it: a chunk or end the host sends for one later breaks the protocol.
            for stage_id, stage in list(self._stages.items()):
                if stage.call == request_id:
                    if stage.task is not None:
                        stage.task.cancel()
                    del self._stages[stage_id]

    async def _watch(self, request_id: int, context: ProviderExecutionContext) -> None:
        """Forward the call's cancellation, and while it may download, keep the downloads backstop."""
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._forward_cancel(request_id, context))
            if isinstance(context.resources, DownloadAccess):
                tasks.create_task(self._backstop(context.limits.max_download_bytes))

    async def _forward_cancel(self, request_id: int, context: ProviderExecutionContext) -> None:
        await context.cancellation.wait()
        with contextlib.suppress(WorkerLost):
            await self.send({"kind": "cancel", "id": request_id}, time.monotonic() + SEND_BOUND_S)

    async def _backstop(self, max_download_bytes: int) -> None:
        """Lose the worker if its downloads directory outgrows what its host's own watch lets an action keep."""
        bound = self._downloads_per_action * max_download_bytes + BACKSTOP_MARGIN_BYTES
        directory = self._engine.downloads_directory(self.handle)
        while self.lost is None:
            if await asyncio.to_thread(_directory_bytes, directory) > bound:
                self._lose("bound")
                return
            await asyncio.sleep(BACKSTOP_INTERVAL_S)

    async def _read(self) -> None:
        try:
            while True:
                # A frame may come at any time; an idle connection is bounded by the worker's lifetime.
                frame = await read_frame(self._reader, time.monotonic() + 365 * 24 * 3600.0)
                await self._receive(frame)
        except ProtocolViolation as violation:
            self._lose(violation.kind)
        except ConnectionError, OSError:
            self._lose("truncated")
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - whatever a frame does to the reader, its worker is lost
            logger.warning("a browser worker's frame could not be read (%s)", type(error).__name__)
            self._lose("malformed")

    async def _receive(self, frame: Mapping[str, Any]) -> None:
        kind = frame.get("kind")
        if kind == "chunk":
            await self._chunk(frame)
            return
        self._count(self._owner(frame))
        if kind == "reply":
            request_id = frame.get("id")
            call = self._calls.get(request_id) if isinstance(request_id, int) else None
            if call is None or call.reply.done():
                raise ProtocolViolation("unexpected", "a reply to no call in flight")
            if any(stage.call == request_id and stage.open for stage in self._stages.values()):
                raise ProtocolViolation("unexpected", "a reply before the end of its call's stage")
            payload = call.assembler.add(frame)
            if payload is not None:
                call.reply.set_result(payload)
        elif kind == "query":
            self._query(frame)
        elif kind == "end":
            stage = self._stage_of(frame)
            if stage is None or not stage.open:
                raise ProtocolViolation("unexpected", "the end of no stage")
            stage.open = False
            if stage.task is not None and stage.task.done():
                del self._stages[frame["stage"]]
            else:
                await stage.queue.put(None)
        else:
            raise ProtocolViolation("unexpected", "a frame the host may not send")

    async def _chunk(self, frame: Mapping[str, Any]) -> None:
        stage = self._stage_of(frame)
        data = frame.get("data")
        if stage is None or not stage.open or not isinstance(data, str):
            raise ProtocolViolation("unexpected", "a chunk of no stage")
        try:
            chunk = base64.b64decode(data, validate=True)
        except binascii.Error:
            raise ProtocolViolation("malformed", "a chunk that is not base64") from None
        if stage.task is not None and stage.task.done():
            # The stage has refused or failed; the rest of its bytes are dropped, and counted like other frames.
            self._count(stage.call)
            return
        await stage.queue.put(chunk)

    def _owner(self, frame: Mapping[str, Any]) -> int | None:
        """The call a frame belongs to, when it names one: a reply's own, a stage query's, a stage end's."""
        kind = frame.get("kind")
        if kind == "reply":
            owner = frame.get("id")
        elif kind == "query":
            owner = frame.get("call")
        elif kind == "end":
            stage = self._stage_of(frame)
            owner = stage.call if stage is not None else None
        else:
            owner = None
        return owner if isinstance(owner, int) and owner in self._calls else None

    def _count(self, owner: int | None) -> None:
        """Count a frame against its call's cap, or against the busy connection's when it names no call."""
        call = self._calls.get(owner) if owner is not None else None
        if call is None:
            self._frames += 1
            count = self._frames
        else:
            call.frames += 1
            count = call.frames
        if count > MAX_FRAMES_PER_CALL:
            raise ProtocolViolation("oversized", "too many frames during one call")

    def _stage_of(self, frame: Mapping[str, Any]) -> _Stage | None:
        stage_id = frame.get("stage")
        return self._stages.get(stage_id) if isinstance(stage_id, int) else None

    def _query(self, frame: Mapping[str, Any]) -> None:
        query_id, method, args = frame.get("id"), frame.get("method"), frame.get("args")
        if not isinstance(query_id, int) or query_id in self._stages or not isinstance(args, dict):
            raise ProtocolViolation("malformed", "a query without its id or arguments")
        if method in ("stage", "stage_download"):
            call_id = frame.get("call")
            call = self._calls.get(call_id) if isinstance(call_id, int) else None
            if call is None or call.context is None or call.reply.done():
                raise ProtocolViolation("unexpected", "a stage for no call in flight")
            stage = _Stage(call_id, asyncio.Queue(STAGE_QUEUE))  # type: ignore[arg-type]
            self._stages[query_id] = stage
            stage.task = self._spawn(self._stage(query_id, method, args, call.context, stage))
        elif method == "renew_egress":
            allowance = args.get("allowance")
            if isinstance(allowance, bool) or not isinstance(allowance, int) or allowance < 0:
                raise ProtocolViolation("malformed", "an egress allowance that is not a count")
            # The egress allowance is the service's to set (AD-400): once per action, to the action's page bytes
            # plus its call's download limit, during a call in flight.
            call = next(
                (
                    candidate
                    for candidate in self._calls.values()
                    if candidate.context is not None
                    and not candidate.renewed
                    and not candidate.reply.done()
                    and allowance == self._action_bytes + candidate.context.limits.max_download_bytes
                ),
                None,
            )
            if call is None:
                raise ProtocolViolation("bound", "an egress renewal that no call in flight allows")
            call.renewed = True
            self._spawn(self._answer(query_id, lambda: self._engine.renew_egress(self.handle, allowance)))
        elif method == "egress_remaining":
            self._spawn(self._answer(query_id, lambda: self._engine.egress_remaining(self.handle)))
        else:
            raise ProtocolViolation("unexpected", "a query the host may not make")

    def _spawn(self, work: Any) -> asyncio.Task[None]:
        task: asyncio.Task[None] = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _answer(self, query_id: int, work: Any) -> None:
        try:
            payload: dict[str, Any] = {"ok": work()}
        except Exception:  # noqa: BLE001 - the host learns only that the query failed
            payload = {"raise": "RuntimeError"}
        await self._reply(query_id, payload)

    async def _stage(
        self, query_id: int, method: str, args: Mapping[str, Any], context: ProviderExecutionContext, stage: _Stage
    ) -> None:
        async def chunks() -> AsyncIterator[bytes]:
            while (chunk := await stage.queue.get()) is not None:
                yield chunk

        try:
            staged = await self._staged(method, args, context, chunks())
            payload: dict[str, Any] = {"ok": encode(staged)}
        except PermissionError:
            payload = {"raise": "PermissionError"}
        except ProtocolViolation as violation:
            self._lose(violation.kind)
            return
        except Exception as error:  # noqa: BLE001 - the host learns only that staging failed
            logger.info("a worker's output could not be staged (%s)", type(error).__name__)
            payload = {"raise": "RuntimeError"}
        finally:
            # Unread chunks are dropped; the reader no longer queues for this stage.
            while not stage.queue.empty():
                stage.queue.get_nowait()
        await self._reply(query_id, payload)
        if not stage.open:
            # Its end has arrived; until then, the chunks the host still sends are dropped.
            self._stages.pop(query_id, None)

    @staticmethod
    async def _staged(
        method: str, args: Mapping[str, Any], context: ProviderExecutionContext, chunks: AsyncIterator[bytes]
    ) -> StagedResource:
        media_type = args.get("media_type")
        if not isinstance(media_type, str) or not 0 < len(media_type) <= 255:
            raise ProtocolViolation("malformed", "a stage without its media type")
        if method == "stage":
            return await context.resources.stage(chunks, media_type)
        if not isinstance(context.resources, DownloadAccess):
            raise PermissionError("the call does not stage downloads")
        requested_url, final_url = args.get("requested_url"), args.get("final_url")
        generated, filename = args.get("generated_by_page"), args.get("filename")
        if not isinstance(requested_url, str) or not isinstance(generated, bool):
            raise ProtocolViolation("malformed", "a download without its address")
        if not isinstance(final_url, str):
            raise ProtocolViolation("malformed", "a download's final address that is not a string")
        if filename is not None and (not isinstance(filename, str) or len(filename) > 1024):
            raise ProtocolViolation("malformed", "a download's file name over its bound")
        from grenslan.search.urls import MAX_URL_CHARS

        if len(requested_url) > MAX_URL_CHARS or len(final_url) > MAX_URL_CHARS:
            raise ProtocolViolation("bound", "a download's address over its bound")
        return await context.resources.stage_download(
            chunks,
            media_type=media_type,
            requested_url=requested_url,
            final_url=final_url,
            generated_by_page=generated,
            filename=filename,
        )

    async def _reply(self, query_id: int, payload: Mapping[str, Any]) -> None:
        text = json.dumps(payload, separators=(",", ":"))
        with contextlib.suppress(WorkerLost):
            await self.send(
                {"kind": "reply", "id": query_id, "part": text, "more": False}, time.monotonic() + SEND_BOUND_S
            )

    def _lose(self, kind: str) -> None:
        if self.lost is not None:
            return
        self.lost = kind
        for call in self._calls.values():
            if not call.reply.done():
                call.reply.set_exception(WorkerLost(kind))
        for stage in self._stages.values():
            if stage.task is not None:
                stage.task.cancel()
        for task in list(self._tasks):
            task.cancel()
        if asyncio.current_task() is not self._read_task:
            self._read_task.cancel()
        self._writer.transport.abort()  # a close would wait to flush what the host never reads
        self._on_end(self)
        self._engine.lose(self.handle, kind)

    def close(self) -> None:
        """End the connection without reporting a loss: its worker has been or is being terminated."""
        self.lost = self.lost or "closed"
        for call in self._calls.values():
            if not call.reply.done():
                call.reply.set_exception(WorkerLost(self.lost))
        self._read_task.cancel()
        for task in list(self._tasks):
            task.cancel()
        self._writer.transport.abort()  # a close would wait to flush what the host never reads
        self._on_end(self)


def _directory_bytes(directory: Path) -> int:
    """The bytes of the regular files in ``directory``, where the browser writes downloads, and in its
    subdirectories; links are not followed."""
    total = 0
    pending = [directory]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    with contextlib.suppress(OSError):
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


def _context(context: ProviderExecutionContext | None) -> dict[str, Any] | None:
    if context is None:
        return None
    return {
        "deadline_s": max(context.deadline_monotonic - time.monotonic(), 0.0),
        "limits": encode(context.limits),
        "download_access": isinstance(context.resources, DownloadAccess),
    }


def _text_chars(args: list[Any]) -> int | None:
    """The ``max_chars`` of an encoded observation request."""
    request = args[0] if args else None
    chars = request.get("max_chars") if isinstance(request, dict) else None
    return chars if isinstance(chars, int) and not isinstance(chars, bool) else None


def _lost() -> ProviderResult[Any]:
    return ProviderResult("interrupted", None, (Issue("interrupted", LOST_MESSAGE),))


class RemoteController:
    """The controller of every browser worker, each driven over its own connection to its controller host."""

    def __init__(
        self, engine: RemoteEngine, settings: Mapping[str, Any], *, close_seconds: float | None = None
    ) -> None:
        """``settings`` are the controller's, sent to each host in ``configure``; see ``host.playwright_controller``."""
        self._engine = engine
        self._settings = dict(settings)
        self._close_seconds = close_seconds
        self._connections: dict[str, _Connection] = {}
        # The connections that have ended: a handle whose worker is lost but not yet terminated still has one.
        self._ended: weakref.WeakSet[WorkerConnection] = weakref.WeakSet()

    @property
    def close_seconds(self) -> float:
        return DEFAULT_CLOSE_SECONDS if self._close_seconds is None else self._close_seconds

    @close_seconds.setter
    def close_seconds(self, seconds: float) -> None:
        self._close_seconds = seconds

    async def _connection(self, handle: str) -> _Connection:
        source = self._engine.connection(handle)
        if source in self._ended:
            raise WorkerLost("ended")
        existing = self._connections.get(handle)
        if existing is not None and existing.source is source:
            return existing
        if existing is not None:
            existing.close()  # the handle's worker was terminated and the handle launched again
        downloads = int(self._settings.get("max_downloads_per_action", 1))
        action_bytes = int(self._settings.get("max_action_bytes", 0))
        connection = _Connection(handle, source, self._engine, downloads, action_bytes, self._ended_connection)
        self._connections[handle] = connection
        settings = {**self._settings, "close_seconds": self._close_seconds}
        await connection.send({"kind": "configure", "settings": settings}, time.monotonic() + SEND_BOUND_S)
        return connection

    def _ended_connection(self, connection: _Connection) -> None:
        self._ended.add(connection.source)
        if self._connections.get(connection.handle) is connection:
            del self._connections[connection.handle]

    async def _call(self, handle: str, method: str, args: list[Any], context: ProviderExecutionContext | None) -> Any:
        connection = await self._connection(handle)
        if context is not None:
            bound = context.deadline_monotonic + REPLY_RESERVE_S
        else:
            # A detach may close its pages, its context and its downloads, each within the close bound.
            bound = time.monotonic() + 3 * self.close_seconds + REPLY_RESERVE_S
        payload = await connection.call(method, args, context, bound)
        if not isinstance(payload, dict) or len(payload) != 1:
            connection._lose("malformed")
            raise WorkerLost("malformed")
        if "raise" in payload:
            name = payload["raise"]
            if not isinstance(name, str) or name not in _EXCEPTIONS:
                connection._lose("malformed")
                raise WorkerLost("malformed")
            raise _EXCEPTIONS[name]("the browser worker's controller failed")
        if "ok" not in payload:
            connection._lose("malformed")
            raise WorkerLost("malformed")
        try:
            result = decode(RESULTS[method], payload["ok"]) if RESULTS[method] is not None else None
            check_bounds(result, text_chars=_text_chars(args) if method == "observe" else None)
        except ProtocolViolation as violation:
            connection._lose(violation.kind)
            raise WorkerLost(violation.kind) from None
        return result

    async def _result(
        self, handle: str, method: str, args: list[Any], context: ProviderExecutionContext | None
    ) -> ProviderResult[Any]:
        try:
            result: ProviderResult[Any] = await self._call(handle, method, args, context)
        except WorkerLost, KeyError:
            return _lost()
        return result

    async def attach(
        self, engine: EngineHandle, request: BrowserSessionRequest, context: ProviderExecutionContext | None
    ) -> ProviderResult[BrowserSession]:
        return await self._result(engine.handle, "attach", [encode(engine), encode(request)], context)

    async def detach(self, session: Identifier, context: ProviderExecutionContext | None) -> ProviderResult[None]:
        return await self._result(session, "detach", [session], context)

    async def identity(self, handle: str) -> ObservedIdentity:
        try:
            identity: ObservedIdentity = await self._call(handle, "identity", [handle], None)
        except WorkerLost as lost:
            raise KeyError(handle) from lost
        return identity

    async def refusals(self, handle: str) -> tuple[tuple[Refusal, ...], int]:
        try:
            refusals: tuple[tuple[Refusal, ...], int] = await self._call(handle, "refusals", [handle], None)
        except WorkerLost as lost:
            raise KeyError(handle) from lost
        return refusals

    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]:
        return await self._result(request.session, "navigate", [encode(request)], context)

    async def observe(
        self, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]:
        return await self._result(request.session, "observe", [encode(request)], context)

    async def interact(
        self, request: InteractionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[InteractionResult]:
        return await self._result(request.session, "interact", [encode(request)], context)

    async def screenshot(
        self, request: ScreenshotRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Screenshot]:
        return await self._result(request.session, "screenshot", [encode(request)], context)
