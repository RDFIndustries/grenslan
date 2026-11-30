"""Controlled fixture search and retrieval providers, registered only by tests (PRP-001 F04).

Production code never registers these, so test data can never reach a real
deployment or stand in for a missing provider.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from grenslan.config.provider_config import validate_provider_config
from grenslan.network.backend import system_resolver
from grenslan.providers.contract import (
    CapabilityDeclaration,
    Category,
    ConstraintDisposition,
    Discovery,
    Health,
    Issue,
    LifecycleContext,
    Outcome,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    ProviderState,
    RetrievalRequest,
    SearchRequest,
    SearchResult,
)
from grenslan.providers.registry import Implementation, ImplementationRegistry, InstanceSettings
from grenslan.providers.runtime import ProviderSet
from grenslan.service.execution import LEDGER, BudgetExhausted

from config_fixtures import connected_config

FIXTURE_IMPLEMENTATION = "fixture_search"
FIXTURE_MANIFEST = Path(__file__).with_name("manifests") / "fixture.json"
Behaviour = Literal["ok", "fail", "raise", "hang"]


@dataclass
class FixtureBehaviour:
    initial_state: ProviderState = "ready"
    initialize: Behaviour = "ok"
    health: Behaviour = "ok"
    health_state: ProviderState = "ready"
    shutdown: Behaviour = "ok"
    failure_message: str = "fixture initialization failed"
    describe_overrides: Mapping[str, Any] = field(default_factory=dict)
    results: tuple[Discovery, ...] = ()
    # When set, the provider pages: continuation "N" asks for pages[N], and the last page has no continuation.
    pages: tuple[tuple[Discovery, ...], ...] = ()
    categories: tuple[Category, ...] = ("general",)
    search_outcome: Outcome = "completed"
    search_issues: tuple[Issue, ...] = ()
    constraints: tuple[ConstraintDisposition, ...] = ()
    search_delay: float = 0.0
    search_raises: bool = False
    # Bytes the provider charges to the invocation's shared download budget before answering.
    download_charge: int = 0


@dataclass
class Calls:
    initialized: int = 0
    health: int = 0
    shut_down: int = 0
    searched: list[str] = field(default_factory=list)
    requests: list[SearchRequest] = field(default_factory=list)
    contexts: list[ProviderExecutionContext] = field(default_factory=list)
    charged: int = 0


FAILURE_DETAIL_TEXT = "fixture-secret-detail"


class FixtureSearchProvider:
    def __init__(self, provider_id: str, behaviour: FixtureBehaviour, calls: Calls) -> None:
        self.provider_id = provider_id
        self.behaviour = behaviour
        self.calls = calls

    def describe(self) -> ProviderDescription:
        values: dict[str, Any] = {
            "implementation_id": FIXTURE_IMPLEMENTATION,
            "family": "search",
            "contract_version": "1.0",
            "implementation_version": "0-test",
            "capabilities": (CapabilityDeclaration(capability="search.query", categories=self.behaviour.categories),),
            "supported_platforms": ("any",),
            "dependency_manifest_id": "fixture",
        }
        values.update(self.behaviour.describe_overrides)
        return ProviderDescription(**values)

    async def _act(self, behaviour: Behaviour) -> None:
        if behaviour == "raise":
            raise RuntimeError(FAILURE_DETAIL_TEXT)
        if behaviour == "hang":
            await asyncio.sleep(3600)

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        self.calls.initialized += 1
        await self._act(self.behaviour.initialize)
        if self.behaviour.initialize == "fail":
            issue = Issue(code="provider_unavailable", message=self.behaviour.failure_message)
            return ProviderResult(outcome="failed", value=None, issues=(issue,))
        return ProviderResult(outcome="completed", value=Health(state=self.behaviour.initial_state))

    async def health(self, context: LifecycleContext) -> Health:
        self.calls.health += 1
        await self._act(self.behaviour.health)
        return Health(state=self.behaviour.health_state)

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        self.calls.shut_down += 1
        await self._act(self.behaviour.shutdown)
        return ProviderResult(outcome="completed", value=None)

    async def search(self, request: SearchRequest, context: ProviderExecutionContext) -> ProviderResult[SearchResult]:
        self.calls.searched.append(request.query)
        self.calls.requests.append(request)
        self.calls.contexts.append(context)
        behaviour = self.behaviour
        if behaviour.search_delay:
            await asyncio.sleep(behaviour.search_delay)
        if behaviour.search_raises:
            raise RuntimeError(FAILURE_DETAIL_TEXT)
        if behaviour.download_charge:
            try:
                LEDGER.charge(context.budget_handle, behaviour.download_charge)
            except BudgetExhausted:
                issue = Issue(code="resource_limit", message="the download budget is exhausted")
                return ProviderResult(outcome="failed", value=None, issues=(issue,))
            self.calls.charged += behaviour.download_charge
        if behaviour.search_outcome in ("failed", "cancelled", "timed_out", "interrupted"):
            return ProviderResult(outcome=behaviour.search_outcome, value=None, issues=behaviour.search_issues)
        items, continuation = behaviour.results, None
        if behaviour.pages:
            index = int(request.continuation or "0")
            items = behaviour.pages[index]
            continuation = str(index + 1) if index + 1 < len(behaviour.pages) else None
        result = SearchResult(
            items=items,
            constraints=behaviour.constraints,
            observed_at="2026-11-27T00:00:00Z",
            continuation=continuation,
        )
        return ProviderResult(outcome=behaviour.search_outcome, value=result, issues=behaviour.search_issues)


class NoSearchMethod(FixtureSearchProvider):
    """Declares search.query but has no callable search method."""

    search = None  # type: ignore[assignment]


@dataclass
class FixtureSet:
    behaviours: dict[str, FixtureBehaviour] = field(default_factory=dict)
    calls: dict[str, Calls] = field(default_factory=dict)
    provider_class: type[FixtureSearchProvider] = FixtureSearchProvider
    manifest: Path = FIXTURE_MANIFEST

    def implementation(self) -> Implementation:
        def create(settings: InstanceSettings) -> FixtureSearchProvider:
            behaviour = self.behaviours.setdefault(settings.provider_id, FixtureBehaviour())
            calls = self.calls.setdefault(settings.provider_id, Calls())
            return self.provider_class(settings.provider_id, behaviour, calls)

        return Implementation(
            implementation_id=FIXTURE_IMPLEMENTATION, family="search", factory=create, manifest=self.manifest
        )


def fixture_config(*provider_ids: str, disabled: tuple[str, ...] = (), timeout_ms: int = 2000) -> dict[str, Any]:
    """A connected provider configuration routing search through fixture instances in order."""
    config = copy.deepcopy(connected_config())
    config["providers"] = {
        provider_id: {
            "family": "search",
            "implementation": FIXTURE_IMPLEMENTATION,
            "enabled": provider_id not in disabled,
            "network_scope": "public_web",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": timeout_ms},
            "search": {"deployment": "internal"},
        }
        for provider_id in provider_ids
    }
    config["routing"] = {family: [] for family in config["routing"]}
    config["routing"]["search"] = list(provider_ids)
    return config


# Retrieval

FIXTURE_RETRIEVAL_IMPLEMENTATION = "fixture_retrieval"
FIXTURE_RETRIEVAL_MANIFEST = Path(__file__).with_name("manifests") / "fixture_retrieval.json"
RetrievalBehaviour = Callable[[RetrievalRequest, ProviderExecutionContext], Awaitable[Any]]


class FixtureRetrievalProvider:
    """A retrieval provider whose ``retrieve`` is the test's own behaviour."""

    def __init__(self, provider_id: str, behaviour: RetrievalBehaviour) -> None:
        self.provider_id = provider_id
        self.behaviour = behaviour

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=FIXTURE_RETRIEVAL_IMPLEMENTATION,
            family="retrieval",
            contract_version="1.0",
            implementation_version="0-test",
            capabilities=(CapabilityDeclaration(capability="retrieval.http"),),
            supported_platforms=("any",),
            dependency_manifest_id="fixture_retrieval",
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        return ProviderResult(outcome="completed", value=Health(state="ready"))

    async def health(self, context: LifecycleContext) -> Health:
        return Health(state="ready")

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        return ProviderResult(outcome="completed", value=None)

    async def retrieve(self, request: RetrievalRequest, context: ProviderExecutionContext) -> Any:
        return await self.behaviour(request, context)


async def retrieval_providers(behaviours: Mapping[str, RetrievalBehaviour], *, timeout_ms: int = 2000) -> ProviderSet:
    """Running fixture retrieval instances, one per behaviour, routed in order."""

    def create(settings: InstanceSettings) -> FixtureRetrievalProvider:
        return FixtureRetrievalProvider(settings.provider_id, behaviours[settings.provider_id])

    registry = ImplementationRegistry(
        [
            Implementation(
                implementation_id=FIXTURE_RETRIEVAL_IMPLEMENTATION,
                family="retrieval",
                factory=create,
                manifest=FIXTURE_RETRIEVAL_MANIFEST,
            )
        ]
    )
    config = copy.deepcopy(connected_config())
    config["providers"] = {
        provider_id: {
            "family": "retrieval",
            "implementation": FIXTURE_RETRIEVAL_IMPLEMENTATION,
            "enabled": True,
            "network_scope": "public_web",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": timeout_ms},
        }
        for provider_id in behaviours
    }
    config["routing"] = {family: [] for family in config["routing"]}
    config["routing"]["retrieval"] = list(behaviours)
    return await ProviderSet.start(
        validate_provider_config(config, registry.specs()), registry, resolver=system_resolver
    )
