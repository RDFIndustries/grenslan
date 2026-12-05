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
    seen_by_model = json.dumps([step.detail for step in model_steps(steps)])
    assert "inline_base64" not in seen_by_model
    assert PNG_BASE64_PREFIX not in seen_by_model
    assert [step.action for step in steps if step.actor == "host"] == ["save_resource"]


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
