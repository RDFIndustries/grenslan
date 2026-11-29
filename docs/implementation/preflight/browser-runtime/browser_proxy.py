"""Disposable spike: a browser variant of Grenslan's egress proxy.

Not Grenslan service code or conformance evidence. Built on
``grenslan.network.egress_proxy.EgressProxy`` (same Unix socket, head
limits, tunnel count, timeouts and ``PolicyBackend`` connections), it adds
what a browser needs:

- ``CONNECT host:port`` carries https, wss and ws alike, so the proxy
  first refuses a target for which neither https nor http is allowed, then
  answers 200, reads the tunnel's first bytes and checks the real scheme: a
  TLS ClientHello as ``https://host:port``, a plaintext WebSocket upgrade as
  ``http://host:port``. Anything else is closed. A refused tunnel is closed
  without contacting the destination.
- An absolute-form ``GET http://host:port/path`` is checked as plain HTTP
  (which the policy admits only to listed http destinations) and forwarded
  in origin form with ``Connection: close``. Only that one request and its
  ``Content-Length`` body are forwarded; nothing more the client sends on
  the connection is relayed, so a browser reusing a proxy connection for
  another origin cannot pass a request through unchecked. A request body
  in chunked transfer coding is refused.
- One instance is one worker's scope, with a cap on the bytes sent back to
  the worker; past it the connection is closed.

Every decision is appended to ``log``.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Literal

import anyio
import httpcore2
from anyio.abc import SocketStream

from grenslan.network.backend import Resolver
from grenslan.network.egress_proxy import READ_BYTES, EgressProxy, _authority, _Refused
from grenslan.network.errors import DestinationDenied, OutboundError
from grenslan.network.policy import NetworkPolicy

Scheme = Literal["https", "http"]


@dataclass
class ProxyEvent:
    kind: Literal["connect", "http", "refused"]
    target: str
    status: int
    bytes: int = 0


def _url(scheme: str, host: str, port: int, path: str = "/") -> str:
    return f"{scheme}://{f'[{host}]' if ':' in host else host}:{port}{path}"


class BrowserProxy(EgressProxy):
    def __init__(self, policy: NetworkPolicy, resolver: Resolver, *, max_bytes: int,
                 connect_timeout: float = 10, idle_timeout: float = 30, max_tunnels: int = 64) -> None:
        super().__init__(policy, resolver=resolver, connect_timeout=connect_timeout, idle_timeout=idle_timeout,
                         max_tunnels=max_tunnels)
        self.max_bytes = max_bytes
        self.sent = 0
        self.log: list[ProxyEvent] = []

    def _allowed(self, scheme: Scheme, host: str, port: int) -> bool:
        try:
            self._policy.check_url(_url(scheme, host, port))
        except DestinationDenied:
            return False
        return True

    async def _connect(self, host: str, port: int) -> httpcore2.AsyncNetworkStream:
        try:
            with anyio.fail_after(self._connect_timeout):
                return await self._backend.connect_tcp(host, port, timeout=self._connect_timeout)
        except DestinationDenied:
            raise _Refused(403) from None
        except TimeoutError:
            raise _Refused(504) from None
        except (OutboundError, httpcore2.ConnectError, httpcore2.ConnectTimeout):
            raise _Refused(502) from None

    async def _tunnel(self, client: SocketStream) -> None:
        head, rest = await self._read_head(client)
        line = head.split(b"\r\n", 1)[0]
        if line.startswith(b"CONNECT "):
            await self._connect_tunnel(client, line, rest)
        else:
            await self._forward_http(client, head, rest)

    async def _connect_tunnel(self, client: SocketStream, line: bytes, rest: bytes) -> None:
        host, port = _authority(line)
        target = f"{host}:{port}"
        if not (self._allowed("https", host, port) or self._allowed("http", host, port)):
            self.log.append(ProxyEvent("refused", target, 403))
            raise _Refused(403)
        await client.send(b"HTTP/1.1 200 Connection established\r\n\r\n")
        first = rest
        with contextlib.suppress(TimeoutError, anyio.EndOfStream):
            with anyio.fail_after(self._idle_timeout):
                while len(first) < 16:
                    first += await client.receive(READ_BYTES)
        scheme: Scheme | None = None
        if first[:1] == b"\x16":
            scheme = "https"
        elif first.startswith(b"GET ") and b"upgrade: websocket" in first.lower():
            scheme = "http"
        if scheme is None or not self._allowed(scheme, host, port):
            self.log.append(ProxyEvent("refused", f"{scheme or 'unknown'}://{target}", 403))
            return
        try:
            upstream = await self._connect(host, port)
        except _Refused as refusal:
            self.log.append(ProxyEvent("refused", f"{scheme}://{target}", refusal.status))
            return
        event = ProxyEvent("connect", f"{scheme}://{target}", 200)
        self.log.append(event)
        try:
            await upstream.write(first)
            await self._relay_counted(client, upstream, event)
        finally:
            await upstream.aclose()

    async def _forward_http(self, client: SocketStream, head: bytes, rest: bytes) -> None:
        line, _, headers = head.partition(b"\r\n")
        try:
            method, url, version = line.decode("ascii").split(" ")
        except (UnicodeDecodeError, ValueError):
            raise _Refused(400) from None
        if not url.startswith("http://"):
            raise _Refused(400)
        authority, _, path = url.removeprefix("http://").partition("/")
        host, port = _authority(f"CONNECT {authority if ':' in authority else authority + ':80'} {version}".encode())
        if not self._allowed("http", host, port):
            self.log.append(ProxyEvent("refused", _url("http", host, port, "/" + path), 403))
            raise _Refused(403)
        upstream = await self._connect(host, port)
        event = ProxyEvent("http", _url("http", host, port, "/" + path), 200)
        self.log.append(event)
        lines = [h for h in headers.split(b"\r\n") if h]
        if any(h.lower().startswith(b"transfer-encoding:") for h in lines):
            await upstream.aclose()
            raise _Refused(400)
        length = 0
        for h in lines:
            if h.lower().startswith(b"content-length:"):
                try:
                    length = int(h.split(b":", 1)[1])
                except ValueError:
                    await upstream.aclose()
                    raise _Refused(400) from None
        kept = [h for h in lines if not h.lower().startswith((b"proxy-", b"connection:", b"keep-alive:"))]
        try:
            await upstream.write(f"{method} /{path} {version}\r\n".encode() + b"\r\n".join([*kept, b"Connection: close"])
                                 + b"\r\n\r\n")
            body = rest[:length]
            await upstream.write(body)
            remaining = length - len(body)
            while remaining > 0:
                chunk = await client.receive(min(READ_BYTES, remaining))
                await upstream.write(chunk)
                remaining -= len(chunk)
            await self._relay_counted(client, upstream, event, outward=False)
        finally:
            await upstream.aclose()

    async def _relay_counted(self, client: SocketStream, upstream: httpcore2.AsyncNetworkStream,
                             event: ProxyEvent, *, outward: bool = True) -> None:
        relay_outward = outward

        async def outward() -> None:
            while True:
                try:
                    chunk = await client.receive(READ_BYTES)
                except (anyio.EndOfStream, anyio.BrokenResourceError):
                    break
                await upstream.write(chunk)
            tasks.cancel_scope.cancel()

        async def inward() -> None:
            while chunk := await upstream.read(READ_BYTES):
                if self.sent + len(chunk) > self.max_bytes:
                    self.log.append(ProxyEvent("refused", event.target + " (byte cap)", 507, event.bytes))
                    break
                self.sent += len(chunk)
                event.bytes += len(chunk)
                await client.send(chunk)
            tasks.cancel_scope.cancel()

        with anyio.move_on_after(self._idle_timeout * 10):
            try:
                async with anyio.create_task_group() as tasks:
                    if relay_outward:
                        tasks.start_soon(outward)
                    tasks.start_soon(inward)
            except* (httpcore2.ReadError, httpcore2.WriteError, anyio.BrokenResourceError,
                     anyio.ClosedResourceError):
                pass
