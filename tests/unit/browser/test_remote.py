"""RemoteController: the service's side of a browser worker's controller host (AD-437)."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import socket
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from grenslan.browser import remote as remote_module
from grenslan.browser.host import ControllerHost, HostEngine
from grenslan.browser.protocol import (
    MAX_FRAME_BYTES,
    MAX_FRAMES_PER_CALL,
    ProtocolViolation,
    WorkerConnection,
    check_bounds,
    encode,
    read_frame,
    reply_frames,
    write_frame,
)
from grenslan.browser.remote import LOST_MESSAGE, REPLY_RESERVE_S, RemoteController
from grenslan.providers.contract import (
    BrowserPage,
    BrowserSession,
    BrowserSessionRequest,
    EngineHandle,
    Issue,
    Limits,
    Link,
    Navigation,
    Observation,
    ProviderExecutionContext,
    ProviderResult,
    StagedResource,
)

LIMITS = Limits(
    max_input_bytes=1,
    max_download_bytes=10_000_000,
    max_output_bytes=1,
    max_temp_bytes=1,
    max_memory_bytes=1,
    max_cpu_ms=1,
    max_pixels=1,
    max_expansion_bytes=1,
    max_recursion=1,
    max_items=1,
    max_redirects=0,
    max_retries=0,
)
PAGE = BrowserPage("h1", "p1", "https://example.test/", "2026-12-13T00:00:00Z", True, "Example")
LOST: ProviderResult[Any] = ProviderResult("interrupted", None, (Issue("interrupted", LOST_MESSAGE),))


class Cancellation:
    def __init__(self) -> None:
        self.event = asyncio.Event()

    def requested(self) -> bool:
        return self.event.is_set()

    async def wait(self) -> None:
        await self.event.wait()


@dataclass
class Resources:
    """The service's staging: keeps what it is given, or refuses past ``budget`` bytes as the core does."""

    budget: int = 100 * 1024 * 1024
    received: list[bytes] = field(default_factory=list)
    finished: int = 0

    def read(self, resource: Any) -> AsyncIterator[bytes]:
        raise NotImplementedError

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        total = 0
        async for chunk in chunks:
            total += len(chunk)
            if total > self.budget:
                raise PermissionError("over the staging budget")
            self.received.append(chunk)
        self.finished += 1
        return StagedResource("h1", media_type, total)


def context(resources: Resources | None = None, seconds: float = 10.0) -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="r",
        operation_id=None,
        provider_id="browser",
        deadline_monotonic=time.monotonic() + seconds,
        limits=LIMITS,
        budget_handle="b",
        resource_scope=(),
        resources=resources or Resources(),
        cancellation=Cancellation(),
        network_scope_id="n",
        disclosure_scope_id="d",
    )


class Controller:
    """The controller the host runs: answers navigations as the test asks."""

    def __init__(self, engine: HostEngine) -> None:
        self.engine = engine

    async def attach(
        self, engine: EngineHandle, request: BrowserSessionRequest, context: ProviderExecutionContext | None
    ) -> ProviderResult[BrowserSession]:
        return ProviderResult("completed", BrowserSession(engine.handle, "open", request.profile.profile_id))

    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]:
        if request.url.endswith("/stage"):

            async def chunks() -> AsyncIterator[bytes]:
                for _ in range(32):
                    yield b"x" * 65536

            try:
                await context.resources.stage(chunks(), "image/png")
            except PermissionError:
                return ProviderResult("partial", PAGE, (Issue("resource_limit", "the screenshot was not kept"),))
        if request.url.endswith("/wait"):
            await context.cancellation.wait()
            return ProviderResult("cancelled", None, (Issue("cancelled", "canceled"),))
        if request.url.endswith("/egress"):
            # The page allowance (none, in these tests) plus the call's download limit.
            allowance = context.limits.max_download_bytes
            await self.engine.renew_egress(request.session, allowance)
            assert await self.engine.egress_remaining(request.session) == allowance
        return ProviderResult("completed", PAGE)


class Engine:
    def __init__(self, connection: WorkerConnection) -> None:
        self._connection = connection
        self.lost: list[tuple[str, str]] = []
        self.allowance = 0
        self.downloads = Path("/nonexistent")

    def connection(self, handle: str) -> WorkerConnection:
        return self._connection

    def lose(self, handle: str, kind: str) -> None:
        self.lost.append((handle, kind))

    def renew_egress(self, handle: str, allowance: int) -> None:
        self.allowance = allowance

    def egress_remaining(self, handle: str) -> int:
        return self.allowance

    def downloads_directory(self, handle: str) -> Path:
        return self.downloads


Peer = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Coroutine[Any, Any, None]]


