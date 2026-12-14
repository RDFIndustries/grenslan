"""Independent MCP and REST consumers retrieve the same controlled fixture evidence (R-G24).

The service runs in the lab of ``test_web_open_gates`` and is reached only
through ``independent_client.IndependentClient``: an HTTPS base URL, an
application token and the service CA, with nothing imported from Grenslan.
Each consumer opens the lab's static page, gets its bytes back through every
delivery path, and sees only the tools that are implemented, configured and
permitted. These tests need the pinned headless browser and run only in the
browser test image (``scripts/browser-gates.sh``).
"""

from __future__ import annotations

import asyncio
import json
import ssl
from typing import Any

import httpx2
import pytest
from mcp import MCPError
from test_browser_provider import ORIGIN, Lab, in_lab
from test_web_open_gates import CALLERS, Gate, deployed, item_of, sha256, token
from web_open_fixtures import STATIC

from grenslan.providers.contract import Discovery

from independent_client import MCP_PROTOCOL_VERSION

pytestmark = [pytest.mark.browser, pytest.mark.integration, pytest.mark.gate("R-G24")]

# The public tools PRP-002 implements (§6); every other defined tool stays deferred.
IMPLEMENTED = {
    "web_search",
    "image_search",
    "capabilities_get",
    "operation_status",
    "operation_results",
    "operation_cancel",
    "web_open",
    "web_traverse",
    "browser_session_create",
    "browser_navigate",
    "browser_observe",
    "browser_interact",
    "browser_screenshot",
    "browser_session_close",
    "artifact_get",
    "artifact_release",
}
DEFERRED = {
    "web_read",
    "web_find",
    "web_links",
    "image_open",
    "image_inspect",
    "image_transform",
    "image_ocr",
    "citation_get",
    "source_verify",
    "quotation_verify",
}


