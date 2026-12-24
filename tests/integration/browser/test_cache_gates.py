"""The ``web_open`` retrieval cache end to end over HTTPS REST and MCP (gate A-G03; T-399, T-412, T-437, T-446).

The service runs in the lab of ``test_web_open_gates`` and is called only through its public interfaces.
A consumer can tell a live observation, a kept copy (``hit``), a copy checked with the origin
(``revalidated``) and an offline answer (``cache_only``) apart; an independent observation is always live
and new; a changed page leaves the earlier observation's bytes as they were; a page private to its visitor
or marked ``no-store`` is never shared, and nothing crosses applications; identical concurrent requests
make one request to the origin. Every page is opened over direct HTTP, so the service runs without a browser
provider and the tests need no browser.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_browser_provider import ORIGIN, Lab, in_lab
from test_web_open_gates import deployed, item_of, sha256
from web_open_fixtures import STATIC, changing_body

pytestmark = [pytest.mark.integration, pytest.mark.gate("A-G03")]

SHARED = {"cache_sharing": "application"}


def opened(url: str, **arguments: Any) -> dict[str, Any]:
    return {"url": f"{ORIGIN}{url}", "route": "http", **arguments}


def status_of(envelope: dict[str, Any]) -> str:
    return str(item_of(envelope)["capture"].get("cache_status"))


def summary(envelope: dict[str, Any]) -> dict[str, Any]:
    item = item_of(envelope)
    return {
        "status": item["status"],
        "codes": item["codes"],
        "cache_status": item["capture"].get("cache_status"),
        "capture_id": item["capture"].get("capture_id"),
        "conditions": item["conditions"],
        "artifacts": [(artifact["artifact_id"], artifact["uri"], artifact["sha256"]) for artifact in item["artifacts"]],
    }


@pytest.mark.parametrize("via", ["rest", "mcp"])
def test_live_hit_revalidated_offline_and_independent_are_told_apart(via: str) -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, browser=False) as gate:
            seen: dict[str, Any] = {}
            seen["live"] = summary(await gate.open("plain", via=via, **opened("/static")))
            seen["hit"] = summary(await gate.open("plain", via=via, **opened("/static")))
            seen["static_requests"] = gate.count("/static")
            await gate.open("plain", via=via, **opened("/etag"))
            seen["revalidated"] = summary(await gate.open("plain", via=via, **opened("/etag", freshness="revalidate")))
            seen["conditional"] = [
                request.headers.get("if-none-match") for request in lab.server.routes.seen if request.path == "/etag"
            ]
            before = gate.count("/static")
            seen["offline"] = summary(await gate.open("plain", via=via, **opened("/static", freshness="cache_only")))
            seen["offline_missing"] = summary(
                await gate.open("plain", via=via, **opened("/missing-never-cached", freshness="cache_only"))
            )
            seen["offline_requests"] = gate.count("/static") - before
            independent = [
                summary(await gate.open("plain", via=via, **opened("/static", freshness="fresh_independent")))
                for _ in range(2)
            ]
            seen["independent"] = independent
            seen["independent_bytes"] = [
                await gate.artifact("plain", artifacts[0][1])
                for artifacts in (entry["artifacts"] for entry in independent)
            ]
            first = summary(await gate.open("plain", via=via, **opened("/changing", freshness="fresh_independent")))
            second = summary(await gate.open("plain", via=via, **opened("/changing", freshness="fresh_independent")))
            seen["changing"] = [first, second]
            seen["changing_bytes"] = [
                await gate.artifact("plain", entry["artifacts"][0][1]) for entry in (first, second)
            ]
            return seen

    seen = in_lab(scenario)
    live, hit = seen["live"], seen["hit"]
    assert (live["cache_status"], hit["cache_status"]) == ("live", "hit")
    assert hit["capture_id"] == live["capture_id"]
    assert [entry[2] for entry in hit["artifacts"]] == [sha256(STATIC)]
    assert seen["static_requests"] == 1
    assert seen["revalidated"]["cache_status"] == "revalidated"
    assert seen["conditional"] == [None, '"v1"']
    assert seen["offline"]["cache_status"] == "hit"
    assert seen["offline_missing"]["codes"] == ["not_found"]
    assert seen["offline_requests"] == 0
    one, two = seen["independent"]
    assert one["cache_status"] == two["cache_status"] == "live"
    assert one["capture_id"] != two["capture_id"]
    assert one["artifacts"][0][0] != two["artifacts"][0][0]
    assert seen["independent_bytes"] == [STATIC, STATIC]
    assert seen["changing_bytes"] == [changing_body(1), changing_body(2)]
    first, second = seen["changing"]
    assert first["capture_id"] != second["capture_id"]


@pytest.mark.parametrize("via", ["rest", "mcp"])
def test_public_pages_are_shared_within_the_application_and_private_ones_are_not(via: str) -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, retrieval=SHARED, browser=False) as gate:
            seen: dict[str, Any] = {}
            for path in ("/static", "/private", "/no-store"):
                made = summary(await gate.open("plain", via=via, **opened(path)))
                neighbor = summary(await gate.open("neighbor", via=via, **opened(path)))
                outsider = summary(await gate.open("outsider", via=via, **opened(path, freshness="cache_only")))
                seen[path] = {"made": made, "neighbor": neighbor, "outsider": outsider, "requests": gate.count(path)}
            return seen

    seen = in_lab(scenario)
    shared = seen["/static"]
    assert shared["neighbor"]["cache_status"] == "hit"
    assert shared["neighbor"]["capture_id"] == shared["made"]["capture_id"]
    assert shared["neighbor"]["artifacts"][0][0] != shared["made"]["artifacts"][0][0]
    assert shared["requests"] == 1
    for path in ("/private", "/no-store"):
        assert seen[path]["neighbor"]["cache_status"] == "live", path
        assert seen[path]["requests"] == 2, path
    for path in ("/static", "/private", "/no-store"):
        assert seen[path]["outsider"]["codes"] == ["not_found"], path


@pytest.mark.parametrize("via", ["rest", "mcp"])
def test_concurrent_identical_calls_make_one_request(via: str) -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, browser=False) as gate:
            one, two = await asyncio.gather(
                gate.open("plain", via=via, **opened("/held")), gate.open("plain", via=via, **opened("/held"))
            )
            seen: dict[str, Any] = {"pair": [summary(one), summary(two)], "requests": gate.count("/held")}
            if via == "rest":
                # A waiting request whose client goes away never affects the acquisition it waited for.
                leader = asyncio.create_task(gate.open("plain", **opened("/held-again")))
                await asyncio.sleep(0.2)
                waiter = asyncio.create_task(gate.open("plain", **opened("/held-again")))
                await asyncio.sleep(0.2)
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
                seen["leader"] = summary(await leader)
                seen["again_requests"] = gate.count("/held-again")
            return seen

    seen = in_lab(scenario)
    statuses = sorted(entry["cache_status"] for entry in seen["pair"])
    assert statuses == ["hit", "live"]
    coalesced = [entry for entry in seen["pair"] if entry["cache_status"] == "hit"]
    assert "coalesced" in coalesced[0]["conditions"]
    assert seen["pair"][0]["capture_id"] == seen["pair"][1]["capture_id"]
    assert seen["requests"] == 1
    if via == "rest":
        assert seen["leader"]["status"] == "completed"
        assert seen["leader"]["cache_status"] == "live"
        assert seen["again_requests"] == 1