@contextlib.asynccontextmanager
async def remote(
    tmp_path: Path, peer: Peer | None = None, *, buffer_bytes: int | None = None
) -> AsyncIterator[tuple[RemoteController, Engine]]:
    """A RemoteController connected to a real ControllerHost, or to ``peer`` standing in for a hostile one."""
    host_socket, service_socket = socket.socketpair()
    if buffer_bytes is not None:
        for side in (host_socket, service_socket):
            side.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, buffer_bytes)
            side.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, buffer_bytes)
    host_reader, host_writer = await asyncio.open_connection(sock=host_socket)
    reader, writer = await asyncio.open_connection(sock=service_socket)
    if peer is None:
        host = ControllerHost(object(), tmp_path, "131.0.0.0", controller_factory=lambda e, s: Controller(e))
        task = asyncio.create_task(host.serve(host_reader, host_writer))
    else:
        task = asyncio.create_task(peer(host_reader, host_writer))
    # The worker reads the host's hello before the connection is handed over.
    hello = await read_frame(reader, time.monotonic() + 5)
    assert hello["kind"] == "hello"
    engine = Engine(WorkerConnection(reader, writer, "131.0.0.0"))
    controller = RemoteController(engine, {}, close_seconds=0.5)
    try:
        yield controller, engine
    finally:
        for connection in list(controller._connections.values()):
            connection.close()
        task.cancel()
        with contextlib.suppress(BaseException):
            await task


def navigation(path: str = "/") -> Navigation:
    return Navigation("h1", "https://example.test" + path, "load")


async def test_results_match_the_controllers(tmp_path: Path) -> None:
    async with remote(tmp_path) as (controller, engine):
        assert await controller.navigate(navigation(), context()) == ProviderResult("completed", PAGE)
    assert engine.lost == []


async def test_staged_outputs_reach_the_context_resources(tmp_path: Path) -> None:
    resources = Resources()
    async with remote(tmp_path) as (controller, _):
        assert await controller.navigate(navigation("/stage"), context(resources)) == ProviderResult("completed", PAGE)
    assert b"".join(resources.received) == b"x" * (2 * 1024 * 1024)
    assert resources.finished == 1


async def test_a_stage_over_budget_is_refused_as_the_controller_expects(tmp_path: Path) -> None:
    resources = Resources(budget=1024 * 1024)
    async with remote(tmp_path) as (controller, engine):
        result = await controller.navigate(navigation("/stage"), context(resources))
    assert result.outcome == "partial"
    assert [issue.code for issue in result.issues] == ["resource_limit"]
    assert resources.finished == 0
    assert engine.lost == []


async def test_egress_queries_reach_the_engine(tmp_path: Path) -> None:
    async with remote(tmp_path) as (controller, engine):
        assert (await controller.navigate(navigation("/egress"), context())).outcome == "completed"
    assert engine.allowance == LIMITS.max_download_bytes


async def test_cancellation_is_forwarded(tmp_path: Path) -> None:
    call = context()
    async with remote(tmp_path) as (controller, _):
        task = asyncio.create_task(controller.navigate(navigation("/wait"), call))
        await asyncio.sleep(0.05)
        call.cancellation.event.set()  # type: ignore[attr-defined]
        result = await asyncio.wait_for(task, 5)
    assert result.outcome == "cancelled"


async def serve_requests(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, answer: Callable[[dict[str, Any]], list[Any]]
) -> None:
    """A hostile host: says hello, then answers each request with the frames ``answer`` returns, raw bytes allowed."""
    await write_frame(writer, {"kind": "hello", "version": 1, "browser_version": "131.0.0.0"})
    while True:
        frame = await read_frame(reader, time.monotonic() + 60)
        if frame.get("kind") != "request":
            continue
        for item in answer(frame):
            if isinstance(item, bytes):
                writer.write(item)
                await writer.drain()
            else:
                await write_frame(writer, item)


def hostile(answer: Callable[[dict[str, Any]], list[Any]]) -> Peer:
    async def peer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await serve_requests(reader, writer, answer)

    return peer


def renewal(query_id: int, allowance: int) -> dict[str, Any]:
    return {"kind": "query", "id": query_id, "method": "renew_egress", "args": {"allowance": allowance}}


def stage_query(request: dict[str, Any], media_type: str = "image/png") -> dict[str, Any]:
    return {"kind": "query", "id": 1, "call": request["id"], "method": "stage", "args": {"media_type": media_type}}


