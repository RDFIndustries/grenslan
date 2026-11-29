"""Disposable preflight spike S4: secure DNS and domain routes (proposed AD-434).

Not Grenslan service code or conformance evidence. Prototypes a resolver that
Grenslan's existing ``resolver=`` parameter can take, built from dnspython
messages:

- DNS-over-TLS over Grenslan's PolicyBackend, so the resolver's own
  connection is policy-checked like any other outbound connection;
- DNS-over-HTTPS over Grenslan's OutboundClient;
- plain DNS (UDP, TCP on truncation) for a domain route to a non-public
  resolver only;
- domain routes by longest whole-label suffix, failing closed with no
  fallback to another resolver.

Runs inside a private network namespace created by run.sh (``unshare``),
with loopback DNS fixtures, a sentinel on 127.0.0.1:53 standing in for the
system resolver, and ``socket.getaddrinfo`` counted to show the system
resolver path is never used. Nothing leaves the host.

Usage (through run.sh): python resolver_spike.py
"""

from __future__ import annotations

import ipaddress
import shutil
import json
import socket
import ssl
import statistics
import struct
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import anyio
import dns.asyncquery
import dns.message
import dns.rdatatype
import dns_fixtures
import netns_fixtures
import httpcore2
from network_fixtures import sentinel
from tls_fixtures import make_tls_material

from grenslan.network.addresses import address_permitted
from grenslan.network.backend import PolicyBackend
from grenslan.network.client import OutboundClient, OutboundError
from grenslan.network.policy import NetworkPolicy

Exchange = Callable[[bytes], Awaitable[bytes]]
MAX_CNAME = 8
LOOKUP_TIMEOUT = 2.0

CUSTOMER = ("127.0.0.53", 5353)
DOT = ("127.0.0.2", 8853)
DOH = ("127.0.0.3", 8443)

DEFAULT_ZONE: dns_fixtures.Zone = {
    "example.com": [("A", "9.9.9.10")],
    "notcorp.example.com": [("A", "9.9.9.11"), ("AAAA", "2620:fe::11")],
    "corp.example.com": [("A", "9.9.9.66")],  # a public twin: must never be asked for routed names
    "a.corp.example.com": [("A", "9.9.9.67")],
}
CUSTOMER_ZONE: dns_fixtures.Zone = {
    "corp.example.com": [("A", "10.0.0.5")],
    "a.corp.example.com": [("A", "10.0.0.6")],
    "alias.corp.example.com": [("CNAME", "a.corp.example.com.")],
}


def _policy(*destinations: tuple[str, str, int]) -> NetworkPolicy:
    return NetworkPolicy.from_scope({
        "destinations": [
            {"scheme": scheme, "host": host, "port": port, "allow_private_address": True}
            for scheme, host, port in destinations
        ],
        "public_web": False,
        "allow_outbound_http": False,
    })


def dot_exchange(address: str, port: int, server_name: str, context: ssl.SSLContext) -> Exchange:
    """DNS-over-TLS (RFC 7858) through PolicyBackend; the server is an IP literal, so no bootstrap lookup."""
    backend = PolicyBackend(_policy(("https", address, port)), _no_lookup)

    async def exchange(wire: bytes) -> bytes:
        stream = await backend.connect_tcp(address, port, timeout=LOOKUP_TIMEOUT)
        stream = await stream.start_tls(context, server_hostname=server_name, timeout=LOOKUP_TIMEOUT)
        try:
            await stream.write(struct.pack("!H", len(wire)) + wire, timeout=LOOKUP_TIMEOUT)
            data = b""
            while len(data) < 2 or len(data) < 2 + struct.unpack("!H", data[:2])[0]:
                chunk = await stream.read(65536, timeout=LOOKUP_TIMEOUT)
                if not chunk:
                    raise OutboundError("unresolved", "the DNS-over-TLS server closed the connection")
                data += chunk
            return data[2 : 2 + struct.unpack("!H", data[:2])[0]]
        finally:
            await stream.aclose()

    return exchange


def doh_exchange(address: str, port: int, context: ssl.SSLContext) -> Exchange:
    """DNS-over-HTTPS (RFC 8484) POST through OutboundClient, which lists only the DoH server."""
    client = OutboundClient(_policy(("https", address, port)), resolver=_no_lookup, ssl_context=context)

    async def exchange(wire: bytes) -> bytes:
        response = await client.request(
            "POST", f"https://{address}:{port}/dns-query", timeout=LOOKUP_TIMEOUT, body=wire,
            headers=[("Content-Type", "application/dns-message"), ("Accept", "application/dns-message")],
        )
        if response.status != 200 or response.header("content-type") != "application/dns-message":
            raise OutboundError("unresolved", f"the DoH server answered {response.status}")
        return response.body

    return exchange


