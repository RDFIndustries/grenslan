"""Gate R-G25: the service resolver on the direct client and the SearXNG egress proxy (AD-434, T-504 to T-507).

Each scenario runs in a private network namespace with loopback-only
addresses, so nothing leaves the host:

- a DNS-over-TLS server at 127.0.0.2:853 and a DNS-over-HTTPS server at
  127.0.0.3:443, both answering a public zone;
- a plain-DNS customer resolver at 127.0.0.53:53 answering an internal zone;
- DoT and DoH servers at 127.0.0.4 presenting a certificate for another name;
- a plain-DNS sentinel at 127.0.0.1:53 (UDP and TCP), and a count of every
  name passed to ``getaddrinfo``;
- stand-ins for the system resolver's own nameservers (``system_dns``): at
  each address ``/etc/resolv.conf`` names, a plain-DNS server that answers
  only ``system-only.test`` and records every name it is asked. The origins'
  own PTR lookups when their fixture servers bind are not counted;
- HTTPS origins at 9.9.9.10 (public) and 10.0.0.5 (private).

The loopback addresses above are the preferred ones. ``system_dns.plan_lab``
moves a server whose address a system nameserver holds (such as 127.0.0.53
under systemd-resolved) to a spare loopback address, and when 127.0.0.1 is a
nameserver its stand-in is also the sentinel.

Every assertion is made through ``OutboundClient`` and through a CONNECT on
``EgressProxy``, the path bundled SearXNG uses. Every DNS server records the
names it was asked, so the tests show which resolver saw which name.
"""

from __future__ import annotations

import ipaddress
import os
import shutil
import socket
import ssl
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from dns_fixtures import Running, Zone, doh_server, dot_server, plain_server
from netns_fixtures import run_in_namespace
from network_fixtures import Sentinel, sentinel
from outbound_fixtures import fixture_server
from system_dns import (
    RES_OPTIONS,
    SENTINEL_ADDRESS,
    SYSTEM_ONLY,
    LabAddresses,
    asked,
    plan_lab,
    reverse_names,
    stand_in_at,
    start_stand_ins,
    system_nameservers,
)

from grenslan.config.provider_config import ConfigValidationError
from grenslan.config.secrets import SecretStore
from grenslan.config.service_config import validate_service_config
from grenslan.contracts.registry import ToolRegistry
from grenslan.intelligence.transport import ModelTransport
from grenslan.network.backend import Resolver, system_resolver
from grenslan.network.client import OutboundClient
from grenslan.network.egress_proxy import EgressProxy
from grenslan.network.errors import OutboundError
from grenslan.network.policy import NetworkPolicy
from grenslan.network.resolver import build_resolver
from grenslan.network.resolver_settings import ResolverRoute, ResolverServer, ResolverSettings

from service_fixtures import service_data
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = pytest.mark.gate("R-G25")

PREFERRED = {"dot": "127.0.0.2", "doh": "127.0.0.3", "customer": "127.0.0.53", "wrong": "127.0.0.4"}
PUBLIC_ORIGIN, PRIVATE_ORIGIN = "9.9.9.10", "10.0.0.5"
ORIGINS = {PUBLIC_ORIGIN: "public origin", PRIVATE_ORIGIN: "private origin"}
ORIGIN_PTR_NAMES = reverse_names(PUBLIC_ORIGIN, PRIVATE_ORIGIN)
ROUTED_NAMES = ("corp.example.com", "a.corp.example.com", "alias.corp.example.com")

DEFAULT_ZONE: Zone = {
    "www.example.com": [("A", PUBLIC_ORIGIN)],
    "corp.example.com": [("A", "9.9.9.66")],  # public twins: must never be asked for routed names
    "a.corp.example.com": [("A", "9.9.9.67")],
    "x.example.org": [("CNAME", "a.corp.example.com.")],
}
CUSTOMER_ZONE: Zone = {
    "corp.example.com": [("A", PRIVATE_ORIGIN)],
    "a.corp.example.com": [("A", PRIVATE_ORIGIN)],
    "alias.corp.example.com": [("CNAME", "a.corp.example.com.")],
}
CERTIFIED = ("dot.test", "doh.test", "www.example.com", *ROUTED_NAMES)

PUBLIC_WEB = NetworkPolicy.from_scope({"destinations": [], "public_web": True, "allow_outbound_http": False})
PRIVATE_ALLOWED = NetworkPolicy.from_scope(
    {
        "destinations": [
            {"scheme": "https", "host": name, "port": 443, "allow_private_address": True} for name in ROUTED_NAMES
        ],
        "public_web": False,
        "allow_outbound_http": False,
    }
)