def page_reply(request_id: int, **changes: Any) -> list[dict[str, Any]]:
    value = encode(ProviderResult("completed", PAGE))
    value["value"].update(changes)
    return reply_frames(request_id, json.dumps({"ok": value}))


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (lambda request: [(MAX_FRAME_BYTES + 1).to_bytes(4, "big") + b"{}"], "oversized"),
        (lambda request: page_reply(request["id"], title="t" * 10_000), "bound"),
        (lambda request: page_reply(request["id"] + 1), "unexpected"),
        (lambda request: [*page_reply(request["id"]), *page_reply(request["id"])], None),
        (lambda request: [{"kind": "event", "kind2": "x"}], "unexpected"),
        (
            lambda request: [{"kind": "query", "id": 1, "call": request["id"], "method": "exec", "args": {}}],
            "unexpected",
        ),
        (lambda request: [{"kind": "chunk", "stage": 5, "data": "AAAA"}], "unexpected"),
        (lambda request: [{"kind": "reply", "id": request["id"], "part": "{}", "more": False}], "malformed"),
        (
            lambda request: [{"kind": "reply", "id": request["id"], "part": '{"ok": {"@type": "X"}}', "more": False}],
            "malformed",
        ),
        (lambda request: [{"kind": "reply", "id": [request["id"]], "part": "{}", "more": False}], "unexpected"),
        (lambda request: [(200_000).to_bytes(4, "big") + b"[" * 200_000], "malformed"),
        (
            lambda request: [{"kind": "reply", "id": request["id"], "part": '{"raise": [1]}', "more": False}],
            "malformed",
        ),
        (
            lambda request: [{"kind": "reply", "id": request["id"], "part": '{"raise": "SystemExit"}', "more": False}],
            "malformed",
        ),
        (lambda request: [{"kind": "chunk", "stage": [1], "data": "AAAA"}], "unexpected"),
        (lambda request: [renewal(1, 10**18)], "bound"),
        (lambda request: [renewal(1, LIMITS.max_download_bytes), renewal(2, LIMITS.max_download_bytes)], "bound"),
        (lambda request: [stage_query(request, media_type=""), {"kind": "end", "stage": 1}], "malformed"),
        (lambda request: [stage_query(request), *page_reply(request["id"])], "unexpected"),
        (lambda request: [{**stage_query(request), "call": [request["id"]]}], "unexpected"),
    ],
)
async def test_a_hostile_reply_loses_the_worker_and_answers_interrupted(
    tmp_path: Path, answer: Callable[[dict[str, Any]], list[Any]], kind: str | None
) -> None:
    async with remote(tmp_path, hostile(answer)) as (controller, engine):
        first = await controller.navigate(navigation(), context())
        if kind is None:
            # A second reply to an answered call is a reply to no call in flight.
            await asyncio.sleep(0.1)
            assert first == ProviderResult("completed", PAGE)
            assert engine.lost == [("h1", "unexpected")]
            return
        assert first == LOST
        assert engine.lost == [("h1", kind)]
        assert await controller.navigate(navigation(), context()) == LOST


async def test_a_reply_past_its_bound_loses_the_worker(tmp_path: Path) -> None:
    started = time.monotonic()
    async with remote(tmp_path, hostile(lambda request: [])) as (controller, engine):
        assert await controller.navigate(navigation(), context(seconds=0.2)) == LOST
    assert time.monotonic() - started < 0.2 + REPLY_RESERVE_S + 1
    assert engine.lost == [("h1", "timeout")]


async def test_a_lost_call_leaves_no_unretrieved_exception(tmp_path: Path) -> None:
    """The loss a timed-out call records on its reply is read before the call is dropped, so the event loop
    never reports an exception that was never retrieved."""
    reported: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _, context: reported.append(context))
    try:
        async with remote(tmp_path, hostile(lambda request: [])) as (controller, _):
            assert await controller.navigate(navigation(), context(seconds=0.2)) == LOST
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(None)
    assert [entry["message"] for entry in reported] == []


async def test_a_header_then_silence_ends_at_the_reply_bound(tmp_path: Path) -> None:
    async with remote(tmp_path, hostile(lambda request: [(100).to_bytes(4, "big") + b"{"])) as (controller, engine):
        assert await controller.navigate(navigation(), context(seconds=0.2)) == LOST
    assert engine.lost == [("h1", "timeout")]


async def test_a_flood_of_frames_past_the_cap_is_a_violation(tmp_path: Path) -> None:
    def flood(request: dict[str, Any]) -> list[Any]:
        query = {"kind": "query", "id": 0, "method": "egress_remaining", "args": {}}
        return [{**query, "id": n} for n in range(1, MAX_FRAMES_PER_CALL + 2)]

    async with remote(tmp_path, hostile(flood)) as (controller, engine):
        assert await controller.navigate(navigation(), context()) == LOST
    assert engine.lost == [("h1", "oversized")]


