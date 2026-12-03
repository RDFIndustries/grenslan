"""The bundled SearXNG with and without an operator contact, observed at an HTTPS fixture upstream (PC-013).

The provider is configured, validated and started as the service does, inside a
private user and network namespace (``netns_fixtures``). There, the engines'
hosts resolve to an address that exists only on the namespace's loopback
interface, where an HTTPS fixture certified by a throwaway test CA records
every request. Nothing reaches the internet. SearXNG still reaches the
fixture only through Grenslan's egress proxy and still verifies its
certificate: the test CA is the one trusted root it is given (through
``SSL_CERT_FILE``, which SearXNG's HTTP client honours), and its generated
settings keep verification on.

Skipped when SearXNG is not installed (see test_bundled_searxng_process), and
as BLOCKED where the host cannot create the namespace.
"""

from __future__ import annotations

import asyncio
import copy
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import anyio
import pytest
from netns_fixtures import run_in_namespace
from outbound_fixtures import SeenRequest, StaticResolver, fixture_server

from grenslan.config.provider_config import validate_provider_config
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import Limits, ProviderExecutionContext, SearchRequest
from grenslan.providers.runtime import ProviderSet
from grenslan.searxng.bundled import BundledSearxng
from grenslan.searxng.provider import CONTACT_REASON
from grenslan.service.execution import LEDGER, InvocationBudget

from config_fixtures import connected_config
from tls_fixtures import make_tls_material

pytestmark = [pytest.mark.integration, pytest.mark.gate("F-G06")]

PREFIX = Path(os.environ.get("GRENSLAN_TEST_SEARXNG_PREFIX", Path(__file__).parents[3] / "local" / "searxng"))
UPSTREAM = "9.9.9.20"
HOSTS = ("en.wikipedia.org", "html.duckduckgo.com")
# Any value of the operator's choosing is accepted; this one is easy to find in a header.
CONTACT = "grenslan-fixture-contact-4c1d"
LAB_SECONDS = 240.0
WIKIPEDIA_UNAVAILABLE = f"upstream engine 'wikipedia' is unavailable: {CONTACT_REASON}"


@pytest.fixture
def prefix() -> Path:
    if not (PREFIX / "venv" / "bin" / "granian").is_file():
        pytest.skip(f"SearXNG is not installed at {PREFIX}")
    return PREFIX


class _NeverCancelled:
    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await anyio.sleep_forever()


def configuration(prefix: Path, engines: list[str], contact: str | None) -> dict[str, Any]:
    config = copy.deepcopy(connected_config())
    search: dict[str, Any] = {"deployment": "internal", "upstream_engines": engines}
    if contact is not None:
        search["contact_url"] = contact
    config["providers"] = {
        "searx": {
            "family": "search",
            "implementation": "searxng",
            "enabled": True,
            "network_scope": "searxng_engines",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": 10_000},
            "search": search,
            "adapter_settings": {
                "categories": ["general"],
                "engine_timeout_ms": 4000,
                "install_prefix": str(prefix),
                "startup_timeout_ms": 9000,
            },
        }
    }
    config["network_scopes"]["searxng_engines"] = {
        "public_web": False,
        "allow_outbound_http": False,
        "destinations": [{"scheme": "https", "host": host, "port": 443} for host in HOSTS],
    }
    config["routing"] = {family: [] for family in config["routing"]}
    config["routing"]["search"] = ["searx"]
    return config


def execution_context() -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="r1", operation_id=None, provider_id="searx", deadline_monotonic=time.monotonic() + 10,
        limits=Limits(*(1_000_000,) * 10, max_redirects=0, max_retries=0),
        budget_handle=LEDGER.open(InvocationBudget(deadline=0.0, download_bytes=1 << 40, output_bytes=1)),
        resource_scope=(), resources=None,  # type: ignore[arg-type]
        cancellation=_NeverCancelled(), network_scope_id="searxng_engines", disclosure_scope_id="search_queries",
    )  # fmt: skip


