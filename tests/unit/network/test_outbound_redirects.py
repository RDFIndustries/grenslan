"""Redirect and credential boundaries, observed with sentinels and fixture logs (PRP-002 §4; AD-398, AD-400, PC-022).

Every redirect hop is checked as a new destination. A forbidden target must
receive nothing, and a credential is sent only while the request stays at
its origin, never again once a redirect has left it.
"""

from __future__ import annotations

from pathlib import Path

import anyio
import pytest
from boundary_fixtures import attempt, destination, policy
from netns_fixtures import run_in_namespace
from network_fixtures import sentinel
from outbound_fixtures import (
    REDIRECT_STATUSES,
    StaticResolver,
    add_redirect,
    add_redirect_chain,
    fixture_server,
    plain_fixture_server,
)

from grenslan.network.client import Credential, OutboundClient, outbound_ssl_context

from tls_fixtures import make_tls_material

LOOPBACK = ["127.0.0.1"]


@pytest.mark.parametrize("status", sorted(REDIRECT_STATUSES))
def test_each_redirect_status_is_checked_per_hop(status: int) -> None:
    def body() -> tuple[str, int]:
        with plain_fixture_server() as origin, sentinel(("10.0.0.5",), port=443) as watch:
            add_redirect(origin.routes, "/go", "https://forbidden.test/", status)
            resolver = StaticResolver({"origin.test": LOOPBACK, "forbidden.test": ["10.0.0.5"]})
            scope = policy(
                destination("origin.test", origin.port, "http", private=True), public_web=True, allow_outbound_http=True
            )

            async def main() -> str:
                async with OutboundClient(scope, resolver=resolver, ssl_context=outbound_ssl_context()) as client:
                    return await attempt(client, f"http://origin.test:{origin.port}/go", timeout=3)

            kind = anyio.run(main)
            watch.assert_untouched()
            return kind, len(origin.routes.seen)

    assert run_in_namespace(["10.0.0.5"], body) == ("denied", 1)


@pytest.mark.parametrize("status", sorted(REDIRECT_STATUSES))
def test_each_redirect_status_is_followed_to_an_allowed_hop(status: int) -> None:
    """Control for the per-hop denial: the same redirect to a permitted private hop does connect to it."""

    def body() -> int:
        with plain_fixture_server() as origin, sentinel(("10.0.0.5",), port=443) as watch:
            add_redirect(origin.routes, "/go", "https://allowed.test/", status)
            resolver = StaticResolver({"origin.test": LOOPBACK, "allowed.test": ["10.0.0.5"]})
            scope = policy(
                destination("origin.test", origin.port, "http", private=True),
                destination("allowed.test", 443, private=True),
                allow_outbound_http=True,
            )

            async def main() -> str:
                async with OutboundClient(scope, resolver=resolver, ssl_context=outbound_ssl_context()) as client:
                    return await attempt(client, f"http://origin.test:{origin.port}/go", timeout=3)

            anyio.run(main)
            return len(watch.assert_contacted("10.0.0.5"))

    assert run_in_namespace(["10.0.0.5"], body) >= 1


async def test_redirect_to_an_unlisted_port_is_denied() -> None:
    with plain_fixture_server() as origin, plain_fixture_server() as other:
        add_redirect(origin.routes, "/go", f"http://origin.test:{other.port}/")
        scope = policy(destination("origin.test", origin.port, "http", private=True), allow_outbound_http=True)
        async with OutboundClient(scope, resolver=StaticResolver({"origin.test": LOOPBACK})) as client:
            assert await attempt(client, f"http://origin.test:{origin.port}/go") == "denied"
        assert other.routes.seen == []


