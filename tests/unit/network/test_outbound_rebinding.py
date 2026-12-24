"""DNS change and rebinding, observed with sentinels (PRP-002 §4; AD-400).

A name that first resolves to a public address and later to loopback must
never reach loopback: each connection uses the answer that was checked for
it. The public origin is a real TLS server on a public address inside a
private network namespace, so the connected-address check runs unmodified.
"""

from __future__ import annotations

from pathlib import Path

import anyio
import pytest
from boundary_fixtures import PUBLIC_ADDRESS, attempt, policy
from netns_fixtures import run_in_namespace
from network_fixtures import sentinel
from outbound_fixtures import SequencedResolver, StaticResolver, add_redirect, fixture_server

from grenslan.network.backend import Resolver
from grenslan.network.client import OutboundClient

from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = pytest.mark.gate("R-G13")

HTTPS = 443


def _material(tmp_path: Path) -> TlsMaterial:
    return make_tls_material(tmp_path, hostnames=("public.test",), ip_addresses=(PUBLIC_ADDRESS,))


def _run(tls: TlsMaterial, resolver: Resolver, urls: list[str], redirect: bool = False) -> tuple[list[str], int, int]:
    """In the namespace: request each URL in turn; returns (outcomes, origin requests, loopback contacts)."""

    def body() -> tuple[list[str], int, int]:
        async def main() -> list[str]:
            async with OutboundClient(
                policy(public_web=True), resolver=resolver, ssl_context=tls.client_context()
            ) as client:
                return [await attempt(client, url, timeout=3) for url in urls]

        with (
            fixture_server(tls, host=PUBLIC_ADDRESS, port=HTTPS) as server,
            sentinel(("127.0.0.1",), port=HTTPS) as watch,
        ):
            if redirect:
                add_redirect(server.routes, "/r", "https://public.test/next")
            outcomes = anyio.run(main)
            watch.assert_untouched()
            return outcomes, len(server.routes.seen), len(watch.contacts)

    return run_in_namespace([PUBLIC_ADDRESS], body)


def test_rebinding_between_requests_never_reaches_loopback(tmp_path: Path) -> None:
    resolver = SequencedResolver({"public.test": [[PUBLIC_ADDRESS], ["127.0.0.1"]]})
    outcomes, served, contacts = _run(_material(tmp_path), resolver, ["https://public.test/", "https://public.test/"])
    assert outcomes == ["ok:200", "denied"]
    assert (served, contacts) == (1, 0)


def test_rebinding_on_a_redirect_hop_never_reaches_loopback(tmp_path: Path) -> None:
    resolver = SequencedResolver({"public.test": [[PUBLIC_ADDRESS], ["127.0.0.1"]]})
    outcomes, served, contacts = _run(_material(tmp_path), resolver, ["https://public.test/r"], redirect=True)
    # The fixture closes each connection, so the redirect hop needs a new lookup, which answers loopback.
    assert outcomes == ["denied"]
    assert (served, contacts) == (1, 0)


def test_mixed_public_and_private_answers_are_refused(tmp_path: Path) -> None:
    resolver = SequencedResolver({"public.test": [[PUBLIC_ADDRESS, "127.0.0.1"]]})
    outcomes, served, contacts = _run(_material(tmp_path), resolver, ["https://public.test/"])
    assert outcomes == ["denied"]
    assert (served, contacts) == (0, 0)


def test_empty_answer_is_unresolved(tmp_path: Path) -> None:
    outcomes, served, contacts = _run(_material(tmp_path), StaticResolver({}), ["https://public.test/"])
    assert outcomes == ["unresolved"]
    assert (served, contacts) == (0, 0)
