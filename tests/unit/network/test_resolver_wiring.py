"""Every outbound path takes the service resolver explicitly (AD-434).

No construction site has a resolver default, so no path can quietly fall
back to the system resolver. Each built-in provider is created with a
recording resolver and asked to work: the recording resolver, never the
system resolver, sees the name the provider connects to.
"""

from __future__ import annotations

import dataclasses
import socket
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from retrieval_fixtures import budget
from retrieval_fixtures import context as retrieval_context

from grenslan.browser.worker import BrowserWorker, WorkerSettings
from grenslan.discovery import arxiv, crossref, github, openalex, pubmed
from grenslan.discovery.api import OutboundFetcher
from grenslan.intelligence import ollama, openai_compatible
from grenslan.network.browser_proxy import BrowserEgressProxy
from grenslan.network.client import OutboundClient
from grenslan.network.egress_proxy import EgressProxy
from grenslan.network.errors import OutboundError
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import RetrievalRequest
from grenslan.providers.registry import InstanceSettings
from grenslan.retrieval import http as direct_http
from grenslan.retrieval.staging import RequestStaging
from grenslan.searxng import provider as searxng

from discovery_fixtures import instance as discovery_instance
from discovery_fixtures import lifecycle, run, started
from intelligence_fixtures import instance as intelligence_instance

POLICY = NetworkPolicy.from_scope({"destinations": [], "public_web": True, "allow_outbound_http": False})
RETRIEVAL = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": True, "allow_outbound_http": False}, retrieval=True
)


SEARXNG_LIMITS = {"timeout_ms": 10_000, "max_download_bytes": 1_000_000, "max_concurrency": 4}
SEARXNG_DISCLOSURE = {
    "allow_query": True,
    "allow_document_content": False,
    "allow_images": False,
    "allow_credentials": False,
    "allow_external": True,
}


def searxng_instance(deployment: str, resolver: Any) -> InstanceSettings:
    adapter: dict[str, Any] = {"categories": ["general"], "engine_timeout_ms": 3000}
    settings: dict[str, Any] = {
        "family": "search",
        "implementation": "searxng",
        "enabled": True,
        "limits": {},
        "search": {"deployment": deployment, "upstream_engines": ["brave"]},
    }
    if deployment == "internal":
        adapter |= {"install_prefix": "/opt/searxng", "startup_timeout_ms": 5000}
        host = "search.brave.com"
    else:
        settings["endpoint"] = {"url": "https://searx.example/"}
        host = "searx.example"
    settings["adapter_settings"] = adapter
    scope = {
        "public_web": False,
        "allow_outbound_http": False,
        "destinations": [{"scheme": "https", "host": host, "port": 443}],
    }
    return InstanceSettings("searx", settings, scope, SEARXNG_DISCLOSURE, SEARXNG_LIMITS, resolver=resolver)


class RecordingResolver:
    """Records each name and answers nothing, so no connection is ever made."""

    def __init__(self) -> None:
        self.lookups: list[str] = []

    async def __call__(self, host: str, port: int) -> list[str]:
        self.lookups.append(host)
        return []


@pytest.fixture
def no_system_lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    looked_up: list[str] = []

    def refuse(host: Any, *args: Any, **kwargs: Any) -> Any:
        looked_up.append(str(host))
        raise socket.gaierror("the system resolver must not be used")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    return looked_up


def test_outbound_constructors_require_a_resolver() -> None:
    builders: list[Callable[[], object]] = [
        lambda: OutboundClient(POLICY),  # type: ignore[call-arg]
        lambda: EgressProxy(POLICY, connect_timeout=1, idle_timeout=1, max_tunnels=1),  # type: ignore[call-arg]
        lambda: BrowserEgressProxy(  # type: ignore[call-arg]
            POLICY, connect_timeout=1, idle_timeout=1, max_tunnels=1, max_bytes=1, worker_id="worker"
        ),
        lambda: direct_http.DirectHttpProvider(RETRIEVAL),  # type: ignore[call-arg]
        lambda: OutboundFetcher(POLICY, max_bytes=1),  # type: ignore[call-arg]
        lambda: BrowserWorker(WorkerSettings(trust_anchors=()), RETRIEVAL),  # type: ignore[call-arg]
    ]
    for build in builders:
        with pytest.raises(TypeError):
            build()


def test_instance_settings_require_a_resolver() -> None:
    with pytest.raises(TypeError):
        InstanceSettings("p", {})  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("module", "host", "category"),
    [
        (arxiv, "export.arxiv.org", "academic"),
        (crossref, "api.crossref.org", "academic"),
        (github, "api.github.com", "software"),
        (openalex, "api.openalex.org", "academic"),
        (pubmed, "eutils.ncbi.nlm.nih.gov", "academic"),
    ],
)
async def test_discovery_providers_use_the_given_resolver(
    module: Any, host: str, category: str, no_system_lookups: list[str]
) -> None:
    resolver = RecordingResolver()
    provider = await started(module.create(discovery_instance(host, resolver=resolver)))
    try:
        await run(provider, category=category)
    finally:
        await provider.shutdown(lifecycle())
    assert host in resolver.lookups
    assert no_system_lookups == []


