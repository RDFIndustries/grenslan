"""The egress proxy for one confined browser worker (RETRIEVAL-VALIDATION §5.5, gap G9).

A confined browser worker has no network of its own. Its only way out is
this proxy on a Unix socket. One instance serves one worker: it carries that
worker's network scope, its own tunnel limit and a cap on the bytes it
returns to the worker, shared by all of the worker's tunnels.

Chromium reaches every destination through the proxy in one of two forms:

- ``CONNECT host:port`` carries https, wss and ws alike. The target is
  refused (403) unless the scope admits it over https or plain http. The
  proxy then answers 200 and reads the tunnel's first bytes, within
  ``idle_timeout`` and at most ``MAX_HEAD_BYTES``, until it can tell what
  they are. A TLS record header (``0x16 0x03``) is checked as
  ``https://host:port``; a complete plaintext ``GET`` head with
  ``Upgrade: websocket`` is checked as ``http://host:port``, so ``ws://``
  needs a listed plain-HTTP destination. Anything else, a refused scheme or
  silence is closed without opening any upstream connection.
- An absolute-form ``http://`` request (``GET http://host/path``) is checked
  as plain HTTP and forwarded in origin form with ``Connection: close``.
  Exactly one request is forwarded per client connection, with its
  ``Content-Length`` body; nothing more the client sends is read. A browser
  reusing a proxy connection therefore cannot pass a second, unchecked
  request to the upstream.

Every upstream connection is opened through ``PolicyBackend``, with the same
resolution, address and peer checks as Grenslan's own requests. TLS runs end
to end between the worker and the destination; the proxy never terminates it.
Refusals are logged with the worker, scheme, host, port and a reason, never
with a path or query.
"""

from __future__ import annotations

import logging
from typing import Literal
from urllib.parse import urlsplit

import anyio
import httpcore2
from anyio.abc import SocketStream

from grenslan.network.backend import Resolver
from grenslan.network.egress_proxy import MAX_HEAD_BYTES, READ_BYTES, EgressProxy, _authority, _Refused
from grenslan.network.errors import DestinationDenied, OutboundError
from grenslan.network.policy import NetworkPolicy, normalize_host, parse_origin

logger = logging.getLogger(__name__)

Scheme = Literal["https", "http"]

FORWARDED_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"})
# Headers that describe one hop, plus Host, which is set from the checked URL.
NOT_FORWARDED = frozenset(
    {
        "connection",
        "host",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "upgrade",
    }
)
UPGRADE_PREFIX = b"GET "


