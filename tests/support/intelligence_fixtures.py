"""Instances, contexts and inputs for testing the intelligence adapters against the stand-in model server."""

from __future__ import annotations

import hashlib
import time
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urlsplit

import anyio

from grenslan.network.backend import system_resolver
from grenslan.providers.contract import (
    InputResource,
    LifecycleContext,
    Limits,
    ProviderExecutionContext,
    StagedResource,
)
from grenslan.providers.registry import InstanceSettings
from grenslan.service.execution import LEDGER, InvocationBudget

from model_fixtures import ModelServer

OPEN_BUDGET = InvocationBudget(deadline=0.0, download_bytes=1 << 40, output_bytes=1)
LIMITS = {
    "timeout_ms": 5_000,
    "max_output_bytes": 64_000,
    "max_input_bytes": 64_000,
    "max_concurrency": 2,
    "max_pixels": 40_000_000,
}
ALL_CAPABILITIES = ["vision", "document_interpretation", "summarization", "translation", "model_ocr"]


def disclosure(**changes: bool) -> dict[str, bool]:
    scope = {
        "allow_query": True,
        "allow_document_content": True,
        "allow_images": True,
        "allow_credentials": True,
        "allow_external": False,
    }
    return {**scope, **changes}


def loopback_scope(server: ModelServer, host: str = "127.0.0.1") -> dict[str, Any]:
    """A network scope admitting only the server's port on ``host``, a private address allowed."""
    port = int(server.url.split(":")[2].split("/")[0])
    scheme = server.url.split(":")[0]
    return {
        "public_web": False,
        "allow_outbound_http": scheme == "http",
        "destinations": [{"scheme": scheme, "host": host, "port": port, "allow_private_address": True}],
    }


def instance(
    server: ModelServer,
    implementation: str,
    *,
    provider_id: str = "model-a",
    capabilities: list[str] | None = None,
    material: dict[str, Any] | None = None,
    scope: dict[str, Any] | None = None,
    disclosure_scope: dict[str, bool] | None = None,
    limits: dict[str, int] | None = None,
    secret: Callable[[], str] | None = None,
    private_ca: Callable[[], str] | None = None,
    url: str | None = None,
) -> InstanceSettings:
    endpoint: dict[str, Any] = {"url": url or server.url}
    if private_ca is not None:
        endpoint["private_ca_ref"] = "model_ca"
    settings: dict[str, Any] = {
        "family": "intelligence",
        "implementation": implementation,
        "enabled": True,
        "endpoint": endpoint,
        "network_scope": "models",
        "disclosure_scope": "models",
        "limits": {},
        "intelligence": {
            "model": "configured-model",
            "capabilities": capabilities or ALL_CAPABILITIES,
            "material_configuration": material if material is not None else {"temperature": 0.0, "seed": 7},
        },
    }
    if secret is not None:
        settings["credential_ref"] = "model_token"
    return InstanceSettings(
        provider_id,
        settings,
        scope if scope is not None else loopback_scope(server),
        disclosure_scope if disclosure_scope is not None else disclosure(),
        limits or LIMITS,
        secret=secret,
        private_ca=private_ca,
        resolver=system_resolver,
    )


class _Cancellation:
    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await anyio.sleep_forever()


class MemoryResources:
    """Inputs held in memory by handle; nothing is staged."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def add(self, data: bytes, media_type: str) -> InputResource:
        handle = f"in-{len(self.data)}"
        self.data[handle] = data
        return InputResource(handle, media_type, len(data), hashlib.sha256(data).hexdigest())

    async def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        yield self.data[resource.handle]

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        raise AssertionError("intelligence adapters stage nothing")


def lifecycle(provider_id: str = "model-a") -> LifecycleContext:
    return LifecycleContext(
        provider_id=provider_id, deadline_monotonic=time.monotonic() + 5, cancellation=_Cancellation()
    )


def execution(
    resources: MemoryResources, provider_id: str = "model-a", seconds: float = 5.0
) -> ProviderExecutionContext:
    limits = Limits(*(1_000_000,) * 10, max_redirects=0, max_retries=0)
    return ProviderExecutionContext(
        request_id="r1", operation_id=None, provider_id=provider_id, deadline_monotonic=time.monotonic() + seconds,
        limits=limits, budget_handle=LEDGER.open(OPEN_BUDGET), resource_scope=(), resources=resources,
        cancellation=_Cancellation(), network_scope_id="models", disclosure_scope_id="models",
    )  # fmt: skip


def intelligence_config(
    instances: dict[str, tuple[ModelServer, str]],
    *,
    scopes: dict[str, dict[str, bool]] | None = None,
    capabilities: dict[str, list[str]] | None = None,
    limits: dict[str, dict[str, int]] | None = None,
    enabled: bool = True,
    urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """A connected configuration routing intelligence through ``instances`` (id -> server, implementation) in order.

    Each instance gets its own network scope (its server on loopback) and disclosure scope (``scopes[id]``, by
    default document content, images and queries allowed, nothing external).
    """
    from config_fixtures import connected_config

    config = connected_config()
    config["optional_intelligence_enabled"] = enabled
    config["routing"] = {family: [] for family in config["routing"]}
    config["routing"]["intelligence"] = list(instances) if enabled else []
    config["providers"] = {}
    for provider_id, (server, implementation) in instances.items():
        scope_name = provider_id.replace("-", "_")
        url = (urls or {}).get(provider_id, server.url)
        config["network_scopes"][scope_name] = loopback_scope(server, urlsplit(url).hostname or "127.0.0.1")
        config["disclosure_scopes"][scope_name] = (scopes or {}).get(provider_id, disclosure())
        config["providers"][provider_id] = {
            "family": "intelligence",
            "implementation": implementation,
            "enabled": enabled,
            "endpoint": {"url": url},
            "network_scope": scope_name,
            "disclosure_scope": scope_name,
            "limits": (limits or {}).get(provider_id, {"timeout_ms": 5000}),
            "intelligence": {
                "model": f"{provider_id}-model",
                "capabilities": (capabilities or {}).get(provider_id, ALL_CAPABILITIES),
                "material_configuration": {"temperature": 0.0},
            },
        }
    return config


def add_intelligence(data: dict[str, Any], instances: dict[str, tuple[ModelServer, str]], **kw: Any) -> dict[str, Any]:
    """``data``, a provider configuration, with the intelligence instances ``intelligence_config`` would make."""
    extra = intelligence_config(instances, **kw)
    data["optional_intelligence_enabled"] = extra["optional_intelligence_enabled"]
    data["routing"]["intelligence"] = extra["routing"]["intelligence"]
    data["providers"].update(extra["providers"])
    for name in extra["providers"]:
        scope = extra["providers"][name]["network_scope"]
        data["network_scopes"][scope] = extra["network_scopes"][scope]
        data["disclosure_scopes"][scope] = extra["disclosure_scopes"][scope]
    return data
