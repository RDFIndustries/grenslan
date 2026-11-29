"""Draining for shutdown over real local HTTPS (EXECUTION-DESIGN.md E7, TC-046).

While the service drains, the listener stays open: new work is refused with
503, lightweight calls still answer, queued operations are interrupted at once
and running work is told to stop.
"""

from __future__ import annotations

import asyncio
import json
import ssl
from pathlib import Path
from typing import Any

import httpx2
import pytest

from grenslan.server.auth import ApplicationCredential, token_digest
from grenslan.service.admission import Admission

from ingress_fixtures import RunningServer, running_server
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = [pytest.mark.integration, pytest.mark.gate("F-G18")]

TOOLS = frozenset({"web_search", "operation_status", "operation_results", "operation_cancel"})
TOKEN = "test-token-drain-" + "d" * 32
CALLER = ApplicationCredential(
    credential_id="drain",
    application_id="app-d",
    token_sha256=token_digest(TOKEN),
    permissions=TOOLS,
    delegation=False,
    user_id="user",
    agent_id="agent",
    instance_id=None,
)


@pytest.fixture
def material(tmp_path: Path) -> TlsMaterial:
    return make_tls_material(tmp_path)


def client(material: TlsMaterial, base_url: str) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(base_url=base_url, verify=ssl.create_default_context(cafile=str(material.ca_file)))


async def post(http: httpx2.AsyncClient, tool: str, arguments: dict[str, Any]) -> httpx2.Response:
    headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
    return await http.post(f"/api/v1/tools/{tool}", headers=headers, content=json.dumps(arguments))


async def state(http: httpx2.AsyncClient, operation_id: str) -> str:
    answer = await post(http, "operation_status", {"operation_id": operation_id})
    assert answer.status_code == 200
    return str(answer.json()["result"]["operation"]["state"])


async def start(http: httpx2.AsyncClient) -> str:
    accepted = await post(http, "web_search", {"query": "q", "execution": {"mode": "async"}})
    assert accepted.status_code == 202
    return str(accepted.json()["operation"]["operation_id"])


def server_with_one_slot(material: TlsMaterial) -> Any:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=4)
    return running_server(
        material, gate=asyncio.Event(), admission=admission, operations=True, extra_credentials=[CALLER]
    )


def drain(server: RunningServer, timeout: float = 5.0) -> asyncio.Task[bool]:
    assert server.dispatcher is not None
    return asyncio.create_task(server.dispatcher.drain(timeout))


async def test_drain_interrupts_queued_operations_at_once_and_running_ones_when_they_stop(
    material: TlsMaterial,
) -> None:
    async with server_with_one_slot(material) as server, client(material, server.base_url) as http:
        running = await start(http)
        await asyncio.wait_for(server.handler.started.wait(), 5)
        queued = await start(http)
        assert await state(http, queued) == "queued"

        draining = drain(server)
        await asyncio.sleep(0)
        assert await state(http, queued) == "interrupted"
        assert await state(http, running) == "running"
        assert await asyncio.wait_for(draining, 5) is True
        assert await state(http, running) == "interrupted"


async def test_new_work_is_refused_with_503_during_drain(material: TlsMaterial) -> None:
    async with server_with_one_slot(material) as server, client(material, server.base_url) as http:
        await start(http)
        await asyncio.wait_for(server.handler.started.wait(), 5)
        draining = drain(server)
        await asyncio.sleep(0)
        for arguments in ({"query": "q"}, {"query": "q", "execution": {"mode": "async"}}):
            refused = await post(http, "web_search", arguments)
            assert refused.status_code == 503
            body = refused.json()
            assert body["status"] == "failed"
            assert [issue["code"] for issue in body["issues"]] == ["provider_unavailable"]
        await asyncio.wait_for(draining, 5)


async def test_lightweight_calls_answer_during_drain(material: TlsMaterial) -> None:
    async with server_with_one_slot(material) as server, client(material, server.base_url) as http:
        running = await start(http)
        await asyncio.wait_for(server.handler.started.wait(), 5)
        draining = drain(server)
        await asyncio.sleep(0)
        assert not draining.done()
        answer = await post(http, "operation_status", {"operation_id": running})
        assert answer.status_code == 200
        assert answer.json()["status"] == "completed"
        await asyncio.wait_for(draining, 5)


async def test_a_queued_sync_caller_is_interrupted_rather_than_admitted(material: TlsMaterial) -> None:
    async with server_with_one_slot(material) as server, client(material, server.base_url) as http:
        holder = asyncio.create_task(post(http, "web_search", {"query": "first"}))
        await asyncio.wait_for(server.handler.started.wait(), 5)
        waiter = asyncio.create_task(post(http, "web_search", {"query": "second"}))
        for _ in range(200):
            if server.dispatcher is not None and len(server.handler.calls) == 1:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        await asyncio.wait_for(drain(server), 5)
        for answer in await asyncio.gather(holder, waiter):
            assert answer.status_code == 200
            assert answer.json()["status"] == "interrupted"
        assert len(server.handler.calls) == 1


async def test_drain_reports_work_still_running_when_its_wait_runs_out(material: TlsMaterial) -> None:
    async with server_with_one_slot(material) as server, client(material, server.base_url) as http:
        await start(http)
        await asyncio.wait_for(server.handler.started.wait(), 5)
        assert server.dispatcher is not None
        assert await server.dispatcher.drain(0.01) is False
