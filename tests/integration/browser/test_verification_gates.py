"""``source_verify`` end to end over HTTPS REST and MCP against the outbound fixture server (gate A-G04;
T-415, T-416).

The service runs in the lab of ``test_web_open_gates`` and is called only through its public interfaces. A fresh
verification is a new live observation even when a kept copy exists; a comparison with an unchanged source is
``identical`` and with a changed one ``changed``; without a text processor the changed text is not listed,
and the answer says so; a source that has gone is a live observation whose retrieval failed; another
application's capture is not found. The direct HTTP route is used, so no browser is needed.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_browser_provider import ORIGIN, Lab, in_lab
from test_web_open_gates import deployed, item_of

pytestmark = [pytest.mark.integration, pytest.mark.gate("A-G04")]


def page(path: str) -> str:
    return f"{ORIGIN}{path}"


def finding(envelope: dict[str, Any]) -> dict[str, Any]:
    result = envelope.get("result") or {}
    observation = result.get("observation") or {}
    return {
        "status": envelope["status"],
        "codes": [issue["code"] for issue in envelope["issues"]],
        "finding": result.get("finding"),
        "cache_status": (observation.get("capture") or {}).get("cache_status"),
        "capture_id": (observation.get("capture") or {}).get("capture_id"),
        "reference": (result.get("reference_capture") or {}).get("capture_id"),
        "differences": [item.get("text", "") for item in result.get("differences", [])],
    }


@pytest.mark.parametrize("via", ["rest", "mcp"])
def test_fresh_and_compare_against_unchanged_changed_and_missing_sources(via: str) -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, tools=("source_verify",), browser=False) as gate:

            async def verify(caller: str = "plain", **arguments: Any) -> dict[str, Any]:
                return finding(await gate.call(caller, "source_verify", arguments, via=via))

            seen: dict[str, Any] = {}
            kept = item_of(await gate.open("plain", via=via, url=page("/static"), route="http"))
            before = gate.count("/static")
            seen["fresh"] = await verify(mode="fresh", url=page("/static"))
            seen["fresh_requests"] = gate.count("/static") - before
            seen["kept"] = kept["capture"]["capture_id"]
            seen["identical"] = await verify(
                mode="compare", url=page("/static"), reference_capture_id=kept["capture"]["capture_id"]
            )
            changing = item_of(await gate.open("plain", via=via, url=page("/changing"), route="http"))
            reference = changing["capture"]["capture_id"]
            seen["changed"] = await verify(mode="compare", url=page("/changing"), reference_capture_id=reference)
            seen["differences"] = await verify(
                mode="compare", url=page("/changing"), reference_capture_id=reference, include_differences=True
            )
            seen["missing"] = await verify(mode="fresh", url=page("/missing"))
            seen["outsider"] = await verify(
                "outsider", mode="compare", url=page("/static"), reference_capture_id=kept["capture"]["capture_id"]
            )
            return seen

    seen = in_lab(scenario)
    fresh = seen["fresh"]
    assert (fresh["status"], fresh["finding"], fresh["cache_status"]) == ("completed", "observed", "live")
    assert fresh["capture_id"] != seen["kept"]
    assert seen["fresh_requests"] == 1
    identical = seen["identical"]
    assert (identical["status"], identical["finding"], identical["reference"]) == (
        "completed",
        "identical",
        seen["kept"],
    )
    assert identical["cache_status"] == "live"
    changed = seen["changed"]
    assert (changed["status"], changed["finding"]) == ("completed", "changed"), changed
    # The lab configures no text processor, so the changed text cannot be listed; the finding stands and the
    # missing listing is stated.
    differences = seen["differences"]
    assert (differences["status"], differences["finding"]) == ("partial", "changed")
    assert differences["codes"] == ["provider_unavailable"]
    assert differences["differences"] == []
    missing = seen["missing"]
    # The origin's 404 is what was observed: a live observation whose retrieval failed, never a kept copy.
    assert (missing["status"], missing["finding"], missing["cache_status"]) == ("partial", "observed", "live")
    assert missing["codes"] == ["retrieval_failed"]
    assert (seen["outsider"]["status"], seen["outsider"]["codes"]) == ("failed", ["not_found"])
