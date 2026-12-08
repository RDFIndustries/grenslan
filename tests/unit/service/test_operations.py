"""Asynchronous search operations and the operation tools (TC-007, TC-044 to TC-046, TC-053, E3, E4)."""

from __future__ import annotations

import re
from typing import Any

import anyio
import pytest
from operation_fixtures import caller, harness

from grenslan.contracts.envelope import Status
from grenslan.service.dispatch import DispatchKind, Invocation, ToolOutcome
from grenslan.service.execution import CancelReason, cancellation_outcome

from fixture_providers import FixtureBehaviour
from search_fixtures import d

pytestmark = pytest.mark.gate("F-G18")

FAST = FixtureBehaviour(results=(d(1, "https://fast.example/a"),))
SLOW = FixtureBehaviour(results=(d(1, "https://slow.example/a"),), search_delay=30)
NOT_FOUND = {"code": "not_found", "message": "the operation does not exist or is not available to this caller"}


def without_request_id(envelope: dict) -> dict:  # type: ignore[type-arg]
    return {key: value for key, value in envelope.items() if key != "request_id"}


async def test_async_search_returns_accepted_with_snapshot() -> None:
    async with harness({"fast": FAST}) as h:
        result = await h.call("web_search", {"query": "q", "execution": {"mode": "async"}})
        envelope = result.envelope
        assert envelope is not None
        assert envelope["status"] == "accepted"
        assert envelope["effective_mode"] == "async"
        operation = envelope["operation"]
        assert operation["state"] in ("queued", "running")
        assert operation["results_available"] is False
        assert operation["tool_name"] == "web_search"
        assert re.fullmatch(r"op_[A-Za-z0-9_-]{43}", operation["operation_id"])


async def test_completed_operation_results() -> None:
    async with harness({"fast": FAST}) as h:
        operation_id = await h.start()
        status = await h.until_terminal(operation_id)
        assert status["status"] == "completed"
        assert status["result"]["operation"]["state"] == "completed"
        assert status["result"]["operation"]["results_available"] is True
        results = await h.results(operation_id)
        assert results["status"] == "completed"
        output = results["result"]["output"]
        assert output["tool_name"] == "web_search"
        assert [r["url"] for r in output["result"]["results"]] == ["https://fast.example/a"]
        assert results["result"]["operation_issues"] == []


async def test_status_reports_state_separately_from_call_outcome() -> None:
    failing = FixtureBehaviour(search_raises=True)
    async with harness({"broken": failing}) as h:
        operation_id = await h.start()
        status = await h.until_terminal(operation_id)
        assert status["status"] == "completed"
        assert status["result"]["operation"]["state"] == "failed"
        results = await h.results(operation_id)
        assert results["status"] == "completed"
        assert "output" not in results["result"]
        assert results["result"]["operation_issues"]


async def test_partial_operation_keeps_results() -> None:
    async with harness({"fast": FAST, "broken": FixtureBehaviour(search_raises=True)}) as h:
        operation_id = await h.start()
        status = await h.until_terminal(operation_id)
        assert status["result"]["operation"]["state"] == "partial"
        results = await h.results(operation_id)
        assert results["result"]["output"]["result"]["results"]


async def test_running_operation_has_no_output_and_reports_progress() -> None:
    async with harness({"fast": FAST, "slow": SLOW}) as h:
        operation_id = await h.start()
        with anyio.fail_after(5):
            while True:
                operation = (await h.status(operation_id))["result"]["operation"]
                if operation.get("progress", {}).get("processed") == 1:
                    break
                await anyio.sleep(0.01)
        assert operation["state"] == "running"
        assert operation["progress"] == {"unit": "providers", "processed": 1, "total": 2}
        results = await h.results(operation_id)
        assert "output" not in results["result"]
        assert results["result"]["operation"]["results_available"] is False
        await h.cancel(operation_id)


