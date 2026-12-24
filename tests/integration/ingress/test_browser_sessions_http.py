"""Browser sessions through the configured service over real local HTTPS, by REST and MCP (R-G06, R-G11, R-G22, R-G24).

The service is started from files on disk with a fixture browser provider that
keeps its sessions in memory, so these tests cover the wiring of the session
store, the session and navigation tools, capability discovery, conflicts,
revocation and shutdown without starting a browser.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import signal
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from deployment_fixtures import Deployment
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from grenslan.contracts.registry import ToolRegistry
from grenslan.providers.contract import ProviderState
from grenslan.server.auth import token_digest

from fixture_providers import (
    FIXTURE_DOM,
    FIXTURE_PNG,
    FixtureBrowserProvider,
    FixtureBrowsers,
    FixtureSet,
    fixture_browser_settings,
    fixture_config,
    with_fixture_browsers,
)
from service_fixtures import service_data

pytestmark = pytest.mark.integration

MCP_VERSION = "2026-07-28"
BROWSER = "browser_a"
SESSION_TOOLS = ("browser_session_create", "browser_session_close")
NAVIGATE = "browser_navigate"
OBSERVE = "browser_observe"
INTERACT = "browser_interact"
PERMISSIONS = ["capabilities_get", NAVIGATE, OBSERVE, INTERACT, *SESSION_TOOLS]
REGISTRY = ToolRegistry.load()


def token(name: str) -> str:
    return f"browser-test-token-{name}-" + "b" * 32


def credential(application: str, agent: str = "agent") -> dict[str, Any]:
    return {
        "application_id": application,
        "token_sha256": token_digest(token(application)).hex(),
        "permissions": list(PERMISSIONS),
        "delegation": False,
        "identity": {"user_id": "user", "agent_id": agent},
    }


FETCHING = "app-z"
"""A caller that may also fetch artifacts."""
FOREIGN = "app-w"
"""Another application that may fetch artifacts."""
CREDENTIALS = {
    "app-x": credential("app-x"),
    "app-y": credential("app-y"),
    **{name: {**credential(name), "permissions": [*PERMISSIONS, "artifact_get"]} for name in (FETCHING, FOREIGN)},
}


def deployment(
    tmp_path: Path,
    *,
    browser: bool = True,
    state: ProviderState = "ready",
    navigating: bool = False,
    observing: bool = False,
    interacting: bool = False,
) -> tuple[Deployment, FixtureBrowsers]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    browsers = FixtureBrowsers(
        states={BROWSER: state}, navigating=navigating, observing=observing, interacting=interacting
    )
    running = Deployment(tmp_path, FixtureSet(), implementations=[browsers.implementation()])
    settings = fixture_browser_settings(max_sessions=16, max_sessions_per_application=8, max_sessions_per_context=4)
    running.write_providers(with_fixture_browsers(fixture_config(), {BROWSER: settings} if browser else {}))
    running.write(service_data(credentials=CREDENTIALS))
    return running, browsers


async def call(http: httpx2.AsyncClient, caller: str, tool: str, arguments: dict[str, Any]) -> httpx2.Response:
    response = await http.post(
        f"/api/v1/tools/{tool}", json=arguments, headers={"Authorization": f"Bearer {token(caller)}"}
    )
    errors = REGISTRY.output_errors(tool, response.json())
    assert errors == [], errors
    return response


async def create(http: httpx2.AsyncClient, caller: str) -> str:
    response = await call(http, caller, "browser_session_create", {})
    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope["status"] == "completed", envelope
    return str(envelope["result"]["session"]["browser_session_id"])


def provider(browsers: FixtureBrowsers) -> FixtureBrowserProvider:
    return browsers.instances[BROWSER]


@contextlib.asynccontextmanager
async def mcp(service: Deployment, caller: str) -> AsyncIterator[Client]:
    async with httpx2.AsyncClient(
        verify=service.material.client_context(),
        trust_env=False,
        headers={"Authorization": f"Bearer {token(caller)}"},
    ) as http:
        transport = streamable_http_client(
            f"https://localhost:{service.port}/mcp", http_client=http, terminate_on_close=False
        )
        async with Client(transport, mode=MCP_VERSION) as client:
            yield client


@pytest.mark.gate("R-G06")
async def test_rest_create_then_close_round_trip(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path)
    async with service.running() as http:
        created = await call(http, "app-x", "browser_session_create", {"lifetime_ms": 60_000})
        assert created.status_code == 200
        session = created.json()["result"]["session"]
        assert session["state"] == "open"
        assert session["identity_profile"] == "desktop"
        session_id = session["browser_session_id"]
        (handle,) = provider(browsers).open
        assert handle not in session_id

        closed = await call(http, "app-x", "browser_session_close", {"browser_session_id": session_id})
        assert closed.status_code == 200
        assert closed.json()["status"] == "completed"
        assert closed.json()["result"]["session"] == {**session, "state": "closed"}
        assert provider(browsers).closed == [handle]

        again = await call(http, "app-x", "browser_session_close", {"browser_session_id": session_id})
        assert again.status_code == 200
        assert again.json()["result"]["session"]["state"] == "closed"
        assert provider(browsers).closed == [handle]


@pytest.mark.gate("R-G11")
async def test_identical_agent_names_in_two_applications_cannot_close_each_others_sessions(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path)
    async with service.running() as http:
        mine = await create(http, "app-x")
        theirs = await create(http, "app-y")
        answers = [
            await call(http, "app-y", "browser_session_close", {"browser_session_id": mine}),
            await call(http, "app-x", "browser_session_close", {"browser_session_id": theirs}),
            await call(http, "app-y", "browser_session_close", {"browser_session_id": "bs_" + "A" * 43}),
        ]
        assert {answer.status_code for answer in answers} == {404}
        bodies = {json.dumps({k: v for k, v in a.json().items() if k != "request_id"}) for a in answers}
        assert len(bodies) == 1
        assert provider(browsers).closed == []
        assert len(provider(browsers).open) == 2

        own = await call(http, "app-x", "browser_session_close", {"browser_session_id": mine})
        assert own.status_code == 200
        assert own.json()["result"]["session"]["state"] == "closed"


@pytest.mark.gate("R-G22")
async def test_revoking_the_creating_credential_closes_its_sessions(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path)
    async with service.running() as http:
        revoked = await create(http, "app-x")
        (revoked_handle,) = provider(browsers).open
        kept = await create(http, "app-y")
        handles = set(provider(browsers).open)
        data = service_data(credentials={"app-y": CREDENTIALS["app-y"]})
        service.write(data)
        os.kill(os.getpid(), signal.SIGHUP)
        for _ in range(250):
            if provider(browsers).closed:
                break
            await asyncio.sleep(0.02)
        (closed,) = provider(browsers).closed
        assert closed == revoked_handle
        assert provider(browsers).open == handles - {revoked_handle}

        # A credential for the same context, issued after the revocation, cannot reach the closed session.
        service.write(service_data(credentials=CREDENTIALS))
        os.kill(os.getpid(), signal.SIGHUP)
        for _ in range(250):
            answer = await http.post(
                "/api/v1/tools/capabilities_get", json={}, headers={"Authorization": f"Bearer {token('app-x')}"}
            )
            if answer.status_code == 200:
                break
            await asyncio.sleep(0.02)
        gone = await call(http, "app-x", "browser_session_close", {"browser_session_id": revoked})
        assert gone.status_code == 404
        still = await call(http, "app-y", "browser_session_close", {"browser_session_id": kept})
        assert still.json()["result"]["session"]["state"] == "closed"


@pytest.mark.gate("R-G06")
async def test_mcp_create_and_close(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path)
    async with service.running(), mcp(service, "app-x") as client:
        created = await client.call_tool("browser_session_create", {})
        assert created.is_error is False
        envelope = created.structured_content
        assert envelope is not None
        assert REGISTRY.output_errors("browser_session_create", envelope) == []
        session_id = envelope["result"]["session"]["browser_session_id"]
        (handle,) = provider(browsers).open

        closed = await client.call_tool("browser_session_close", {"browser_session_id": session_id})
        envelope = closed.structured_content
        assert envelope is not None
        assert REGISTRY.output_errors("browser_session_close", envelope) == []
        assert envelope["status"] == "completed"
        assert envelope["result"]["session"]["state"] == "closed"
    assert provider(browsers).closed == [handle]


@pytest.mark.gate("R-G11")
async def test_mcp_close_of_another_owners_session_answers_as_an_unknown_id(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path)
    async with service.running():
        async with mcp(service, "app-x") as owner:
            created = await owner.call_tool("browser_session_create", {})
            assert created.structured_content is not None
            session_id = created.structured_content["result"]["session"]["browser_session_id"]
        answers = []
        async with mcp(service, "app-y") as other:
            for target in (session_id, "bs_" + "A" * 43):
                closed = await other.call_tool("browser_session_close", {"browser_session_id": target})
                envelope = closed.structured_content
                assert envelope is not None
                assert REGISTRY.output_errors("browser_session_close", envelope) == []
                answers.append((closed.is_error, {k: v for k, v in envelope.items() if k != "request_id"}))
        crossed, unknown = answers
        assert crossed == unknown
        assert unknown[1]["status"] == "failed"
        assert [(i["code"], i["message"]) for i in unknown[1]["issues"]] == [
            ("not_found", "no browser session with this ID is available to this context")
        ]
        assert provider(browsers).closed == []
        assert len(provider(browsers).open) == 1


async def discovered(service: Deployment) -> tuple[list[str], dict[str, dict[str, Any]]]:
    async with mcp(service, "app-x") as client:
        listed = [tool.name for tool in (await client.list_tools()).tools]
        described = await client.call_tool("capabilities_get", {})
    assert described.structured_content is not None
    entries = described.structured_content["result"]["capabilities"]
    return listed, {entry["name"]: entry for entry in entries}


@pytest.mark.gate("R-G24")
async def test_browser_tools_are_listed_only_when_a_browser_provider_is_configured(tmp_path: Path) -> None:
    with_browser, _ = deployment(tmp_path / "with")
    async with with_browser.running():
        listed, entries = await discovered(with_browser)
    assert set(SESSION_TOOLS) <= set(listed)
    assert all(entries[tool]["status"] == "enabled" for tool in SESSION_TOOLS)
    # The provider does not declare browser.navigate, so navigation is not offered.
    assert NAVIGATE not in listed
    assert entries[NAVIGATE]["status"] == "disabled"

    without_browser, _ = deployment(tmp_path / "without", browser=False)
    async with without_browser.running():
        listed, entries = await discovered(without_browser)
    assert not set(SESSION_TOOLS) & set(listed)
    assert "capabilities_get" in listed
    assert all(entries[tool]["status"] == "disabled" for tool in SESSION_TOOLS)


@pytest.mark.gate("R-G24")
async def test_browser_tools_stay_listed_as_unavailable_while_their_provider_is_not_ready(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path, state="unavailable")
    async with service.running() as http:
        listed, entries = await discovered(service)
        refused = await call(http, "app-x", "browser_session_create", {})
    assert set(SESSION_TOOLS) <= set(listed)
    assert all(entries[tool]["status"] == "unavailable" for tool in SESSION_TOOLS)
    assert refused.status_code == 200
    assert refused.json()["status"] == "failed"
    assert [issue["code"] for issue in refused.json()["issues"]] == ["provider_unavailable"]
    assert provider(browsers).events == [("shutdown", "")]


@pytest.mark.gate("R-G24")
async def test_create_without_a_browser_provider_is_refused_as_unavailable(tmp_path: Path) -> None:
    service, _ = deployment(tmp_path, browser=False)
    async with service.running() as http:
        refused = await call(http, "app-x", "browser_session_create", {})
    assert refused.status_code == 200
    envelope = refused.json()
    assert envelope["status"] == "failed"
    assert [issue["code"] for issue in envelope["issues"]] == ["provider_unavailable"]
    assert "result" not in envelope


@pytest.mark.gate("R-G06")
async def test_capabilities_report_the_session_limits_as_limitations(tmp_path: Path) -> None:
    service, _ = deployment(tmp_path)
    async with service.running():
        _, entries = await discovered(service)
    statement = "sessions last at most 300000 ms; at most 4 open sessions per context, 8 per application, 16 in all"
    for tool in SESSION_TOOLS:
        assert statement in entries[tool]["limitations"]
    assert BROWSER not in json.dumps(entries)


@pytest.mark.gate("R-G22")
async def test_shutdown_closes_open_sessions_before_providers_stop(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path)
    async with service.running() as http:
        await create(http, "app-x")
        await create(http, "app-y")
        handles = set(provider(browsers).open)
    events = provider(browsers).events
    assert events[-1] == ("shutdown", "")
    assert {handle for event, handle in events[:-1] if event == "close"} == handles
    assert provider(browsers).open == set()


NAVIGATION_NOTE = (
    "Navigation waits for load unless wait_until says otherwise; selectors are standard CSS matched in the main "
    "frame (at most 1024 characters); each session has one page; navigation is bounded by the request deadline and "
    "the browser's navigation timeout."
)


@pytest.mark.gate("R-G24")
async def test_browser_navigate_is_listed_with_a_navigating_provider(tmp_path: Path) -> None:
    service, _ = deployment(tmp_path, navigating=True)
    async with service.running():
        listed, entries = await discovered(service)
    assert NAVIGATE in listed
    assert entries[NAVIGATE]["status"] == "enabled"
    assert NAVIGATION_NOTE in entries[NAVIGATE]["limitations"]


async def navigation_started(browsers: FixtureBrowsers) -> None:
    async with asyncio.timeout(5):
        while not any(event == "navigate" for event, _ in provider(browsers).events):
            await asyncio.sleep(0.01)


def conflict_issues(envelope: dict[str, Any]) -> list[tuple[str, str]]:
    return [(issue["code"], issue["message"]) for issue in envelope["issues"]]


BUSY = [("conflict", "another action is in progress on this browser session")]


@pytest.mark.gate("R-G06")
async def test_rest_answers_409_for_a_conflict(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path, navigating=True)
    async with service.running() as http:
        session_id = await create(http, "app-x")
        provider(browsers).navigate_gate = gate = asyncio.Event()
        arguments = {"browser_session_id": session_id, "url": "https://example.com/"}
        first = asyncio.create_task(call(http, "app-x", NAVIGATE, arguments))
        await navigation_started(browsers)
        second = await call(http, "app-x", NAVIGATE, arguments)
        gate.set()
        finished = await first
    assert second.status_code == 409
    assert second.json()["status"] == "failed"
    assert conflict_issues(second.json()) == BUSY
    assert finished.status_code == 200
    page = finished.json()["result"]["page"]
    assert (page["browser_session_id"], page["url"], page["complete"]) == (session_id, "https://example.com/", True)


@pytest.mark.gate("R-G06")
async def test_mcp_answers_a_conflict_as_a_tool_result(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path, navigating=True)
    async with service.running(), mcp(service, "app-x") as client:
        created = await client.call_tool("browser_session_create", {})
        assert created.structured_content is not None
        session_id = created.structured_content["result"]["session"]["browser_session_id"]
        provider(browsers).navigate_gate = gate = asyncio.Event()
        arguments = {"browser_session_id": session_id, "url": "https://example.com/"}
        first = asyncio.create_task(client.call_tool(NAVIGATE, arguments))
        await navigation_started(browsers)
        second = await client.call_tool(NAVIGATE, arguments)
        gate.set()
        finished = await first
    envelope = second.structured_content
    assert envelope is not None
    assert REGISTRY.output_errors(NAVIGATE, envelope) == []
    assert second.is_error is True
    assert envelope["status"] == "failed"
    assert conflict_issues(envelope) == BUSY
    assert finished.structured_content is not None
    assert finished.structured_content["status"] == "completed"


OBSERVATION_NOTE = (
    "Observation returns at most 200 headings, links and elements each and max_chars characters of text "
    "(default 16000); names and texts are cut to 512 characters and longer URLs are dropped; open shadow roots "
    "are read as part of the page, and up to 16 rendered child frames are returned in frames, sharing those "
    "bounds after the page; dom and screenshot are published as artifacts of one browser capture, each frame's "
    "dom as its own, the screenshot full page and clipped to the browser's limits; continuation is not "
    "supported."
)


@pytest.mark.gate("R-G24")
async def test_browser_observe_is_listed_with_an_observing_provider(tmp_path: Path) -> None:
    navigating, _ = deployment(tmp_path / "navigating", navigating=True)
    async with navigating.running():
        listed, entries = await discovered(navigating)
    assert OBSERVE not in listed
    assert entries[OBSERVE]["status"] == "disabled"

    observing, _ = deployment(tmp_path / "observing", navigating=True, observing=True)
    async with observing.running():
        listed, entries = await discovered(observing)
    assert OBSERVE in listed
    assert entries[OBSERVE]["status"] == "enabled"
    assert OBSERVATION_NOTE in entries[OBSERVE]["limitations"]


@pytest.mark.gate("R-G06")
async def test_rest_observe_during_a_navigate_answers_409(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path, navigating=True, observing=True)
    async with service.running() as http:
        session_id = await create(http, "app-x")
        provider(browsers).navigate_gate = gate = asyncio.Event()
        navigation = {"browser_session_id": session_id, "url": "https://example.com/"}
        first = asyncio.create_task(call(http, "app-x", NAVIGATE, navigation))
        await navigation_started(browsers)
        observed = await call(http, "app-x", OBSERVE, {"browser_session_id": session_id})
        gate.set()
        finished = await first
        after = await call(http, "app-x", OBSERVE, {"browser_session_id": session_id})
    assert observed.status_code == 409
    assert observed.json()["status"] == "failed"
    assert conflict_issues(observed.json()) == BUSY
    assert finished.status_code == 200
    assert after.status_code == 200
    assert after.json()["status"] == "completed"
    assert [event for event, _ in provider(browsers).events].count("observe") == 1


@pytest.mark.gate("R-G06")
async def test_mcp_observe_round_trip(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path, navigating=True, observing=True)
    async with service.running(), mcp(service, "app-x") as client:
        created = await client.call_tool("browser_session_create", {})
        assert created.structured_content is not None
        session_id = created.structured_content["result"]["session"]["browser_session_id"]
        navigated = await client.call_tool(NAVIGATE, {"browser_session_id": session_id, "url": "https://example.com/a"})
        assert navigated.structured_content is not None
        navigated_state = navigated.structured_content["result"]["page"]["page_state_id"]
        observed = await client.call_tool(OBSERVE, {"browser_session_id": session_id})
        unknown = await client.call_tool(OBSERVE, {"browser_session_id": "bs_unknown"})
        (handle,) = provider(browsers).open
    envelope = observed.structured_content
    assert envelope is not None
    assert REGISTRY.output_errors(OBSERVE, envelope) == []
    assert observed.is_error is False
    assert envelope["status"] == "completed"
    result = envelope["result"]
    assert result["page"]["page_state_id"].startswith("ps_")
    assert result["page"]["page_state_id"] != navigated_state
    assert result["page"]["url"] == "https://example.com/a"
    assert result["text"] == "Fixture text"
    assert result["links"] == [
        {
            "original_url": "/next",
            "resolved_url": "https://example.com/next",
            "anchor_text": "Next",
            "relation": "internal",
        }
    ]
    [element] = result["elements"]
    assert element["element_id"].startswith("el_")
    assert (element["role"], element["name"], element["actions"]) == ("button", "Go", ["click"])
    assert handle not in json.dumps(envelope)
    assert unknown.structured_content is not None
    assert unknown.is_error is True
    assert [issue["code"] for issue in unknown.structured_content["issues"]] == ["not_found"]


@pytest.mark.gate("R-G06", "R-G19", "R-G22")
async def test_rest_observe_with_dom_and_screenshot_then_artifact_get(tmp_path: Path) -> None:
    service, _ = deployment(tmp_path, navigating=True, observing=True)
    async with service.running() as http:
        session_id = await create(http, FETCHING)
        navigation = {"browser_session_id": session_id, "url": "https://example.com/a"}
        assert (await call(http, FETCHING, NAVIGATE, navigation)).status_code == 200
        include = ["text", "dom", "screenshot"]
        observed = await call(http, FETCHING, OBSERVE, {"browser_session_id": session_id, "include": include})
        envelope = observed.json()
        closed = await call(http, FETCHING, "browser_session_close", {"browser_session_id": session_id})
        assert closed.status_code == 200
        fetched: list[httpx2.Response] = []
        foreign: list[httpx2.Response] = []
        for artifact in envelope["result"].get("artifacts", []):
            path = f"/api/v1/artifacts/{artifact['artifact_id']}"
            fetched.append(await http.get(path, headers={"Authorization": f"Bearer {token(FETCHING)}"}))
            foreign.append(await http.get(path, headers={"Authorization": f"Bearer {token(FOREIGN)}"}))
        without_get = await call(http, "app-x", "browser_session_create", {})
        other_session = without_get.json()["result"]["session"]["browser_session_id"]
        await call(http, "app-x", NAVIGATE, {"browser_session_id": other_session, "url": "https://example.com/b"})
        refused = await call(http, "app-x", OBSERVE, {"browser_session_id": other_session, "include": ["dom"]})
    assert observed.status_code == 200
    assert envelope["status"] == "completed", envelope
    result = envelope["result"]
    capture = result["page"]["capture"]
    assert (capture["method"], capture["cache_status"]) == ("browser", "live")
    assert (capture["requested_url"], capture["final_url"]) == ("https://example.com/a", "https://example.com/a")
    dom, screenshot = result["artifacts"]
    assert [dom["media_type"], screenshot["media_type"]] == ["text/html", "image/png"]
    assert {dom["capture_id"], screenshot["capture_id"]} == {capture["capture_id"]}
    assert [response.status_code for response in fetched] == [200, 200]
    assert [response.content for response in fetched] == [FIXTURE_DOM, FIXTURE_PNG]
    assert [hashlib.sha256(response.content).hexdigest() for response in fetched] == [
        dom["sha256"],
        screenshot["sha256"],
    ]
    assert [response.status_code for response in foreign] == [404, 404]
    assert refused.status_code == 200
    assert refused.json()["status"] == "partial"
    assert [issue["code"] for issue in refused.json()["issues"]] == ["artifact_unavailable"]
    assert "artifacts" not in refused.json()["result"]


async def observed_button(http: httpx2.AsyncClient, caller: str) -> tuple[str, str, str]:
    """A new session of ``caller`` navigated and observed: its ID, page state and the fixture button's element ID."""
    session_id = await create(http, caller)
    navigated = await call(http, caller, NAVIGATE, {"browser_session_id": session_id, "url": "https://example.com/a"})
    assert navigated.json()["status"] == "completed", navigated.text
    observed = (await call(http, caller, OBSERVE, {"browser_session_id": session_id})).json()
    [button] = [element for element in observed["result"]["elements"] if element["name"] == "Go"]
    return session_id, observed["result"]["page"]["page_state_id"], button["element_id"]


