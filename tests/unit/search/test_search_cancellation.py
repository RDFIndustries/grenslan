"""Cancelling a search keeps the providers that already answered (EXECUTION-DESIGN.md E5, TC-050)."""

from __future__ import annotations

from typing import Any

import anyio
import pytest

from grenslan.service.execution import CancelReason, InvocationCancellation

from fixture_providers import FixtureBehaviour
from search_fixtures import d, searcher, urls

pytestmark = pytest.mark.gate("F-G11", "F-G18")


async def cancelled_after(search: Any, provider: str, reason: CancelReason) -> dict[str, Any]:
    cancellation = InvocationCancellation()
    envelope: dict[str, Any] = {}

    async def call() -> None:
        envelope.update(await search(cancellation=cancellation))

    async with anyio.create_task_group() as group:
        group.start_soon(call)
        with anyio.fail_after(5):
            while not search.calls[provider].contexts or (provider == "fast" and not search.calls["fast"].searched):
                await anyio.sleep(0.01)
            await anyio.sleep(0.05)
        cancellation.cancel(reason)
    return envelope


async def test_cancel_keeps_answered_providers() -> None:
    search = await searcher(
        {
            "fast": FixtureBehaviour(results=(d(1, "https://fast.example/a"),)),
            "slow": FixtureBehaviour(results=(d(1, "https://slow.example/a"),), search_delay=30),
        }
    )
    envelope = await cancelled_after(search, "fast", CancelReason.CANCELLED)
    assert envelope["status"] == "cancelled"
    assert urls(envelope) == ["https://fast.example/a"]
    assert "cancelled" in [issue["code"] for issue in envelope["issues"]]
    (slow,) = search.calls["slow"].contexts
    assert slow.cancellation.requested()


async def test_cancel_before_any_answer_has_no_result() -> None:
    search = await searcher({"slow": FixtureBehaviour(results=(d(1, "https://slow.example/a"),), search_delay=30)})
    envelope = await cancelled_after(search, "slow", CancelReason.CANCELLED)
    assert envelope["status"] == "cancelled"
    assert "result" not in envelope
    assert envelope["issues"]


async def test_shutdown_reason_maps_to_interrupted() -> None:
    search = await searcher(
        {
            "fast": FixtureBehaviour(results=(d(1, "https://fast.example/a"),)),
            "slow": FixtureBehaviour(results=(d(1, "https://slow.example/a"),), search_delay=30),
        }
    )
    envelope = await cancelled_after(search, "fast", CancelReason.SHUTDOWN)
    assert envelope["status"] == "interrupted"
    assert urls(envelope) == ["https://fast.example/a"]
    assert "interrupted" in [issue["code"] for issue in envelope["issues"]]
