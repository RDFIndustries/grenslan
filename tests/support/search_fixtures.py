"""A web_search harness over the real dispatcher and ProviderSet with fixture providers.

Every envelope it returns has passed the canonical output schema, because the
dispatcher validates it.
"""

from __future__ import annotations

import time
from typing import Any

from grenslan.config.provider_config import validate_provider_config
from grenslan.contracts.registry import ToolRegistry
from grenslan.network.backend import system_resolver
from grenslan.providers.contract import Discovery
from grenslan.providers.registry import ImplementationRegistry
from grenslan.providers.runtime import ProviderSet
from grenslan.search.image_search import ImageSearchHandler
from grenslan.search.urls import UrlCleaner
from grenslan.search.web_search import WebSearchHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, DispatchKind, ToolDispatcher
from grenslan.service.execution import InvocationCancellation

from fixture_providers import Calls, FixtureBehaviour, FixtureSet, fixture_config

REGISTRY = ToolRegistry.load()
CALLER = InvocationContext(
    application_id="app-a",
    user_id="u1",
    agent_id=None,
    instance_id=None,
    permissions=frozenset({"web_search", "image_search"}),
)


class Granted:
    def permits(self, context: InvocationContext, tool: str) -> bool:
        return tool in context.permissions


def d(rank: int, url: str, **fields: Any) -> Discovery:
    return Discovery(original_rank=rank, url=url, **fields)


class Clock:
    """Monotonic time that a test can move forward."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.offset


HANDLERS: dict[str, type[WebSearchHandler]] = {"web_search": WebSearchHandler, "image_search": ImageSearchHandler}


class Search:
    def __init__(
        self,
        providers: ProviderSet,
        fixtures: FixtureSet,
        limits: dict[str, int],
        cache: dict[str, Any],
        tool: str = "web_search",
        cleaner: UrlCleaner | None = None,
        retriever: Any = None,
    ) -> None:
        self.clock = Clock()
        self.tool = tool
        extra = {"retriever": retriever} if retriever is not None else {}
        handler = HANDLERS[tool](
            providers=providers, limits=limits, cache=cache, clock=self.clock, cleaner=cleaner, **extra
        )
        self.calls: dict[str, Calls] = fixtures.calls
        self.dispatcher = ToolDispatcher(
            REGISTRY,
            handlers={tool: handler},
            policy=Granted(),
            profile=frozenset({tool}),
            max_request_bytes=65536,
            argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
            cancel_grace_seconds=0.5,
            admission=None,
            max_wait_seconds=1.0,
        )

    async def __call__(
        self,
        caller: InvocationContext = CALLER,
        cancellation: InvocationCancellation | None = None,
        **arguments: Any,
    ) -> dict[str, Any]:
        result = await self.dispatcher.invoke(
            self.tool,
            {"query": "fixture query", **arguments},
            caller,
            cancellation=cancellation,
            principal="principal-a",
        )
        assert result.envelope is not None
        if result.kind is DispatchKind.OUTCOME:
            assert result.envelope["status"] != "failed" or result.envelope["issues"]
        return result.envelope


async def searcher(
    behaviours: dict[str, FixtureBehaviour],
    *,
    disabled: tuple[str, ...] = (),
    timeout_ms: int = 2000,
    cache: dict[str, Any] | None = None,
    tool: str = "web_search",
    cleaner: UrlCleaner | None = None,
    retriever: Any = None,
    **limits: int,
) -> Search:
    fixtures = FixtureSet(behaviours=dict(behaviours))
    registry = ImplementationRegistry([fixtures.implementation()])
    config = validate_provider_config(
        fixture_config(*behaviours, disabled=disabled, timeout_ms=timeout_ms), registry.specs()
    )
    providers = await ProviderSet.start(config, registry, resolver=system_resolver)
    limits = {**config.data["limits"], **limits}
    return Search(providers, fixtures, limits, {**config.data["cache"], **(cache or {})}, tool, cleaner, retriever)


def urls(envelope: dict[str, Any]) -> list[str]:
    return [item["url"] for item in envelope["result"]["results"]]