def plain_exchange(address: str, port: int) -> Exchange:
    """Plain DNS, allowed only to a resolver at a non-public address (refused at configuration)."""
    if address_permitted(ipaddress.ip_address(address)):
        raise ValueError(f"plain DNS is permitted only to a non-public resolver, not {address}")

    async def exchange(wire: bytes) -> bytes:
        query = dns.message.from_wire(wire)
        response, _ = await dns.asyncquery.udp_with_fallback(query, address, timeout=LOOKUP_TIMEOUT, port=port)
        return response.to_wire()

    return exchange


async def _no_lookup(host: str, port: int) -> list[str]:
    raise OutboundError("unresolved", "resolver connections use IP literals and never look names up")


class DnsResolver:
    """A Grenslan ``Resolver`` (``(host, port) -> addresses``) over one DNS transport."""

    def __init__(self, exchange: Exchange) -> None:
        self._exchange = exchange

    async def _query(self, name: str, rdtype: str) -> tuple[list[str], str | None]:
        query = dns.message.make_query(name, rdtype)
        try:
            with anyio.fail_after(LOOKUP_TIMEOUT):
                response = dns.message.from_wire(await self._exchange(query.to_wire()))
        except OutboundError:
            raise
        except Exception as error:  # noqa: BLE001 - any transport or parse failure fails the lookup closed
            raise OutboundError("unresolved", f"lookup failed: {type(error).__name__}") from error
        addresses, cname = [], None
        for rrset in response.answer:
            if rrset.rdtype == dns.rdatatype.CNAME:
                cname = rrset[0].target.to_text(omit_final_dot=True)
            elif rrset.rdtype == dns.rdatatype.from_text(rdtype):
                addresses.extend(rdata.to_text() for rdata in rrset)
        return addresses, cname

    async def __call__(self, host: str, port: int) -> list[str]:
        name = host
        for _ in range(MAX_CNAME + 1):
            found: list[str] = []
            cname = None
            for rdtype in ("A", "AAAA"):
                addresses, alias = await self._query(name, rdtype)
                found.extend(addresses)
                cname = cname or alias
            if found or cname is None:
                return found
            name = cname
        raise OutboundError("unresolved", "too many CNAME hops")


class RouteResolver:
    """Sends each name to its route's resolver (longest whole-label suffix), else to the default; never falls back."""

    def __init__(self, default: DnsResolver, routes: Sequence[tuple[str, DnsResolver]]) -> None:
        self._default = default
        self._routes = sorted(((s.lower().rstrip("."), r) for s, r in routes), key=lambda item: -len(item[0]))

    def route_for(self, host: str) -> str:
        name = host.lower().rstrip(".")
        for suffix, _ in self._routes:
            if name == suffix or name.endswith("." + suffix):
                return suffix
        return "(default)"

    async def __call__(self, host: str, port: int) -> list[str]:
        name = host.lower().rstrip(".")
        for suffix, resolver in self._routes:
            if name == suffix or name.endswith("." + suffix):
                return await resolver(name, port)
        return await self._default(name, port)


async def _resolve(resolver: Any, name: str) -> str | list[str]:
    try:
        return sorted(await resolver(name, 443))
    except OutboundError as error:
        return f"{error.kind}: {error}"


def confirm_isolated_namespace() -> None:
    """Refuse to run unless the only network interface is loopback, as in the namespace run.sh creates."""
    interfaces = [name for _, name in socket.if_nameindex()]
    if interfaces != ["lo"]:
        raise SystemExit(f"run this spike through run.sh s4; interfaces here: {interfaces}")
    netns_fixtures._in_namespace = True  # lets sentinels listen on non-loopback addresses on this lo


async def main() -> dict[str, Any]:
    confirm_isolated_namespace()
    looked_up: list[str] = []
    real_getaddrinfo = socket.getaddrinfo

    def counting_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        looked_up.append(str(host))
        return real_getaddrinfo(host, *args, **kwargs)

    socket.getaddrinfo = counting_getaddrinfo  # type: ignore[assignment]
    work = Path(tempfile.mkdtemp(prefix="grenslan-s4-"))
    try:
        return await measure(work, looked_up)
    finally:
        shutil.rmtree(work)


