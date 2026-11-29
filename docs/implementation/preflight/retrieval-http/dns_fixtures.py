"""Disposable loopback DNS servers for the resolver spike: plain DNS (UDP and TCP), DNS-over-TLS and DNS-over-HTTPS.

Not Grenslan service code or conformance evidence. Each server answers from a
small zone and records every name it was asked, so the spike can show which
resolver saw which query.
"""

from __future__ import annotations

import asyncio
import ssl
import struct
from dataclasses import dataclass, field

import dns.message
import dns.rcode
import dns.rdatatype
import dns.rrset

Zone = dict[str, list[tuple[str, str]]]  # name -> [(rdtype, value)]


@dataclass
class Log:
    names: list[str] = field(default_factory=list)


def answer(wire: bytes, zone: Zone, log: Log) -> bytes:
    query = dns.message.from_wire(wire)
    question = query.question[0]
    name = question.name.to_text(omit_final_dot=True).lower()
    log.names.append(name)
    response = dns.message.make_response(query)
    records = zone.get(name)
    if records is None:
        response.set_rcode(dns.rcode.NXDOMAIN)
        return response.to_wire()
    for rdtype, value in records:
        if rdtype == "CNAME" or dns.rdatatype.from_text(rdtype) == question.rdtype:
            response.answer.append(dns.rrset.from_text(question.name, 60, "IN", rdtype, value))
    return response.to_wire()


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, zone: Zone, log: Log) -> None:
        self.zone, self.log = zone, log

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.transport.sendto(answer(data, self.zone, self.log), addr)  # type: ignore[attr-defined]


async def _framed(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, zone: Zone, log: Log) -> None:
    try:
        while True:
            (length,) = struct.unpack("!H", await reader.readexactly(2))
            reply = answer(await reader.readexactly(length), zone, log)
            writer.write(struct.pack("!H", len(reply)) + reply)
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
        pass
    finally:
        writer.close()


async def _doh(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, zone: Zone, log: Log) -> None:
    try:
        while True:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:] if line)}
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            if not lines[0].startswith("POST /dns-query ") or headers.get("content-type") != "application/dns-message":
                writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            else:
                reply = answer(body, zone, log)
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/dns-message\r\n"
                    + f"Content-Length: {len(reply)}\r\n\r\n".encode()
                    + reply
                )
            await writer.drain()
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, ssl.SSLError):
        pass
    finally:
        writer.close()


@dataclass
class Running:
    log: Log
    closers: list[object]

    async def stop(self) -> None:
        for closer in self.closers:
            closer.close()  # type: ignore[attr-defined]


async def plain_server(host: str, port: int, zone: Zone) -> Running:
    log = Log()
    loop = asyncio.get_running_loop()
    udp, _ = await loop.create_datagram_endpoint(lambda: _Udp(zone, log), local_addr=(host, port))
    tcp = await asyncio.start_server(lambda r, w: _framed(r, w, zone, log), host, port)
    return Running(log, [udp, tcp])


async def dot_server(host: str, port: int, zone: Zone, context: ssl.SSLContext) -> Running:
    log = Log()
    server = await asyncio.start_server(lambda r, w: _framed(r, w, zone, log), host, port, ssl=context)
    return Running(log, [server])


async def doh_server(host: str, port: int, zone: Zone, context: ssl.SSLContext) -> Running:
    log = Log()
    server = await asyncio.start_server(lambda r, w: _doh(r, w, zone, log), host, port, ssl=context)
    return Running(log, [server])
