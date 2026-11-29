"""Disposable preflight spike S5: listed public plain-HTTP destinations for retrieval only.

Not Grenslan service code or conformance evidence. Prototypes, without
changing ``grenslan.network.policy``, the rule the maintainer set for
retrieval providers:

- an operator may list a specific public ``http://`` destination, which a
  retrieval scope may reach and no other scope may, and ``public_web`` never
  admits;
- a credential is refused for a public plain-HTTP destination, and still
  sent to a listed local-network ``http://`` destination;
- an HTTPS-to-HTTP redirect is followed only to a listed HTTP destination,
  and a credential never follows it (credentials are bound to their origin).

The credential refusal is made twice: when the request is made, from the
destination's listing (a listed public destination can only connect to
public addresses, a local one only to non-public ones), and again where the
connection is opened, from the address actually resolved. Runs inside a
private network namespace (``netns_fixtures``) with real listeners on
9.9.9.9 and 10.0.0.5; nothing leaves the host.

Usage (through run.sh): python public_http_spike.py
"""

from __future__ import annotations

import contextvars
import json
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import httpcore2
from boundary_fixtures import attempt
from netns_fixtures import run_in_namespace
from outbound_fixtures import StaticResolver, add_redirect, fixture_server, plain_fixture_server
from tls_fixtures import make_tls_material

from grenslan.network.backend import PolicyBackend, Resolver
from grenslan.network.client import Credential, OutboundClient, OutboundResponse
from grenslan.network.errors import DestinationDenied
from grenslan.network.policy import AddressRule, NetworkPolicy, Target, normalize_host, parse_origin

PUBLIC, LOCAL = "9.9.9.9", "10.0.0.5"
ROOT = Path(__file__).resolve().parents[4]

# The origin a credentialed request is being sent to, for the connection-time backstop.
_credential_origin: contextvars.ContextVar[tuple[str, str, int] | None] = contextvars.ContextVar(
    "credential_origin", default=None
)


@dataclass(frozen=True, slots=True)
class RetrievalPolicy(NetworkPolicy):
    retrieval: bool = False

    @classmethod
    def for_scope(cls, scope: dict[str, Any], *, retrieval: bool) -> RetrievalPolicy:
        base = NetworkPolicy.from_scope(scope)
        return cls(base.destinations, base.public_web, base.allow_outbound_http, retrieval)

    def _public_http(self, host: str, port: int) -> bool:
        return self.retrieval and ("http", host, port, False) in self.destinations

    def check_url(self, url: str) -> Target:
        scheme, host, port = parse_origin(url)
        if scheme == "http" and self.allow_outbound_http and self._public_http(host, port):
            if not any(p for (s, h, q, p) in self.destinations if (s, h, q) == (scheme, host, port)):
                return Target(scheme, host, port, False)
        return NetworkPolicy.check_url(self, url)

    def connection_rule(self, host: str, port: int) -> AddressRule:
        host = normalize_host(host)
        if self.allow_outbound_http and self._public_http(host, port):
            if not any(p for (s, h, q, p) in self.destinations if (s, h, q) == ("http", host, port)):
                return "public"
        return NetworkPolicy.connection_rule(self, host, port)

    def credential_allowed(self, origin: tuple[str, str, int]) -> bool:
        scheme, host, port = origin
        return scheme != "http" or not self._public_http(host, port)


class RetrievalBackend(PolicyBackend):
    """Refuses, before connecting, a credentialed plain-HTTP connection whose rule admits public addresses."""

    def __init__(self, policy: RetrievalPolicy, resolver: Resolver) -> None:
        super().__init__(policy, resolver)
        self._retrieval_policy = policy

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                          local_address: str | None = None,
                          socket_options: Iterable[Any] | None = None) -> httpcore2.AsyncNetworkStream:
        origin = _credential_origin.get()
        if origin is not None and origin[0] == "http" and (origin[1], origin[2]) == (normalize_host(host), port):
            for answer in await self._answers(host, port):
                if NetworkPolicy.address_allowed(answer, "any") and not NetworkPolicy.address_allowed(answer, "local"):
                    raise DestinationDenied("a credential is never sent over plain http to a public address")
        return await super().connect_tcp(host, port, timeout, local_address, socket_options)


