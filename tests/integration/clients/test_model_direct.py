"""The model-direct client sample against a real local Grenslan over HTTPS.

A scripted run stands in for a model calling Grenslan's tools through a host's
MCP connection. The fixture browser stages a fixed DOM and screenshot as real
artifacts, so no browser is started.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from client_fixtures import TOKEN, client_deployment
from deployment_fixtures import Deployment
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS
from model_direct import SYSTEM_PROMPT_GUIDANCE, Host, Identity, Step, scripted_run

from fixture_providers import FIXTURE_DOM, FIXTURE_PNG

pytestmark = pytest.mark.integration

ANALYST = Identity("alice", "analyst", "chat-1")
PNG_BASE64_PREFIX = "iVBORw0KGgo"


class Storage:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    async def __call__(self, data: bytes, artifact: Mapping[str, Any]) -> str:
        reference = f"saved-{len(self.files) + 1}"
        self.files[reference] = data
        return reference


def host(service: Deployment, identity: Identity = ANALYST) -> Host:
    return Host(f"https://localhost:{service.port}", TOKEN, service.material.ca_file, identity)


def model_steps(steps: list[Step]) -> list[Step]:
    return [step for step in steps if step.actor == "model"]


def released_uris(steps: list[Step]) -> list[str]:
    return [step.detail["artifact_uri"] for step in model_steps(steps) if step.action == "artifact_release"]


async def test_a_model_reads_text_inline_and_the_host_saves_the_image(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    storage = Storage()
    async with service.running(), host(service) as connection:
        steps = await scripted_run(connection, "https://example.com/a", storage)
        after = [await connection.tool("artifact_get", {"artifact_uri": uri}) for uri in released_uris(steps)]
    texts = [step.detail["text"] for step in model_steps(steps) if "text" in step.detail]
    assert texts == [FIXTURE_DOM.decode()]
    assert list(storage.files.values()) == [FIXTURE_PNG]
    assert len(released_uris(steps)) == 2
    assert [[issue["code"] for issue in answer["issues"]] for answer in after] == [["not_found"], ["not_found"]]
    seen_by_model = json.dumps([step.detail["seen"] for step in model_steps(steps)])
    assert "inline_base64" not in seen_by_model
    assert PNG_BASE64_PREFIX not in seen_by_model
    assert [step.action for step in steps if step.actor == "host"] == ["save_resource"]
    assert all("seen" in step.detail for step in model_steps(steps))


async def test_an_inline_answer_that_does_not_fit_falls_back_to_the_host(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    storage = Storage()
    async with service.running(), host(service) as connection:
        steps = await scripted_run(connection, "https://example.com/a", storage, inline_limit=16)
    assert not [step for step in model_steps(steps) if "text" in step.detail]
    assert sorted(storage.files.values()) == sorted([FIXTURE_DOM, FIXTURE_PNG])
    assert [step.action for step in steps if step.actor == "host"] == ["save_resource", "save_resource"]


async def test_another_agent_s_resource_read_answers_not_found(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    async with service.running():
        async with host(service) as connection:
            created = await connection.tool("browser_session_create", {})
            session = created["result"]["session"]["browser_session_id"]
            await connection.tool("browser_navigate", {"browser_session_id": session, "url": "https://example.com/a"})
            observed = await connection.tool("browser_observe", {"browser_session_id": session, "include": ["dom"]})
        (dom,) = observed["result"]["artifacts"]
        async with host(service, Identity("alice", "other-agent", "chat-1")) as other:
            with pytest.raises(MCPError) as excinfo:
                await other.save_resource(dom, Storage())
    assert excinfo.value.code == INVALID_PARAMS
    assert excinfo.value.message == "resource not found"


def test_the_system_prompt_guidance_mentions_release_and_binary() -> None:
    assert "artifact_release" in SYSTEM_PROMPT_GUIDANCE
    assert "inline" in SYSTEM_PROMPT_GUIDANCE
    assert "binary" in SYSTEM_PROMPT_GUIDANCE


OVER_READ_LIMIT = (
    "the artifact is larger than the MCP read limit; download it over HTTPS with artifact_get delivery download"
)


class OverReadLimit(Host):
    """A host whose MCP reads are refused as Grenslan refuses one over its read limit.

    The fixture's artifacts are smaller than any read limit at which an
    observation still fits, so the refusal is produced here; the download that
    follows is real.
    """

    async def _read(self, artifact: Mapping[str, Any]) -> bytes:
        raise MCPError(INVALID_PARAMS, OVER_READ_LIMIT)


async def test_an_artifact_over_the_mcp_read_limit_is_saved_over_https(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    storage = Storage()
    async with service.running():
        connection = OverReadLimit(f"https://localhost:{service.port}", TOKEN, service.material.ca_file, ANALYST)
        async with connection:
            steps = await scripted_run(connection, "https://example.com/a", storage)
    assert list(storage.files.values()) == [FIXTURE_PNG]
    assert [(step.action, step.detail["via"]) for step in steps if step.actor == "host"] == [("save_resource", "https")]
    assert len(released_uris(steps)) == 2


class Base64Text(Host):
    """A host whose inline answers come back as base64, as a text artifact that is not UTF-8 would."""

    async def tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        envelope = await super().tool(name, arguments)
        if name == "artifact_get" and arguments.get("delivery") == "inline" and envelope["status"] == "completed":
            (item,) = envelope["result"]["content"]
            item["inline_base64"] = "PCFET0NUWVBF"
            del item["text"]
        return envelope


async def test_a_text_artifact_inlined_as_base64_goes_to_the_host(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    storage = Storage()
    async with service.running():
        connection = Base64Text(f"https://localhost:{service.port}", TOKEN, service.material.ca_file, ANALYST)
        async with connection:
            steps = await scripted_run(connection, "https://example.com/a", storage)
    assert sorted(storage.files.values()) == sorted([FIXTURE_DOM, FIXTURE_PNG])
    assert not [step for step in model_steps(steps) if "text" in step.detail]
    assert len(released_uris(steps)) == 2


class FailingStorage(Storage):
    async def __call__(self, data: bytes, artifact: Mapping[str, Any]) -> str:
        if artifact["media_type"] == "image/png":
            raise OSError("the host's storage is unavailable")
        return await super().__call__(data, artifact)


async def test_a_failed_host_save_keeps_that_artifact_and_the_run_goes_on(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    storage = FailingStorage()
    async with service.running(), host(service) as connection:
        steps = await scripted_run(connection, "https://example.com/a", storage, inline_limit=16)
        png = next(step.detail["artifact_uri"] for step in steps if step.action == "not_saved")
        kept = await connection.tool("artifact_get", {"artifact_uri": png})
    assert list(storage.files.values()) == [FIXTURE_DOM]
    assert len(released_uris(steps)) == 1
    assert kept["result"]["artifact"]["availability"] == "available"
    assert steps[-1].action == "browser_session_close"


PASSWORD = "s3ntinel-Passw0rd"  # noqa: S105 - a sentinel searched for in what the model sees


@pytest.mark.gate("R-G08")
async def test_a_host_supplies_a_login_out_of_band(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    async with service.running(), host(service) as connection:
        created = await connection.tool("browser_session_create", {})
        session = created["result"]["session"]["browser_session_id"]
        await connection.tool("browser_navigate", {"browser_session_id": session, "url": "https://example.com/a"})
        # The host asks the user for the login and supplies it over REST; the model gets only the login ID.
        login_id = await connection.add_login(session, "https://example.com", "alice", PASSWORD)
        observed = await connection.tool("browser_observe", {"browser_session_id": session, "include": ["elements"]})
        state = observed["result"]["page"]["page_state_id"]
        ids = {element["name"]: element["element_id"] for element in observed["result"]["elements"]}
        action = {"type": "fill_login", "element_id": ids["Password"], "login_id": login_id, "field": "password"}
        typed = await connection.tool(
            "browser_interact", {"browser_session_id": session, "page_state_id": state, "action": action}
        )
        tools = {tool.name for tool in (await connection._client().list_tools()).tools}
    assert typed["status"] == "completed", typed
    assert PASSWORD not in json.dumps([observed, typed])
    assert "browser_interact" in tools
    assert not any("login" in name for name in tools)