@pytest.mark.gate("F-G11")
async def test_cancel_running_is_requested_and_keeps_partial_results() -> None:
    async with harness({"fast": FAST, "slow": SLOW}) as h:
        operation_id = await h.start()
        with anyio.fail_after(5):
            while (await h.status(operation_id))["result"]["operation"].get("progress", {}).get("processed") != 1:
                await anyio.sleep(0.01)
        cancelled = await h.cancel(operation_id)
        assert cancelled["status"] == "completed"
        assert cancelled["result"]["disposition"] == "requested"
        status = await h.until_terminal(operation_id)
        assert status["result"]["operation"]["state"] == "cancelled"
        results = await h.results(operation_id)
        assert [r["url"] for r in results["result"]["output"]["result"]["results"]] == ["https://fast.example/a"]
        assert "cancelled" in [issue["code"] for issue in results["result"]["operation_issues"]]


@pytest.mark.gate("F-G11")
async def test_cancel_queued_is_immediate() -> None:
    async with harness({"slow": SLOW}, max_concurrent=1) as h:
        first = await h.start()
        queued = await h.start()
        assert (await h.status(queued))["result"]["operation"]["state"] == "queued"
        cancelled = await h.cancel(queued)
        assert cancelled["result"]["disposition"] == "requested"
        assert cancelled["result"]["operation"]["state"] == "cancelled"
        await h.cancel(first)
        await h.until_terminal(first)
        assert h.calls["slow"].searched == ["fixture query"]


async def test_cancel_terminal_is_already_terminal_and_idempotent() -> None:
    async with harness({"fast": FAST}) as h:
        operation_id = await h.start()
        await h.until_terminal(operation_id)
        for _ in range(2):
            again = await h.cancel(operation_id)
            assert again["result"]["disposition"] == "already_terminal"
            assert again["result"]["operation"]["state"] == "completed"


async def test_cancel_racing_completion_keeps_first_terminal_state() -> None:
    async with harness({"fast": FAST}) as h:
        operation_id = await h.start()
        await h.until_terminal(operation_id)
        record = h.store.find(operation_id, caller())
        assert record is not None
        h.store.finish(record, ToolOutcome(Status.FAILED, issues=[]))
        assert (await h.status(operation_id))["result"]["operation"]["state"] == "completed"


async def test_results_larger_than_requested_are_omitted() -> None:
    async with harness({"fast": FAST}) as h:
        operation_id = await h.start()
        await h.until_terminal(operation_id)
        results = await h.results(operation_id, max_output_bytes=10)
        assert results["status"] == "completed"
        assert results["result"]["omitted"] is True
        assert "output" not in results["result"]
        assert results["result"]["operation"]["state"] == "completed"
        assert "resource_limit" in [issue["code"] for issue in results["issues"]]


@pytest.mark.gate("F-G05")
async def test_foreign_unknown_and_expired_ids_are_identical() -> None:
    async with harness({"fast": FAST}) as h:
        mine = await h.start()
        await h.until_terminal(mine)
        expiring = await h.start()
        await h.until_terminal(expiring)
        other_agent = caller(agent="agent-2")
        answers = [
            await h.call("operation_status", {"operation_id": mine}, other_agent),
            await h.call("operation_status", {"operation_id": "op_" + "A" * 43}),
            await h.call("operation_results", {"operation_id": mine}, caller(application="app-b")),
            await h.call("operation_cancel", {"operation_id": mine}, caller(user="user-2")),
        ]
        h.clock.now += 10_000
        answers.append(await h.call("operation_status", {"operation_id": expiring}))
        for answer in answers:
            assert answer.kind is DispatchKind.NOT_FOUND
            assert answer.envelope is not None
            assert answer.envelope["status"] == "failed"
            assert answer.envelope["issues"] == [NOT_FOUND]
        assert len({str(sorted(without_request_id(a.envelope).items())) for a in answers if a.envelope}) == 1