async def test_https_to_http_redirect_is_denied_under_the_current_rule(tmp_path: Path) -> None:
    tls = make_tls_material(tmp_path, hostnames=("secure.test",))
    with fixture_server(tls) as secure, plain_fixture_server() as plain:
        add_redirect(secure.routes, "/go", f"http://plain.test:{plain.port}/")
        scope = policy(
            destination("secure.test", secure.port, private=True),
            destination("plain.test", plain.port, "http", private=True),
        )
        resolver = StaticResolver({"secure.test": LOOPBACK, "plain.test": LOOPBACK})
        async with OutboundClient(scope, resolver=resolver, ssl_context=tls.client_context()) as client:
            assert await attempt(client, f"https://secure.test:{secure.port}/go") == "denied"
        assert len(secure.routes.seen) == 1
        assert plain.routes.seen == []


@pytest.mark.parametrize(("length", "loop"), [(2, True), (6, False)])
async def test_redirect_loop_and_over_length_chain_stop_at_the_limit(length: int, loop: bool) -> None:
    with plain_fixture_server() as origin:
        start = add_redirect_chain(origin.routes, "/c", length, loop=loop)
        scope = policy(destination("origin.test", origin.port, "http", private=True), allow_outbound_http=True)
        async with OutboundClient(scope, resolver=StaticResolver({"origin.test": LOOPBACK}), max_redirects=5) as client:
            assert await attempt(client, f"http://origin.test:{origin.port}{start}") == "redirect_limit"
        assert len(origin.routes.seen) == 6


async def test_malformed_location_sends_no_second_request() -> None:
    with plain_fixture_server() as origin:
        add_redirect(origin.routes, "/go", "http://[::1")
        scope = policy(destination("origin.test", origin.port, "http", private=True), allow_outbound_http=True)
        async with OutboundClient(scope, resolver=StaticResolver({"origin.test": LOOPBACK})) as client:
            with pytest.raises(Exception):  # noqa: B017, PT011 - any failure; its kind is checked separately
                await client.request("GET", f"http://origin.test:{origin.port}/go", timeout=5)
        assert len(origin.routes.seen) == 1


@pytest.mark.xfail(strict=True, reason="gap: a malformed redirect Location raises ValueError, not an OutboundError")
async def test_malformed_location_fails_as_an_outbound_error() -> None:
    with plain_fixture_server() as origin:
        add_redirect(origin.routes, "/go", "http://[::1")
        scope = policy(destination("origin.test", origin.port, "http", private=True), allow_outbound_http=True)
        async with OutboundClient(scope, resolver=StaticResolver({"origin.test": LOOPBACK})) as client:
            assert await attempt(client, f"http://origin.test:{origin.port}/go") in {"denied", "protocol"}


async def test_relative_location_resolves_against_the_current_url() -> None:
    with plain_fixture_server() as origin:
        add_redirect(origin.routes, "/a", "b")
        add_redirect(origin.routes, "/b", "/final")
        scope = policy(destination("origin.test", origin.port, "http", private=True), allow_outbound_http=True)
        async with OutboundClient(scope, resolver=StaticResolver({"origin.test": LOOPBACK})) as client:
            assert await attempt(client, f"http://origin.test:{origin.port}/a") == "ok:200"
        assert [seen.path for seen in origin.routes.seen] == ["/a", "/b", "/final"]


async def test_credential_is_not_resent_after_returning_to_its_origin() -> None:
    with plain_fixture_server() as first, plain_fixture_server() as second:
        add_redirect(first.routes, "/start", f"http://b.test:{second.port}/hop")
        add_redirect(second.routes, "/hop", f"http://a.test:{first.port}/back")
        scope = policy(
            destination("a.test", first.port, "http", private=True),
            destination("b.test", second.port, "http", private=True),
            allow_outbound_http=True,
        )
        credential = Credential(f"http://a.test:{first.port}", [("Authorization", "Bearer test-only")])
        resolver = StaticResolver({"a.test": LOOPBACK, "b.test": LOOPBACK})
        async with OutboundClient(scope, resolver=resolver) as client:
            assert await attempt(client, f"http://a.test:{first.port}/start", credential=credential) == "ok:200"
        assert [seen.path for seen in first.routes.seen] == ["/start", "/back"]
        assert "authorization" in first.routes.seen[0].headers
        assert "authorization" not in second.routes.seen[0].headers
        assert "authorization" not in first.routes.seen[1].headers