@pytest.mark.gate("R-G08")
async def test_rest_interact_round_trip_matches_the_output_schema(tmp_path: Path) -> None:
    service, browsers = deployment(tmp_path, navigating=True, observing=True, interacting=True)
    async with service.running() as http:
        session_id, state, element_id = await observed_button(http, "app-x")
        clicked = await call(
            http,
            "app-x",
            INTERACT,
            {
                "browser_session_id": session_id,
                "page_state_id": state,
                "action": {"type": "click", "element_id": element_id},
            },
        )
        stale = await call(
            http,
            "app-x",
            INTERACT,
            {
                "browser_session_id": session_id,
                "page_state_id": "ps_old",
                "action": {"type": "click", "element_id": element_id},
            },
        )
        foreign = await call(
            http,
            "app-y",
            INTERACT,
            {
                "browser_session_id": session_id,
                "page_state_id": state,
                "action": {"type": "click", "element_id": element_id},
            },
        )
    assert clicked.status_code == 200, clicked.text
    envelope = clicked.json()
    assert envelope["status"] == "completed"
    assert envelope["result"]["effect"] == "observed"
    assert envelope["result"]["irreversible"] is False
    assert envelope["result"]["page"]["page_state_id"] == state
    [request] = provider(browsers).interactions
    assert request.session not in clicked.text
    assert [issue["code"] for issue in stale.json()["issues"]] == ["stale_handle"]
    assert [issue["code"] for issue in foreign.json()["issues"]] == ["not_found"]


