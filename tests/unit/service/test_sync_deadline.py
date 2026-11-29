"""A synchronous work call's deadline is fixed on arrival and covers its wait for a slot (EXECUTION-DESIGN.md E1)."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import anyio
import pytest

from grenslan.contracts.envelope import Issue, Status
from grenslan.contracts.registry import ToolRegistry
from grenslan.service.admission import Admission
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, Invocation, ToolDispatcher, ToolOutcome
from grenslan.service.profiles import profile_tools

pytestmark = pytest.mark.gate("F-G11", "F-G18")

SEARCH_RESULT = {"results": [], "constraints": [], "ranking": "provider_order", "freshness": "default"}
CONTEXT = InvocationContext(
    application_id="app", user_id="user", agent_id="agent", instance_id=None, permissions=frozenset({"web_search"})
)


@dataclass
class Recording:
    calls: list[tuple[float, Invocation]] = field(default_factory=list)

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        self.calls.append((time.monotonic(), invocation))
        return ToolOutcome(Status.COMPLETED, result=SEARCH_RESULT)


def dispatcher(handler: Recording, admission: Admission, *, work_timeout: float | None = None) -> ToolDispatcher:
    return ToolDispatcher(
        ToolRegistry.load(),
        handlers={"web_search": handler},
        policy=type("Allow", (), {"permits": lambda self, context, tool: True})(),
        profile=profile_tools("full"),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
        cancel_grace_seconds=0.5,
        admission=admission,
        max_wait_seconds=5.0,
        work_timeout_seconds=work_timeout,
    )


async def holding(admission: Admission, seconds: float, entered: anyio.Event) -> None:
    async with admission.slot("other", wait_seconds=1):
        entered.set()
        await anyio.sleep(seconds)


async def test_a_wait_that_reaches_the_callers_deadline_is_timed_out() -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=4)
    handler = Recording()
    dispatch = dispatcher(handler, admission)
    async with anyio.create_task_group() as group:
        entered = anyio.Event()
        group.start_soon(holding, admission, 2.0, entered)
        await entered.wait()
        started = time.monotonic()
        result = await dispatch.invoke("web_search", {"query": "q", "execution": {"timeout_ms": 200}}, CONTEXT)
        elapsed = time.monotonic() - started
        group.cancel_scope.cancel()
    assert result.envelope is not None
    assert result.envelope["status"] == "timed_out"
    assert [issue["code"] for issue in result.envelope["issues"]] == ["timeout"]
    assert elapsed < 1.0
    assert handler.calls == []


async def test_time_spent_waiting_counts_against_the_requested_timeout() -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=4)
    handler = Recording()
    dispatch = dispatcher(handler, admission)
    async with anyio.create_task_group() as group:
        entered = anyio.Event()
        group.start_soon(holding, admission, 0.3, entered)
        await entered.wait()
        arrived = time.monotonic()
        await dispatch.invoke("web_search", {"query": "q", "execution": {"timeout_ms": 1000}}, CONTEXT)
    ((ran_at, invocation),) = handler.calls
    assert ran_at - arrived >= 0.25
    assert invocation.deadline is not None
    assert invocation.deadline <= arrived + 1.0 + 0.05


async def test_the_operators_timeout_bounds_a_call_that_names_none() -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=4)
    handler = Recording()
    dispatch = dispatcher(handler, admission, work_timeout=2.0)
    arrived = time.monotonic()
    await dispatch.invoke("web_search", {"query": "q"}, CONTEXT)
    ((_, invocation),) = handler.calls
    assert invocation.deadline is not None
    assert arrived + 1.9 <= invocation.deadline <= arrived + 2.0 + 0.05
