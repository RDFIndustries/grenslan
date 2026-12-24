"""The controller host that serves a browser worker's controller over the bounded protocol (AD-437)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import socket
import time
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from grenslan.browser.host import ControllerHost, HostEngine
from grenslan.browser.protocol import (
    CHUNK_BYTES,
    PROTOCOL_VERSION,
    ReplyAssembler,
    decode,
    encode,
    read_frame,
    write_frame,
)
from grenslan.providers.contract import (
    BrowserPage,
    Issue,
    Limits,
    Navigation,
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
PAGE = BrowserPage("s1", "p1", "https://example.test/", "2026-12-13T00:00:00Z", True, "Example")
STAGED = StagedResource("h1", "image/png", 2 * 1024 * 1024)


class FakeController:
    """Answers each call; ``navigate`` stages 2 MiB and records the context it was given."""

    def __init__(self, engine: HostEngine) -> None:
        self.engine = engine
        self.contexts: list[ProviderExecutionContext] = []
        self.release = asyncio.Event()

    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]:
        self.contexts.append(context)
        if request.url.endswith("/stage"):

            async def chunks() -> AsyncIterator[bytes]:
                for _ in range(32):
                    yield b"x" * 65536

            staged = await context.resources.stage(chunks(), "image/png")
            assert staged == STAGED
        if request.url.endswith("/wait"):
            await context.cancellation.wait()
            return ProviderResult("cancelled", None, (Issue("cancelled", "canceled"),))
        return ProviderResult("completed", PAGE)


class Peer:
    """The service's side of the connection, as a test drives it."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader, self.writer = reader, writer

    async def read(self) -> dict[str, Any]:
        return await read_frame(self.reader, time.monotonic() + 5)

    async def send(self, message: dict[str, Any]) -> None:
        await write_frame(self.writer, message)

    async def request(self, request_id: int, method: str, args: list[Any], context: dict[str, Any] | None) -> None:
        await self.send({"kind": "request", "id": request_id, "method": method, "args": args, "context": context})

    async def reply(self, first: dict[str, Any]) -> Any:
        assembler = ReplyAssembler()
        frame = first
        while True:
            assert frame["kind"] == "reply", frame
            done = assembler.add(frame)
            if done is not None:
                return done
            frame = await self.read()


@contextlib.asynccontextmanager
async def hosted(tmp_path: Path) -> AsyncIterator[tuple[Peer, list[FakeController]]]:
    host_socket, peer_socket = socket.socketpair()
    controllers: list[FakeController] = []

    def factory(engine: HostEngine, settings: Mapping[str, Any]) -> Any:
        controllers.append(FakeController(engine))
        return controllers[-1]

    host = ControllerHost(object(), tmp_path, "131.0.0.0", controller_factory=factory)
    host_reader, host_writer = await asyncio.open_connection(sock=host_socket)
    peer_reader, peer_writer = await asyncio.open_connection(sock=peer_socket)
    task = asyncio.create_task(host.serve(host_reader, host_writer))
    peer = Peer(peer_reader, peer_writer)
    try:
        yield peer, controllers
    finally:
        peer_writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, 5)


def context(deadline_s: float = 30, *, download_access: bool = False) -> dict[str, Any]:
    return {"deadline_s": deadline_s, "limits": encode(LIMITS), "download_access": download_access}


async def configured(peer: Peer) -> dict[str, Any]:
    hello = await peer.read()
    await peer.send({"kind": "configure", "settings": {}})
    return hello


async def test_hello_reports_the_protocol_and_browser_versions(tmp_path: Path) -> None:
    async with hosted(tmp_path) as (peer, _):
        hello = await peer.read()
    assert hello == {"kind": "hello", "version": PROTOCOL_VERSION, "browser_version": "131.0.0.0"}


async def test_each_method_is_dispatched_and_its_result_encoded(tmp_path: Path) -> None:
    async with hosted(tmp_path) as (peer, _):
        await configured(peer)
        await peer.request(1, "navigate", [encode(Navigation("s1", "https://example.test/", "load"))], context())
        payload = await peer.reply(await peer.read())
    assert decode(ProviderResult[BrowserPage], payload["ok"]) == ProviderResult("completed", PAGE)


async def test_stage_sends_begin_chunks_and_end_and_returns_the_reply(tmp_path: Path) -> None:
    async with hosted(tmp_path) as (peer, _):
        await configured(peer)
        await peer.request(1, "navigate", [encode(Navigation("s1", "https://example.test/stage", "load"))], context())
        query = await peer.read()
        assert (query["kind"], query["method"], query["args"]) == ("query", "stage", {"media_type": "image/png"})
        received = b""
        frames = 0
        while True:
            frame = await peer.read()
            if frame["kind"] == "end":
                assert frame["stage"] == query["id"]
                break
            assert frame["kind"] == "chunk"
            assert frame["stage"] == query["id"]
            data = base64.b64decode(frame["data"])
            assert len(data) <= CHUNK_BYTES
            received += data
            frames += 1
        assert received == b"x" * (2 * 1024 * 1024)
        assert frames == 3
        await peer.send(
            {"kind": "reply", "id": query["id"], "part": '{"ok":' + _json(encode(STAGED)) + "}", "more": False}
        )
        payload = await peer.reply(await peer.read())
    assert payload["ok"]["outcome"] == "completed"


def _json(value: Any) -> str:
    import json

    return json.dumps(value)


async def test_cancel_sets_the_context_cancellation(tmp_path: Path) -> None:
    async with hosted(tmp_path) as (peer, _):
        await configured(peer)
        await peer.request(1, "navigate", [encode(Navigation("s1", "https://example.test/wait", "load"))], context())
        await peer.send({"kind": "cancel", "id": 1})
        payload = await peer.reply(await peer.read())
    assert payload["ok"]["outcome"] == "cancelled"


async def test_the_deadline_is_rebased_from_deadline_s(tmp_path: Path) -> None:
    async with hosted(tmp_path) as (peer, controllers):
        await configured(peer)
        before = time.monotonic()
        await peer.request(1, "navigate", [encode(Navigation("s1", "https://example.test/", "load"))], context(12))
        await peer.reply(await peer.read())
    deadline = controllers[0].contexts[0].deadline_monotonic
    assert before + 11 < deadline < time.monotonic() + 12.5
    assert controllers[0].contexts[0].limits == LIMITS


async def test_an_unknown_method_answers_an_error_without_closing(tmp_path: Path) -> None:
    async with hosted(tmp_path) as (peer, _):
        await configured(peer)
        await peer.request(1, "exec", [], None)
        assert await peer.reply(await peer.read()) == {"raise": "ValueError"}
        await peer.request(2, "navigate", [encode(Navigation("s1", "https://example.test/", "load"))], context())
        payload = await peer.reply(await peer.read())
    assert payload["ok"]["outcome"] == "completed"


@pytest.mark.parametrize("message", [{"kind": "request"}, {"kind": "reply", "id": 99, "part": "{}", "more": False}])
async def test_a_malformed_or_unexpected_service_message_closes_the_host(
    tmp_path: Path, message: dict[str, Any]
) -> None:
    async with hosted(tmp_path) as (peer, _):
        await configured(peer)
        await peer.send(message)
        with pytest.raises(Exception):  # noqa: B017, PT011 - the host closes; the read fails either way
            await peer.read()
