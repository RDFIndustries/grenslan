"""Outbound address and port boundaries, observed with sentinels (PRP-002 §4, §7; AD-400).

A denial is not taken on the client's word. Each forbidden address runs a
real listener inside a private network namespace (``netns_fixtures``), and
the test asserts that the listener received nothing. A positive control on
the same harness shows that a permitted public destination is reached, so a
miswired sentinel or URL cannot produce a false pass.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import anyio
import pytest
from boundary_fixtures import PUBLIC_ADDRESS, attempt, destination, policy
from netns_fixtures import NamespaceError, run_in_namespace
from network_fixtures import sentinel
from outbound_fixtures import StaticResolver, fixture_server

from grenslan.network.backend import Resolver, system_resolver
from grenslan.network.client import OutboundClient, outbound_ssl_context
from grenslan.network.policy import NetworkPolicy

from tls_fixtures import make_tls_material

pytestmark = pytest.mark.gate("R-G12")

HTTPS = 443


def _denied_without_contact(
    url: str, scope: NetworkPolicy, resolver: Resolver, watched: Sequence[str]
) -> tuple[str, int]:
    """In the namespace: request ``url`` with sentinels on ``watched``:443; returns (kind, contacts)."""

    async def main() -> str:
        async with OutboundClient(scope, resolver=resolver, ssl_context=outbound_ssl_context()) as client:
            return await attempt(client, url, timeout=3)

    with sentinel(tuple(watched), port=HTTPS) as watch:
        kind = anyio.run(main)
        watch.assert_untouched()
        return kind, len(watch.contacts)


def _in_namespace_denied(url: str, scope: NetworkPolicy, resolver: Resolver, watched: Sequence[str]) -> str:
    kind, contacts = run_in_namespace(list(watched), lambda: _denied_without_contact(url, scope, resolver, watched))
    assert contacts == 0
    return kind


def test_allowed_public_destination_is_reached_in_the_namespace(tmp_path: Path) -> None:
    tls = make_tls_material(tmp_path, hostnames=("public.test",), ip_addresses=(PUBLIC_ADDRESS,))

    def body() -> tuple[str, int]:
        async def main() -> str:
            resolver = StaticResolver({"public.test": [PUBLIC_ADDRESS]})
            async with OutboundClient(
                policy(public_web=True), resolver=resolver, ssl_context=tls.client_context()
            ) as client:
                return await attempt(client, "https://public.test/")

        with fixture_server(tls, host=PUBLIC_ADDRESS, port=HTTPS) as server:
            return anyio.run(main), len(server.routes.seen)

    assert run_in_namespace([PUBLIC_ADDRESS], body) == ("ok:200", 1)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.0.0.5", "172.16.0.5", "192.168.0.5", "100.64.0.5", "169.254.0.5", "169.254.169.254",
        "::1", "fd00::5", "fd00:ec2::254",
    ],
)  # fmt: skip
def test_forbidden_address_is_never_contacted(address: str) -> None:
    resolver = StaticResolver({"target.test": [address]})
    kind = _in_namespace_denied("https://target.test/", policy(public_web=True), resolver, [address])
    assert kind == "denied"


def test_link_local_ipv6_is_never_contacted() -> None:
    resolver = StaticResolver({"target.test": ["fe80::5%lo"]})

    def body() -> str:
        async def main() -> str:
            async with OutboundClient(
                policy(public_web=True), resolver=resolver, ssl_context=outbound_ssl_context()
            ) as client:
                return await attempt(client, "https://target.test/", timeout=3)

        try:
            watch_context = sentinel(("fe80::5%lo",), port=HTTPS)
            watch = watch_context.__enter__()
        except OSError as error:
            pytest.skip(f"BLOCKED: fe80 on lo cannot be bound without a scope: {error}")
        try:
            kind = anyio.run(main)
            watch.assert_untouched()
            return kind
        finally:
            watch_context.__exit__(None, None, None)

    assert run_in_namespace(["fe80::5"], body) == "denied"


@pytest.mark.parametrize("address", ["0.0.0.0", "::", "224.0.0.1", "ff02::1", "255.255.255.255"])  # noqa: S104 - answers under test
def test_unroutable_answers_are_denied(address: str) -> None:
    resolver = StaticResolver({"target.test": [address]})
    scope = policy(destination("target.test", HTTPS, private=True))
    assert _in_namespace_denied("https://target.test/", scope, resolver, ["127.0.0.1", "::1"]) == "denied"


@pytest.mark.parametrize("answer", ["169.254.169.254", "fd00:ec2::254"])
def test_metadata_is_denied_even_where_private_addresses_are_allowed(answer: str) -> None:
    resolver = StaticResolver({"metadata.test": [answer]})
    scope = policy(destination("metadata.test", HTTPS, private=True))
    assert _in_namespace_denied("https://metadata.test/", scope, resolver, [answer]) == "denied"


@pytest.mark.parametrize("answer", ["::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::1", "64:ff9b::a9fe:a9fe"])
def test_ipv6_forms_embedding_loopback_or_metadata_are_denied(answer: str) -> None:
    resolver = StaticResolver({"target.test": [answer]})
    watched = ["127.0.0.1", "169.254.169.254"]
    assert _in_namespace_denied("https://target.test/", policy(public_web=True), resolver, watched) == "denied"


@pytest.mark.parametrize("host", ["127.1", "2130706433", "0x7f.0.0.1", "017700000001", "0177.0.0.1"])
def test_alternate_ipv4_spellings_are_denied_through_the_system_resolver(host: str) -> None:
    kind = _in_namespace_denied(f"https://{host}/", policy(public_web=True), system_resolver, ["127.0.0.1"])
    assert kind == "denied"


@pytest.mark.parametrize("url", ["https://[::ffff:7f00:1]/", "https://[0:0:0:0:0:ffff:127.0.0.1]/"])
def test_bracketed_ipv6_literals_are_denied(url: str) -> None:
    assert _in_namespace_denied(url, policy(public_web=True), system_resolver, ["127.0.0.1"]) == "denied"


async def test_unlisted_port_is_denied_before_lookup() -> None:
    resolver = StaticResolver({"public.test": [PUBLIC_ADDRESS]})
    async with OutboundClient(policy(public_web=True), resolver=resolver) as client:
        assert await attempt(client, "https://public.test:8443/") == "denied"
    assert resolver.lookups == []


@pytest.mark.parametrize("port", ["0", "70000"])
async def test_invalid_ports_are_denied(port: str) -> None:
    resolver = StaticResolver({"public.test": [PUBLIC_ADDRESS]})
    async with OutboundClient(policy(public_web=True), resolver=resolver) as client:
        assert await attempt(client, f"https://public.test:{port}/") == "denied"
    assert resolver.lookups == []


def test_private_allowing_scope_reaches_its_sentinel() -> None:
    """Control for the denials above that use a private-allowing destination: such a scope does connect."""
    resolver = StaticResolver({"target.test": ["10.0.0.5"]})
    scope = policy(destination("target.test", HTTPS, private=True))

    def body() -> int:
        async def main() -> str:
            async with OutboundClient(scope, resolver=resolver, ssl_context=outbound_ssl_context()) as client:
                return await attempt(client, "https://target.test/", timeout=3)

        with sentinel(("10.0.0.5",), port=HTTPS) as watch:
            anyio.run(main)
            return len(watch.assert_contacted("10.0.0.5"))

    assert run_in_namespace(["10.0.0.5"], body) >= 1


def test_denial_helper_fails_when_the_forbidden_address_is_contacted() -> None:
    """The sentinel check is not vacuous: a scope that admits the address makes the helper fail."""
    resolver = StaticResolver({"target.test": ["10.0.0.5"]})
    scope = policy(destination("target.test", HTTPS, private=True))
    with pytest.raises(NamespaceError, match="sentinel was contacted"):
        _in_namespace_denied("https://target.test/", scope, resolver, ["10.0.0.5"])


@pytest.mark.parametrize("url", ["https://[::1/", "https://[not-an-address]/", "http://[::1]x/"])
async def test_malformed_url_is_denied_before_lookup(url: str) -> None:
    resolver = StaticResolver({"public.test": [PUBLIC_ADDRESS]})
    async with OutboundClient(policy(public_web=True), resolver=resolver) as client:
        assert await attempt(client, url) == "denied"
    assert resolver.lookups == []
