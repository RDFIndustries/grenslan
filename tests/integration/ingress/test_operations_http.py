"""Asynchronous operations over real local HTTPS (TC-007, TC-044 to TC-046, F-G05, T-398)."""

from __future__ import annotations

import asyncio
import json
import ssl
from pathlib import Path
from typing import Any

import httpx2
import pytest

from grenslan.server.auth import ApplicationCredential, token_digest

from ingress_fixtures import running_server
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = pytest.mark.integration

OPERATION_TOOLS = frozenset({"web_search", "operation_status", "operation_results", "operation_cancel"})


def credential(name: str, application: str, agent: str = "agent") -> ApplicationCredential:
    return ApplicationCredential(
        credential_id=name,
        application_id=application,
        token_sha256=token_digest(token(name)),
        permissions=OPERATION_TOOLS,
        delegation=False,
        user_id="user",
        agent_id=agent,
        instance_id=None,
    )


def token(name: str) -> str:
    return f"test-token-{name}-" + "o" * 32


CALLERS = [credential("ops-x", "app-x"), credential("ops-y", "app-y"), credential("ops-z", "app-z")]


@pytest.fixture
def material(tmp_path: Path) -> TlsMaterial:
    return make_tls_material(tmp_path)


def client(material: TlsMaterial, base_url: str) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(base_url=base_url, verify=ssl.create_default_context(cafile=str(material.ca_file)))


async def post(http: httpx2.AsyncClient, name: str, tool: str, arguments: dict[str, Any]) -> httpx2.Response:
    headers = {"Authorization": f"Bearer {token(name)}", "Content-Type": "application/json"}
    return await http.post(f"/api/v1/tools/{tool}", headers=headers, content=json.dumps(arguments))


async def terminal(http: httpx2.AsyncClient, name: str, operation_id: str) -> dict[str, Any]:
    for _ in range(500):
        answer = await post(http, name, "operation_status", {"operation_id": operation_id})
        operation: dict[str, Any] = answer.json()["result"]["operation"]
        if operation["state"] not in ("queued", "running"):
            return operation
        await asyncio.sleep(0.01)
    raise AssertionError("the operation did not finish")


@pytest.mark.gate("F-G18")
async def test_async_search_is_accepted_with_202_and_completes(material: TlsMaterial) -> None:
    async with (
        running_server(material, operations=True, extra_credentials=CALLERS) as server,
        client(material, server.base_url) as http,
    ):
        accepted = await post(http, "ops-x", "web_search", {"query": "q", "execution": {"mode": "async"}})
        assert accepted.status_code == 202
        envelope = accepted.json()
        assert envelope["status"] == "accepted"
        assert envelope["effective_mode"] == "async"
        operation_id = envelope["operation"]["operation_id"]
        assert (await terminal(http, "ops-x", operation_id))["state"] == "completed"
        results = await post(http, "ops-x", "operation_results", {"operation_id": operation_id})
        assert results.status_code == 200
        assert results.json()["result"]["output"]["tool_name"] == "web_search"


@pytest.mark.gate("F-G18")
async def test_async_disconnect_does_not_cancel(material: TlsMaterial) -> None:
    gate = asyncio.Event()
    async with running_server(material, gate=gate, operations=True, extra_credentials=CALLERS) as server:
        async with client(material, server.base_url) as http:
            accepted = await post(http, "ops-x", "web_search", {"query": "q", "execution": {"mode": "async"}})
            operation_id = accepted.json()["operation"]["operation_id"]
        await asyncio.wait_for(server.handler.started.wait(), 5)
        gate.set()
        async with client(material, server.base_url) as http:
            assert (await terminal(http, "ops-x", operation_id))["state"] == "completed"
        assert server.handler.canceled is False


@pytest.mark.gate("F-G05")
async def test_three_applications_identical_agent_names_isolated(material: TlsMaterial) -> None:
    async with (
        running_server(material, operations=True, extra_credentials=CALLERS) as server,
        client(material, server.base_url) as http,
    ):
        started = {}
        for caller in ("ops-x", "ops-y", "ops-z"):
            accepted = await post(http, caller, "web_search", {"query": "q", "execution": {"mode": "async"}})
            started[caller] = accepted.json()["operation"]["operation_id"]
        for caller, operation_id in started.items():
            assert (await terminal(http, caller, operation_id))["state"] == "completed"
        answers = []
        for caller, operation_id in started.items():
            for other in ("ops-x", "ops-y", "ops-z"):
                if other == caller:
                    continue
                for tool in ("operation_status", "operation_results", "operation_cancel"):
                    answers.append(await post(http, other, tool, {"operation_id": operation_id}))
        unknown = await post(http, "ops-x", "operation_status", {"operation_id": "op_" + "Z" * 43})
        answers.append(unknown)
        assert {answer.status_code for answer in answers} == {404}
        bodies = {json.dumps({k: v for k, v in a.json().items() if k != "request_id"}) for a in answers}
        assert len(bodies) == 1


@pytest.mark.gate("F-G05")
async def test_revoked_credential_operation_reads_as_not_found_for_its_replacement(material: TlsMaterial) -> None:
    gate = asyncio.Event()
    async with (
        running_server(material, gate=gate, operations=True, extra_credentials=CALLERS) as server,
        client(material, server.base_url) as http,
    ):
        accepted = await post(http, "ops-x", "web_search", {"query": "q", "execution": {"mode": "async"}})
        operation_id = accepted.json()["operation"]["operation_id"]
        await asyncio.wait_for(server.handler.started.wait(), 5)
        rotated = credential("ops-x2", "app-x", agent="other-agent")
        server.store.replace([*(c for c in server.store.current() if c.credential_id != "ops-x"), rotated])
        answer = await post(http, "ops-x2", "operation_status", {"operation_id": operation_id})
        assert answer.status_code == 404
        gate.set()


@pytest.mark.gate("A-G02")
async def test_an_operation_from_before_a_restart_is_not_found_never_completed(material: TlsMaterial) -> None:
    gate = asyncio.Event()
    async with (
        running_server(material, gate=gate, operations=True, extra_credentials=CALLERS) as server,
        client(material, server.base_url) as http,
    ):
        accepted = await post(http, "ops-x", "web_search", {"query": "q", "execution": {"mode": "async"}})
        operation_id = accepted.json()["operation"]["operation_id"]
        await asyncio.wait_for(server.handler.started.wait(), 5)
    # The service stops with the operation still running, then starts again.
    async with (
        running_server(material, operations=True, extra_credentials=CALLERS) as server,
        client(material, server.base_url) as http,
    ):
        answers = {}
        for tool in ("operation_status", "operation_results"):
            earlier = await post(http, "ops-x", tool, {"operation_id": operation_id})
            unknown = await post(http, "ops-x", tool, {"operation_id": "op_" + "Z" * 43})
            answers[tool] = (
                earlier.status_code,
                earlier.json()["issues"],
                unknown.status_code,
                unknown.json()["issues"],
            )
    for earlier_status, earlier_issues, unknown_status, unknown_issues in answers.values():
        assert (earlier_status, earlier_issues) == (unknown_status, unknown_issues)
        assert [issue["code"] for issue in earlier_issues] == ["not_found"]
