"""Invocation cancellation and its hard bound (EXECUTION-DESIGN.md E5)."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

import anyio
import pytest

from grenslan.contracts.envelope import Issue, Status
from grenslan.contracts.registry import ToolRegistry
from grenslan.service.admission import Admission
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, Invocation, ToolDispatcher, ToolOutcome
from grenslan.service.execution import CancelReason, InvocationCancellation, cancellation_outcome
from grenslan.service.profiles import profile_tools

pytestmark = pytest.mark.gate("F-G11", "F-G18")

CONTEXT = InvocationContext(application_id="app-a", user_id=None, agent_id=None, instance_id=None)


class Stubborn:
    """Never checks its cancellation; only cancelling its scope stops it."""

    def __init__(self) -> None:
        self.started = anyio.Event()

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        self.started.set()
        await anyio.sleep(3600)
        raise AssertionError("not reached")


def dispatcher(handler: Any, grace: float = 0.2, admission: Admission | None = None) -> ToolDispatcher:
    return ToolDispatcher(
        ToolRegistry.load(),
        handlers={"web_search": handler},
        policy=type("All", (), {"permits": lambda self, context, tool: True})(),
        profile=profile_tools("full"),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
        cancel_grace_seconds=grace,
        admission=admission,
        max_wait_seconds=1.0,
    )


def test_first_reason_wins() -> None:
    cancellation = InvocationCancellation()
    assert not cancellation.requested()
    cancellation.cancel(CancelReason.DISCONNECTED)
    cancellation.cancel(CancelReason.SHUTDOWN)
    assert cancellation.requested()
    assert cancellation.reason is CancelReason.DISCONNECTED


@pytest.mark.parametrize(
    ("reason", "status", "code"),
    [
        (CancelReason.CANCELLED, Status.CANCELLED, "cancelled"),
        (CancelReason.DISCONNECTED, Status.CANCELLED, "cancelled"),
        (CancelReason.SHUTDOWN, Status.INTERRUPTED, "interrupted"),
        (CancelReason.TIMEOUT, Status.TIMED_OUT, "timeout"),
    ],
)
def test_reasons_map_to_outcomes(reason: CancelReason, status: Status, code: str) -> None:
    mapped, issue = cancellation_outcome(reason)
    assert mapped is status
    assert issue.code == code
    assert issue.retryable is True


async def test_hard_bound_when_handler_ignores_cancellation() -> None:
    handler = Stubborn()
    cancellation = InvocationCancellation()
    started = time.monotonic()
    result: dict[str, Any] = {}

    async def call() -> None:
        outcome = await dispatcher(handler).invoke("web_search", {"query": "q"}, CONTEXT, cancellation=cancellation)
        result.update(outcome.envelope or {})

    async with anyio.create_task_group() as group:
        group.start_soon(call)
        await handler.started.wait()
        cancellation.cancel(CancelReason.CANCELLED)
    assert time.monotonic() - started < 1.5
    assert result["status"] == "cancelled"
    assert "result" not in result
    assert [issue["code"] for issue in result["issues"]] == ["cancelled"]


async def test_shutdown_hard_bound_is_interrupted() -> None:
    handler = Stubborn()
    cancellation = InvocationCancellation()
    result: dict[str, Any] = {}

    async def call() -> None:
        outcome = await dispatcher(handler).invoke("web_search", {"query": "q"}, CONTEXT, cancellation=cancellation)
        result.update(outcome.envelope or {})

    async with anyio.create_task_group() as group:
        group.start_soon(call)
        await handler.started.wait()
        cancellation.cancel(CancelReason.SHUTDOWN)
    assert result["status"] == "interrupted"


async def test_hard_bound_frees_the_admission_slot() -> None:
    handler = Stubborn()
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=1)
    cancellation = InvocationCancellation()
    result: dict[str, Any] = {}

    async def call() -> None:
        outcome = await dispatcher(handler, admission=admission).invoke(
            "web_search", {"query": "q"}, CONTEXT, cancellation=cancellation
        )
        result.update(outcome.envelope or {})

    async with anyio.create_task_group() as group:
        group.start_soon(call)
        await handler.started.wait()
        assert admission.running() == 1
        cancellation.cancel(CancelReason.CANCELLED)
    assert result["status"] == "cancelled"
    assert admission.running() == 0