def evidence(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    """What two acquisitions of the same page must agree on, item by item."""
    agreed = []
    for index, _ in enumerate(envelope["result"]["items"]):
        item = item_of(envelope, index)
        capture = item["capture"]
        agreed.append(
            {
                "status": item["status"],
                "codes": item["codes"],
                "method": capture.get("method"),
                "final_url": capture.get("final_url"),
                "media_type": capture.get("media_type"),
                "artifacts": [(a["sha256"], a["size_bytes"], a["media_type"]) for a in item["artifacts"]],
            }
        )
    return agreed


def leaves(group: BaseExceptionGroup[Any]) -> list[BaseException]:
    """The exceptions at the bottom of a possibly nested exception group."""
    found: list[BaseException] = []
    for error in group.exceptions:
        found.extend(leaves(error) if isinstance(error, BaseExceptionGroup) else [error])
    return found


async def opened_uri(gate: Gate, caller: str = "plain") -> str:
    """The URI of the original that a fresh ``web_open`` of the static page published."""
    envelope = await gate.open(caller, url=f"{ORIGIN}/static", route="http", freshness="fresh_independent")
    assert envelope["status"] == "completed", envelope
    (artifact,) = item_of(envelope)["artifacts"]
    uri: str = artifact["uri"]
    return uri


def test_rest_and_mcp_consumers_retrieve_the_same_fixture_evidence() -> None:
    """Two consumers, one over REST and one over MCP, each open the static page live and get
    schema-valid envelopes with the same completed item and the same original bytes."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            arguments = {"url": f"{ORIGIN}/static", "route": "http", "freshness": "fresh_independent"}
            rest = await gate.open("plain", **arguments)
            mcp = await gate.open("plain", via="mcp", **arguments)
            return {"rest": rest, "mcp": mcp, "requests": gate.count("/static")}

    result = in_lab(scenario)
    for envelope in (result["rest"], result["mcp"]):
        assert envelope["status"] == "completed", envelope
        item = item_of(envelope)
        assert item["status"] == "completed"
        assert [artifact["sha256"] for artifact in item["artifacts"]] == [sha256(STATIC)]
    assert evidence(result["rest"]) == evidence(result["mcp"])
    assert item_of(result["rest"])["capture"]["capture_id"] != item_of(result["mcp"])["capture"]["capture_id"]
    assert result["requests"] == 2


@pytest.mark.gate("R-G19")
def test_each_delivery_path_returns_the_captured_bytes() -> None:
    """``artifact_get`` over REST and MCP, its HTTPS download URL and MCP ``resources/read`` all return the
    captured bytes to the owner; another application is refused on every path."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            uri = await opened_uri(gate)
            inline_rest = await gate.artifact("plain", uri)
            inline_mcp = await gate.call(
                "plain", "artifact_get", {"artifact_uri": uri, "delivery": "inline"}, via="mcp"
            )
            download = await gate.call("plain", "artifact_get", {"artifact_uri": uri, "delivery": "download"})
            url = download["result"]["download_url"]
            async with gate.client("plain") as owner:
                fetched = await owner.fetch_artifact(url)
                read = await owner.read_resource(uri)
            other = await gate.call("renderer", "artifact_get", {"artifact_uri": uri, "delivery": "inline"})
            async with gate.client("renderer") as stranger:
                other_fetch = await stranger.fetch_artifact(url)
                other_read: Any = None
                try:
                    other_read = await stranger.read_resource(uri)
                except* MCPError as refused:
                    other_read = [str(error) for error in leaves(refused)]
            return {
                "inline_rest": inline_rest,
                "inline_mcp": inline_mcp,
                "fetched": fetched,
                "read": read,
                "other": other,
                "other_fetch": other_fetch,
                "other_read": other_read,
            }

    result = in_lab(scenario)
    assert result["inline_rest"] == STATIC
    assert result["inline_mcp"]["status"] == "completed", result["inline_mcp"]
    assert result["fetched"] == (200, STATIC)
    assert result["read"] == STATIC
    assert result["other"]["status"] == "failed"
    assert [issue["code"] for issue in result["other"]["issues"]] == ["not_found"]
    status, body = result["other_fetch"]
    assert status == 404
    assert STATIC not in body
    assert result["other_read"] == ["resource not found"]


def test_a_batch_uses_the_controls_of_single_requests() -> None:
    """A batch's items are answered as the same URLs alone, and a batch over ``retrieval.max_batch_urls`` is
    an invalid request over both interfaces before anything is fetched."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, retrieval={"max_batch_urls": 2}) as gate:
            urls = [f"{ORIGIN}/static", f"{ORIGIN}/static"]
            batch = await gate.open("plain", urls=urls, route="http", freshness="fresh_independent")
            single = await gate.open("plain", url=urls[0], route="http", freshness="fresh_independent")
            before = gate.count("/static")
            over = [f"{ORIGIN}/static"] * 3
            too_many = {
                via: await gate.open("plain", urls=over, route="http", freshness="fresh_independent", via=via)
                for via in ("rest", "mcp")
            }
            return {"batch": batch, "single": single, "too_many": too_many, "fetched": gate.count("/static") - before}

    result = in_lab(scenario)
    (alone,) = evidence(result["single"])
    assert evidence(result["batch"]) == [alone, alone]
    assert alone["status"] == "completed"
    for via, envelope in result["too_many"].items():
        assert envelope["status"] == "failed", (via, envelope)
        assert [issue["code"] for issue in envelope["issues"]] == ["invalid_request"], (via, envelope)
    assert result["fetched"] == 0


def test_only_implemented_configured_and_permitted_tools_are_listed() -> None:
    """With a browser provider, MCP lists only implemented tools the caller is permitted, and no deferred
    tool is listed or reported enabled."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            async with gate.client("renderer") as consumer:
                listed = set(await consumer.mcp_tools())
            described = await gate.call("renderer", "capabilities_get", {})
            return {"listed": listed, "described": described}

    result = in_lab(scenario)
    permitted = set(CALLERS["renderer"])
    assert result["listed"] <= IMPLEMENTED & permitted
    assert {"web_open", "web_search", "artifact_get", "capabilities_get"} <= result["listed"]
    statuses = {entry["name"]: entry["status"] for entry in result["described"]["result"]["capabilities"]}
    assert not DEFERRED & result["listed"]
    assert not {name for name in statuses if name.startswith("document_")} & result["listed"]
    assert {name for name, status in statuses.items() if status == "enabled" and name in DEFERRED} == set()
    assert {name for name, status in statuses.items() if status == "enabled" and name.startswith("document_")} == set()


def test_retrieval_tools_are_refused_over_plaintext_and_legacy_transport() -> None:
    """A ``web_open`` call is not served over plaintext HTTP or a legacy MCP initialize, and a client
    without the service CA refuses the service's certificate."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            port = gate.deployment.port
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            body = json.dumps({"url": f"{ORIGIN}/static"}).encode()
            writer.write(
                b"POST /api/v1/tools/web_open HTTP/1.1\r\nHost: localhost\r\n"
                + f"Authorization: Bearer {token('plain')}\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            await writer.drain()
            plaintext = await asyncio.wait_for(reader.read(4096), 5)
            writer.close()
            legacy_body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "x", "version": "0"},
                    },
                }
            )
            context = ssl.create_default_context(cafile=str(gate.deployment.material.ca_file))
            async with httpx2.AsyncClient(verify=context, trust_env=False) as http:
                legacy = await http.post(
                    f"https://localhost:{port}/mcp",
                    content=legacy_body,
                    headers={
                        "Authorization": f"Bearer {token('plain')}",
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                )
            try:
                async with httpx2.AsyncClient(verify=ssl.create_default_context(), trust_env=False) as untrusted:
                    await untrusted.post(
                        f"https://localhost:{port}/api/v1/tools/web_open",
                        content=body,
                        headers={"Authorization": f"Bearer {token('plain')}", "Content-Type": "application/json"},
                    )
                refused: str = "served"
            except httpx2.ConnectError as error:
                refused = "ssl" if "CERTIFICATE_VERIFY_FAILED" in str(error) else str(error)
            return {
                "plaintext": plaintext,
                "legacy": (legacy.status_code, "mcp-session-id" in legacy.headers),
                "refused": refused,
                "requests": gate.count("/static"),
            }

    result = in_lab(scenario)
    assert not result["plaintext"].startswith(b"HTTP/1.1 200")
    assert b'"status"' not in result["plaintext"]
    assert result["legacy"] == (400, False)
    assert result["refused"] == "ssl"
    assert result["requests"] == 0
    assert MCP_PROTOCOL_VERSION != "2025-11-25"


def test_ordinary_research_runs_without_optional_components() -> None:
    """With no inference or other optional component configured, a consumer searches and then opens a result,
    and no optional intelligence capability is reported enabled."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        found = (Discovery(original_rank=1, url=f"{ORIGIN}/static", title="Static", snippet="A static page"),)
        async with deployed(lab, browser=False, search=found) as gate:
            searched = await gate.call("plain", "web_search", {"query": "static page"})
            url = searched["result"]["results"][0]["url"]
            opened = await gate.open("plain", url=url, route="http")
            described = await gate.call("plain", "capabilities_get", {})
            return {"searched": searched, "opened": opened, "described": described}

    result = in_lab(scenario)
    assert result["searched"]["status"] == "completed"
    assert result["opened"]["status"] == "completed", result["opened"]
    assert [artifact["sha256"] for artifact in item_of(result["opened"])["artifacts"]] == [sha256(STATIC)]
    enabled = {entry["name"] for entry in result["described"]["result"]["capabilities"] if entry["status"] == "enabled"}
    assert not {name for name in enabled if "inference" in name or "intelligence" in name}
