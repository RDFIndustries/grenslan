"""Listed public plain-HTTP destinations, which only a retrieval scope may reach.

An operator may list a specific public ``http://`` destination for retrieval
providers. ``public_web`` never admits plain HTTP, other scopes still deny it,
a listed public destination connects only to public addresses, and no
credential is ever sent to one. Each test runs in a private network namespace
with listeners on a public (9.9.9.9) and a private (10.0.0.5) address, so
nothing leaves the host.
"""

from __future__ import annotations

from typing import Any

import anyio
import pytest
from boundary_fixtures import PUBLIC_ADDRESS, attempt, destination
from netns_fixtures import run_in_namespace
from network_fixtures import sentinel
from outbound_fixtures import StaticResolver, add_redirect, fixture_server, plain_fixture_server

from grenslan.network.client import Credential, OutboundClient
from grenslan.network.policy import NetworkPolicy

from tls_fixtures import make_tls_material

pytestmark = pytest.mark.gate("R-G13")

LOCAL_ADDRESS = "10.0.0.5"
HTTP = 80


def _scope(*destinations: dict[str, Any], public_web: bool = False) -> dict[str, Any]:
    return {"destinations": list(destinations), "public_web": public_web, "allow_outbound_http": True}


def _public_listing() -> dict[str, Any]:
    return destination("plain.test", HTTP, "http", private=False)


def test_listed_public_http_is_reached_only_by_a_retrieval_scope() -> None:
    def body() -> tuple[str, str, int]:
        async def main(retrieval: bool) -> str:
            scope = NetworkPolicy.from_scope(_scope(_public_listing()), retrieval=retrieval)
            async with OutboundClient(scope, resolver=StaticResolver({"plain.test": [PUBLIC_ADDRESS]})) as client:
                return await attempt(client, "http://plain.test/")

        with plain_fixture_server(host=PUBLIC_ADDRESS, port=HTTP) as server:
            other = anyio.run(main, False)
            seen_before = len(server.routes.seen)
            retrieval = anyio.run(main, True)
            return other, retrieval, seen_before

    assert run_in_namespace([PUBLIC_ADDRESS], body) == ("denied", "ok:200", 0)


def test_public_web_never_admits_plain_http() -> None:
    def body() -> tuple[str, int]:
        async def main() -> str:
            scope = NetworkPolicy.from_scope(_scope(public_web=True), retrieval=True)
            async with OutboundClient(scope, resolver=StaticResolver({"plain.test": [PUBLIC_ADDRESS]})) as client:
                return await attempt(client, "http://plain.test/")

        with sentinel((PUBLIC_ADDRESS,), port=HTTP) as watch:
            kind = anyio.run(main)
            return kind, len(watch.contacts)

    assert run_in_namespace([PUBLIC_ADDRESS], body) == ("denied", 0)


def test_listed_public_http_cannot_connect_to_a_private_address() -> None:
    def body() -> tuple[str, int]:
        async def main() -> str:
            scope = NetworkPolicy.from_scope(_scope(_public_listing()), retrieval=True)
            async with OutboundClient(scope, resolver=StaticResolver({"plain.test": [LOCAL_ADDRESS]})) as client:
                return await attempt(client, "http://plain.test/")

        with sentinel((LOCAL_ADDRESS,), port=HTTP) as watch:
            kind = anyio.run(main)
            return kind, len(watch.contacts)

    assert run_in_namespace([LOCAL_ADDRESS], body) == ("denied", 0)


def test_https_to_http_redirect_followed_only_to_a_listed_destination(tmp_path: Any) -> None:
    tls = make_tls_material(tmp_path, hostnames=("secure.test",), ip_addresses=(PUBLIC_ADDRESS,))

    def body() -> tuple[str, str, list[str]]:
        async def main(target: str) -> str:
            scope = NetworkPolicy.from_scope(_scope(destination("secure.test", 443), _public_listing()), retrieval=True)
            resolver = StaticResolver(
                {"secure.test": [PUBLIC_ADDRESS], "plain.test": [PUBLIC_ADDRESS], "other.test": [PUBLIC_ADDRESS]}
            )
            async with OutboundClient(scope, resolver=resolver, ssl_context=tls.client_context()) as client:
                return await attempt(client, f"https://secure.test/{target}")

        with (
            fixture_server(tls, host=PUBLIC_ADDRESS, port=443) as secure,
            plain_fixture_server(host=PUBLIC_ADDRESS, port=HTTP) as plain,
        ):
            add_redirect(secure.routes, "/listed", "http://plain.test/landed")
            add_redirect(secure.routes, "/unlisted", "http://other.test/landed")
            listed = anyio.run(main, "listed")
            unlisted = anyio.run(main, "unlisted")
            return listed, unlisted, [seen.path for seen in plain.routes.seen]

    assert run_in_namespace([PUBLIC_ADDRESS], body) == ("ok:200", "denied", ["/landed"])


def test_credential_refused_for_public_plain_http() -> None:
    def body() -> tuple[str, int]:
        async def main() -> str:
            scope = NetworkPolicy.from_scope(_scope(_public_listing()), retrieval=True)
            credential = Credential("http://plain.test:80", [("Authorization", "Bearer test-only")])
            async with OutboundClient(scope, resolver=StaticResolver({"plain.test": [PUBLIC_ADDRESS]})) as client:
                return await attempt(client, "http://plain.test/", credential=credential)

        with plain_fixture_server(host=PUBLIC_ADDRESS, port=HTTP) as server:
            kind = anyio.run(main)
            return kind, len(server.routes.seen)

    assert run_in_namespace([PUBLIC_ADDRESS], body) == ("denied", 0)


def test_credential_still_sent_to_listed_local_http() -> None:
    def body() -> tuple[str, list[str | None]]:
        async def main() -> str:
            scope = NetworkPolicy.from_scope(
                _scope(destination("intranet.test", HTTP, "http", private=True)), retrieval=True
            )
            credential = Credential("http://intranet.test:80", [("Authorization", "Bearer test-only")])
            async with OutboundClient(scope, resolver=StaticResolver({"intranet.test": [LOCAL_ADDRESS]})) as client:
                return await attempt(client, "http://intranet.test/", credential=credential)

        with plain_fixture_server(host=LOCAL_ADDRESS, port=HTTP) as server:
            kind = anyio.run(main)
            return kind, [
                next((v for k, v in seen.headers.items() if k.lower() == "authorization"), None)
                for seen in server.routes.seen
            ]

    assert run_in_namespace([LOCAL_ADDRESS], body) == ("ok:200", ["Bearer test-only"])
