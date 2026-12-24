"""Admission saturation over real local HTTPS (F-G11, T-441, TC-050)."""

from __future__ import annotations

import asyncio
import json
import ssl
from pathlib import Path

import httpx2
import pytest

from grenslan.service.admission import Admission

from ingress_fixtures import TOKEN, StubCapabilities, running_server
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = [pytest.mark.integration, pytest.mark.gate("F-G11")]

MCP_HEADERS = {"MCP-Protocol-Version": "2026-07-28", "Accept": "application/json, text/event-stream"}


@pytest.fixture
def material(tmp_path: Path) -> TlsMaterial:
    return make_tls_material(tmp_path)


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}


def client(material: TlsMaterial, base_url: str) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(base_url=base_url, verify=ssl.create_default_context(cafile=str(material.ca_file)))


async def saturated(material: TlsMaterial, gate: asyncio.Event):  # type: ignore[no-untyped-def]
    return running_server(
        material,
        gate=gate,
        admission=Admission(max_concurrent=1, max_per_application=1, max_waiting=1),
        extra_handlers={"capabilities_get": StubCapabilities()},
    )


async def test_rest_429_with_retry_after_when_saturated(material: TlsMaterial) -> None:
    gate = asyncio.Event()
    async with await saturated(material, gate) as server, client(material, server.base_url) as http:
        body = json.dumps({"query": "q"})
        holder = asyncio.create_task(http.post("/api/v1/tools/web_search", headers=auth(), content=body))
        await asyncio.wait_for(server.handler.started.wait(), 5)
        refused = await http.post("/api/v1/tools/web_search", headers=auth(), content=body)
        assert refused.status_code == 429
        assert int(refused.headers["retry-after"]) >= 1
        envelope = refused.json()
        assert envelope["status"] == "failed"
        assert envelope["issues"][0]["code"] == "rate_limited"
        assert envelope["issues"][0]["retry_after_ms"] >= 1000
        gate.set()
        assert (await holder).status_code == 200


async def test_lightweight_tools_succeed_while_saturated(material: TlsMaterial) -> None:
    gate = asyncio.Event()
    async with await saturated(material, gate) as server, client(material, server.base_url) as http:
        holder = asyncio.create_task(
            http.post("/api/v1/tools/web_search", headers=auth(), content=json.dumps({"query": "q"}))
        )
        await asyncio.wait_for(server.handler.started.wait(), 5)
        answer = await http.post("/api/v1/tools/capabilities_get", headers=auth(), content="{}")
        assert answer.status_code == 200
        assert answer.json()["status"] == "completed"
        gate.set()
        await holder


async def test_mcp_rate_limited_tool_error_when_saturated(material: TlsMaterial) -> None:
    gate = asyncio.Event()
    async with await saturated(material, gate) as server, client(material, server.base_url) as http:
        holder = asyncio.create_task(
            http.post("/api/v1/tools/web_search", headers=auth(), content=json.dumps({"query": "q"}))
        )
        await asyncio.wait_for(server.handler.started.wait(), 5)
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "grenslan-test", "version": "0"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "web_search", "arguments": {"query": "q"}, "_meta": meta},
        }
        mcp_headers = {**auth(), **MCP_HEADERS, "Mcp-Method": "tools/call", "Mcp-Name": "web_search"}
        answer = await http.post("/mcp", headers=mcp_headers, content=json.dumps(call))
        assert answer.status_code == 200
        result = answer.json()["result"]
        assert result["isError"] is True
        assert result["structuredContent"]["issues"][0]["code"] == "rate_limited"
        gate.set()
        await holder
