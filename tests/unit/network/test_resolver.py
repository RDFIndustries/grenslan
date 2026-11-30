"""The service resolver (AD-434): hosts step, domain routes, alias chains, cache and diagnostics.

Transports here answer from zones in memory, so these tests show the
resolver's own decisions: which resolver a name is sent to, which answers it
accepts and what it records. The transports themselves, and the gate evidence
in a private network namespace, are tested separately.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import anyio
import dns.message
import dns.name
import dns.rcode
import pytest
from dns_fixtures import Log, Zone, ZoneTransport, answer

from grenslan.network.errors import OutboundError
from grenslan.network.resolver import (
    DEFAULT_ROUTE,
    HOSTS_ROUTE,
    MAX_CNAME_STEPS,
    SYSTEM_ROUTE,
    ServiceResolver,
    parse_hosts,
)
from grenslan.network.resolver_settings import ResolverRoute, ResolverServer, ResolverSettings

DOT = ResolverServer("dot", "9.9.9.9", 853)
PLAIN = ResolverServer("plain", "10.0.0.53", 53)

DEFAULT_ZONE: Zone = {
    "example.com": [("A", "9.9.9.10")],
    "notcorp.example.com": [("A", "9.9.9.11"), ("AAAA", "2620:fe::11")],
    "corp.example.com": [("A", "9.9.9.66")],  # public twins: never asked for routed names
    "a.corp.example.com": [("A", "9.9.9.67")],
    "x.example.org": [("CNAME", "a.corp.example.com.")],
    "ollama": [("A", "9.9.9.70")],
}
CORP_ZONE: Zone = {
    "corp.example.com": [("A", "10.0.0.5")],
    "a.corp.example.com": [("A", "10.0.0.6")],
    "b.a.corp.example.com": [("A", "10.0.0.7")],
    "alias.corp.example.com": [("CNAME", "a.corp.example.com.")],
}


class RecordingSystem:
    def __init__(self, answers: dict[str, list[str]] | None = None) -> None:
        self.answers = answers or {}
        self.lookups: list[str] = []

    async def __call__(self, host: str, port: int) -> list[str]:
        self.lookups.append(host)
        return self.answers.get(host, [])


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def settings(
    *,
    default: bool = True,
    routes: Sequence[tuple[str, ResolverServer]] = (),
    max_entries: int = 0,
    max_ttl: int = 300,
    timeout_ms: int = 2000,
) -> ResolverSettings:
    return ResolverSettings(
        timeout_ms=timeout_ms,
        cache_max_entries=max_entries,
        cache_max_ttl_seconds=max_ttl,
        hosts_file=None,
        default=DOT if default else None,
        routes=tuple(ResolverRoute(domain, server) for domain, server in routes),
    )


def resolver(
    *,
    default: ZoneTransport | None,
    routes: Sequence[tuple[str, ZoneTransport]] = (),
    hosts: dict[str, list[str]] | None = None,
    system: RecordingSystem | None = None,
    clock: Clock | None = None,
    **options: Any,
) -> ServiceResolver:
    return ServiceResolver(
        settings(default=default is not None, routes=[(domain, PLAIN) for domain, _ in routes], **options),
        default=default,
        routes=list(routes),
        hosts=hosts or {},
        system=system or RecordingSystem(),
        clock=clock or Clock(),
    )


def corp_resolver(**options: Any) -> tuple[ServiceResolver, ZoneTransport, ZoneTransport]:
    default, corp = ZoneTransport(DEFAULT_ZONE), ZoneTransport(CORP_ZONE)
    return resolver(default=default, routes=[("corp.example.com", corp)], **options), default, corp


def reply_with(change: Any) -> Any:
    def reply(wire: bytes) -> bytes:
        response = dns.message.from_wire(answer(wire, DEFAULT_ZONE, Log()))
        change(response)
        return response.to_wire()

    return reply


async def unresolved(service: ServiceResolver, name: str) -> OutboundError:
    with pytest.raises(OutboundError) as caught:
        await service(name, 443)
    assert caught.value.kind == "unresolved"
    return caught.value


async def test_routes_by_longest_whole_label_suffix() -> None:
    service = resolver(
        default=ZoneTransport(DEFAULT_ZONE),
        routes=[("corp.example.com", ZoneTransport(CORP_ZONE)), ("a.corp.example.com", ZoneTransport(CORP_ZONE))],
    )
    assert service.route_for("b.a.corp.example.com") == "a.corp.example.com"
    assert service.route_for("corp.example.com") == "corp.example.com"
    assert service.route_for("notcorp.example.com") == DEFAULT_ROUTE
    assert service.route_for("a.corp.example.com") == "a.corp.example.com"
    assert service.route_for("example.com") == DEFAULT_ROUTE


async def test_names_resolve_through_the_default() -> None:
    service, default, corp = corp_resolver()
    assert sorted(await service("notcorp.example.com", 443)) == ["2620:fe::11", "9.9.9.11"]
    assert set(default.log.names) == {"notcorp.example.com"}
    assert corp.log.names == []


async def test_routed_names_reach_only_their_route() -> None:
    service, default, corp = corp_resolver()
    assert await service("corp.example.com", 443) == ["10.0.0.5"]
    assert await service("b.a.corp.example.com", 443) == ["10.0.0.7"]
    assert await service("A.Corp.Example.COM.", 443) == ["10.0.0.6"]
    assert default.log.names == []
    assert set(corp.log.names) == {"corp.example.com", "b.a.corp.example.com", "a.corp.example.com"}


async def test_single_label_route_matches_the_container_name() -> None:
    default, containers = ZoneTransport(DEFAULT_ZONE), ZoneTransport({"searxng": [("A", "172.18.0.3")]})
    service = resolver(default=default, routes=[("searxng", containers)])
    assert await service("searxng", 443) == ["172.18.0.3"]
    assert default.log.names == []


async def test_unrouted_single_label_goes_to_the_default() -> None:
    default = ZoneTransport({})
    service = resolver(default=default)
    assert await service("ollama", 443) == []
    assert set(default.log.names) == {"ollama"}


async def test_routed_name_never_reaches_default_or_system_when_its_route_fails() -> None:
    system = RecordingSystem({"a.corp.example.com.": ["9.9.9.99"]})
    service, default, corp = corp_resolver(system=system)
    corp.failure = ConnectionRefusedError("the customer resolver is down")
    error = await unresolved(service, "a.corp.example.com")
    message = str(error)
    assert "corp.example.com" in message
    assert "connect" in message
    assert "a.corp" not in message
    assert default.log.names == []
    assert system.lookups == []


async def test_default_failure_is_reported_without_the_name() -> None:
    service, default, _ = corp_resolver()
    default.failure = ConnectionRefusedError("down")
    error = await unresolved(service, "notcorp.example.com")
    assert str(error) == "the default resolver failed: connect"


async def test_cname_within_the_route_is_followed() -> None:
    service, default, corp = corp_resolver()
    assert await service("alias.corp.example.com", 443) == ["10.0.0.6"]
    assert default.log.names == []
    assert set(corp.log.names) == {"alias.corp.example.com"}


async def test_cname_into_another_route_is_asked_of_that_route() -> None:
    service, default, corp = corp_resolver()
    assert await service("x.example.org", 443) == ["10.0.0.6"]  # not the default's 9.9.9.67
    assert corp.log.names == ["a.corp.example.com"] * 2  # A and AAAA
    assert set(default.log.names) == {"x.example.org"}


async def test_cname_ending_without_addresses_starts_a_new_step() -> None:
    default = ZoneTransport({"start.example.com": [("CNAME", "elsewhere.example.net.")]})
    elsewhere = ZoneTransport({"elsewhere.example.net": [("A", "9.9.9.20")]})
    service = resolver(default=default, routes=[("example.net", elsewhere)])
    assert await service("start.example.com", 443) == ["9.9.9.20"]


async def test_more_than_eight_cname_steps_is_unresolved() -> None:
    hops = MAX_CNAME_STEPS + 1
    routes = [(f"h{i}.test", ZoneTransport({f"h{i}.test": [("CNAME", f"h{i + 1}.test.")]})) for i in range(hops)]
    routes.append((f"h{hops}.test", ZoneTransport({f"h{hops}.test": [("A", "9.9.9.30")]})))
    service = resolver(default=None, routes=routes)
    await unresolved(service, "h0.test")


async def test_cname_loop_is_unresolved() -> None:
    first = ZoneTransport({"a.loop.test": [("CNAME", "b.other.test.")]})
    second = ZoneTransport({"b.other.test": [("CNAME", "a.loop.test.")]})
    service = resolver(default=None, routes=[("loop.test", first), ("other.test", second)])
    await unresolved(service, "a.loop.test")


@pytest.mark.parametrize("rcode", [dns.rcode.SERVFAIL, dns.rcode.REFUSED, dns.rcode.FORMERR])
async def test_bad_rcode_is_unresolved(rcode: dns.rcode.Rcode) -> None:
    service = resolver(default=ZoneTransport({}, reply=reply_with(lambda response: response.set_rcode(rcode))))
    error = await unresolved(service, "example.com")
    assert "protocol" in str(error)


async def test_nxdomain_and_nodata_return_no_addresses() -> None:
    service, _, _ = corp_resolver()
    assert await service("missing.example.com", 443) == []
    assert await service("example.com.", 443) == ["9.9.9.10"]
    service = resolver(default=ZoneTransport({"v4only.example.com": [("A", "9.9.9.40")], "none.example.com": []}))
    assert await service("none.example.com", 443) == []


def _other_id(response: dns.message.Message) -> None:
    response.id = (response.id + 1) % 65536


def _other_question(response: dns.message.Message) -> None:
    response.question[0].name = dns.name.from_text("other.example.com.")


@pytest.mark.parametrize("change", [_other_id, _other_question])
async def test_mismatched_reply_is_unresolved(change: Any) -> None:
    service = resolver(default=ZoneTransport({}, reply=reply_with(change)))
    error = await unresolved(service, "example.com")
    assert "protocol" in str(error)


async def test_malformed_reply_is_unresolved() -> None:
    service = resolver(default=ZoneTransport({}, reply=lambda wire: b"\x00\x01garbage"))
    error = await unresolved(service, "example.com")
    assert "protocol" in str(error)


async def test_hosts_entry_is_answered_without_any_resolver() -> None:
    system = RecordingSystem()
    service, default, corp = corp_resolver(hosts={"build.lan": ["10.9.9.9"], "a.corp.example.com": ["10.9.9.8"]})
    assert await service("Build.LAN.", 443) == ["10.9.9.9"]
    assert await service("a.corp.example.com", 443) == ["10.9.9.8"]
    assert service.route_for("build.lan") == HOSTS_ROUTE
    assert default.log.names == []
    assert corp.log.names == []
    assert system.lookups == []


def test_hosts_file_parsing() -> None:
    text = (
        "# comment\n"
        "127.0.0.1 localhost Localhost. # trailing comment\n"
        "::1\tlocalhost ip6-localhost\n"
        "fe80::1%lo zoned\n"
        "not-an-address name\n"
        "10.0.0.1\n"
        "\n"
        "10.0.0.2 build.lan\n"
        "10.0.0.2 build.lan\n"
    )
    assert parse_hosts(text) == {
        "localhost": ["127.0.0.1", "::1"],
        "ip6-localhost": ["::1"],
        "build.lan": ["10.0.0.2"],
    }


async def test_without_a_default_unrouted_names_reach_the_system_resolver_as_absolute_names() -> None:
    system = RecordingSystem({"intranet.": ["10.1.1.1"]})
    corp = ZoneTransport(CORP_ZONE)
    service = resolver(default=None, routes=[("corp.example.com", corp)], system=system)
    assert await service("intranet", 443) == ["10.1.1.1"]
    assert await service("www.example.com.", 443) == []
    assert system.lookups == ["intranet.", "www.example.com."]
    assert service.route_for("intranet") == SYSTEM_ROUTE


async def test_answers_are_cached_for_their_ttl() -> None:
    clock = Clock()
    default = ZoneTransport({"example.com": [("A", "9.9.9.10", 60)]})
    service = resolver(default=default, clock=clock, max_entries=16)
    await service("example.com", 443)
    asked = len(default.log.names)
    clock.now += 59
    assert await service("EXAMPLE.com.", 443) == ["9.9.9.10"]
    assert len(default.log.names) == asked
    clock.now += 2
    await service("example.com", 443)
    assert len(default.log.names) == 2 * asked


async def test_ttl_is_capped() -> None:
    clock = Clock()
    default = ZoneTransport({"example.com": [("A", "9.9.9.10", 3600)]})
    service = resolver(default=default, clock=clock, max_entries=16, max_ttl=300)
    await service("example.com", 443)
    asked = len(default.log.names)
    clock.now += 299
    await service("example.com", 443)
    assert len(default.log.names) == asked
    clock.now += 2
    await service("example.com", 443)
    assert len(default.log.names) == 2 * asked


async def test_chain_ttl_is_the_smallest_in_the_chain() -> None:
    clock = Clock()
    default = ZoneTransport(
        {"alias.example.com": [("CNAME", "example.com.", 10)], "example.com": [("A", "9.9.9.10", 3600)]}
    )
    service = resolver(default=default, clock=clock, max_entries=16)
    await service("alias.example.com", 443)
    asked = len(default.log.names)
    clock.now += 11
    await service("alias.example.com", 443)
    assert len(default.log.names) == 2 * asked


async def test_cache_is_bounded_lru() -> None:
    default = ZoneTransport({f"n{i}.example.com": [("A", f"9.9.9.{i}")] for i in range(3)})
    service = resolver(default=default, max_entries=2)
    for i in range(3):
        await service(f"n{i}.example.com", 443)
    asked = len(default.log.names)
    await service("n2.example.com", 443)
    await service("n1.example.com", 443)
    assert len(default.log.names) == asked
    await service("n0.example.com", 443)
    assert len(default.log.names) > asked


async def test_zero_entries_disables_the_cache() -> None:
    default = ZoneTransport(DEFAULT_ZONE)
    service = resolver(default=default, max_entries=0)
    await service("example.com", 443)
    asked = len(default.log.names)
    await service("example.com", 443)
    assert len(default.log.names) == 2 * asked


async def test_failures_and_empty_answers_are_not_cached() -> None:
    default = ZoneTransport(DEFAULT_ZONE)
    service = resolver(default=default, max_entries=16)
    assert await service("missing.example.com", 443) == []
    asked = len(default.log.names)
    assert await service("missing.example.com", 443) == []
    assert len(default.log.names) == 2 * asked
    default.failure = ConnectionRefusedError("down")
    await unresolved(service, "example.com")
    default.failure = None
    assert await service("example.com", 443) == ["9.9.9.10"]


async def test_lookup_timeout_is_unresolved() -> None:
    class Slow(ZoneTransport):
        async def exchange(self, wire: bytes) -> bytes:
            await anyio.sleep(5)
            return await super().exchange(wire)

    service = resolver(default=Slow(DEFAULT_ZONE), timeout_ms=100)
    with anyio.fail_after(2):
        error = await unresolved(service, "example.com")
    assert str(error) == "the default resolver failed: timeout"


@pytest.mark.parametrize(
    "name",
    ["a" * 64 + ".example.com", ".".join(["a" * 60] * 5) + ".com", "a..example.com"],
)
async def test_invalid_names_are_unresolved(name: str) -> None:
    service, default, _ = corp_resolver()
    await unresolved(service, name)
    assert default.log.names == []


async def test_close_closes_every_transport() -> None:
    service, default, corp = corp_resolver()
    await service.aclose()
    assert default.closed
    assert corp.closed


async def test_diagnostics_never_contain_the_name(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="grenslan.resolver")
    service, _, corp = corp_resolver(max_entries=16, hosts={"build.lan": ["10.9.9.9"]})
    await service("a.corp.example.com", 443)
    await service("a.corp.example.com", 443)  # from the cache
    await service("notcorp.example.com", 443)
    await service("x.example.org", 443)
    await service("build.lan", 443)
    corp.failure = ConnectionRefusedError("down")
    await unresolved(service, "b.a.corp.example.com")
    records = [record for record in caplog.records if record.name == "grenslan.resolver"]
    assert len(records) == 6
    text = " ".join(f"{record.getMessage()} {record.__dict__}" for record in records)
    assert "corp.example.com" in text
    assert "default" in text
    for name in ("a.corp.example.com", "notcorp.example.com", "x.example.org", "build.lan", "10.0.0.6"):
        assert name not in text
    assert [record.levelno for record in records].count(logging.WARNING) == 1


@pytest.mark.parametrize("name", ["localhost..", "a.corp.example.com..", ".", ""])
async def test_names_with_empty_labels_are_unresolved(name: str) -> None:
    service, default, corp = corp_resolver(hosts={"localhost": ["127.0.0.1"]})
    error = await unresolved(service, name)
    assert str(error) == "the name is not a valid DNS name"
    assert default.log.names == corp.log.names == []


async def test_a_name_is_routed_as_it_is_queried() -> None:
    corp = ZoneTransport(CORP_ZONE)
    default = ZoneTransport(DEFAULT_ZONE)
    service = resolver(default=default, routes=[("corp.example.com", corp)])
    assert await service("a.corp。example.com", 443) == ["10.0.0.6"]
    assert default.log.names == []


async def test_same_route_cname_ending_without_addresses_starts_a_new_step() -> None:
    asked = Log()

    def authoritative_only(wire: bytes) -> bytes:
        # The alias for a.corp, not followed into b.dev.corp's zone on the same server.
        name = dns.message.from_wire(wire).question[0].name.to_text(omit_final_dot=True)
        zone: Zone = {
            "a.corp.example.com": [("CNAME", "b.dev.corp.example.com.")],
            "b.dev.corp.example.com": [("A", "10.0.0.8")],
        }
        return answer(wire, {name: zone.get(name, [])}, asked)

    corp = ZoneTransport({}, reply=authoritative_only)
    service = resolver(default=ZoneTransport(DEFAULT_ZONE), routes=[("corp.example.com", corp)])
    assert await service("a.corp.example.com", 443) == ["10.0.0.8"]
    assert "b.dev.corp.example.com" in asked.names


@pytest.mark.parametrize("label", ["default", "system", "hosts"])
async def test_a_route_named_like_an_internal_label_is_still_its_own_route(label: str) -> None:
    default = ZoneTransport({f"x.{label}": [("A", "9.9.9.99")]})
    routed = ZoneTransport({f"x.{label}": [("A", "10.0.0.99")]})
    system = RecordingSystem({f"x.{label}.": ["9.9.9.98"]})
    service = resolver(default=default, routes=[(label, routed)], system=system)
    assert await service(f"x.{label}", 443) == ["10.0.0.99"]
    assert await service(f"x.{label}.", 443) == ["10.0.0.99"]
    assert default.log.names == []
    assert system.lookups == []
