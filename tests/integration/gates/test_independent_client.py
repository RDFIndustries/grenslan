"""An independent consumer sees schema-conformant envelopes and only implemented tools (T-450, T-495).

The client in ``independent_client.py`` uses only the public HTTPS interfaces,
an application token and the service CA. These tests check that it imports
nothing from Grenslan or a consumer framework, that every envelope it receives
validates against the published Tool Schemas, that MCP and REST map issues the
same way, and that no tool outside the enabled set is advertised as available.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from deployment_fixtures import Deployment
from jsonschema import Draft202012Validator, FormatChecker

from independent_fixtures import ENABLED, FULL_TOKEN, LIMITED_TOKEN, client, service

pytestmark = pytest.mark.integration
__all__ = ["service"]

ROOT = Path(__file__).parents[3]
SCHEMAS = json.loads((ROOT / "docs" / "contracts" / "TOOL_SCHEMAS.json").read_text(encoding="utf-8"))


def output_validator(tool: str) -> Draft202012Validator:
    schema = {**SCHEMAS["tools"][tool]["outputSchema"], "$defs": SCHEMAS["$defs"]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


@pytest.mark.gate("F-G20")
def test_the_independent_client_imports_nothing_from_grenslan() -> None:
    """Its imports are limited to the standard library, the HTTP client and the MCP SDK."""
    source = (ROOT / "tests" / "support" / "independent_client.py").read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add((node.module or "").split(".")[0])
    allowed = {"__future__", "base64", "collections", "contextlib", "json", "pathlib", "ssl", "typing", "httpx2", "mcp"}
    assert imported <= allowed
    assert "grenslan" not in imported


@pytest.mark.gate("F-G20")
async def test_envelopes_match_the_published_schemas(service: Deployment) -> None:
    calls = [
        ("web_search", {"query": "grenslan"}),
        ("image_search", {"query": "grenslan"}),
        ("capabilities_get", {}),
        ("web_search", {"query": ""}),
    ]
    async with client(service) as consumer:
        for tool, arguments in calls:
            _, over_rest = await consumer.rest(tool, arguments)
            over_mcp = await consumer.mcp(tool, arguments)
            for envelope in (over_rest, over_mcp):
                errors = [error.message for error in output_validator(tool).iter_errors(envelope)]
                assert errors == [], (tool, arguments)


@pytest.mark.gate("F-G16", "F-G20")
async def test_only_enabled_tools_are_advertised(service: Deployment) -> None:
    """No tool beyond the implemented set is listed over MCP or reported enabled by capability discovery."""
    async with client(service) as consumer:
        listed = set(await consumer.mcp_tools())
        _, described = await consumer.rest("capabilities_get", {})
    assert listed <= ENABLED
    assert {"web_search", "image_search", "capabilities_get"} <= listed
    statuses = {entry["name"]: entry["status"] for entry in described["result"]["capabilities"]}
    assert {name for name, status in statuses.items() if status == "enabled"} <= ENABLED
    assert statuses.get("web_open") != "enabled"


@pytest.mark.gate("F-G02", "F-G20")
async def test_issue_mapping_is_the_same_over_both_interfaces(service: Deployment) -> None:
    """An invalid argument, an unpermitted tool and an unimplemented tool fail with the same issues either way."""
    cases = [
        (FULL_TOKEN, "web_search", {"query": "x", "application_id": "someone-else"}),
        (FULL_TOKEN, "web_search", {"query": ""}),
        (LIMITED_TOKEN, "image_search", {"query": "x"}),
        (FULL_TOKEN, "web_open", {"url": "https://example.org/"}),
    ]
    for token, tool, arguments in cases:
        async with client(service, token) as consumer:
            status, over_rest = await consumer.rest(tool, arguments)
            over_mcp = await consumer.mcp(tool, arguments)
        assert status >= 400 or over_rest["status"] != "completed", (tool, arguments)
        assert over_rest["status"] == over_mcp["status"], (tool, arguments)
        assert [i["code"] for i in over_rest["issues"]] == [i["code"] for i in over_mcp["issues"]], (tool, arguments)
        assert over_rest["issues"], (tool, arguments)
