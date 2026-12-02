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


SESSION_RESULT = {"session": {"browser_session_id": "bs_1", "state": "open", "expires_at": "2026-12-01T00:10:00Z"}}
SESSION_CONTEXT = InvocationContext(
    application_id="app",
    user_id="user",
    agent_id="agent",
    instance_id=None,
    permissions=frozenset({"browser_session_create"}),
)


@dataclass
class SessionHandler:
    """Records each call; with ``hold`` set, runs until the dispatcher's grace bound cuts it off."""

    hold: bool = False
    started: anyio.Event = field(default_factory=anyio.Event)
    calls: list[tuple[float, Invocation]] = field(default_factory=list)

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        self.calls.append((time.monotonic(), invocation))
        self.started.set()
        if self.hold:
            await anyio.sleep(3600)
            raise AssertionError("not reached")
        return ToolOutcome(Status.COMPLETED, result=SESSION_RESULT)


def session_dispatcher(
    handler: SessionHandler, admission: Admission | None, *, work_timeout: float | None = None
) -> ToolDispatcher:
    return ToolDispatcher(
        ToolRegistry.load(),
        handlers={"browser_session_create": handler},
        policy=type("Allow", (), {"permits": lambda self, context, tool: True})(),
        profile=profile_tools("full"),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
        cancel_grace_seconds=0.2,
        admission=admission,
        max_wait_seconds=5.0,
        work_timeout_seconds=work_timeout,
        admitted_sync=frozenset({"browser_session_create"}),
    )


async def test_admitted_sync_tool_waits_for_an_admission_slot() -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=4)
    handler = SessionHandler()
    dispatch = session_dispatcher(handler, admission)
    async with anyio.create_task_group() as group:
        entered = anyio.Event()
        group.start_soon(holding, admission, 0.3, entered)
        await entered.wait()
        arrived = time.monotonic()
        result = await dispatch.invoke("browser_session_create", {}, SESSION_CONTEXT)
    ((ran_at, _),) = handler.calls
    assert ran_at - arrived >= 0.25
    assert result.envelope is not None
    assert result.envelope["status"] == "completed"
    assert admission.running() == 0


async def test_admitted_sync_tool_gets_a_deadline_from_timeout_ms() -> None:
    handler = SessionHandler()
    dispatch = session_dispatcher(handler, Admission(max_concurrent=1, max_per_application=1, max_waiting=4))
    arrived = time.monotonic()
    result = await dispatch.invoke("browser_session_create", {"execution": {"timeout_ms": 1000}}, SESSION_CONTEXT)
    assert result.envelope is not None
    assert result.envelope["status"] == "completed"
    ((_, invocation),) = handler.calls
    assert invocation.deadline is not None
    assert arrived < invocation.deadline <= arrived + 1.0 + 0.05


async def test_admitted_sync_tool_is_interrupted_at_drain() -> None:
    handler = SessionHandler(hold=True)
    dispatch = session_dispatcher(handler, None)
    envelope: dict[str, Any] = {}

    async def call() -> None:
        result = await dispatch.invoke("browser_session_create", {}, SESSION_CONTEXT)
        envelope.update(result.envelope or {})

    async with anyio.create_task_group() as group:
        group.start_soon(call)
        await handler.started.wait()
        dispatch.interrupt_running()
    assert envelope["status"] == "interrupted"
    assert [issue["code"] for issue in envelope["issues"]] == ["interrupted"]
    assert await dispatch.drained(1.0)


async def test_a_sync_tool_that_is_not_admitted_is_not_tracked_as_work() -> None:
    handler = SessionHandler()
    dispatch = ToolDispatcher(
        ToolRegistry.load(),
        handlers={"browser_session_create": handler},
        policy=type("Allow", (), {"permits": lambda self, context, tool: True})(),
        profile=profile_tools("full"),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
        cancel_grace_seconds=0.2,
        admission=None,
        max_wait_seconds=5.0,
        work_timeout_seconds=2.0,
    )
    await dispatch.invoke("browser_session_create", {"execution": {"timeout_ms": 1000}}, SESSION_CONTEXT)
    ((_, invocation),) = handler.calls
    assert invocation.deadline is None
