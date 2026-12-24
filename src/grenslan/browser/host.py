"""The controller host: the browser worker's own process that runs Playwright and the controller (AD-437).

``python -m grenslan.browser.host`` is the program the confinement runs. It
starts Playwright's browser server (``launch_server.js``) on a loopback port
inside the worker's namespaces, connects Playwright to it, opens a blank page
so a renderer exists for the service's sandbox check, and then serves one
connection from the service on the port that the launcher's ``control.sock``
relays to. Nothing outside the namespaces holds a Playwright connection.

Over that connection (``grenslan.browser.protocol``) the host says ``hello``
with its protocol and browser versions, takes one ``configure`` with the
controller's settings, and then answers ``request`` frames by calling the
controller. A call's context is rebuilt here: its deadline from the seconds
left when the service sent it, its limits as sent, its cancellation from
``cancel`` frames, and its staging as ``query`` frames back to the service,
each followed by the staged bytes in ``chunk`` frames and an ``end``. The
egress proxy stays in the service, so renewing and reading the worker's
egress allowance are queries as well.

The host trusts the service, which started it; a frame from the service that
it cannot read closes the connection, and the worker with it.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import sys
import time
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from grenslan.browser.protocol import (
    CHUNK_BYTES,
    PROTOCOL_VERSION,
    ProtocolViolation,
    ReplyAssembler,
    decode,
    encode,
    read_frame,
    reply_frames,
    reply_text,
    write_frame,
)
from grenslan.browser.write_guard import Refusal
from grenslan.providers.contract import (
    BrowserSessionRequest,
    EngineHandle,
    InputResource,
    InteractionRequest,
    Limits,
    Navigation,
    ObservationRequest,
    ProviderExecutionContext,
    ScreenshotRequest,
    StagedResource,
)

if TYPE_CHECKING:
    from playwright.async_api import Browser

logger = logging.getLogger(__name__)

# How long the host waits for the service between frames; the service closes an idle connection itself.
IDLE_SECONDS = 24 * 3600.0
# Exceptions a controller call may raise that the service re-raises by name; any other is reported as RuntimeError.
RAISED = ("KeyError", "ValueError", "TimeoutError", "RuntimeError")

# The argument types of each method, in order; None marks the call's context.
METHODS: dict[str, tuple[Any, ...]] = {
    "attach": (EngineHandle, BrowserSessionRequest, None),
    "detach": (str, None),
    "identity": (str,),
    "refusals": (str,),
    "navigate": (Navigation, None),
    "observe": (ObservationRequest, None),
    "interact": (InteractionRequest, None),
    "screenshot": (ScreenshotRequest, None),
}
SYNC_METHODS = frozenset({"refusals"})

__all__ = ["METHODS", "RAISED", "ControllerHost", "HostEngine", "main"]


class _Link:
    """The host's side of the connection: one writer, and the queries it has sent and awaits."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self._lock = asyncio.Lock()
        self._next = 1
        self._queries: dict[int, asyncio.Future[Any]] = {}
        self._assemblers: dict[int, ReplyAssembler] = {}

    async def send(self, message: Mapping[str, Any]) -> None:
        async with self._lock:
            await write_frame(self._writer, message)

    async def send_all(self, messages: list[dict[str, Any]]) -> None:
        async with self._lock:
            for message in messages:
                await write_frame(self._writer, message)

    def _new_query(self) -> tuple[int, asyncio.Future[Any]]:
        query_id = self._next
        self._next += 1
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._queries[query_id] = future
        self._assemblers[query_id] = ReplyAssembler()
        return query_id, future

    async def query(self, method: str, args: Mapping[str, Any]) -> Any:
        query_id, future = self._new_query()
        await self.send({"kind": "query", "id": query_id, "method": method, "args": dict(args)})
        return _unwrap(await future)

    async def stage(self, call: int, method: str, args: Mapping[str, Any], chunks: AsyncIterator[bytes]) -> Any:
        """Stage ``chunks`` through the context of the service's request ``call``."""
        query_id, future = self._new_query()
        await self.send({"kind": "query", "id": query_id, "call": call, "method": method, "args": dict(args)})
        buffered = bytearray()
        try:
            async for chunk in chunks:
                buffered += chunk
                while len(buffered) >= CHUNK_BYTES and not future.done():
                    await self._chunk(query_id, bytes(buffered[:CHUNK_BYTES]))
                    del buffered[:CHUNK_BYTES]
                if future.done():
                    break  # the service has answered, refusing the rest
            if buffered and not future.done():
                await self._chunk(query_id, bytes(buffered))
        finally:
            await self.send({"kind": "end", "stage": query_id})
        return _unwrap(await future)

    async def _chunk(self, query_id: int, data: bytes) -> None:
        await self.send({"kind": "chunk", "stage": query_id, "data": base64.b64encode(data).decode("ascii")})

    def answered(self, frame: Mapping[str, Any]) -> None:
        query_id = frame.get("id")
        assembler = self._assemblers.get(query_id) if isinstance(query_id, int) else None
        if assembler is None:
            raise ProtocolViolation("unexpected", "a reply to no query")
        payload = assembler.add(frame)
        if payload is None:
            return
        del self._assemblers[query_id]  # type: ignore[arg-type]
        future = self._queries.pop(query_id)  # type: ignore[arg-type]
        if not future.done():
            future.set_result(payload)

    def close(self) -> None:
        for future in self._queries.values():
            if not future.done():
                future.set_exception(ConnectionError("the service closed the connection"))
        self._queries.clear()