@pytest.mark.gate("F-G05")
async def test_lost_originating_tool_permission_hides_operation() -> None:
    async with harness({"fast": FAST}) as h:
        operation_id = await h.start()
        await h.until_terminal(operation_id)
        narrowed = caller()
        narrowed = type(narrowed)(
            application_id=narrowed.application_id,
            user_id=narrowed.user_id,
            agent_id=narrowed.agent_id,
            instance_id=None,
            permissions=frozenset({"operation_status", "operation_results", "operation_cancel"}),
        )
        answer = await h.call("operation_results", {"operation_id": operation_id}, narrowed)
        assert answer.kind is DispatchKind.NOT_FOUND


@pytest.mark.gate("F-G11")
async def test_operation_bounds_refuse_with_resource_limit() -> None:
    async with harness({"slow": SLOW}, max_operations=2, max_operations_per_application=1) as h:
        await h.start()
        refused = await h.call("web_search", {"query": "q", "execution": {"mode": "async"}})
        assert refused.kind is DispatchKind.RATE_LIMITED
        assert refused.envelope is not None
        assert refused.envelope["issues"][0]["code"] == "resource_limit"
        other = await h.envelope("web_search", {"query": "q", "execution": {"mode": "async"}}, caller("app-b"))
        assert other["status"] == "accepted"
        third = await h.call("web_search", {"query": "q", "execution": {"mode": "async"}}, caller("app-c"))
        assert third.kind is DispatchKind.RATE_LIMITED


async def test_queued_operation_times_out_at_its_deadline() -> None:
    async with harness({"slow": SLOW}, max_concurrent=1) as h:
        first = await h.start()
        queued = await h.start(execution={"mode": "async", "timeout_ms": 500})
        h.clock.now += 1
        h.store.expire()
        status = await h.status(queued)
        assert status["result"]["operation"]["state"] == "timed_out"
        await h.cancel(first)


async def test_sync_mode_is_unchanged() -> None:
    async with harness({"fast": FAST}) as h:
        envelope = await h.envelope("web_search", {"query": "q"})
        assert envelope["status"] == "completed"
        assert envelope["effective_mode"] == "sync"


@pytest.mark.parametrize("tool", ["operation_status", "operation_results", "operation_cancel"])
async def test_operation_tools_have_no_async_mode(tool: str) -> None:
    async with harness({"fast": FAST}) as h:
        answer = await h.call(tool, {"operation_id": "op_x", "execution": {"mode": "async"}})
        assert answer.kind is DispatchKind.INVALID_REQUEST


async def test_running_operation_stops_at_its_deadline_like_a_sync_call() -> None:
    async with harness({"fast": FAST, "slow": SLOW}) as h:
        operation_id = await h.start(execution={"mode": "async", "timeout_ms": 300})
        status = await h.until_terminal(operation_id)
        assert status["result"]["operation"]["state"] == "partial"
        results = await h.results(operation_id)
        assert [r["url"] for r in results["result"]["output"]["result"]["results"]] == ["https://fast.example/a"]
        assert "timeout" in [issue["code"] for issue in results["result"]["operation_issues"]]


async def test_work_overrunning_its_deadline_is_told_to_stop_and_timed_out() -> None:
    async def overrun(invocation: Invocation) -> ToolOutcome:
        await invocation.cancellation.wait()
        reason = invocation.cancellation.reason
        assert reason is CancelReason.TIMEOUT
        status, issue = cancellation_outcome(reason)
        return ToolOutcome(status, issues=[issue])

    async with harness({"fast": FAST}, cancel_grace_ms=50) as h:
        invocation = Invocation("req_x", "web_search", {"query": "q", "execution": {"timeout_ms": 50}}, caller())
        snapshot = h.store.submit("web_search", invocation, None, overrun)
        status = await h.until_terminal(snapshot["operation_id"])
        assert status["result"]["operation"]["state"] == "timed_out"


async def test_submitting_does_not_measure_stored_results_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from grenslan.service import operations

    async with harness({"fast": FAST}) as h:
        for _ in range(3):
            await h.until_terminal(await h.start())
        measured: list[object] = []
        original = operations.result_bytes

        def counting(result: Any) -> int:
            measured.append(result)
            return original(result)

        monkeypatch.setattr(operations, "result_bytes", counting)
        await h.start()
    assert measured == []