def observe(prefix: Path, engines: list[str], contact: str | None) -> dict[str, Any]:
    """Start the configured provider, search once if it serves, and return what the provider and the upstream saw."""

    def body() -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="grenslan-searxng-contact-") as work:
            tls = make_tls_material(Path(work), hostnames=HOSTS, ip_addresses=())
            environment = BundledSearxng._environment
            BundledSearxng._environment = lambda self, runtime: {  # type: ignore[method-assign]
                **environment(self, runtime),
                "SSL_CERT_FILE": str(tls.ca_file),
            }
            with fixture_server(tls, host=UPSTREAM, port=443) as server:
                return asyncio.run(exercise(prefix, engines, contact, server.routes.seen))

    return run_in_namespace([UPSTREAM], body, timeout=LAB_SECONDS)


async def exercise(prefix: Path, engines: list[str], contact: str | None, seen: list[SeenRequest]) -> dict[str, Any]:
    registry = builtin_registry()
    config = validate_provider_config(configuration(prefix, engines, contact), registry.specs())
    resolver = StaticResolver({host: [UPSTREAM] for host in HOSTS})
    providers = await ProviderSet.start(config, registry, resolver=resolver)
    try:
        health = providers.health("searx")
        description = providers.description("searx")
        assert description is not None
        observed: dict[str, Any] = {
            "state": health.state,
            "health_issues": [(issue.code, issue.message) for issue in health.issues],
            "limitations": list(description.capabilities[0].limitations),
        }
        if health.state in ("ready", "degraded"):
            request = SearchRequest(query="grenslan contact check", category="general", max_results=5)
            outcome = await providers.provider("searx").search(request, execution_context())
            observed["outcome"] = outcome.outcome
            observed["search_issues"] = [(issue.code, issue.message) for issue in outcome.issues]
    finally:
        await providers.shutdown()
    observed["seen"] = [(request.headers.get("host", ""), request.headers) for request in seen]
    return observed


def wikipedia_requests(observed: dict[str, Any]) -> list[dict[str, str]]:
    return [headers for host, headers in observed["seen"] if host.endswith("wikipedia.org")]


def test_with_a_contact_wikipedia_loads_and_its_requests_carry_the_contact(prefix: Path) -> None:
    observed = observe(prefix, ["wikipedia", "duckduckgo"], CONTACT)
    assert observed["state"] == "ready", observed["health_issues"]
    assert not any("unavailable" in line for line in observed["limitations"])
    requests = wikipedia_requests(observed)
    assert requests, f"no Wikipedia request reached the fixture: {[host for host, _ in observed['seen']]}"
    for headers in requests:
        assert headers["user-agent"].startswith("SearXNG/")
        assert headers["user-agent"].endswith(f" {CONTACT}")


def test_without_a_contact_wikipedia_is_reported_and_no_request_carries_contact_information(prefix: Path) -> None:
    observed = observe(prefix, ["wikipedia", "duckduckgo"], None)
    assert observed["state"] == "degraded"
    assert observed["health_issues"] == [("provider_unavailable", WIKIPEDIA_UNAVAILABLE)]
    assert f"Upstream engine 'wikipedia' is unavailable: {CONTACT_REASON}." in observed["limitations"]
    assert observed["outcome"] == "partial"
    assert observed["search_issues"][0] == ("provider_unavailable", WIKIPEDIA_UNAVAILABLE)
    # The search still went to the engine that loaded, and nothing was sent to Wikipedia.
    assert any(host == "html.duckduckgo.com" for host, _ in observed["seen"])
    assert wikipedia_requests(observed) == []
    for _, headers in observed["seen"]:
        assert CONTACT not in " ".join(headers.values())
        agent = headers.get("user-agent", "")
        assert not agent.startswith("SearXNG/") or agent.count(" ") == 0, agent


def test_with_no_configured_engine_loaded_the_provider_is_unavailable(prefix: Path) -> None:
    observed = observe(prefix, ["wikipedia"], None)
    assert observed["state"] == "unavailable"
    assert observed["health_issues"] == [("provider_unavailable", WIKIPEDIA_UNAVAILABLE)]
    assert "outcome" not in observed
    assert observed["seen"] == []