def _bracketed(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _origin(scheme: Scheme, host: str, port: int) -> str:
    return f"{scheme}://{_bracketed(host)}:{port}/"


def _checked_host(host: str) -> str:
    """The normalized host of a request target; refuses control characters and invalid names."""
    if not host or any(ord(character) <= 0x20 or ord(character) == 0x7F for character in host):
        raise _Refused(400)
    try:
        return normalize_host(host)
    except DestinationDenied:
        raise _Refused(400) from None


def _headers(lines: list[bytes]) -> list[tuple[str, str]]:
    """Header fields as ``(name, value)``; refuses obsolete line folding and malformed fields."""
    fields = []
    for line in lines:
        if line[:1] in (b" ", b"\t"):
            raise _Refused(400)
        name, separator, value = line.decode("latin-1").partition(":")
        if not separator or not name or name != name.strip() or any(c in name for c in " \t"):
            raise _Refused(400)
        fields.append((name, value.strip()))
    return fields


def _is_websocket_upgrade(head: bytes) -> bool:
    lines = head.split(b"\r\n")
    if not lines[0].startswith(UPGRADE_PREFIX):
        return False
    try:
        fields = _headers(lines[1:])
    except _Refused:
        return False
    return any(
        name.lower() == "upgrade" and "websocket" in {token.strip().lower() for token in value.split(",")}
        for name, value in fields
    )


def _tunnel_scheme(data: bytes) -> Scheme | Literal["unrecognised"] | None:
    """What the first bytes of a tunnel carry, or None while more bytes are needed."""
    if not data:
        return None
    if data[0] == 0x16:
        if len(data) < 2:
            return None
        return "https" if data[1] == 0x03 else "unrecognised"
    prefix = min(len(data), len(UPGRADE_PREFIX))
    if data[:prefix] != UPGRADE_PREFIX[:prefix]:
        return "unrecognised"
    head, separator, _ = data.partition(b"\r\n\r\n")
    if not separator:
        return "unrecognised" if len(data) > MAX_HEAD_BYTES else None
    if len(head) > MAX_HEAD_BYTES:
        return "unrecognised"
    return "http" if _is_websocket_upgrade(head) else "unrecognised"


class BrowserEgressProxy(EgressProxy):
    """One browser worker's way out: scheme-aware ``CONNECT`` and checked plain HTTP, under a byte budget."""

    def __init__(
        self,
        policy: NetworkPolicy,
        *,
        resolver: Resolver,
        connect_timeout: float,
        idle_timeout: float,
        max_tunnels: int,
        max_bytes: int,
        worker_id: str,
    ) -> None:
        if max_bytes < 0:
            raise ValueError("max_bytes must not be negative")
        super().__init__(
            policy,
            resolver=resolver,
            connect_timeout=connect_timeout,
            idle_timeout=idle_timeout,
            max_tunnels=max_tunnels,
        )
        self._max_bytes = max_bytes
        self._worker_id = worker_id
        self._returned = 0

    @property
    def bytes_returned(self) -> int:
        """Bytes sent back to the worker from upstream so far, across all tunnels."""
        return self._returned

    def _log_refusal(self, scheme: str, host: str, port: int, reason: str) -> None:
        logger.warning(
            "browser egress refused worker=%s scheme=%s host=%s port=%d reason=%s",
            self._worker_id,
            scheme,
            host,
            port,
            reason,
        )

    def _allowed(self, scheme: Scheme, host: str, port: int) -> bool:
        try:
            self._policy.check_url(_origin(scheme, host, port))
        except DestinationDenied:
            return False
        return True

    def _check_budget(self, scheme: str, host: str, port: int) -> None:
        if self._returned >= self._max_bytes:
            self._log_refusal(scheme, host, port, "the byte budget is exhausted")
            raise _Refused(403)

    async def _connect(self, scheme: Scheme, host: str, port: int) -> httpcore2.AsyncNetworkStream:
        try:
            with anyio.fail_after(self._connect_timeout):
                return await self._backend.connect_tcp(host, port, timeout=self._connect_timeout)
        except DestinationDenied as denial:
            self._log_refusal(scheme, host, port, str(denial))
            raise _Refused(403) from None
        except TimeoutError:
            self._log_refusal(scheme, host, port, "the connection timed out")
            raise _Refused(504) from None
        except (OutboundError, httpcore2.ConnectError, httpcore2.ConnectTimeout) as error:
            self._log_refusal(scheme, host, port, f"the connection failed: {type(error).__name__}")
            raise _Refused(502) from None

    async def _deliver(self, client: SocketStream, chunk: bytes) -> bool:
        remaining = self._max_bytes - self._returned
        if remaining <= 0:
            return False
        allowed = chunk[:remaining]
        self._returned += len(allowed)
        await client.send(allowed)
        return self._returned < self._max_bytes

    async def _relay_counted(
        self,
        client: SocketStream,
        upstream: httpcore2.AsyncNetworkStream,
        target: tuple[Scheme, str, int],
        *,
        both_ways: bool,
    ) -> None:
        try:
            await self._relay(client, upstream, both_ways=both_ways)
        finally:
            if self._returned >= self._max_bytes:
                self._log_refusal(*target, "the byte budget is exhausted")

    async def _tunnel(self, client: SocketStream) -> None:
        head, rest = await self._read_head(client)
        line = head.split(b"\r\n", 1)[0]
        if line.startswith(b"CONNECT "):
            await self._connect_tunnel(client, line, rest)
        else:
            await self._forward(client, head, rest)

    async def _connect_tunnel(self, client: SocketStream, line: bytes, rest: bytes) -> None:
        raw_host, port = _authority(line)
        host = _checked_host(raw_host)
        self._check_budget("tunnel", host, port)
        if not (self._allowed("https", host, port) or self._allowed("http", host, port)):
            self._log_refusal("tunnel", host, port, "neither https nor http is an approved destination")
            raise _Refused(403)
        await client.send(b"HTTP/1.1 200 Connection established\r\n\r\n")
        scheme, data = await self._classify(client, rest)
        if scheme is None or scheme == "unrecognised":
            reason = "no recognisable request within the idle timeout" if scheme is None else "unrecognised bytes"
            self._log_refusal("unknown", host, port, reason)
            return
        if not self._allowed(scheme, host, port):
            self._log_refusal(scheme, host, port, f"{scheme} is not an approved destination")
            return
        try:
            upstream = await self._connect(scheme, host, port)
        except _Refused:
            return  # the client already has 200; closing is the only refusal left
        try:
            await upstream.write(data)
            await self._relay_counted(client, upstream, (scheme, host, port), both_ways=True)
        except (httpcore2.ReadError, httpcore2.WriteError):
            pass
        finally:
            await upstream.aclose()

    async def _classify(
        self, client: SocketStream, data: bytes
    ) -> tuple[Scheme | Literal["unrecognised"] | None, bytes]:
        """Read until the tunnel's first bytes are recognisable; None if the client stays silent."""
        try:
            with anyio.fail_after(self._idle_timeout):
                while (scheme := _tunnel_scheme(data)) is None:
                    data += await client.receive(READ_BYTES)
        except TimeoutError:
            return None, data
        return scheme, data

    async def _forward(self, client: SocketStream, head: bytes, rest: bytes) -> None:
        line, _, header_block = head.partition(b"\r\n")
        try:
            method, target, version = line.decode("ascii").split(" ")
        except (UnicodeDecodeError, ValueError):
            raise _Refused(400) from None
        if method not in FORWARDED_METHODS:
            raise _Refused(405)
        if version not in ("HTTP/1.1", "HTTP/1.0") or not target.lower().startswith("http://"):
            raise _Refused(400)
        if any(ord(character) <= 0x20 or ord(character) == 0x7F or character == "\\" for character in target):
            raise _Refused(400)
        try:
            _, host, port = parse_origin(target)
        except DestinationDenied:
            raise _Refused(400) from None
        self._check_budget("http", host, port)
        if not self._allowed("http", host, port):
            self._log_refusal("http", host, port, "http is not an approved destination")
            raise _Refused(403)
        fields = _headers([field for field in header_block.split(b"\r\n") if field])
        length = self._content_length(fields)
        named = {
            token.strip().lower()
            for name, value in fields
            if name.lower() == "connection"
            for token in value.split(",")
        }
        dropped = NOT_FORWARDED | named
        kept = [(name, value) for name, value in fields if name.lower() not in dropped]
        authority = _bracketed(host) if port == 80 else f"{_bracketed(host)}:{port}"
        request = f"{method} {self._origin_form(target)} {version}\r\nHost: {authority}\r\n"
        request += "".join(f"{name}: {value}\r\n" for name, value in kept)
        request += "Connection: close\r\n\r\n"
        upstream = await self._connect("http", host, port)
        try:
            await upstream.write(request.encode("latin-1") + rest[:length])
            await self._forward_body(client, upstream, length - len(rest[:length]))
            await self._relay_counted(client, upstream, ("http", host, port), both_ways=False)
        except TimeoutError:
            raise _Refused(408) from None  # the request body stalled; nothing has been returned yet
        except (httpcore2.ReadError, httpcore2.WriteError):
            pass
        finally:
            await upstream.aclose()

    @staticmethod
    def _content_length(fields: list[tuple[str, str]]) -> int:
        if any(name.lower() == "transfer-encoding" for name, _ in fields):
            raise _Refused(400)  # only Content-Length bodies are forwarded
        lengths = {value for name, value in fields if name.lower() == "content-length"}
        if not lengths:
            return 0
        if len(lengths) != 1:
            raise _Refused(400)
        (value,) = lengths
        if not value.isdigit():
            raise _Refused(400)
        return int(value)

    @staticmethod
    def _origin_form(target: str) -> str:
        parts = urlsplit(target)
        path = parts.path or "/"
        return f"{path}?{parts.query}" if parts.query else path

    async def _forward_body(self, client: SocketStream, upstream: httpcore2.AsyncNetworkStream, remaining: int) -> None:
        while remaining > 0:
            with anyio.fail_after(self._idle_timeout):
                chunk = await client.receive(min(READ_BYTES, remaining))
            await upstream.write(chunk)
            remaining -= len(chunk)