def _unwrap(payload: Any) -> Any:
    if isinstance(payload, dict) and "ok" in payload:
        return payload["ok"]
    if isinstance(payload, dict) and payload.get("raise") == "PermissionError":
        raise PermissionError("the service refused to stage the output")
    raise RuntimeError("the service could not answer the query")


class _Cancellation:
    def __init__(self) -> None:
        self._event = asyncio.Event()

    def requested(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def cancel(self) -> None:
        self._event.set()


class _Resources:
    """Staging for one call, through the service; ``stage_download`` only when the service's context allows it."""

    def __init__(self, link: _Link, call: int) -> None:
        self._link = link
        self._call = call

    def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        raise PermissionError("a browser worker reads no input resources")

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        staged = await self._link.stage(self._call, "stage", {"media_type": media_type}, chunks)
        return decode(StagedResource, staged)


class _DownloadResources(_Resources):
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
        args = {
            "media_type": media_type,
            "requested_url": requested_url,
            "final_url": final_url,
            "generated_by_page": generated_by_page,
            "filename": filename,
        }
        staged = await self._link.stage(self._call, "stage_download", args, chunks)
        return decode(StagedResource, staged)


class HostEngine:
    """What the controller needs of its engine, inside the worker: the browser here, the egress proxy in the service.

    A worker serves one engine handle, the first the controller asks for; any other is unknown.
    """

    def __init__(
        self,
        browser: Browser,
        downloads: Path,
        link: _Link | None,
        native_identity: Mapping[str, Any] | None = None,
    ) -> None:
        # What the browser reports of itself when started without an identity of its own, if the service knows it.
        self.native_identity = native_identity
        self._browser = browser
        self._downloads = downloads
        self._link = link
        self._handle: str | None = None

    def _check(self, handle: str) -> None:
        if self._handle is None:
            self._handle = handle
        elif handle != self._handle:
            raise KeyError(handle)

    def browser(self, handle: str) -> Browser:
        self._check(handle)
        return self._browser

    def downloads_directory(self, handle: str) -> Path:
        self._check(handle)
        return self._downloads

    async def renew_egress(self, handle: str, allowance: int) -> None:
        self._check(handle)
        if self._link is None:
            raise KeyError(handle)
        await self._link.query("renew_egress", {"allowance": allowance})

    async def egress_remaining(self, handle: str) -> int:
        self._check(handle)
        if self._link is None:
            raise KeyError(handle)
        remaining = await self._link.query("egress_remaining", {})
        if isinstance(remaining, bool) or not isinstance(remaining, int):
            raise RuntimeError("the service answered no egress allowance")
        return remaining


ControllerFactory = Callable[[HostEngine, Mapping[str, Any]], Any]


def playwright_controller(engine: HostEngine, settings: Mapping[str, Any]) -> Any:
    """The controller the host runs, built from the settings the service sends in ``configure``."""
    from grenslan.browser.controller import PlaywrightController
    from grenslan.network.policy import NetworkPolicy

    return PlaywrightController(
        engine,
        policy=NetworkPolicy.from_scope(settings["network_scope"], retrieval=bool(settings["retrieval"])),
        navigation_timeout_s=float(settings["navigation_timeout_s"]),
        screenshot_max=(int(settings["screenshot_max"][0]), int(settings["screenshot_max"][1])),
        max_screenshot_pixels=int(settings["max_screenshot_pixels"]),
        max_downloads_per_action=int(settings["max_downloads_per_action"]),
        max_action_bytes=int(settings["max_action_bytes"]),
        close_seconds=settings.get("close_seconds"),
        background_write_hosts=frozenset(settings["background_write_hosts"]),
    )


class ControllerHost:
    """Serves one connection from the service: ``hello``, one ``configure``, then requests until it closes."""

    def __init__(
        self,
        browser: Browser | Any,
        downloads: Path,
        browser_version: str,
        *,
        controller_factory: ControllerFactory = playwright_controller,
        on_configured: Callable[[], None] | None = None,
        reported_identity: Mapping[str, Any] | None = None,
        native_identity: Mapping[str, Any] | None = None,
    ) -> None:
        self._reported_identity = reported_identity
        self._native_identity = native_identity
        self._browser = browser
        self._downloads = downloads
        self._browser_version = browser_version
        self._factory = controller_factory
        self._on_configured = on_configured
        self._controller: Any = None
        self._calls: dict[int, tuple[asyncio.Task[None], _Cancellation]] = {}

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        link = _Link(writer)
        try:
            hello: dict[str, Any] = {
                "kind": "hello",
                "version": PROTOCOL_VERSION,
                "browser_version": self._browser_version,
            }
            if self._reported_identity is not None:
                hello["native_identity"] = dict(self._reported_identity)
            await link.send(hello)
            while True:
                frame = await read_frame(reader, time.monotonic() + IDLE_SECONDS)
                self._receive(frame, link)
        except (ProtocolViolation, ConnectionError) as error:
            if not (isinstance(error, ProtocolViolation) and error.kind == "truncated"):
                logger.warning("the service connection ended: %s", type(error).__name__)
        finally:
            link.close()
            for task, _ in list(self._calls.values()):
                task.cancel()
            writer.close()

    def _receive(self, frame: Mapping[str, Any], link: _Link) -> None:
        kind = frame.get("kind")
        if kind == "configure" and self._controller is None and isinstance(frame.get("settings"), dict):
            self._controller = self._factory(
                HostEngine(self._browser, self._downloads, link, self._native_identity), frame["settings"]
            )
            if self._on_configured is not None:
                self._on_configured()
        elif kind == "request" and self._controller is not None:
            request_id, method, args = frame.get("id"), frame.get("method"), frame.get("args")
            if not isinstance(request_id, int) or request_id in self._calls or not isinstance(method, str):
                raise ProtocolViolation("malformed", "a request without its id or method")
            if not isinstance(args, list):
                raise ProtocolViolation("malformed", "a request without its arguments")
            cancellation = _Cancellation()
            task = asyncio.create_task(self._call(request_id, method, args, frame.get("context"), cancellation, link))
            self._calls[request_id] = (task, cancellation)
            task.add_done_callback(lambda _: self._calls.pop(request_id, None))
        elif kind == "cancel":
            call = self._calls.get(frame.get("id"))  # type: ignore[arg-type]
            if call is not None:
                call[1].cancel()
        elif kind == "reply":
            link.answered(frame)
        else:
            raise ProtocolViolation("unexpected", f"a {kind!r} frame")

    async def _call(
        self,
        request_id: int,
        method: str,
        args: list[Any],
        context_data: Any,
        cancellation: _Cancellation,
        link: _Link,
    ) -> None:
        try:
            payload = {"ok": encode(await self._run(request_id, method, args, context_data, cancellation, link))}
        except Exception as error:  # noqa: BLE001 - every failure is answered by its kind alone
            name = type(error).__name__
            if name not in RAISED:
                logger.warning("a controller call failed (%s)", name)
            payload = {"raise": name if name in RAISED else "RuntimeError"}
        try:
            await link.send_all(reply_frames(request_id, reply_text(payload)))
        except Exception as error:  # noqa: BLE001 - the service notices the missing reply at its bound
            logger.warning("a reply could not be sent (%s)", type(error).__name__)

    async def _run(
        self, call: int, method: str, args: list[Any], context_data: Any, cancellation: _Cancellation, link: _Link
    ) -> Any:
        kinds = METHODS.get(method)
        if kinds is None or sum(kind is not None for kind in kinds) != len(args):
            raise ValueError("an unknown method or the wrong arguments")
        given = iter(args)
        values = [
            self._context(context_data, cancellation, link, call) if kind is None else decode(kind, next(given))
            for kind in kinds
        ]
        bound = getattr(self._controller, method)
        result = bound(*values)
        if method not in SYNC_METHODS:
            result = await result
        if method == "refusals":
            refusals, count = result
            return (tuple(Refusal(item.method, item.origin) for item in refusals), count)
        return result

    @staticmethod
    def _context(data: Any, cancellation: _Cancellation, link: _Link, call: int) -> ProviderExecutionContext | None:
        if data is None:
            return None
        if not isinstance(data, dict):
            raise ValueError("a context that is not an object")
        deadline_s = data.get("deadline_s")
        if isinstance(deadline_s, bool) or not isinstance(deadline_s, int | float):
            raise ValueError("a context without its deadline")
        resources = _DownloadResources(link, call) if data.get("download_access") is True else _Resources(link, call)
        # The identifiers name the service's request; the controller reads none of them.
        return ProviderExecutionContext(
            request_id="worker",
            operation_id=None,
            provider_id="worker",
            deadline_monotonic=time.monotonic() + float(deadline_s),
            limits=decode(Limits, data.get("limits")),
            budget_handle="worker",
            resource_scope=(),
            resources=resources,
            cancellation=cancellation,
            network_scope_id="worker",
            disclosure_scope_id="worker",
        )


async def _run_host(options: Mapping[str, Any]) -> int:
    """Start the browser server, connect, open the self-test page, report ready, then serve the service."""
    from playwright.async_api import async_playwright

    launch = dict(options["launch"])
    server_port = int(launch["port"])
    control_port = int(options["control_port"])
    downloads = Path(str(options["downloads"]))
    driver = Path(os.environ["PLAYWRIGHT_DRIVER_PACKAGE"]).parent
    server = await asyncio.create_subprocess_exec(
        str(driver / "node"),
        str(Path(__file__).with_name("launch_server.js")),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    assert server.stdin is not None  # noqa: S101 - requested as pipes above
    assert server.stdout is not None  # noqa: S101
    server.stdin.write(json.dumps(launch).encode())
    await server.stdin.drain()
    server.stdin.close()
    line = await server.stdout.readline()
    try:
        ready = json.loads(line)
    except ValueError:
        ready = None
    if not isinstance(ready, dict) or ready.get("port") != server_port:
        # The server's own error line, or its absence, is what the service reports.
        sys.stdout.write(line.decode("utf-8", "replace") if line else "")
        sys.stdout.flush()
        return 65
    async with async_playwright() as playwright:
        endpoint = f"ws://127.0.0.1:{server_port}{launch['wsPath']}"
        browser = await playwright.chromium.connect(endpoint)
        self_test = await browser.new_page()
        served = asyncio.Event()
        done = asyncio.Event()

        def close_self_test() -> None:
            asyncio.get_running_loop().create_task(self_test.close())

        reported = None
        if options.get("report_identity"):
            from grenslan.browser.controller import native_identity

            reported = await native_identity(browser)
        host = ControllerHost(
            browser,
            downloads,
            browser.version,
            on_configured=close_self_test,
            reported_identity=reported,
            native_identity=options.get("native_identity"),
        )
        # A browser that disconnects ends the host, so the service sees its connection end and loses the worker.
        browser.on("disconnected", lambda _browser: done.set())
        connections: list[asyncio.StreamWriter] = []

        async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            if served.is_set():
                writer.close()  # the worker serves exactly one connection
                return
            served.set()
            connections.append(writer)
            try:
                await host.serve(reader, writer)
            finally:
                done.set()

        listener = await asyncio.start_server(accept, "127.0.0.1", control_port)
        sys.stdout.write(json.dumps({"port": control_port}) + "\n")
        sys.stdout.flush()
        async with listener:
            await done.wait()
            for writer in connections:
                writer.close()
        with contextlib.suppress(Exception):
            await browser.close()
    server.terminate()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(server.wait(), 5)
    return 0


def main() -> None:
    """Read the host's options from standard input and run it until the service's connection ends."""
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    options = json.loads(sys.stdin.read())
    sys.exit(asyncio.run(_run_host(options)))


if __name__ == "__main__":
    main()
