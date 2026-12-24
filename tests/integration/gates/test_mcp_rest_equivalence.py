"""MCP and REST give the same results for the same deterministic fixtures (T-481, T-482, T-496).

Each call goes through the independent client once over REST and once over
MCP. After removing what legitimately differs per call (request IDs,
operation IDs and times), the envelopes must be equal: the two interfaces are
two transports for one set of application semantics.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from deployment_fixtures import Deployment

from independent_client import IndependentClient, normalized
from independent_fixtures import client, service

pytestmark = [pytest.mark.integration, pytest.mark.gate("F-G02")]
__all__ = ["service"]


def differences(left: Any, right: Any, path: str = "") -> list[str]:
    """Where two JSON values differ, as paths, so a failure names the field rather than the whole envelope."""
    if isinstance(left, dict) and isinstance(right, dict):
        return [
            d
            for key in sorted(set(left) | set(right))
            for d in differences(left.get(key), right.get(key), f"{path}/{key}")
        ]
    if isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
        return [
            d for index, pair in enumerate(zip(left, right, strict=True)) for d in differences(*pair, f"{path}/{index}")
        ]
    return [] if left == right else [f"{path}: {left!r} != {right!r}"]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("web_search", {"query": "grenslan"}),
        ("web_search", {"query": "grenslan", "max_results": 1}),
        ("image_search", {"query": "grenslan"}),
        ("capabilities_get", {}),
    ],
)
async def test_search_results_are_equivalent_over_mcp_and_rest(
    service: Deployment, tool: str, arguments: dict[str, Any]
) -> None:
    async with client(service) as consumer:
        status, over_rest = await consumer.rest(tool, arguments)
        over_mcp = await consumer.mcp(tool, arguments)
    assert status == 200
    assert over_rest["status"] in ("completed", "partial")
    assert differences(normalized(over_rest), normalized(over_mcp)) == []


async def test_a_continuation_continues_the_same_way_over_mcp_and_rest(service: Deployment) -> None:
    """Each interface's cursor works on that interface and leads to the same next page."""
    first = {"query": "grenslan", "max_results": 1}
    async with client(service) as consumer:
        _, page_rest = await consumer.rest("web_search", first)
        page_mcp = await consumer.mcp("web_search", first)
        cursors = (page_rest["result"]["continuation"], page_mcp["result"]["continuation"])
        assert cursors[0] != cursors[1]
        _, next_rest = await consumer.rest("web_search", {**first, "cursor": cursors[0]})
        next_mcp = await consumer.mcp("web_search", {**first, "cursor": cursors[1]})
    assert next_rest["status"] in ("completed", "partial")
    assert next_rest["result"]["results"] != page_rest["result"]["results"]
    assert differences(normalized(next_rest), normalized(next_mcp)) == []


async def finished(consumer: IndependentClient, operation_id: str, *, over_mcp: bool) -> dict[str, Any]:
    arguments = {"operation_id": operation_id}
    for _ in range(200):
        if over_mcp:
            status = await consumer.mcp("operation_status", arguments)
        else:
            _, status = await consumer.rest("operation_status", arguments)
        if status["result"]["operation"]["state"] not in ("queued", "running"):
            break
        await asyncio.sleep(0.02)
    if over_mcp:
        return await consumer.mcp("operation_results", arguments)
    _, results = await consumer.rest("operation_results", arguments)
    return results


async def test_an_async_operation_is_equivalent_over_mcp_and_rest(service: Deployment) -> None:
    arguments = {"query": "grenslan", "execution": {"mode": "async"}}
    async with client(service) as consumer:
        status, accepted_rest = await consumer.rest("web_search", arguments)
        accepted_mcp = await consumer.mcp("web_search", arguments)
        assert status == 202
        assert differences(normalized(accepted_rest), normalized(accepted_mcp)) == []
        assert accepted_rest["operation"]["operation_id"] != accepted_mcp["operation"]["operation_id"]
        over_rest = await finished(consumer, accepted_rest["operation"]["operation_id"], over_mcp=False)
        over_mcp = await finished(consumer, accepted_mcp["operation"]["operation_id"], over_mcp=True)
    assert over_rest["status"] == "completed"
    assert differences(normalized(over_rest), normalized(over_mcp)) == []