async def test_eof_answers_interrupted(tmp_path: Path) -> None:
    async def closes(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await write_frame(writer, {"kind": "hello", "version": 1, "browser_version": "131.0.0.0"})
        await read_frame(reader, time.monotonic() + 5)  # configure
        writer.close()

    async with remote(tmp_path, closes) as (controller, engine):
        assert await controller.navigate(navigation(), context()) == LOST
    assert engine.lost == [("h1", "truncated")]


async def test_cancel_mid_stage_leaves_no_staged_resource(tmp_path: Path) -> None:
    async def stalls(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def answer(request: dict[str, Any]) -> None:
            await write_frame(
                writer,
                {
                    "kind": "query",
                    "id": 1,
                    "call": request["id"],
                    "method": "stage",
                    "args": {"media_type": "image/png"},
                },
            )
            await write_frame(writer, {"kind": "chunk", "stage": 1, "data": "AAAA"})

        await write_frame(writer, {"kind": "hello", "version": 1, "browser_version": "131.0.0.0"})
        while True:
            frame = await read_frame(reader, time.monotonic() + 60)
            if frame.get("kind") == "request":
                await answer(frame)
            if frame.get("kind") == "cancel":
                writer.close()
                return

    resources = Resources()
    call = context(resources)
    async with remote(tmp_path, stalls) as (controller, _):
        task = asyncio.create_task(controller.navigate(navigation(), call))
        await asyncio.sleep(0.1)
        call.cancellation.event.set()  # type: ignore[attr-defined]
        assert await asyncio.wait_for(task, 5) == LOST
    assert resources.finished == 0


class DownloadResources(Resources):
    async def stage_download(
        self,
        chunks: AsyncIterator[bytes],
        *,
        media_type: str,
        requested_url: str,
        final_url: str,
        generated_by_page: bool,
        filename: str | None,
    ) -> StagedResource:
        return await self.stage(chunks, media_type)


async def test_the_downloads_backstop_stops_a_worker_over_its_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote_module, "BACKSTOP_MARGIN_BYTES", 1024)
    monkeypatch.setattr(remote_module, "BACKSTOP_INTERVAL_S", 0.01)
    call = context(DownloadResources())
    async with remote(tmp_path) as (controller, engine):
        engine.downloads = tmp_path
        task = asyncio.create_task(controller.navigate(navigation("/wait"), call))
        await asyncio.sleep(0.1)
        assert engine.lost == []
        # One download per action of at most LIMITS.max_download_bytes, plus the margin, is the bound; files in a
        # subdirectory count too.
        (tmp_path / "a").write_bytes(b"x" * (LIMITS.max_download_bytes // 2))
        (tmp_path / "nested").mkdir()
        (tmp_path / "nested" / "b").write_bytes(b"x" * (LIMITS.max_download_bytes // 2 + 1025))
        assert await asyncio.wait_for(task, 5) == LOST
    assert engine.lost == [("h1", "bound")]


@pytest.mark.parametrize("blocked", ["request", "reply"])
async def test_a_host_that_stops_reading_is_lost_at_the_send_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    """The service's writes are bounded: a request by its call's bound, a query's reply by ``SEND_BOUND_S``."""
    monkeypatch.setattr(remote_module, "SEND_BOUND_S", 0.5)
    write = write_frame

    async def full_socket(writer: Any, message: Any) -> None:
        if message.get("kind") == blocked:
            await asyncio.Event().wait()  # a socket the host has stopped reading stays full
        await write(writer, message)

    monkeypatch.setattr(remote_module, "write_frame", full_socket)
    query = {"kind": "query", "id": 1, "method": "egress_remaining", "args": {}}
    seconds = 0.5 if blocked == "request" else 30.0
    started = time.monotonic()
    async with remote(tmp_path, hostile(lambda request: [query])) as (controller, engine):
        assert await controller.navigate(navigation(), context(seconds=seconds)) == LOST
    # A request waits until its call's bound, the deadline plus REPLY_RESERVE_S; a reply far less than 30 s.
    assert time.monotonic() - started < 0.5 + REPLY_RESERVE_S + 1
    assert engine.lost == [("h1", "timeout")]


def test_every_string_and_list_of_a_result_is_bounded() -> None:
    long_anchor = Observation(PAGE, links=(Link("https://example.test/", None, "internal", "a" * 9000),))
    with pytest.raises(ProtocolViolation, match="bound"):
        check_bounds(ProviderResult("completed", long_anchor))
    many_issues = tuple(Issue("resource_limit", "x") for _ in range(1000))
    with pytest.raises(ProtocolViolation, match="bound"):
        check_bounds(ProviderResult("partial", PAGE, many_issues))
    with pytest.raises(ProtocolViolation, match="bound"):
        check_bounds(ProviderResult("completed", Observation(PAGE, text="t" * 101)), text_chars=99)
    check_bounds(ProviderResult("completed", Observation(PAGE, text="t" * 100)), text_chars=99)
