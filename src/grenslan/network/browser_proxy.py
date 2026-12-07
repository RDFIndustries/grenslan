"""The egress proxy for one confined browser worker (RETRIEVAL-VALIDATION §5.5, gap G9).

A confined browser worker has no network of its own. Its only way out is
this proxy on a Unix socket. One instance serves one worker: it carries that
worker's network scope, its own tunnel limit and a byte budget shared by
all of the worker's tunnels. ``renew`` sets what is left of the budget, so
the controller can give each action an allowance of its own; tunnels already
open count against the renewed allowance. The budget counts both ways: bytes
returned to the worker and bytes sent upstream for it (request heads and
bodies, tunnel and WebSocket uploads). It is checked before each upstream connection is
opened, a plain-HTTP request whose head and body would overrun it is
refused (403) before any connection, and a tunnel is closed as soon as
either direction spends it, with the refusal logged.

The socket's owner-only mode admits any process of the service's user,
such as bundled SearXNG. Each accepted connection is therefore checked
against its peer's credentials (``SO_PEERCRED``): only a process in the
worker's PID namespace, made known with ``admit_pid_namespace``, is served.
Until then, and for any other peer, the connection is closed without an
answer or an upstream connection, and the refusal is logged with the
worker, the peer's PID and the reason.

Chromium reaches every destination through the proxy in one of two forms:

- ``CONNECT host:port`` carries https, wss and ws alike. The target is
  refused (403) unless the scope admits it over https or plain http. The
  proxy then answers 200 and reads the tunnel's first bytes, within
  ``idle_timeout`` and at most ``MAX_HEAD_BYTES``, until it can tell what
  they are. A TLS record header (``0x16 0x03``) is checked as
  ``https://host:port``; a complete plaintext ``GET`` head with
  ``Upgrade: websocket`` is checked as ``http://host:port``, so ``ws://``
  needs a listed plain-HTTP destination. The upgrade must name the tunnel's
  own ``host:port`` in its single ``Host`` header (and in its target, if
  absolute), and nothing may follow it before the upstream answers.
  Anything else, a refused scheme or silence is closed without opening any
  upstream connection. If the upstream declines the upgrade, its answer is
  passed on with ``Connection: close`` and the tunnel ends, so no second
  request can follow on it.
- An absolute-form ``http://`` request (``GET http://host/path``) is checked
  as plain HTTP and forwarded in origin form with ``Connection: close`` and
  an explicit ``Content-Length``. Header names must be tokens and values may
  hold no control character but a tab; a ``Connection`` header cannot remove
  ``Content-Length``, ``Transfer-Encoding`` or ``Host``.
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
import os
import re
import socket
import struct
from typing import Literal
from urllib.parse import urlsplit

import anyio
import httpcore2
from anyio.abc import SocketAttribute, SocketStream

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
# Framing headers that a Connection header can never remove; Content-Length is always rewritten.
FRAMING = frozenset({"content-length", "transfer-encoding", "host"})
UPGRADE_PREFIX = b"GET "
TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
FIELD_VALUE = re.compile(r"[\t\x20-\x7e\x80-\xff]*")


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


def _headers(block: bytes) -> list[tuple[str, str]]:
    """Header fields as ``(name, value)`` from the lines after a request line.

    A name must be an RFC 9110 token, and a value may hold no control
    character but a tab: a bare CR, LF or NUL inside a line is refused rather
    than passed on, where another parser could read it as a line break.
    Obsolete line folding is refused too.
    """
    fields = []
    for line in block.split(b"\r\n"):
        if not line:
            continue
        name, separator, value = line.decode("latin-1").partition(":")
        if not separator or not TOKEN.fullmatch(name) or not FIELD_VALUE.fullmatch(value):
            raise _Refused(400)
        fields.append((name, value.strip(" \t")))
    return fields


def _authority_matches(authority: str, host: str, port: int) -> bool:
    """Whether ``authority`` (``host[:port]``) names ``host`` and ``port``; port 80 may be left out."""
    try:
        parts = urlsplit(f"http://{authority}")
        named, named_port = parts.hostname, parts.port
    except ValueError:
        return False
    if not named or parts.username is not None or parts.password is not None or parts.netloc != authority:
        return False
    try:
        return normalize_host(named) == host and (named_port or 80) == port
    except DestinationDenied:
        return False


def _upgrade_names(head: bytes, host: str, port: int) -> bool:
    """Whether a WebSocket upgrade head names only the tunnel's ``host:port``, in Host and in its target."""
    line, _, block = head.partition(b"\r\n")
    target = line.decode("latin-1").split(" ")[1]
    hosts = [value for name, value in _headers(block) if name.lower() == "host"]
    if len(hosts) != 1 or not _authority_matches(hosts[0], host, port):
        return False
    if target.startswith("/"):
        return True
    scheme, separator, rest = target.partition("://")
    if not separator or scheme.lower() not in ("ws", "http"):
        return False
    authority = rest.split("/", 1)[0].split("?", 1)[0]
    return _authority_matches(authority, host, port)


