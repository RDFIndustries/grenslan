"""The document tools over an uploaded workbook, on real local HTTPS through MCP and REST, with the real confined
parser worker: inspected, read by sheet, tabulated and searched; render refused, the original delivered
(T-409, D-G03).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import binary_fixtures as fx
import pytest
from deployment_fixtures import Deployment
from jsonschema import Draft202012Validator, FormatChecker

from grenslan.contracts.registry import ToolRegistry
from grenslan.extraction import families
from grenslan.server.auth import token_digest
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

from fixture_providers import FixtureSet, fixture_config
from independent_client import IndependentClient
from service_fixtures import service_data

pytestmark = [pytest.mark.integration, pytest.mark.gate("D-G04")]

REGISTRY = ToolRegistry.load()
TOKEN = "office-tools-test-token-" + "a" * 32
PERMISSIONS = (
    "capabilities_get",
    "artifact_get",
    "upload",
    "document_inspect",
    "document_read",
    "document_find",
    "document_tables",
    "document_render",
)


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


def deployment(tmp_path: Path) -> Deployment:
    running = Deployment(tmp_path, FixtureSet(), implementations=[families.implementation(families.OFFICE)])
    providers = fixture_config()
    providers["providers"]["office"] = {"family": "content", "implementation": "office", "enabled": True, "limits": {}}
    providers["routing"]["content"] = ["office"]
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


def valid(tool: str, envelope: dict[str, Any]) -> dict[str, Any]:
    validator = Draft202012Validator(REGISTRY.output_schema(tool), format_checker=FormatChecker())
    assert list(validator.iter_errors(envelope)) == [], tool
    return envelope


async def test_workbook_tools_over_mcp_and_rest(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    workbook = fx.xlsx_rich()
    async with service.running() as http:
        uploaded = await http.post(
            "/api/v1/uploads",
            content=workbook,
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/octet-stream"},
        )
        assert uploaded.status_code == 201, uploaded.text
        uri = uploaded.json()["artifact"]["uri"]
        base_url = str(http.base_url).rstrip("/")
        async with IndependentClient(base_url, TOKEN, service.material.ca_file) as consumer:
            inspected = valid("document_inspect", await consumer.mcp("document_inspect", {"artifact_uri": uri}))
            assert inspected["status"] == "completed", inspected["issues"]
            sheets = [node for node in inspected["result"]["structure"] if node["type"] == "sheet"]
            assert [(node["locator"]["sheet"], node["label"]) for node in sheets] == [
                ("Sales", "visible"),
                ("Hidden", "hidden"),
            ]

            status, read = await consumer.rest("document_read", {"artifact_uri": uri, "selection": {"sheet": "Sales"}})
            assert status == 200
            valid("document_read", read)
            assert read["status"] == "completed", read["issues"]
            assert read["result"]["content"][0]["locator"]["cells"] == "A1"

            tables = valid("document_tables", await consumer.mcp("document_tables", {"artifact_uri": uri}))
            assert tables["status"] == "completed", tables["issues"]
            cells = {cell["locator"]["cells"]: cell for cell in tables["result"]["tables"][0]["cells"]}
            assert (cells["B4"]["formula"], cells["B4"]["cached_value"]) == ("=SUM(B2:B3)", 5.5)

            status, found = await consumer.rest("document_find", {"artifact_uri": uri, "query": "Pens"})
            assert status == 200
            valid("document_find", found)
            assert [match["locator"]["cells"] for match in found["result"]["matches"]] == ["A2"]

            rendered = valid(
                "document_render",
                await consumer.mcp("document_render", {"artifact_uri": uri, "selection": {"sheet": "Sales"}}),
            )
            assert rendered["status"] == "failed"
            assert rendered["issues"][0]["code"] == "unsupported_capability"
            assert "deliver the original" in rendered["issues"][0]["message"]

            original = valid(
                "document_read",
                await consumer.mcp("document_read", {"artifact_uri": uri, "representation": "original"}),
            )
            assert original["status"] == "completed"
            assert original["result"]["artifacts"][0]["sha256"] == uploaded.json()["artifact"]["sha256"]
