"""Direct-acquisition boundaries, exercised through the retrieval provider itself (PRP-002 §4, §7).

Each forbidden destination is probed in a private network namespace with a
sentinel listening on the forbidden address: the provider must report the
request as not permitted and the sentinel must see no contact. The control
cases show the same provider does reach a scoped private exception and a
listed destination, so the denials are not a provider that cannot connect.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import anyio
import pytest
from boundary_fixtures import PUBLIC_ADDRESS, destination
from netns_fixtures import run_in_namespace
from network_fixtures import sentinel
from outbound_fixtures import SequencedResolver, StaticResolver, add_redirect, fixture_server, plain_fixture_server
from retrieval_fixtures import budget, context

from grenslan.network.backend import system_resolver
from grenslan.network.client import REDIRECT_STATUSES
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import RetrievalRequest
from grenslan.retrieval.http import DirectHttpProvider
from grenslan.retrieval.staging import RequestStaging

from tls_fixtures import TlsMaterial, make_tls_material

HTTPS = 443
LOOPBACK = ["127.0.0.1"]


def _scope(*destinations: dict[str, Any], public_web: bool = False, http: bool = False) -> NetworkPolicy:
    return NetworkPolicy.from_scope(
        {"destinations": list(destinations), "public_web": public_web, "allow_outbound_http": http}, retrieval=True
    )


async def _outcome(provider: DirectHttpProvider, url: str) -> str:
    """``"<outcome>:<first issue code>"``, or ``"completed:<status>"``."""
    with tempfile.TemporaryDirectory() as root:
        async with RequestStaging(max_temp_bytes=10_000_000, root=Path(root)) as staging:
            with budget() as handle:
                result = await provider.retrieve(
                    RetrievalRequest(url=url, freshness="default"), context(staging, handle, seconds=5)
                )
    if result.outcome == "completed":
        assert result.value is not None
        return f"completed:{result.value.http_status}"
    return f"{result.outcome}:{result.issues[0].code}"


def _denied_without_contact(url: str, scope: NetworkPolicy, resolver: Any, watched: list[str]) -> str:
    def body() -> tuple[str, int]:
        provider = DirectHttpProvider(scope, resolver=resolver)
        with sentinel(tuple(watched), port=HTTPS) as watch:
            outcome = anyio.run(_outcome, provider, url)
            watch.assert_untouched()
            return outcome, len(watch.contacts)

    outcome, contacts = run_in_namespace(watched, body)
    assert contacts == 0
    return outcome


DENIED = "failed:invalid_request"
REDIRECTED_TO_DENIED = "failed:retrieval_failed"


@pytest.mark.gate("R-G12")
@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.0.0.5", "172.16.0.5", "192.168.0.5", "100.64.0.5", "169.254.0.5", "169.254.169.254",
        "::1", "fd00::5", "fd00:ec2::254",
    ],
)  # fmt: skip
def test_provider_refuses_prohibited_addresses(address: str) -> None:
    resolver = StaticResolver({"target.test": [address]})
    assert _denied_without_contact("https://target.test/", _scope(public_web=True), resolver, [address]) == DENIED


@pytest.mark.gate("R-G12")
@pytest.mark.parametrize(
    "url",
    [
        "https://127.1/", "https://2130706433/", "https://0x7f.0.0.1/", "https://0177.0.0.1/",
        "https://[::ffff:7f00:1]/", "https://[0:0:0:0:0:ffff:127.0.0.1]/",
    ],
)  # fmt: skip
def test_provider_refuses_alternate_address_forms(url: str) -> None:
    assert _denied_without_contact(url, _scope(public_web=True), system_resolver, ["127.0.0.1"]) == DENIED


@pytest.mark.gate("R-G12")
@pytest.mark.parametrize(
    "url", ["https://[::1/", "https://public.test:8443/", "https://public.test:0/", "ftp://public.test/"]
)
async def test_provider_refuses_malformed_urls_and_unauthorized_ports(url: str) -> None:
    resolver = StaticResolver({"public.test": [PUBLIC_ADDRESS]})
    assert await _outcome(DirectHttpProvider(_scope(public_web=True), resolver=resolver), url) == DENIED
    assert resolver.lookups == []


@pytest.mark.gate("R-G12")
def test_scoped_private_exception_succeeds() -> None:
    def body() -> tuple[str, int]:
        with plain_fixture_server(host="10.0.0.5", port=80) as origin:
            provider = DirectHttpProvider(
                _scope(destination("intranet.test", 80, "http", private=True), http=True),
                resolver=StaticResolver({"intranet.test": ["10.0.0.5"]}),
            )
            return anyio.run(_outcome, provider, "http://intranet.test/doc"), len(origin.routes.seen)

    assert run_in_namespace(["10.0.0.5"], body) == ("completed:200", 1)


def _tls(tmp_path: Path, *hostnames: str) -> TlsMaterial:
    return make_tls_material(tmp_path, hostnames=hostnames, ip_addresses=(PUBLIC_ADDRESS,))


@pytest.mark.gate("R-G13")
def test_provider_rebinding_binds_the_checked_address(tmp_path: Path) -> None:
    tls = _tls(tmp_path, "public.test")
    resolver = SequencedResolver({"public.test": [[PUBLIC_ADDRESS], ["127.0.0.1"]]})

    def body() -> tuple[list[str], int, int]:
        provider = DirectHttpProvider(_scope(public_web=True), resolver=resolver, ssl_context=tls.client_context())
        with (
            fixture_server(tls, host=PUBLIC_ADDRESS, port=HTTPS) as server,
            sentinel(("127.0.0.1",), port=HTTPS) as watch,
        ):
            outcomes = [anyio.run(_outcome, provider, "https://public.test/") for _ in range(2)]
            watch.assert_untouched()
            return outcomes, len(server.routes.seen), len(watch.contacts)

    assert run_in_namespace([PUBLIC_ADDRESS], body) == (["completed:200", DENIED], 1, 0)


@pytest.mark.gate("R-G13")
@pytest.mark.parametrize("status", sorted(REDIRECT_STATUSES))
def test_provider_redirects_to_prohibited_targets_are_refused(status: int) -> None:
    def body() -> tuple[str, int]:
        with plain_fixture_server() as origin, sentinel(("10.0.0.5",), port=HTTPS) as watch:
            add_redirect(origin.routes, "/go", "https://forbidden.test/", status)
            provider = DirectHttpProvider(
                _scope(destination("origin.test", origin.port, "http", private=True), public_web=True, http=True),
                resolver=StaticResolver({"origin.test": LOOPBACK, "forbidden.test": ["10.0.0.5"]}),
            )
            outcome = anyio.run(_outcome, provider, f"http://origin.test:{origin.port}/go")
            watch.assert_untouched()
            return outcome, len(origin.routes.seen)

    assert run_in_namespace(["10.0.0.5"], body) == (REDIRECTED_TO_DENIED, 1)


@pytest.mark.gate("R-G13")
def test_provider_https_to_unlisted_http_redirect_is_refused(tmp_path: Path) -> None:
    tls = _tls(tmp_path, "secure.test")

    def body() -> tuple[str, str, list[str]]:
        provider = DirectHttpProvider(
            _scope(
                destination("secure.test", HTTPS), destination("plain.test", 80, "http"), public_web=True, http=True
            ),
            resolver=StaticResolver(
                {"secure.test": [PUBLIC_ADDRESS], "plain.test": [PUBLIC_ADDRESS], "other.test": [PUBLIC_ADDRESS]}
            ),
            ssl_context=tls.client_context(),
        )
        with (
            fixture_server(tls, host=PUBLIC_ADDRESS, port=HTTPS) as secure,
            plain_fixture_server(host=PUBLIC_ADDRESS, port=80) as plain,
        ):
            add_redirect(secure.routes, "/listed", "http://plain.test/landed")
            add_redirect(secure.routes, "/unlisted", "http://other.test/landed")
            listed = anyio.run(_outcome, provider, "https://secure.test/listed")
            unlisted = anyio.run(_outcome, provider, "https://secure.test/unlisted")
            return listed, unlisted, [seen.path for seen in plain.routes.seen]

    assert run_in_namespace([PUBLIC_ADDRESS], body) == ("completed:200", REDIRECTED_TO_DENIED, ["/landed"])
