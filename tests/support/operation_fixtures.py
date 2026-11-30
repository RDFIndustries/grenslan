"""A dispatcher with a running operation store over fixture search providers, for operation tests."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import anyio

from grenslan.config.provider_config import validate_provider_config
from grenslan.config.service_config import ExecutionSettings
from grenslan.network.backend import system_resolver
from grenslan.providers.registry import ImplementationRegistry
from grenslan.providers.runtime import ProviderSet
from grenslan.search.web_search import WebSearchHandler
from grenslan.service.admission import Admission
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, DispatchResult, ToolDispatcher
from grenslan.service.operation_tools import OperationCancelHandler, OperationResultsHandler, OperationStatusHandler
from grenslan.service.operations import OperationStore, Reach

from fixture_providers import Calls, FixtureBehaviour, FixtureSet, fixture_config
from search_fixtures import REGISTRY
from service_fixtures import EXECUTION

OPERATION_TOOLS = ("operation_status", "operation_results", "operation_cancel")


def caller(application: str = "app-a", agent: str | None = "agent-1", user: str | None = "user-1") -> InvocationContext:
    return InvocationContext(
        application_id=application,
        user_id=user,
        agent_id=agent,
        instance_id=None,
        permissions=frozenset({"web_search", *OPERATION_TOOLS}),
    )


class Permitted:
    def permits(self, context: InvocationContext, tool: str) -> bool:
        return tool in context.permissions


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Harness:
    dispatcher: ToolDispatcher
    store: OperationStore
    admission: Admission
    calls: dict[str, Calls]
    clock: Clock
    wall: Clock

    async def call(
        self,
        tool: str,
        arguments: dict[str, Any],
        context: InvocationContext | None = None,
        principal: object | None = None,
    ) -> DispatchResult:
        return await self.dispatcher.invoke(tool, arguments, context or caller(), principal=principal)

    async def envelope(
        self, tool: str, arguments: dict[str, Any], context: InvocationContext | None = None
    ) -> dict[str, Any]:
        result = await self.call(tool, arguments, context)
        assert result.envelope is not None
        return result.envelope

    async def start(
        self, context: InvocationContext | None = None, principal: object | None = None, **arguments: Any
    ) -> str:
        arguments = {"query": "fixture query", "execution": {"mode": "async"}, **arguments}
        result = await self.call("web_search", arguments, context, principal)
        envelope = result.envelope
        assert envelope is not None
        assert envelope["status"] == "accepted", envelope
        return str(envelope["operation"]["operation_id"])

    async def status(self, operation_id: str, context: InvocationContext | None = None) -> dict[str, Any]:
        return await self.envelope("operation_status", {"operation_id": operation_id}, context)

    async def results(
        self, operation_id: str, context: InvocationContext | None = None, **extra: Any
    ) -> dict[str, Any]:
        return await self.envelope("operation_results", {"operation_id": operation_id, **extra}, context)

    async def cancel(self, operation_id: str, context: InvocationContext | None = None) -> dict[str, Any]:
        return await self.envelope("operation_cancel", {"operation_id": operation_id}, context)

    async def until_terminal(self, operation_id: str, context: InvocationContext | None = None) -> dict[str, Any]:
        with anyio.fail_after(10):
            while True:
                envelope = await self.status(operation_id, context)
                state = envelope["result"]["operation"]["state"]
                if state not in ("queued", "running"):
                    return envelope
                await anyio.sleep(0.01)


@contextlib.asynccontextmanager
async def harness(
    behaviours: dict[str, FixtureBehaviour],
    *,
    max_concurrent: int = 4,
    timeout_ms: int = 2000,
    reach: Reach | None = None,
    **execution: int,
) -> AsyncIterator[Harness]:
    fixtures = FixtureSet(behaviours=dict(behaviours))
    registry = ImplementationRegistry([fixtures.implementation()])
    config = validate_provider_config(fixture_config(*behaviours, timeout_ms=timeout_ms), registry.specs())
    providers = await ProviderSet.start(config, registry, resolver=system_resolver)
    clock, wall = Clock(), Clock()
    settings = ExecutionSettings(**{**EXECUTION, **execution})
    admission = Admission(
        max_concurrent=max_concurrent,
        max_per_application=min(max_concurrent, settings.max_concurrent_per_application),
        max_waiting=settings.max_waiting,
    )
    policy = Permitted()
    store = OperationStore(
        settings,
        admission,
        policy=policy,
        work_timeout_seconds=timeout_ms / 1000,
        max_output_bytes=int(config.data["limits"]["max_output_bytes"]),
        reach=reach,
        clock=clock,
        wall=wall,
    )
    search = WebSearchHandler(providers=providers, limits=config.data["limits"], cache=config.data["cache"])
    dispatcher = ToolDispatcher(
        REGISTRY,
        handlers={
            "web_search": search,
            "operation_status": OperationStatusHandler(store),
            "operation_results": OperationResultsHandler(store),
            "operation_cancel": OperationCancelHandler(store),
        },
        policy=policy,
        profile=frozenset({"web_search", *OPERATION_TOOLS}),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
        cancel_grace_seconds=0.5,
        admission=admission,
        max_wait_seconds=1.0,
        operations=store,
    )
    try:
        async with anyio.create_task_group() as group:
            await group.start(store.run)
            yield Harness(dispatcher, store, admission, fixtures.calls, clock, wall)
            group.cancel_scope.cancel()
    finally:
        await providers.shutdown()
