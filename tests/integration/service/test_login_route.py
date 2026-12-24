"""The REST login route: a user's login for a browser session, supplied outside any model (TC-059)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx2
import pytest
from deployment_fixtures import Deployment
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from grenslan.server.auth import token_digest

from fixture_providers import (
    FixtureBrowsers,
    FixtureSet,
    fixture_browser_settings,
    fixture_config,
    with_fixture_browsers,
)
from service_fixtures import service_data

pytestmark = [pytest.mark.integration, pytest.mark.gate("R-G08")]

TOKEN = "login-route-token-" + "l" * 32
PLAIN_TOKEN = "login-route-plain-" + "p" * 32
PASSWORD = "s3ntinel-Passw0rd"  # noqa: S105 - a sentinel searched for in every answer
BROWSER_TOOLS = ["browser_session_create", "browser_session_close", "browser_navigate", "browser_observe"]
ALICE = {"Grenslan-User-Id": "alice", "Grenslan-Agent-Id": "analyst", "Grenslan-Instance-Id": "run-1"}


def deployment(tmp_path: Path) -> Deployment:
    browsers = FixtureBrowsers(navigating=True, observing=True)
    running = Deployment(tmp_path, FixtureSet(), implementations=[browsers.implementation()])
    running.write_providers(with_fixture_browsers(fixture_config(), {"browser_a": fixture_browser_settings()}))
    credentials = {
        "logins": {
            "application_id": "example-app",
            "token_sha256": token_digest(TOKEN).hex(),
            "permissions": [*BROWSER_TOOLS, "browser_interact", "browser_authenticate"],
            "delegation": True,
        },
        "plain": {
            "application_id": "example-app",
            "token_sha256": token_digest(PLAIN_TOKEN).hex(),
            "permissions": [*BROWSER_TOOLS, "browser_interact"],
            "delegation": True,
        },
    }
    running.write(service_data(credentials=credentials))
    return running


def headers(token: str = TOKEN, identity: dict[str, str] | None = None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **(identity or ALICE)}


async def open_session(client: httpx2.AsyncClient, token: str = TOKEN) -> str:
    answer = await client.post("/api/v1/tools/browser_session_create", json={}, headers=headers(token))
    assert answer.status_code == 200, answer.text
    return str(answer.json()["result"]["session"]["browser_session_id"])


def login_body(**changes: Any) -> dict[str, Any]:
    return {"origin": "https://example.org", "username": "alice", "password": PASSWORD, **changes}


def login_path(session_id: str) -> str:
    return f"/api/v1/browser/sessions/{session_id}/logins"


async def test_the_owner_adds_a_login_and_gets_an_id(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        answer = await client.post(login_path(session_id), json=login_body(), headers=headers())
    assert answer.status_code == 201, answer.text
    body = answer.json()
    assert set(body) == {"login_id", "origin"}
    assert body["origin"] == "https://example.org"
    assert PASSWORD not in answer.text


async def test_another_agent_gets_the_unknown_session_answer(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    other = {**ALICE, "Grenslan-Agent-Id": "other-agent"}
    async with service.running() as client:
        session_id = await open_session(client)
        theirs = await client.post(login_path(session_id), json=login_body(), headers=headers(identity=other))
        unknown = await client.post(login_path("bs_unknown"), json=login_body(), headers=headers())
    assert theirs.status_code == unknown.status_code == 404
    assert theirs.json()["issues"] == unknown.json()["issues"]


async def test_a_credential_without_browser_authenticate_gets_the_unknown_session_answer(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client, PLAIN_TOKEN)
        answer = await client.post(login_path(session_id), json=login_body(), headers=headers(PLAIN_TOKEN))
        unknown = await client.post(login_path("bs_unknown"), json=login_body(), headers=headers(PLAIN_TOKEN))
    assert answer.status_code == 404
    assert answer.json()["issues"] == unknown.json()["issues"]


async def test_an_unauthenticated_request_is_refused(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        answer = await client.post(login_path(session_id), json=login_body(), headers=ALICE)
    assert answer.status_code == 401


async def test_a_plain_http_origin_is_refused_with_400(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        answer = await client.post(
            login_path(session_id), json=login_body(origin="http://example.org"), headers=headers()
        )
    assert answer.status_code == 400
    (issue,) = answer.json()["issues"]
    assert issue["code"] == "invalid_request"
    assert "origin" in issue["message"]
    assert PASSWORD not in answer.text


@pytest.mark.parametrize(
    "body",
    [
        {"origin": "https://example.org", "username": "alice"},
        {"origin": "https://example.org", "username": "alice", "password": 7},
        {"origin": "https://example.org", "username": "alice", "password": PASSWORD, "extra": 1},
        ["https://example.org", "alice", PASSWORD],
    ],
)
async def test_a_malformed_body_is_refused_with_400(tmp_path: Path, body: Any) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        answer = await client.post(login_path(session_id), json=body, headers=headers())
    assert answer.status_code == 400
    assert PASSWORD not in answer.text


@pytest.mark.parametrize(
    "raw",
    [
        b'{"origin": "https://example.org", "username": "alice", "password": "a", "password": "b"}',
        b'{"origin": ' + b"[" * 5000 + b"]" * 5000 + b"}",
        b'{"origin": "https://example.org", "username": "alice", "password": NaN}',
    ],
    ids=["duplicate-key", "deep-nesting", "non-finite"],
)
async def test_a_body_the_strict_decoder_refuses_is_refused_with_400(tmp_path: Path, raw: bytes) -> None:
    """The route decodes its body as tool calls do: no duplicate keys, bounded nesting, finite numbers."""
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        answer = await client.post(
            login_path(session_id), content=raw, headers={**headers(), "Content-Type": "application/json"}
        )
    assert answer.status_code == 400
    (issue,) = answer.json()["issues"]
    assert issue["code"] == "invalid_request"
    assert "alice" not in answer.text


async def test_a_body_that_is_not_json_is_refused_like_a_tool_call(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        answer = await client.post(login_path(session_id), content=b"origin=https://example.org", headers=headers())
    assert answer.status_code == 400
    assert answer.json() == {"error": "unsupported_content_type"}


async def test_an_oversize_body_is_refused_with_413(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        answer = await client.post(login_path(session_id), json=login_body(username="a" * 20_000), headers=headers())
    assert answer.status_code == 413


async def test_a_fifth_login_is_refused(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        statuses = [
            (await client.post(login_path(session_id), json=login_body(), headers=headers())).status_code
            for _ in range(5)
        ]
    assert statuses == [201, 201, 201, 201, 409]


async def test_a_closed_session_accepts_no_login(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        await client.post(
            "/api/v1/tools/browser_session_close", json={"browser_session_id": session_id}, headers=headers()
        )
        answer = await client.post(login_path(session_id), json=login_body(), headers=headers())
    assert answer.status_code == 404


async def test_only_post_is_accepted(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        answer = await client.get(login_path(session_id), headers=headers())
    assert answer.status_code == 405


async def test_the_route_is_not_an_mcp_tool(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running():
        http = httpx2.AsyncClient(verify=service.material.client_context(), trust_env=False, headers=headers())
        async with http:
            transport = streamable_http_client(f"https://localhost:{service.port}/mcp", http_client=http)
            async with Client(transport, mode="2026-07-28") as mcp:
                listed = await mcp.list_tools()
    names = {tool.name for tool in listed.tools}
    assert "browser_session_create" in names
    assert not any("login" in name or "authenticate" in name for name in names)


async def test_the_password_appears_in_no_log_line(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    service = deployment(tmp_path)
    async with service.running() as client:
        session_id = await open_session(client)
        await client.post(login_path(session_id), json=login_body(), headers=headers())
        await client.post(login_path(session_id), json=login_body(origin="http://bad"), headers=headers())
        await client.post(login_path("bs_unknown"), json=login_body(), headers=headers())
    assert caplog.records
    for record in caplog.records:
        assert PASSWORD not in record.getMessage()
        assert PASSWORD not in repr(record.__dict__)