class Lab:
    """The namespace's DNS servers, sentinel, certificates and secrets, and the two outbound paths."""

    def __init__(self, work: Path, at: LabAddresses) -> None:
        self.at = at
        (work / "good").mkdir()
        (work / "wrong").mkdir()
        self.work = work
        self.good: TlsMaterial = make_tls_material(
            work / "good", hostnames=CERTIFIED, ip_addresses=(at["dot"], at["doh"])
        )
        self.wrong: TlsMaterial = make_tls_material(work / "wrong", hostnames=("other.test",), ip_addresses=())
        secrets = work / "secrets"
        secrets.mkdir(mode=0o700)
        for name, material in (("good-ca.pem", self.good), ("wrong-ca.pem", self.wrong)):
            (secrets / name).write_bytes(material.ca_file.read_bytes())
            (secrets / name).chmod(0o600)
        self.store = SecretStore(secrets)
        self.looked_up: list[str] = []

    def context(self, material: TlsMaterial) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(material.cert_file), str(material.key_file))
        return context

    async def start(self) -> None:
        at = self.at
        self.dot = await dot_server(at["dot"], DEFAULT_ZONE, self.context(self.good), port=853)
        self.doh = await doh_server(at["doh"], DEFAULT_ZONE, self.context(self.good), port=443)
        self.customer = await plain_server(at["customer"], CUSTOMER_ZONE, port=53)
        self.wrong_dot = await dot_server(at["wrong"], DEFAULT_ZONE, self.context(self.wrong), port=853)
        self.wrong_doh = await doh_server(at["wrong"], DEFAULT_ZONE, self.context(self.wrong), port=443)
        self.system_dns = await start_stand_ins(at.nameservers, PUBLIC_ORIGIN)

    async def stop(self) -> None:
        for server in (self.dot, self.doh, self.customer, self.wrong_dot, self.wrong_doh, *self.system_dns):
            await server.stop()

    def system_asked(self) -> list[str]:
        """Every name the system resolver's stand-ins were asked, but the origin servers' own PTR lookups."""
        return asked(self.system_dns, ORIGIN_PTR_NAMES)

    def sentinel_contacts(self, system: Sentinel) -> int:
        """Contacts with the plain-DNS sentinel, or with the stand-in at 127.0.0.1 when it is the sentinel."""
        merged = stand_in_at(self.system_dns, self.at.nameservers, SENTINEL_ADDRESS)
        return len(system.contacts) + (merged.connections if merged is not None else 0)

    def defaults(self) -> list[Running]:
        return [self.dot, self.doh, self.wrong_dot, self.wrong_doh]

    def default_names(self) -> list[str]:
        return [name for server in self.defaults() for name in server.log.names]

    def settings(self, protocol: str, *, wrong: bool = False) -> ResolverSettings:
        address = self.at["wrong"] if wrong else self.at[protocol]
        default = ResolverServer(
            protocol,  # type: ignore[arg-type]
            address,
            853 if protocol == "dot" else 443,
            tls_name=f"{protocol}.test",
            path="/dns-query" if protocol == "doh" else None,
            ca_ref="wrong-ca.pem" if wrong else "good-ca.pem",
        )
        customer = ResolverRoute("corp.example.com", ResolverServer("plain", self.at["customer"], 53))
        return ResolverSettings(2000, 0, 300, None, default, (customer,))

    def names_given_to_getaddrinfo(self) -> list[str]:
        names = []
        for host in self.looked_up:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                names.append(host)
        return names

    async def through(self, path: str, resolver: Resolver, policy: NetworkPolicy, host: str) -> str:
        """``ok`` if ``host``:443 was reached through ``path``, else the failure kind and message."""
        if path == "client":
            async with OutboundClient(policy, resolver=resolver, ssl_context=self.good.client_context()) as client:
                try:
                    response = await client.request("GET", f"https://{host}/", timeout=5)
                except OutboundError as error:
                    return f"{error.kind}: {error}"
            return "ok" if response.status == 200 else f"status {response.status}"
        if path == "model_endpoint":
            # An inference instance's transport to its operator-approved endpoint.
            transport = ModelTransport(
                f"https://{host}",
                policy,
                timeout=5,
                max_bytes=1_000_000,
                resolver=resolver,
                health_path="/",
                private_ca=self.good.ca_file.read_text,
            )
            await transport.start()
            try:
                return "ok" if await transport.healthy() else "failed"
            finally:
                await transport.stop()
        proxy = EgressProxy(policy, resolver=resolver, connect_timeout=3, idle_timeout=3, max_tunnels=4)
        socket_path = self.work / f"egress-{len(list(self.work.glob('egress-*')))}.sock"
        async with anyio.create_task_group() as tasks:
            await tasks.start(proxy.serve, socket_path)
            try:
                stream = await anyio.connect_unix(socket_path)
                await stream.send(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
                head = b""
                with anyio.fail_after(5):
                    while b"\r\n\r\n" not in head:
                        head += await stream.receive()
                await stream.aclose()
            finally:
                tasks.cancel_scope.cancel()
        status = head.split(b" ", 2)[1].decode()
        return "ok" if status == "200" else f"status {status}"


Scenario = Callable[..., Awaitable[dict[str, Any]]]


def in_lab(scenario: Scenario, *args: Any) -> dict[str, Any]:
    """Run ``scenario(lab, *args)`` in a private network namespace and return what it observed."""
    at = plan_lab(PREFERRED, ORIGINS, system_nameservers())

    def body() -> dict[str, Any]:
        os.environ["RES_OPTIONS"] = RES_OPTIONS
        work = Path(tempfile.mkdtemp(prefix="grenslan-rg25-"))
        lab = Lab(work, at)
        real = socket.getaddrinfo

        def counting(host: Any, *rest: Any, **kwargs: Any) -> Any:
            lab.looked_up.append(host.decode() if isinstance(host, bytes) else str(host))
            return real(host, *rest, **kwargs)

        socket.getaddrinfo = counting

        async def run() -> dict[str, Any]:
            with sentinel(at.sentinel_addresses, udp=True, port=53) as system:
                await lab.start()
                try:
                    observed = await scenario(lab, *args)
                finally:
                    await lab.stop()
                observed["system_resolver_contacts"] = lab.sentinel_contacts(system)
                observed["sentinel_is_stand_in"] = at.sentinel_is_stand_in
                observed["system_asked"] = lab.system_asked()
            observed["getaddrinfo_names"] = lab.names_given_to_getaddrinfo()
            return observed

        try:
            return anyio.run(run)
        finally:
            socket.getaddrinfo = real
            shutil.rmtree(work)

    return run_in_namespace([*ORIGINS, *at.nameservers], body)


PATHS = ["client", "egress_proxy", pytest.param("model_endpoint", marks=pytest.mark.gate("I-G02"))]
SECURE = ["dot", "doh"]


async def _secure_default(lab: Lab, path: str, protocol: str) -> dict[str, Any]:
    with fixture_server(lab.good, host=PUBLIC_ORIGIN, port=443):
        async with build_resolver(lab.settings(protocol), lab.store) as resolver:
            outcomes = [await lab.through(path, resolver, PUBLIC_WEB, "www.example.com") for _ in range(3)]
    server = lab.dot if protocol == "dot" else lab.doh
    return {"outcomes": outcomes, "asked": server.log.names, "connections": server.connections}


@pytest.mark.parametrize("protocol", SECURE)
@pytest.mark.parametrize("path", PATHS)
def test_secure_default_leaves_the_plain_dns_sentinel_untouched(path: str, protocol: str) -> None:
    observed = in_lab(_secure_default, path, protocol)
    assert observed["outcomes"] == ["ok"] * 3
    assert set(observed["asked"]) == {"www.example.com"}
    assert observed["connections"] == 1  # one connection carries every lookup
    assert observed["system_resolver_contacts"] == 0
    assert observed["system_asked"] == []
    assert observed["getaddrinfo_names"] == []


async def _routed(lab: Lab, path: str) -> dict[str, Any]:
    async with build_resolver(lab.settings("dot"), lab.store) as resolver:
        answers = {name: await resolver(name, 443) for name in (*ROUTED_NAMES, "A.Corp.Example.COM.")}
        with fixture_server(lab.good, host=PRIVATE_ORIGIN, port=443):
            reached = await lab.through(path, resolver, PRIVATE_ALLOWED, "a.corp.example.com")
        customer_asked = list(lab.customer.log.names)
        await lab.customer.stop()
        default_before = len(lab.default_names())
        down = await lab.through(path, resolver, PRIVATE_ALLOWED, "a.corp.example.com")
    return {
        "answers": answers,
        "reached": reached,
        "down": down,
        "customer_asked": customer_asked,
        "default_asked": lab.default_names(),
        "default_asked_after_down": lab.default_names()[default_before:],
    }


@pytest.mark.parametrize("path", PATHS)
def test_routed_names_reach_only_their_route_and_fail_closed(path: str) -> None:
    observed = in_lab(_routed, path)
    assert all(addresses == [PRIVATE_ORIGIN] for addresses in observed["answers"].values())
    assert observed["reached"] == "ok"
    assert set(observed["customer_asked"]) == set(ROUTED_NAMES)
    assert not set(observed["default_asked"]) & set(ROUTED_NAMES)
    if path == "client":
        assert observed["down"].startswith("unresolved: the resolver for route corp.example.com failed")
    else:
        assert observed["down"] != "ok"
    assert observed["default_asked_after_down"] == []
    assert observed["system_resolver_contacts"] == 0
    assert observed["system_asked"] == []
    assert observed["getaddrinfo_names"] == []


async def _public_chain(lab: Lab) -> dict[str, Any]:
    async with build_resolver(lab.settings("doh"), lab.store) as resolver:
        answer = await resolver("x.example.org", 443)
    return {"answer": answer, "customer_asked": lab.customer.log.names, "default_asked": lab.default_names()}


def test_a_public_chain_into_a_routed_name_is_answered_by_the_route() -> None:
    observed = in_lab(_public_chain)
    assert observed["answer"] == [PRIVATE_ORIGIN]  # not the public resolver's 9.9.9.67
    assert set(observed["customer_asked"]) == {"a.corp.example.com"}
    assert set(observed["default_asked"]) == {"x.example.org"}


@pytest.mark.parametrize(
    ("resolver", "location"),
    [
        ({"routes": [{"domain": "corp.example.com", "protocol": "plain", "address": "9.9.9.9", "port": 53}]},
         "/resolver/routes/0/address"),
        ({"default": {"protocol": "plain", "address": "10.0.0.53", "port": 53}}, "/resolver/default/protocol"),
        ({"default": {"protocol": "dot", "address": "dns.example.net", "port": 853}}, "/resolver/default/address"),
    ],
)  # fmt: skip
def test_plain_route_to_a_public_address_is_refused_at_load(resolver: dict[str, Any], location: str) -> None:
    section = {"timeout_ms": 2000, "cache": {"max_entries": 0, "max_ttl_seconds": 0}, **resolver}
    with pytest.raises(ConfigValidationError) as caught:
        validate_service_config(service_data(resolver=section), tool_names=frozenset(ToolRegistry.load().tool_names))
    assert location in {problem.location for problem in caught.value.problems}


async def _identity_failure(lab: Lab, path: str, protocol: str) -> dict[str, Any]:
    with fixture_server(lab.good, host=PUBLIC_ORIGIN, port=443):
        async with build_resolver(lab.settings(protocol, wrong=True), lab.store) as resolver:
            outcome = await lab.through(path, resolver, PUBLIC_WEB, "www.example.com")
    return {"outcome": outcome, "customer_asked": lab.customer.log.names, "default_asked": lab.default_names()}


@pytest.mark.parametrize("protocol", SECURE)
@pytest.mark.parametrize("path", PATHS)
def test_resolver_identity_failure_fails_the_lookup(path: str, protocol: str) -> None:
    observed = in_lab(_identity_failure, path, protocol)
    if path == "client":
        assert observed["outcome"] == "unresolved: the default resolver failed: tls"
    else:
        assert observed["outcome"] != "ok"
    assert observed["default_asked"] == []  # the handshake failed before any query was sent
    assert observed["customer_asked"] == []
    assert observed["system_resolver_contacts"] == 0
    assert observed["system_asked"] == []
    assert observed["getaddrinfo_names"] == []


async def _private_answer(lab: Lab, path: str) -> dict[str, Any]:
    async with build_resolver(lab.settings("dot"), lab.store) as resolver:
        with sentinel((PRIVATE_ORIGIN,), port=443) as private:
            denied = await lab.through(path, resolver, PUBLIC_WEB, "corp.example.com")
            contacts = len(private.contacts)
        with fixture_server(lab.good, host=PRIVATE_ORIGIN, port=443):
            allowed = await lab.through(path, resolver, PRIVATE_ALLOWED, "corp.example.com")
    return {"denied": denied, "private_contacts": contacts, "allowed": allowed}


@pytest.mark.parametrize("path", PATHS)
def test_private_answer_is_denied_unless_the_destination_allows_it(path: str) -> None:
    observed = in_lab(_private_answer, path)
    if path == "client":
        assert observed["denied"].startswith("denied:")
    else:
        assert observed["denied"] != "ok"
    assert observed["private_contacts"] == 0
    assert observed["allowed"] == "ok"


async def _system_lookup(lab: Lab) -> dict[str, Any]:
    return {"answer": await system_resolver(SYSTEM_ONLY, 443)}


def test_a_system_lookup_reaches_the_stand_ins() -> None:
    """Positive control: the system resolver, given a name, asks the stand-ins, so the tests above would see it."""
    observed = in_lab(_system_lookup)
    assert observed["answer"] == [PUBLIC_ORIGIN]
    assert set(observed["system_asked"]) == {SYSTEM_ONLY}
    assert observed["getaddrinfo_names"] == [SYSTEM_ONLY]
    if not observed["sentinel_is_stand_in"]:
        assert observed["system_resolver_contacts"] == 0
    # Otherwise the stand-in at 127.0.0.1 is the sentinel too, and this lookup is meant to reach it.


async def test_without_configuration_the_system_resolver_is_used(tmp_path: Path) -> None:
    async with build_resolver(None, SecretStore(tmp_path)) as resolver:
        assert resolver is system_resolver