async def test_an_operation_granted_after_its_deadline_ends_timed_out_without_running() -> None:
    slow = FixtureBehaviour(results=(d(1, "https://slow.example/a"),), search_delay=30)
    async with harness({"slow": slow}, max_concurrent=1) as h:
        holder = await h.start(query="holder")
        queued = await h.start(query="queued")
        records = {record.operation_id: record for record in h.store.live()}
        assert records[queued].state == "queued"
        h.clock.now += 60
        h.store.cancel(records[holder])
        with anyio.fail_after(5):
            while records[queued].state == "queued":
                await anyio.sleep(0.01)
        assert records[queued].state == "timed_out"
        assert h.calls["slow"].searched == ["holder"]


async def test_an_async_result_that_breaks_the_output_schema_is_stored_as_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from grenslan.search.web_search import WebSearchHandler

    async def invalid(self: WebSearchHandler, invocation: Invocation) -> ToolOutcome:
        return ToolOutcome(Status.COMPLETED, result={"not": "a search result"})

    monkeypatch.setattr(WebSearchHandler, "__call__", invalid)
    async with harness({"fast": FAST}) as h:
        operation_id = await h.start()
        status = await h.until_terminal(operation_id)
        assert status["result"]["operation"]["state"] == "failed"
        assert status["result"]["operation"]["results_available"] is False
        results = await h.results(operation_id)
        assert results["status"] == "completed"
        assert [issue["code"] for issue in results["result"]["operation_issues"]] == ["internal_error"]


async def test_cancel_while_the_work_is_completing_reports_the_work_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    from grenslan.search.web_search import WebSearchHandler

    result = {"results": [], "constraints": [], "ranking": "provider_order", "freshness": "default"}

    async def finishes_on_signal(self: WebSearchHandler, invocation: Invocation) -> ToolOutcome:
        await invocation.cancellation.wait()
        return ToolOutcome(Status.COMPLETED, result=result)

    monkeypatch.setattr(WebSearchHandler, "__call__", finishes_on_signal)
    async with harness({"fast": FAST}) as h:
        operation_id = await h.start()
        with anyio.fail_after(5):
            while (await h.status(operation_id))["result"]["operation"]["state"] != "running":
                await anyio.sleep(0.01)
        first = await h.cancel(operation_id)
        assert first["result"]["disposition"] == "requested"
        final = await h.until_terminal(operation_id)
        assert final["result"]["operation"]["state"] == "completed"
        again = await h.cancel(operation_id)
        assert again["result"]["disposition"] == "already_terminal"
        assert again["result"]["operation"]["state"] == "completed"


async def test_a_submit_during_shutdown_is_unavailable_even_when_the_store_is_full() -> None:
    slow = FixtureBehaviour(results=(d(1, "https://slow.example/a"),), search_delay=30)
    async with harness({"slow": slow}, max_operations=1, max_operations_per_application=1) as h:
        await h.start()
        h.admission.close()
        refused = await h.call("web_search", {"query": "q", "execution": {"mode": "async"}})
        assert refused.kind is DispatchKind.UNAVAILABLE
        assert refused.envelope is not None
        assert [issue["code"] for issue in refused.envelope["issues"]] == ["provider_unavailable"]


async def test_an_operation_runs_with_the_principal_that_started_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Work that publishes artifacts or opens browser sessions holds them for the operation's own principal."""
    from grenslan.search.web_search import WebSearchHandler

    seen: list[object] = []
    original = WebSearchHandler.__call__

    async def recording(self: WebSearchHandler, invocation: Invocation) -> ToolOutcome:
        seen.append(invocation.principal)
        return await original(self, invocation)

    monkeypatch.setattr(WebSearchHandler, "__call__", recording)
    principal = object()
    async with harness({"fast": FAST}) as h:
        operation_id = await h.start(principal=principal)
        await h.until_terminal(operation_id)
    assert seen == [principal]