class RetrievalClient(OutboundClient):
    def __init__(self, policy: RetrievalPolicy, *, resolver: Resolver, **kwargs: Any) -> None:
        super().__init__(policy, resolver=resolver, **kwargs)
        self._retrieval_policy = policy
        self._pool._network_backend = RetrievalBackend(policy, resolver)  # prototype wiring only

    async def request(self, method: str, url: str, *, timeout: float, credential: Credential | None = None,
                      **kwargs: Any) -> OutboundResponse:
        if credential is not None and not self._retrieval_policy.credential_allowed(credential.origin):
            raise DestinationDenied("a credential is never sent over plain http to a public destination")
        token = _credential_origin.set(credential.origin if credential is not None else None)
        try:
            return await super().request(method, url, timeout=timeout, credential=credential, **kwargs)
        finally:
            _credential_origin.reset(token)


def scope(*destinations: tuple[str, str, int, bool], public_web: bool = False) -> dict[str, Any]:
    return {"destinations": [{"scheme": s, "host": h, "port": p, "allow_private_address": v}
                             for s, h, p, v in destinations],
            "public_web": public_web, "allow_outbound_http": True}


def measure(work: Path) -> dict[str, Any]:
    tls = make_tls_material(work, hostnames=("secure.public.test",), ip_addresses=(PUBLIC,))
    resolver = StaticResolver({"plain.public.test": [PUBLIC], "other.public.test": [PUBLIC],
                               "secure.public.test": [PUBLIC], "intranet.test": [LOCAL]})
    listed = scope(("http", "plain.public.test", 80, False), ("http", "intranet.test", 80, True),
                   ("https", "secure.public.test", 443, False))
    results: dict[str, Any] = {}

    async def run(policy: RetrievalPolicy, url: str, credential: Credential | None = None) -> str:
        async with RetrievalClient(policy, resolver=resolver, ssl_context=tls.client_context()) as client:
            return await attempt(client, url, credential=credential)

    with (plain_fixture_server(host=PUBLIC, port=80) as public, plain_fixture_server(host=LOCAL, port=80) as local,
          fixture_server(tls, host=PUBLIC, port=443) as secure):
        retrieval = RetrievalPolicy.for_scope(listed, retrieval=True)
        other = RetrievalPolicy.for_scope(listed, retrieval=False)
        results["1_listed_public_http"] = {
            "retrieval": anyio.run(run, retrieval, "http://plain.public.test/"),
            "non_retrieval": anyio.run(run, other, "http://plain.public.test/"),
        }
        open_web = RetrievalPolicy.for_scope(scope(public_web=True), retrieval=True)
        results["2_public_web_never_admits_http"] = anyio.run(run, open_web, "http://other.public.test/")
        public.routes.seen.clear()
        token = Credential("http://plain.public.test", [("Authorization", "Bearer test-only")])
        results["3_credential_to_public_http"] = {
            "outcome": anyio.run(run, retrieval, "http://plain.public.test/", token),
            "requests_seen": len(public.routes.seen),
        }
        # Backstop alone: bypass the request-time check and let the connection-time check refuse.
        bypass = RetrievalPolicy.for_scope(listed, retrieval=True)
        original = RetrievalPolicy.credential_allowed
        RetrievalPolicy.credential_allowed = lambda self, origin: True  # type: ignore[method-assign]
        try:
            results["3b_connection_time_backstop"] = {
                "outcome": anyio.run(run, bypass, "http://plain.public.test/", token),
                "requests_seen": len(public.routes.seen),
            }
        finally:
            RetrievalPolicy.credential_allowed = original  # type: ignore[method-assign]
        intranet = Credential("http://intranet.test", [("Authorization", "Bearer test-only")])
        results["4_credential_to_local_http"] = {
            "outcome": anyio.run(run, retrieval, "http://intranet.test/", intranet),
            "authorization_sent": "authorization" in local.routes.seen[-1].headers,
        }
        add_redirect(secure.routes, "/to-listed", "http://plain.public.test/landed")
        add_redirect(secure.routes, "/to-unlisted", "http://other.public.test/")
        secure_token = Credential("https://secure.public.test", [("Authorization", "Bearer test-only")])
        public.routes.seen.clear()
        results["5_https_to_http_redirect"] = {
            "to_listed": anyio.run(run, retrieval, "https://secure.public.test/to-listed", secure_token),
            "landed_with_authorization": ["authorization" in s.headers for s in public.routes.seen],
            "to_unlisted": anyio.run(run, retrieval, "https://secure.public.test/to-unlisted", secure_token),
            "unlisted_requests_seen": len([s for s in public.routes.seen if s.path == "/"]),
        }
    return results


def main() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="grenslan-s5-") as work:
        results = run_in_namespace([PUBLIC, LOCAL], lambda: measure(Path(work)))
    unchanged = subprocess.run(  # the existing outbound tests, against the unmodified NetworkPolicy
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/unit/network/test_outbound.py"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    results["6_existing_outbound_tests"] = unchanged.stdout.strip().splitlines()[-1]
    return results


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
