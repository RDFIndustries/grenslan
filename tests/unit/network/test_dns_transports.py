"""DNS transports and building the service resolver (AD-434).

Each transport reaches only its one configured server, at its IP literal,
with TLS verified against the configured identity. The servers here are
loopback fixtures; the gate evidence for the full outbound paths runs in a
private network namespace elsewhere.
"""

from __future__ import annotations

import socket
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import dns.message
import pytest
from dns_fixtures import Running, Zone, doh_server, dot_server, plain_server

from grenslan.config.secrets import SecretStore, SecretUnavailable
from grenslan.network.backend import system_resolver
from grenslan.network.dns_transports import DOH_MAX_RESPONSE_BYTES, pinned_resolver, transport_for
from grenslan.network.errors import OutboundError
from grenslan.network.resolver import MAX_HOSTS_BYTES, ServiceResolver, Transport, build_resolver, read_resolver_cas
from grenslan.network.resolver_settings import ResolverServer, ResolverSettings

from tls_fixtures import TlsMaterial, make_tls_material

LOOPBACK = "127.0.0.1"
TIMEOUT = 2.0
ZONE: Zone = {f"n{i}.example.com": [("A", f"9.9.9.{i}")] for i in range(32)}
ZONE["example.com"] = [("A", "9.9.9.10")]


@dataclass
class Tls:
    good: TlsMaterial
    wrong: TlsMaterial

    def server_context(self, material: TlsMaterial) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(material.cert_file), str(material.key_file))
        return context

    @property
    def ca(self) -> str:
        return self.good.ca_file.read_text(encoding="utf-8")


@pytest.fixture
def tls(tmp_path: Path) -> Tls:
    (tmp_path / "good").mkdir()
    (tmp_path / "wrong").mkdir()
    return Tls(
        make_tls_material(tmp_path / "good", hostnames=("dot.test", "doh.test"), ip_addresses=(LOOPBACK,)),
        make_tls_material(tmp_path / "wrong", hostnames=("other.test",), ip_addresses=()),
    )


async def lookup(transport: Transport, name: str) -> list[str]:
    query = dns.message.make_query(name, "A")
    response = dns.message.from_wire(await transport.exchange(query.to_wire()))
    assert query.is_response(response)
    return [rdata.to_text() for rrset in response.answer for rdata in rrset]


async def failure(transport: Transport, name: str = "example.com") -> str:
    """The cause category the service resolver reports when ``transport`` fails a lookup."""
    settings = ResolverSettings(2000, 0, 300, None, ResolverServer("dot", LOOPBACK, 853), ())
    resolver = ServiceResolver(settings, default=transport, routes=(), hosts={}, system=system_resolver)
    with pytest.raises(OutboundError) as caught:
        await resolver(name, 443)
    assert caught.value.kind == "unresolved"
    message = str(caught.value)
    assert message.startswith("the default resolver failed: ")
    return message.removeprefix("the default resolver failed: ")


@pytest.fixture
async def dot(tls: Tls) -> AsyncIterator[Running]:
    server = await dot_server(LOOPBACK, ZONE, tls.server_context(tls.good))
    yield server
    await server.stop()


def dot_server_settings(port: int, tls_name: str | None = "dot.test") -> ResolverServer:
    return ResolverServer("dot", LOOPBACK, port, tls_name=tls_name)


async def test_dot_resolves_and_reuses_one_connection(tls: Tls, dot: Running) -> None:
    transport = transport_for(dot_server_settings(dot.port), ca_bundle=tls.ca, timeout=TIMEOUT)
    try:
        assert await lookup(transport, "n1.example.com") == ["9.9.9.1"]
        assert await lookup(transport, "n2.example.com") == ["9.9.9.2"]
        assert await lookup(transport, "n3.example.com") == ["9.9.9.3"]
    finally:
        await transport.aclose()
    assert dot.connections == 1


async def test_dot_verifies_tls_name_not_only_the_address(tls: Tls) -> None:
    server = await dot_server(LOOPBACK, ZONE, tls.server_context(tls.wrong))
    transport = transport_for(
        dot_server_settings(server.port), ca_bundle=tls.wrong.ca_file.read_text(), timeout=TIMEOUT
    )
    try:
        assert await failure(transport) == "tls"
    finally:
        await transport.aclose()
        await server.stop()
    assert server.log.names == []


async def test_dot_with_unapproved_ca_is_a_tls_failure(dot: Running) -> None:
    transport = transport_for(dot_server_settings(dot.port), ca_bundle=None, timeout=TIMEOUT)
    try:
        assert await failure(transport) == "tls"
    finally:
        await transport.aclose()
    assert dot.log.names == []