@pytest.mark.gate("R-G08")
async def test_mcp_interact_round_trip_matches_the_output_schema(tmp_path: Path) -> None:
    service, _ = deployment(tmp_path, navigating=True, observing=True, interacting=True)
    async with service.running() as http:
        session_id, state, element_id = await observed_button(http, "app-x")
        async with mcp(service, "app-x") as client:
            listed = {tool.name for tool in (await client.list_tools()).tools}
            clicked = await client.call_tool(
                INTERACT,
                {
                    "browser_session_id": session_id,
                    "page_state_id": state,
                    "action": {"type": "click", "element_id": element_id},
                },
            )
    assert INTERACT in listed
    envelope = clicked.structured_content
    assert envelope is not None
    assert REGISTRY.output_errors(INTERACT, envelope) == []
    assert clicked.is_error is False
    assert (envelope["status"], envelope["result"]["effect"]) == ("completed", "observed")


@pytest.mark.gate("R-G08")
@pytest.mark.parametrize(
    "action",
    [
        {"type": "evaluate", "script": "document.forms[0].submit()"},
        {"type": "click", "element_id": "el_x", "script": "alert(1)"},
        {"type": "fill", "element_id": "el_x", "value": "x", "selector": "form"},
    ],
)
async def test_an_arbitrary_script_or_selector_action_is_rejected_before_the_browser(
    tmp_path: Path, action: dict[str, Any]
) -> None:
    service, browsers = deployment(tmp_path, navigating=True, observing=True, interacting=True)
    async with service.running() as http:
        session_id, state, _ = await observed_button(http, "app-x")
        answer = await call(
            http, "app-x", INTERACT, {"browser_session_id": session_id, "page_state_id": state, "action": action}
        )
    assert answer.status_code == 400, answer.text
    assert [issue["code"] for issue in answer.json()["issues"]] == ["invalid_request"]
    assert provider(browsers).interactions == []
