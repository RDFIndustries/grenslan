"""A web_search harness over the real dispatcher and ProviderSet with fixture providers.

Every envelope it returns has passed the canonical output schema, because the
dispatcher validates it.
"""

from __future__ import annotations

import time
from typing import Any

from grenslan.config.provider_config import validate_provider_config
from grenslan.contracts.registry import ToolRegistry
from grenslan.providers.contract import Discovery
from grenslan.providers.registry import ImplementationRegistry
from grenslan.providers.runtime import ProviderSet
from grenslan.search.web_search import WebSearchHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, DispatchKind, ToolDispatcher

from fixture_providers import Calls, FixtureBehaviour, FixtureSet, fixture_config

REGISTRY = ToolRegistry.load()
CALLER = InvocationContext(
    application_id="app-a", user_id="u1", agent_id=None, instance_id=None, permissions=frozenset({"web_search"})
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


class Search:
    def __init__(
        self, providers: ProviderSet, fixtures: FixtureSet, limits: dict[str, int], cache: dict[str, Any]
    ) -> None:
        self.clock = Clock()
        handler = WebSearchHandler(providers=providers, limits=limits, cache=cache, clock=self.clock)
        self.calls: dict[str, Calls] = fixtures.calls
        self.dispatcher = ToolDispatcher(
            REGISTRY,
            handlers={"web_search": handler},
            policy=Granted(),
            profile=frozenset({"web_search"}),
            max_request_bytes=65536,
            argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
        )

    async def __call__(self, caller: InvocationContext = CALLER, **arguments: Any) -> dict[str, Any]:
        result = await self.dispatcher.invoke("web_search", {"query": "fixture query", **arguments}, caller)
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
    **limits: int,
) -> Search:
    fixtures = FixtureSet(behaviours=dict(behaviours))
    registry = ImplementationRegistry([fixtures.implementation()])
    config = validate_provider_config(
        fixture_config(*behaviours, disabled=disabled, timeout_ms=timeout_ms), registry.specs()
    )
    providers = await ProviderSet.start(config, registry)
    return Search(providers, fixtures, {**config.data["limits"], **limits}, {**config.data["cache"], **(cache or {})})


def urls(envelope: dict[str, Any]) -> list[str]:
    return [item["url"] for item in envelope["result"]["results"]]