async def test_dot_address_identity_needs_the_address_in_the_certificate(tls: Tls) -> None:
    server = await dot_server(LOOPBACK, ZONE, tls.server_context(tls.wrong))
    transport = transport_for(
        dot_server_settings(server.port, tls_name=None), ca_bundle=tls.wrong.ca_file.read_text(), timeout=TIMEOUT
    )
    try:
        assert await failure(transport) == "tls"
    finally:
        await transport.aclose()
        await server.stop()


async def test_dot_reconnects_after_the_server_closes_idle_connection(tls: Tls, dot: Running) -> None:
    transport = transport_for(dot_server_settings(dot.port), ca_bundle=tls.ca, timeout=TIMEOUT)
    try:
        assert await lookup(transport, "n1.example.com") == ["9.9.9.1"]
        dot.drop_idle()
        await anyio.sleep(0.05)
        assert await lookup(transport, "n2.example.com") == ["9.9.9.2"]
    finally:
        await transport.aclose()
    assert dot.connections == 2  # the dropped connection and its one replacement


async def test_dot_does_not_retry_a_fresh_connection_that_fails(tls: Tls, dot: Running) -> None:
    await dot.stop()
    transport = transport_for(dot_server_settings(dot.port), ca_bundle=tls.ca, timeout=TIMEOUT)
    try:
        assert await failure(transport) == "connect"
    finally:
        await transport.aclose()


async def test_concurrent_dot_lookups_each_get_their_own_answer(tls: Tls, dot: Running) -> None:
    transport = transport_for(dot_server_settings(dot.port), ca_bundle=tls.ca, timeout=TIMEOUT)
    results: dict[int, list[str]] = {}

    async def one(i: int) -> None:
        results[i] = await lookup(transport, f"n{i}.example.com")

    try:
        async with anyio.create_task_group() as group:
            for i in range(20):
                group.start_soon(one, i)
    finally:
        await transport.aclose()
    assert results == {i: [f"9.9.9.{i}"] for i in range(20)}


@pytest.fixture
def no_system_lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    looked_up: list[str] = []

    def refuse(host: Any, *args: Any, **kwargs: Any) -> Any:
        looked_up.append(str(host))
        raise socket.gaierror("the system resolver must not be used")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    return looked_up


async def test_doh_resolves_with_tls_name_pinned_to_the_address(tls: Tls, no_system_lookups: list[str]) -> None:
    server = await doh_server(LOOPBACK, ZONE, tls.server_context(tls.good))
    transport = transport_for(
        ResolverServer("doh", LOOPBACK, server.port, tls_name="doh.test", path="/dns-query"),
        ca_bundle=tls.ca,
        timeout=TIMEOUT,
    )
    try:
        assert await lookup(transport, "example.com") == ["9.9.9.10"]
        assert await lookup(transport, "n4.example.com") == ["9.9.9.4"]
    finally:
        await transport.aclose()
        await server.stop()
    assert no_system_lookups == []
    assert server.connections == 1


async def test_doh_with_wrong_identity_is_a_tls_failure(tls: Tls) -> None:
    server = await doh_server(LOOPBACK, ZONE, tls.server_context(tls.wrong))
    transport = transport_for(
        ResolverServer("doh", LOOPBACK, server.port, tls_name="doh.test", path="/dns-query"),
        ca_bundle=tls.wrong.ca_file.read_text(),
        timeout=TIMEOUT,
    )
    try:
        assert await failure(transport) == "tls"
    finally:
        await transport.aclose()
        await server.stop()
    assert server.log.names == []


@pytest.mark.parametrize("behaviour", ["redirect", "oversize", "wrong_type", "status_500"])
async def test_doh_misbehaviour_is_unresolved(tls: Tls, behaviour: str) -> None:
    target = await doh_server(LOOPBACK, ZONE, tls.server_context(tls.good))
    server = await doh_server(
        LOOPBACK,
        ZONE,
        tls.server_context(tls.good),
        behaviour=behaviour,
        redirect_to=f"https://doh.test:{target.port}/dns-query",
    )
    transport = transport_for(
        ResolverServer("doh", LOOPBACK, server.port, tls_name="doh.test", path="/dns-query"),
        ca_bundle=tls.ca,
        timeout=TIMEOUT,
    )
    try:
        assert await failure(transport) == "protocol"
    finally:
        await transport.aclose()
        await server.stop()
        await target.stop()
    assert target.connections == 0
    assert DOH_MAX_RESPONSE_BYTES == 65_535  # the largest DNS message


