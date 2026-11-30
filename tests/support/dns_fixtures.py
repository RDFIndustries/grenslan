"""DNS test fixtures: zones answered from memory, and loopback DNS servers.

A zone maps a name to its records, ``(rdtype, value)`` or
``(rdtype, value, ttl)``. Answers follow CNAMEs inside the zone, as a
recursive resolver does, so one response can carry a whole alias chain. Every
fixture records the names it was asked, so tests can show which resolver saw
which query.

A server normally binds its own socket. ``bound`` hands it sockets bound
earlier instead, for a test that binds a privileged port while it still may and
then drops to an unprivileged user before starting the server.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdatatype
import dns.rrset

Record = tuple[str, str] | tuple[str, str, int]
Zone = dict[str, list[Record]]

DEFAULT_TTL = 60
_MAX_CHAIN = 16


@dataclass
class Log:
    names: list[str] = field(default_factory=list)


def answer(wire: bytes, zone: Zone, log: Log) -> bytes:
    """The response to the query in ``wire`` from ``zone``, recording the name asked."""
    query = dns.message.from_wire(wire)
    question = query.question[0]
    name = question.name.to_text(omit_final_dot=True).lower()
    log.names.append(name)
    response = dns.message.make_response(query)
    if name not in zone:
        response.set_rcode(dns.rcode.NXDOMAIN)
        return response.to_wire()
    owner = name
    for _ in range(_MAX_CHAIN):
        records = zone.get(owner, [])
        target = None
        for record in records:
            rdtype, value = record[0], record[1]
            ttl = record[2] if len(record) == 3 else DEFAULT_TTL  # (rdtype, value, ttl)
            if rdtype == "CNAME":
                response.answer.append(dns.rrset.from_text(owner + ".", ttl, "IN", "CNAME", value))
                target = value.rstrip(".").lower()
            elif dns.rdatatype.from_text(rdtype) == question.rdtype:
                response.answer.append(dns.rrset.from_text(owner + ".", ttl, "IN", rdtype, value))
        if target is None or target not in zone:
            break
        owner = target
    return response.to_wire()


class ZoneTransport:
    """A resolver transport answering from a zone in memory, for resolver unit tests."""

    def __init__(self, zone: Zone, *, reply: Callable[[bytes], bytes] | None = None) -> None:
        self.zone = zone
        self.log = Log()
        self.closed = False
        self.failure: BaseException | None = None
        self._reply = reply

    async def exchange(self, wire: bytes) -> bytes:
        if self.failure is not None:
            name = dns.message.from_wire(wire).question[0].name.to_text(omit_final_dot=True).lower()
            self.log.names.append(name)
            raise self.failure
        if self._reply is not None:
            return self._reply(wire)
        return answer(wire, self.zone, self.log)

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class Running:
    """A loopback DNS server: the names it was asked, its port and the connections it accepted."""

    log: Log
    port: int
    closers: list[Any] = field(default_factory=list)
    writers: list[asyncio.StreamWriter] = field(default_factory=list)
    connections: int = 0

    async def stop(self) -> None:
        self.drop_idle()
        for closer in self.closers:
            closer.close()
        await asyncio.sleep(0)

    def drop_idle(self) -> None:
        """Close every open client connection, as a server does when it ends idle sessions."""
        for writer in self.writers:
            writer.close()
        self.writers.clear()


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, zone: Zone, log: Log, truncate: bool) -> None:
        self.zone, self.log, self.truncate = zone, log, truncate
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        assert self.transport is not None
        if self.truncate:
            query = dns.message.from_wire(data)
            self.log.names.append(query.question[0].name.to_text(omit_final_dot=True).lower())
            response = dns.message.make_response(query)
            response.flags |= dns.flags.TC
            self.transport.sendto(response.to_wire(), addr)
            return
        self.transport.sendto(answer(data, self.zone, self.log), addr)


async def _framed(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, zone: Zone, running: Running) -> None:
    running.connections += 1
    running.writers.append(writer)
    try:
        while True:
            (length,) = struct.unpack("!H", await reader.readexactly(2))
            reply = answer(await reader.readexactly(length), zone, running.log)
            writer.write(struct.pack("!H", len(reply)) + reply)
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError, OSError):
        pass
    finally:
        writer.close()


async def plain_server(
    host: str,
    zone: Zone,
    *,
    port: int = 0,
    truncate_udp: bool = False,
    bound: tuple[socket.socket, socket.socket] | None = None,
) -> Running:
    """Plain DNS over TCP and UDP on one port; ``truncate_udp`` answers every UDP query truncated.

    ``bound`` is a bound (TCP, UDP) socket pair to serve on in place of ``host`` and ``port``.
    """
    running = Running(Log(), 0)
    handler = lambda r, w: _framed(r, w, zone, running)  # noqa: E731 - one handler for either way of binding
    if bound is None:
        tcp = await asyncio.start_server(handler, host, port)
    else:
        tcp = await asyncio.start_server(handler, sock=bound[0])
    running.port = tcp.sockets[0].getsockname()[1]
    loop = asyncio.get_running_loop()
    if bound is None:
        udp, _ = await loop.create_datagram_endpoint(
            lambda: _Udp(zone, running.log, truncate_udp), local_addr=(host, running.port)
        )
    else:
        udp, _ = await loop.create_datagram_endpoint(lambda: _Udp(zone, running.log, truncate_udp), sock=bound[1])
    running.closers += [tcp, udp]
    return running


async def dot_server(
    host: str, zone: Zone, context: ssl.SSLContext, *, port: int = 0, bound: socket.socket | None = None
) -> Running:
    """DNS-over-TLS (RFC 7858): length-framed messages over TLS, many per connection.

    ``bound`` is a bound TCP socket to serve on in place of ``host`` and ``port``.
    """
    running = Running(Log(), 0)
    handler = lambda r, w: _framed(r, w, zone, running)  # noqa: E731 - one handler for either way of binding
    if bound is None:
        server = await asyncio.start_server(handler, host, port, ssl=context)
    else:
        server = await asyncio.start_server(handler, sock=bound, ssl=context)
    running.port = server.sockets[0].getsockname()[1]
    running.closers.append(server)
    return running


DohBehaviour = str  # "ok", "redirect", "oversize", "wrong_type" or "status_500"


async def doh_server(
    host: str,
    zone: Zone,
    context: ssl.SSLContext,
    *,
    port: int = 0,
    behaviour: DohBehaviour = "ok",
    redirect_to: str = "",
) -> Running:
    """DNS-over-HTTPS (RFC 8484) POST at /dns-query, or one of the misbehaviours the resolver must refuse."""
    running = Running(Log(), 0)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        running.connections += 1
        running.writers.append(writer)
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                headers = {
                    k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:] if line)
                }
                body = await reader.readexactly(int(headers.get("content-length", "0")))
                if (
                    not lines[0].startswith("POST /dns-query ")
                    or headers.get("content-type") != "application/dns-message"
                ):
                    writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                elif behaviour == "redirect":
                    writer.write(f"HTTP/1.1 302 Found\r\nLocation: {redirect_to}\r\nContent-Length: 0\r\n\r\n".encode())
                elif behaviour == "status_500":
                    writer.write(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\n\r\n")
                else:
                    reply = answer(body, zone, running.log)
                    kind = "text/plain" if behaviour == "wrong_type" else "application/dns-message"
                    if behaviour == "oversize":
                        reply = reply + bytes(70_000)
                    writer.write(
                        f"HTTP/1.1 200 OK\r\nContent-Type: {kind}\r\nContent-Length: {len(reply)}\r\n\r\n".encode()
                        + reply
                    )
                await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, ssl.SSLError, OSError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, host, port, ssl=context)
    running.port = server.sockets[0].getsockname()[1]
    running.closers.append(server)
    return running
