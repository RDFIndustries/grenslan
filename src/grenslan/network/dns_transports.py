"""DNS transports for the service resolver (AD-434), each pinned to one configured server.

A secure transport reaches its server through Grenslan's own outbound
enforcement. Its network scope lists that one destination. Its resolver
knows one name, the server's TLS identity, and maps it to the configured
address, so no lookup ever precedes the resolver and resolver traffic can
reach nothing else.

- DNS-over-TLS (RFC 7858) runs over ``PolicyBackend``. One connection is kept
  open across queries (RFC 7858 §3.4), and queries on it are serialized.
  When a reused connection turns out to be closed, the query is sent once
  more on a new connection to the same server.
- DNS-over-HTTPS (RFC 8484) runs over ``OutboundClient``. It POSTs to the
  configured path, follows no redirects and accepts at most one DNS
  message's worth of body.
- Plain DNS uses dnspython's UDP exchange with TCP on truncation. It is
  permitted only to a non-public address, which the configuration loader
  also enforces.

TLS verification is always on, with the system trust store or the
configured private CA bundle.
"""

from __future__ import annotations

import ipaddress
import ssl
import struct

import anyio
import dns.asyncquery
import dns.message
import httpcore2

from grenslan.network.addresses import address_permitted
from grenslan.network.backend import PolicyBackend, Resolver
from grenslan.network.client import OutboundClient, outbound_ssl_context
from grenslan.network.errors import OutboundError
from grenslan.network.policy import NetworkPolicy
from grenslan.network.resolver_settings import ResolverServer

__all__ = ["DOH_MAX_RESPONSE_BYTES", "pinned_resolver", "transport_for"]

DOH_MAX_RESPONSE_BYTES = 65_535
_DNS_MESSAGE = "application/dns-message"
_READ_BYTES = 65_536


class _ConnectionClosed(EOFError):
    """The server closed the DNS-over-TLS connection."""


def pinned_resolver(name: str, address: str) -> Resolver:
    """A resolver that knows only ``name``, answering the configured ``address`` for it."""
    expected = name.lower().rstrip(".")

    async def resolve(host: str, port: int) -> list[str]:
        if host.lower().rstrip(".") != expected:
            raise OutboundError("unresolved", "a resolver connection reaches only its configured server")
        return [address]

    return resolve


def _policy(server: ResolverServer) -> NetworkPolicy:
    private = not address_permitted(ipaddress.ip_address(server.address))
    return NetworkPolicy.from_scope(
        {
            "destinations": [
                {"scheme": "https", "host": server.identity, "port": server.port, "allow_private_address": private}
            ],
            "public_web": False,
            "allow_outbound_http": False,
        }
    )


def _context(ca_bundle: str | None) -> ssl.SSLContext:
    return outbound_ssl_context() if ca_bundle is None else outbound_ssl_context(ca_data=ca_bundle)


class _DotTransport:
    def __init__(self, server: ResolverServer, context: ssl.SSLContext, timeout: float) -> None:
        self._server = server
        self._context = context
        self._timeout = timeout
        self._backend = PolicyBackend(_policy(server), pinned_resolver(server.identity, server.address))
        self._stream: httpcore2.AsyncNetworkStream | None = None
        self._lock = anyio.Lock()

    async def exchange(self, wire: bytes) -> bytes:
        async with self._lock:
            reused = self._stream is not None
            try:
                return await self._round_trip(wire)
            except (_ConnectionClosed, httpcore2.ReadError, httpcore2.WriteError, OSError):
                await self._drop()
                if not reused:
                    raise
            except BaseException:
                await self._drop()
                raise
            try:
                return await self._round_trip(wire)
            except BaseException:
                await self._drop()
                raise

    async def _round_trip(self, wire: bytes) -> bytes:
        if self._stream is None:
            stream = await self._backend.connect_tcp(self._server.identity, self._server.port, timeout=self._timeout)
            try:
                self._stream = await stream.start_tls(
                    self._context, server_hostname=self._server.identity, timeout=self._timeout
                )
            except BaseException:
                await stream.aclose()
                raise
        stream = self._stream
        await stream.write(struct.pack("!H", len(wire)) + wire, timeout=self._timeout)
        data = b""
        while len(data) < 2 or len(data) < 2 + struct.unpack("!H", data[:2])[0]:  # the two-byte length prefix
            chunk = await stream.read(_READ_BYTES, timeout=self._timeout)
            if not chunk:
                raise _ConnectionClosed("the DNS-over-TLS server closed the connection")
            data += chunk
        length = struct.unpack("!H", data[:2])[0]
        return data[2 : 2 + length]

    async def _drop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            with anyio.CancelScope(shield=True):
                await stream.aclose()

    async def aclose(self) -> None:
        async with self._lock:
            await self._drop()


class _DohTransport:
    def __init__(self, server: ResolverServer, context: ssl.SSLContext, timeout: float) -> None:
        assert server.path is not None  # noqa: S101 - the configuration requires a path for doh
        identity = server.identity
        host = f"[{identity}]" if ":" in identity else identity
        self._url = f"https://{host}:{server.port}{server.path}"
        self._timeout = timeout
        self._client = OutboundClient(
            _policy(server),
            resolver=pinned_resolver(identity, server.address),
            ssl_context=context,
            max_redirects=0,
            max_response_bytes=DOH_MAX_RESPONSE_BYTES,
            max_connections=1,
        )

    async def exchange(self, wire: bytes) -> bytes:
        response = await self._client.request(
            "POST",
            self._url,
            timeout=self._timeout,
            body=wire,
            headers=(("Content-Type", _DNS_MESSAGE), ("Accept", _DNS_MESSAGE)),
        )
        content_type = (response.header("content-type") or "").split(";", 1)[0].strip().lower()
        if response.status != 200 or content_type != _DNS_MESSAGE:
            raise OutboundError("protocol", "the DNS-over-HTTPS server did not return a DNS message")
        return response.body

    async def aclose(self) -> None:
        await self._client.aclose()


class _PlainTransport:
    def __init__(self, server: ResolverServer, timeout: float) -> None:
        if address_permitted(ipaddress.ip_address(server.address)):
            raise ValueError("plain DNS is permitted only to a non-public resolver address")
        self._server = server
        self._timeout = timeout

    async def exchange(self, wire: bytes) -> bytes:
        query = dns.message.from_wire(wire)
        response, _ = await dns.asyncquery.udp_with_fallback(
            query, self._server.address, timeout=self._timeout, port=self._server.port
        )
        return response.to_wire()

    async def aclose(self) -> None:
        return None


def transport_for(
    server: ResolverServer, *, ca_bundle: str | None, timeout: float
) -> _DotTransport | _DohTransport | _PlainTransport:
    """The transport for one configured server; ``ca_bundle`` replaces the system trust store."""
    if server.protocol == "dot":
        return _DotTransport(server, _context(ca_bundle), timeout)
    if server.protocol == "doh":
        return _DohTransport(server, _context(ca_bundle), timeout)
    return _PlainTransport(server, timeout)