async def test_plain_dns_answers_over_udp() -> None:
    server = await plain_server(LOOPBACK, ZONE)
    transport = transport_for(ResolverServer("plain", LOOPBACK, server.port), ca_bundle=None, timeout=TIMEOUT)
    try:
        assert await lookup(transport, "n5.example.com") == ["9.9.9.5"]
    finally:
        await transport.aclose()
        await server.stop()
    assert server.connections == 0


async def test_plain_dns_uses_tcp_on_truncation() -> None:
    server = await plain_server(LOOPBACK, ZONE, truncate_udp=True)
    transport = transport_for(ResolverServer("plain", LOOPBACK, server.port), ca_bundle=None, timeout=TIMEOUT)
    try:
        assert await lookup(transport, "n6.example.com") == ["9.9.9.6"]
    finally:
        await transport.aclose()
        await server.stop()
    assert server.connections == 1


def test_plain_transport_refuses_a_public_address() -> None:
    with pytest.raises(ValueError, match="non-public"):
        transport_for(ResolverServer("plain", "9.9.9.9", 53), ca_bundle=None, timeout=TIMEOUT)


async def test_pinned_resolver_refuses_other_names() -> None:
    resolver = pinned_resolver("dot.test", LOOPBACK)
    assert await resolver("dot.test", 853) == [LOOPBACK]
    assert await resolver("DOT.test.", 853) == [LOOPBACK]
    with pytest.raises(OutboundError) as caught:
        await resolver("evil.test", 853)
    assert caught.value.kind == "unresolved"


def _settings(tmp_path: Path, **fields: Any) -> ResolverSettings:
    values: dict[str, Any] = {
        "timeout_ms": 2000,
        "cache_max_entries": 0,
        "cache_max_ttl_seconds": 300,
        "hosts_file": None,
        "default": None,
        "routes": (),
    }
    values.update(fields)
    return ResolverSettings(**values)


async def test_build_resolver_without_settings_is_the_system_resolver(tmp_path: Path) -> None:
    async with build_resolver(None, SecretStore(tmp_path)) as resolver:
        assert resolver is system_resolver


async def test_build_resolver_reads_the_hosts_file(tmp_path: Path, no_system_lookups: list[str]) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_text("10.9.9.9 build.lan\n", encoding="utf-8")
    async with build_resolver(_settings(tmp_path, hosts_file=hosts), SecretStore(tmp_path)) as resolver:
        assert await resolver("build.lan", 443) == ["10.9.9.9"]


async def test_build_resolver_treats_a_missing_hosts_file_as_empty(tmp_path: Path) -> None:
    settings = _settings(tmp_path, hosts_file=tmp_path / "absent")
    async with build_resolver(settings, SecretStore(tmp_path)) as resolver:
        assert resolver is not system_resolver


async def test_build_resolver_refuses_an_oversize_hosts_file(tmp_path: Path) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_bytes(b"#" * (MAX_HOSTS_BYTES + 1))
    with pytest.raises(ValueError, match="hosts_file"):
        async with build_resolver(_settings(tmp_path, hosts_file=hosts), SecretStore(tmp_path)):
            pass


async def test_build_resolver_uses_the_configured_ca(tmp_path: Path, tls: Tls, dot: Running) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o700)
    (secrets / "dns-ca.pem").write_text(tls.ca, encoding="utf-8")
    (secrets / "dns-ca.pem").chmod(0o600)
    server = ResolverServer("dot", LOOPBACK, dot.port, tls_name="dot.test", ca_ref="dns-ca.pem")
    settings = _settings(tmp_path, default=server)
    assert read_resolver_cas(settings, SecretStore(secrets)) == {"dns-ca.pem": tls.ca}
    async with build_resolver(settings, SecretStore(secrets)) as resolver:
        assert await resolver("n7.example.com", 443) == ["9.9.9.7"]


async def test_build_resolver_refuses_an_unreadable_ca(tmp_path: Path, tls: Tls) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o700)
    (secrets / "dns-ca.pem").write_text(tls.ca, encoding="utf-8")
    (secrets / "dns-ca.pem").chmod(0o620)
    settings = _settings(tmp_path, default=ResolverServer("dot", LOOPBACK, 853, ca_ref="dns-ca.pem"))
    with pytest.raises(SecretUnavailable):
        async with build_resolver(settings, SecretStore(secrets)):
            pass
