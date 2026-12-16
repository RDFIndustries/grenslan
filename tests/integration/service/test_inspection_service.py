"""The inspection tools through the running service: listed, called synchronously and as an operation."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from deployment_fixtures import Deployment
from derivation_fixtures import require_namespaces

from grenslan.providers.builtin import builtin_implementations
from grenslan.server.auth import token_digest
from grenslan.service.artifacts import CaptureFacts
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

from fixture_providers import FixtureSet, fixture_config
from service_fixtures import service_data

pytestmark = [pytest.mark.integration, pytest.mark.slow]

TOKEN = "inspection-token-" + "i" * 40
TOOLS = ("web_read", "web_find", "web_links")
PERMISSIONS = ["capabilities_get", "artifact_get", "operation_status", "operation_results", *TOOLS]
CONTEXT = InvocationContext("app-i", "user", "agent", None, permissions=frozenset(PERMISSIONS))
PAGE = (
    b"<html><body><article><h1>Flow</h1><p>Water runs downhill to the sea, as the <a href='/more'>survey</a>"
    b" of the basin shows in detail over many seasons of careful measurement.</p></article></body></html>"
)


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[tuple[Deployment, httpx2.AsyncClient]]:
    require_namespaces()
    text = next(item for item in builtin_implementations() if item.implementation_id == "native-text")
    running = Deployment(tmp_path, FixtureSet(), implementations=[text])
    providers = fixture_config()
    providers["providers"]["text"] = {
        "family": "content",
        "implementation": "native-text",
        "enabled": True,
        "limits": {},
    }
    providers["routing"]["content"] = ["text"]
    running.write_providers(providers)
    credential = {
        "application_id": "app-i",
        "token_sha256": token_digest(TOKEN).hex(),
        "permissions": PERMISSIONS,
        "delegation": False,
        "identity": {"user_id": "user", "agent_id": "agent"},
    }
    running.write(service_data(credentials={"inspector": credential}))
    async with running.running() as client:
        yield running, client


async def publish(running: Deployment) -> str:
    store = running.artifacts
    assert store is not None
    url = "https://example.test/flow"
    capture = store.open_capture(CONTEXT, CaptureFacts("http", url, url, time.time()))

    async def chunks() -> AsyncIterator[bytes]:
        yield PAGE

    invocation = Invocation("req_publish", "artifact_get", {}, CONTEXT, principal="inspector")
    published = await store.publish(invocation, capture, chunks(), media_type="text/html")
    assert published.artifact is not None, published.issue
    return str(published.artifact["uri"])


async def rest(client: httpx2.AsyncClient, tool: str, arguments: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    response = await client.post(f"/api/v1/tools/{tool}", json=arguments, headers={"Authorization": f"Bearer {TOKEN}"})
    return response.status_code, response.json()


async def test_the_tools_are_listed_and_answer_sync_and_async(
    service: tuple[Deployment, httpx2.AsyncClient],
) -> None:
    running, client = service
    _, capabilities = await rest(client, "capabilities_get", {})
    listed = {entry["name"]: entry for entry in capabilities["result"]["capabilities"]}
    for tool in TOOLS:
        assert listed[tool]["status"] == "enabled", listed[tool]
        assert any("never acquiring it again" in note for note in listed[tool]["limitations"])
    uri = await publish(running)
    status, read = await rest(client, "web_read", {"resource_uri": uri})
    assert status == 200
    assert read["status"] == "completed", read
    assert "Water runs downhill" in "".join(item["text"] for item in read["result"]["content"])
    _, links = await rest(client, "web_links", {"resource_uri": uri})
    assert links["result"]["links"][0]["resolved_url"] == "https://example.test/more"
    status, accepted = await rest(
        client, "web_find", {"resource_uri": uri, "query": "sea", "execution": {"mode": "async"}}
    )
    assert status == 202
    operation = {"operation_id": accepted["operation"]["operation_id"]}
    for _ in range(200):
        _, state = await rest(client, "operation_status", operation)
        if state["result"]["operation"]["state"] not in ("queued", "running"):
            break
        await asyncio.sleep(0.02)
    _, results = await rest(client, "operation_results", operation)
    assert results["status"] == "completed", results
    assert [match["text"] for match in results["result"]["output"]["result"]["matches"]] == ["sea", "sea"]