async def measure(work: Path, looked_up: list[str]) -> dict[str, Any]:
    (work / "good").mkdir()
    tls = make_tls_material(work / "good", hostnames=("dot.test", "doh.test"), ip_addresses=(DOT[0], DOH[0]))
    (work / "wrong").mkdir()
    wrong = make_tls_material(work / "wrong", hostnames=("other.test",), ip_addresses=())
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(str(tls.cert_file), str(tls.key_file))
    client_context = tls.client_context()
    results: dict[str, Any] = {}

    with sentinel(("127.0.0.1",), udp=True, port=53) as system_dns:
        customer = await dns_fixtures.plain_server(*CUSTOMER, CUSTOMER_ZONE)
        dot = await dns_fixtures.dot_server(*DOT, DEFAULT_ZONE, server_context)
        doh = await dns_fixtures.doh_server(*DOH, DEFAULT_ZONE, server_context)
        customer_resolver = DnsResolver(plain_exchange(*CUSTOMER))
        via_dot = RouteResolver(DnsResolver(dot_exchange(*DOT, "dot.test", client_context)),
                                [("corp.example.com", customer_resolver)])
        via_doh = RouteResolver(DnsResolver(doh_exchange(*DOH, client_context)),
                                [("corp.example.com", customer_resolver)])

        # 1. names resolve through DoT and DoH
        results["1_secure_default"] = {
            "dot": await _resolve(via_dot, "notcorp.example.com"), "doh": await _resolve(via_doh, "example.com"),
        }
        # 2. routing
        before = (len(dot.log.names), len(customer.log.names))
        routed = {n: [via_dot.route_for(n), await _resolve(via_dot, n)]
                  for n in ("corp.example.com", "a.corp.example.com", "alias.corp.example.com",
                            "example.com", "notcorp.example.com", "A.Corp.Example.COM.")}
        results["2_routing"] = {
            "answers": routed,
            "default_asked": sorted(set(dot.log.names[before[0]:])),
            "customer_asked": sorted(set(customer.log.names[before[1]:])),
        }
        # 3. customer resolver down: fails closed, the default never sees the routed name
        await customer.stop()
        await anyio.sleep(0.1)
        dot_before, doh_before = len(dot.log.names), len(doh.log.names)
        results["3_customer_down"] = {
            "a.corp.example.com via dot": await _resolve(via_dot, "a.corp.example.com"),
            "a.corp.example.com via doh": await _resolve(via_doh, "a.corp.example.com"),
            "default_asked_after": dot.log.names[dot_before:] + doh.log.names[doh_before:],
        }
        # 4. DoT identity failure: the lookup fails, with no retry over plain DNS
        wrong_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        wrong_context.load_cert_chain(str(wrong.cert_file), str(wrong.key_file))
        wrong_dot = await dns_fixtures.dot_server("127.0.0.4", 8853, DEFAULT_ZONE, wrong_context)
        bad = RouteResolver(DnsResolver(dot_exchange("127.0.0.4", 8853, "dot.test", wrong.client_context())), [])
        results["4_dot_identity_failure"] = {
            "example.com": await _resolve(bad, "example.com"), "wrong_server_answered": wrong_dot.log.names,
        }
        # 6. plain DNS to a public resolver is refused at configuration
        try:
            plain_exchange("9.9.9.9", 53)
            results["6_plain_to_public"] = "accepted"
        except ValueError as error:
            results["6_plain_to_public"] = f"refused: {error}"
        # 7. a private answer grants no access: destination without allow_private_address is still denied
        customer = await dns_fixtures.plain_server(*CUSTOMER, CUSTOMER_ZONE)
        with sentinel(("10.0.0.5",), port=443) as private:
            async with OutboundClient(NetworkPolicy.from_scope(
                {"destinations": [], "public_web": True, "allow_outbound_http": False}), resolver=via_dot) as client:
                try:
                    await client.request("GET", "https://corp.example.com/", timeout=3)
                    outcome = "reached"
                except OutboundError as error:
                    outcome = error.kind
            private.assert_untouched()
            results["7_private_answer"] = {"outcome": outcome, "private_sentinel_contacts": len(private.contacts)}
        # 8. latency per transport (median of 50 lookups)
        latency = {}
        for label, resolver, name in (("dot", via_dot, "example.com"), ("doh", via_doh, "example.com"),
                                      ("plain_route", via_dot, "corp.example.com")):
            samples = []
            for _ in range(50):
                started = time.perf_counter()
                await resolver(name, 443)
                samples.append((time.perf_counter() - started) * 1000)
            latency[label] = round(statistics.median(samples), 2)
        results["8_median_lookup_ms"] = latency
        # 5. the system resolver was never used
        system_dns.assert_untouched()
        results["5_system_resolver"] = {
            "sentinel_127.0.0.1:53_contacts": len(system_dns.contacts),
            "getaddrinfo_hosts": sorted(set(looked_up)),
        }
        for server in (customer, dot, doh, wrong_dot):
            await server.stop()
        results["routed_names_ever_sent_to_a_default_resolver"] = sorted(
            {n for n in dot.log.names + doh.log.names + wrong_dot.log.names if via_dot.route_for(n) != "(default)"}
        )
    return results


if __name__ == "__main__":
    print(json.dumps(anyio.run(main), indent=2))
