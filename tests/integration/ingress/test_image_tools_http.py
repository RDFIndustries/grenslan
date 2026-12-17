"""The image tools over real local HTTPS, through MCP and REST, with the real confined parser worker: an uploaded
image opened, cropped and delivered inline, then inspected (TC-023, TC-031, TC-032, D-G03).
"""

from __future__ import annotations

import base64
import io
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from deployment_fixtures import Deployment
from jsonschema import Draft202012Validator, FormatChecker
from PIL import Image

from grenslan.contracts.registry import ToolRegistry
from grenslan.extraction import families
from grenslan.server.auth import token_digest
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

from fixture_providers import FixtureSet, fixture_config
from independent_client import IndependentClient
from service_fixtures import service_data

pytestmark = [pytest.mark.integration, pytest.mark.gate("D-G03")]

REGISTRY = ToolRegistry.load()
TOKEN = "image-tools-test-token-" + "a" * 32
PERMISSIONS = ("capabilities_get", "artifact_get", "upload", "image_open", "image_inspect", "image_transform")


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


def deployment(tmp_path: Path) -> Deployment:
    running = Deployment(tmp_path, FixtureSet(), implementations=[families.implementation(families.IMAGE)])
    providers = fixture_config()
    providers["providers"]["image"] = {"family": "content", "implementation": "image", "enabled": True, "limits": {}}
    providers["routing"]["content"] = ["image"]
    running.write_providers(providers)
    credential = {
        "application_id": "app-x",
        "token_sha256": token_digest(TOKEN).hex(),
        "permissions": list(PERMISSIONS),
        "delegation": False,
        "identity": {"user_id": "user", "agent_id": "agent"},
    }
    running.write(service_data(credentials={"owner": credential}))
    return running


def picture() -> bytes:
    image = Image.new("RGB", (64, 32), "white")
    image.paste((200, 0, 0), (0, 0, 16, 8))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def valid(tool: str, envelope: dict[str, Any]) -> dict[str, Any]:
    validator = Draft202012Validator(REGISTRY.output_schema(tool), format_checker=FormatChecker())
    assert list(validator.iter_errors(envelope)) == [], tool
    return envelope


async def test_image_tools_over_mcp_and_rest(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        uploaded = await http.post(
            "/api/v1/uploads",
            content=picture(),
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/octet-stream"},
        )
        assert uploaded.status_code == 201, uploaded.text
        uri = uploaded.json()["artifact"]["uri"]
        base_url = str(http.base_url).rstrip("/")
        async with IndependentClient(base_url, TOKEN, service.material.ca_file) as consumer:
            opened = valid("image_open", await consumer.mcp("image_open", {"artifact_uri": uri}))
            assert opened["status"] == "completed", opened["issues"]
            assert opened["result"]["detected_format"] == "png"
            status, cropped = await consumer.rest(
                "image_transform",
                {
                    "artifact_uri": uri,
                    "operation": "crop",
                    "region": {"coordinate_space": "pixels", "x": 0, "y": 0, "width": 16, "height": 8},
                    "delivery": "inline",
                },
            )
            assert status == 200
            valid("image_transform", cropped)
            assert cropped["status"] == "completed", cropped["issues"]
            inline = cropped["result"]["inline"]
            crop = Image.open(io.BytesIO(base64.b64decode(inline["inline_base64"])))
            assert crop.size == (16, 8)
            assert crop.convert("RGB").getpixel((8, 4)) == (200, 0, 0)
            derived = cropped["result"]["artifact"]["uri"]
            inspected = valid("image_inspect", await consumer.mcp("image_inspect", {"artifact_uri": derived}))
            assert inspected["status"] == "completed", inspected["issues"]
            assert (inspected["result"]["image"]["width"], inspected["result"]["image"]["height"]) == (16, 8)