def _is_websocket_upgrade(head: bytes) -> bool:
    line, _, block = head.partition(b"\r\n")
    if not line.startswith(UPGRADE_PREFIX) or len(line.split(b" ")) != 3:
        return False
    try:
        fields = _headers(block)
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
        self._sent = 0
        self._pid_namespace: str | None = None

    def admit_pid_namespace(self, namespace: str) -> None:
        """Serve clients whose process is in PID namespace ``namespace``, a ``pid:[inode]`` link; no others."""
        self._pid_namespace = namespace

    def _peer_refusal(self, client: SocketStream) -> tuple[int, str] | None:
        """The peer's PID and why it is refused, or None if it runs in the admitted PID namespace."""
        raw = client.extra(SocketAttribute.raw_socket)  # noqa: S610 - anyio typed attributes, not Django
        try:
            credentials = raw.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            pid, _, _ = struct.unpack("3i", credentials)
        except OSError:
            return 0, "the peer's credentials cannot be read"
        if self._pid_namespace is None:
            return pid, "the worker's PID namespace is not known yet"
        if pid <= 0:
            return pid, "the peer is in no PID namespace visible here"
        try:
            namespace = os.readlink(f"/proc/{pid}/ns/pid")
        except OSError:
            return pid, "the peer's PID namespace cannot be read"
        if namespace != self._pid_namespace:
            return pid, "the peer is not in the worker's PID namespace"
        return None

    async def _handle(self, client: SocketStream) -> None:
        refusal = self._peer_refusal(client)
        if refusal is None:
            await super()._handle(client)
            return
        pid, reason = refusal
        logger.warning("browser egress refused worker=%s peer_pid=%d reason=%s", self._worker_id, pid, reason)
        await client.aclose()

    @property
    def bytes_returned(self) -> int:
        """Bytes sent back to the worker from upstream so far, across all tunnels."""
        return self._returned

    @property
    def bytes_sent(self) -> int:
        """Bytes sent upstream for the worker so far, across all tunnels."""
        return self._sent

    @property
    def bytes_remaining(self) -> int:
        """Bytes the worker may still spend, both ways together, before its tunnels are closed and requests refused."""
        return max(self._remaining(), 0)

    def renew(self, allowance: int) -> None:
        """Make the bytes left exactly ``allowance``, whatever was spent before.

        Tunnels already open keep counting against the new allowance; the
        totals ``bytes_returned`` and ``bytes_sent`` keep counting too.
        """
        if allowance < 0:
            raise ValueError("the egress allowance must not be negative")
        self._max_bytes = self._returned + self._sent + allowance

    def _remaining(self) -> int:
        return self._max_bytes - self._returned - self._sent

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

    def _check_budget(self, scheme: str, host: str, port: int, needed: int = 0) -> None:
        """Refuse (403) unless the budget has more than ``needed`` bytes left."""
        if self._remaining() <= needed:
            self._log_refusal(scheme, host, port, "the byte budget is exhausted")
            raise _Refused(403)

    async def _connect(self, scheme: Scheme, host: str, port: int) -> httpcore2.AsyncNetworkStream:
        self._check_budget(scheme, host, port)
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
        remaining = self._remaining()
        if remaining <= 0:
            return False
        allowed = chunk[:remaining]
        self._returned += len(allowed)
        await client.send(allowed)
        return self._remaining() > 0

    async def _send_upstream(self, upstream: httpcore2.AsyncNetworkStream, chunk: bytes) -> bool:
        """Send as much of ``chunk`` as the budget allows; True only if all of it went and some budget is left."""
        remaining = self._remaining()
        if remaining <= 0:
            return False
        allowed = chunk[:remaining]
        self._sent += len(allowed)
        await upstream.write(allowed)
        return len(allowed) == len(chunk) and self._remaining() > 0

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
            if self._remaining() <= 0:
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
        if scheme == "http":
            head, _, after = data.partition(b"\r\n\r\n")
            if after:
                self._log_refusal(scheme, host, port, "bytes followed the upgrade request")
                return
            if not _upgrade_names(head, host, port):
                self._log_refusal(scheme, host, port, "the upgrade request names another authority")
                return
        try:
            upstream = await self._connect(scheme, host, port)
        except _Refused:
            return  # the client already has 200; closing is the only refusal left
        try:
            if not await self._send_upstream(upstream, data):
                self._log_refusal(scheme, host, port, "the byte budget is exhausted")
                return
            if scheme == "http" and not await self._upgraded(client, upstream, host, port):
                return
            await self._relay_counted(client, upstream, (scheme, host, port), both_ways=True)
        except httpcore2.ReadError, httpcore2.WriteError:
            pass
        finally:
            await upstream.aclose()

    async def _upgraded(
        self, client: SocketStream, upstream: httpcore2.AsyncNetworkStream, host: str, port: int
    ) -> bool:
        """Pass on the upstream's answer to an upgrade; True only if it switched protocols.

        Any other answer is passed on with ``Connection: close`` and its
        ``Content-Length`` body, and the tunnel then ends, so no further
        request can follow it on the same connection.
        """
        data = await self._answer_head(upstream)
        head, _, rest = data.partition(b"\r\n\r\n")
        if not data or len(head) > MAX_HEAD_BYTES:
            self._log_refusal("http", host, port, "no usable answer to the upgrade request")
            return False
        status_line, _, block = head.partition(b"\r\n")
        if status_line.split(b" ")[1:2] != [b"101"]:
            await self._declined(client, upstream, status_line, block, rest)
            return False
        return await self._deliver(client, data)

    async def _answer_head(self, upstream: httpcore2.AsyncNetworkStream) -> bytes:
        """The upstream's response head and any bytes after it; empty if it closes, stalls or overruns."""
        data = b""
        with anyio.move_on_after(self._idle_timeout):
            while b"\r\n\r\n" not in data and len(data) <= MAX_HEAD_BYTES:
                chunk = await upstream.read(READ_BYTES)
                if not chunk:
                    return b""
                data += chunk
            return data
        return b""

    async def _declined(
        self,
        client: SocketStream,
        upstream: httpcore2.AsyncNetworkStream,
        status_line: bytes,
        block: bytes,
        rest: bytes,
    ) -> None:
        fields = [(line.partition(b":")[0].strip().lower(), line) for line in block.split(b"\r\n") if line]
        kept = [line for name, line in fields if name not in (b"connection", b"keep-alive")]
        lengths = {line.partition(b":")[2].strip() for name, line in fields if name == b"content-length"}
        length = 0  # without one clear Content-Length (or with a coded body) only the head is passed on
        if len(lengths) == 1 and not any(name == b"transfer-encoding" for name, _ in fields):
            (value,) = lengths
            length = int(value) if value.isdigit() else 0
        reply = b"\r\n".join([status_line, *kept, b"Connection: close"]) + b"\r\n\r\n"
        if not await self._deliver(client, reply):
            return
        remaining = length
        pending = rest[:remaining]
        # Streamed one read at a time, so a huge declared length never accumulates here.
        with anyio.move_on_after(self._idle_timeout) as idle:
            while remaining > 0:
                if not pending:
                    pending = await upstream.read(min(READ_BYTES, remaining))
                    if not pending:
                        return
                    idle.deadline = anyio.current_time() + self._idle_timeout
                if not await self._deliver(client, pending):
                    return
                remaining -= len(pending)
                pending = b""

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
        except UnicodeDecodeError, ValueError:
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
        fields = _headers(header_block)
        length = self._content_length(fields)
        named = {
            token.strip().lower()
            for name, value in fields
            if name.lower() == "connection"
            for token in value.split(",")
        }
        dropped = NOT_FORWARDED | (named - FRAMING) | {"content-length"}
        kept = [(name, value) for name, value in fields if name.lower() not in dropped]
        authority = _bracketed(host) if port == 80 else f"{_bracketed(host)}:{port}"
        request = f"{method} {self._origin_form(target)} {version}\r\nHost: {authority}\r\n"
        request += "".join(f"{name}: {value}\r\n" for name, value in kept)
        request += f"Content-Length: {length}\r\nConnection: close\r\n\r\n"
        head_bytes = request.encode("latin-1")
        # The whole request must fit, with room left for at least part of the answer.
        self._check_budget("http", host, port, needed=len(head_bytes) + length)
        upstream = await self._connect("http", host, port)
        try:
            if not await self._send_upstream(upstream, head_bytes + rest[:length]):
                self._check_budget("http", host, port)
            await self._forward_body(client, upstream, length - len(rest[:length]), (host, port))
            await self._relay_counted(client, upstream, ("http", host, port), both_ways=False)
        except TimeoutError:
            raise _Refused(408) from None  # the request body stalled; nothing has been returned yet
        except httpcore2.ReadError, httpcore2.WriteError:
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

    async def _forward_body(
        self, client: SocketStream, upstream: httpcore2.AsyncNetworkStream, remaining: int, target: tuple[str, int]
    ) -> None:
        """Send the rest of a request body upstream; refuse (403) if other tunnels spend the budget meanwhile."""
        while remaining > 0:
            with anyio.fail_after(self._idle_timeout):
                chunk = await client.receive(min(READ_BYTES, remaining))
            if not await self._send_upstream(upstream, chunk):
                self._check_budget("http", *target)
            remaining -= len(chunk)