async def test_direct_retrieval_uses_the_given_resolver(no_system_lookups: list[str]) -> None:
    resolver = RecordingResolver()
    settings = {"family": "retrieval", "enabled": True, "limits": {}}
    scope = {"destinations": [], "public_web": True, "allow_outbound_http": False}
    disclosure = {"allow_query": True, "allow_external": True, "allow_credentials": False}
    provider = direct_http.create(InstanceSettings("direct", settings, scope, disclosure, resolver=resolver))
    with tempfile.TemporaryDirectory() as root:
        async with RequestStaging(max_temp_bytes=1_000_000, root=Path(root)) as staging:
            with budget() as handle:
                await provider.retrieve(
                    RetrievalRequest(url="https://source.example/", freshness="default"),
                    retrieval_context(staging, handle, seconds=5),
                )
    assert resolver.lookups == ["source.example"]
    assert no_system_lookups == []


def test_bundled_searxng_is_given_the_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    received: dict[str, Any] = {}

    class Recorder:
        startup_allowance = 30.0

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            received.update(kwargs)

    monkeypatch.setattr(searxng, "BundledSearxng", Recorder)
    resolver = RecordingResolver()
    searxng.create(searxng_instance("internal", resolver))
    assert received["resolver"] is resolver


async def test_external_searxng_uses_the_given_resolver(no_system_lookups: list[str]) -> None:
    resolver = RecordingResolver()
    provider = await started(searxng.create(searxng_instance("external", resolver)))  # type: ignore[arg-type]
    try:
        await run(provider, category="general")
    finally:
        await provider.shutdown(lifecycle())
    assert "searx.example" in resolver.lookups
    assert no_system_lookups == []


@pytest.mark.gate("I-G02")
@pytest.mark.parametrize("module", [ollama, openai_compatible])
async def test_inference_providers_use_the_given_resolver(module: Any, no_system_lookups: list[str]) -> None:
    resolver = RecordingResolver()
    scope = {
        "public_web": False,
        "allow_outbound_http": False,
        "destinations": [{"scheme": "https", "host": "models.example", "port": 443}],
    }
    settings = dataclasses.replace(
        intelligence_instance(
            cast(Any, None), module.DIALECT.implementation_id, url="https://models.example/v1", scope=scope
        ),
        resolver=resolver,
    )
    provider = module.implementation().factory(settings)
    started_result = await provider.initialize(lifecycle())
    await provider.shutdown(lifecycle())
    assert started_result.value is None or started_result.value.state != "ready"
    assert resolver.lookups == ["models.example"]
    assert no_system_lookups == []


@pytest.mark.browser
@pytest.mark.gate("I-G02")
async def test_the_browser_provider_gives_its_workers_the_given_resolver(no_system_lookups: list[str]) -> None:
    """The instance's resolver reaches each worker's egress proxy, the only path the worker's browser has out."""
    from grenslan.config.provider_config import validate_provider_config
    from grenslan.providers.builtin import builtin_registry

    from config_fixtures import connected_config

    data = connected_config()
    data["providers"] = {
        "browser": {
            "family": "browser",
            "implementation": "browser",
            "enabled": True,
            "network_scope": "browser_web",
            "disclosure_scope": "browser_pages",
            "limits": {},
            "browser": {
                "engine": "chromium",
                "controller": "playwright",
                "max_sessions": 1,
                "session_lifetime_ms": 60_000,
                "max_interactions": 10,
                "max_pages": 2,
                "max_screenshot_pixels": 1_000_000,
                "profile_selection": "default",
                "allowed_profiles": ["desktop"],
                "default_profile": "desktop",
            },
        }
    }
    data["routing"] = {family: [] for family in data["routing"]}
    data["routing"]["browser"] = ["browser"]
    data["network_scopes"]["browser_web"] = {"public_web": True, "allow_outbound_http": False, "destinations": []}
    data["disclosure_scopes"]["browser_pages"] = {
        "allow_query": False,
        "allow_document_content": False,
        "allow_images": False,
        "allow_credentials": False,
        "allow_external": True,
    }
    data["browser_profiles"] = {"desktop": {"engine": "chromium", "viewport": {"width": 1280, "height": 800}}}
    registry = builtin_registry()
    resolver = RecordingResolver()
    provider, _ = registry.create("browser", validate_provider_config(data, registry.specs()), resolver=resolver)
    engine = provider._engine  # type: ignore[attr-defined]
    worker = engine._worker_factory(WorkerSettings(trust_anchors=()), engine._policy, engine._resolver)
    assert isinstance(worker, BrowserWorker)
    with pytest.raises(OutboundError, match="has no address"):
        await worker._proxy._backend.connect_tcp("example.com", 443, timeout=1)
    assert resolver.lookups == ["example.com"]
    assert no_system_lookups == []
