"""The evidence tools on real local HTTPS through REST and MCP, with the real confined parser worker: a find's
citation resolved, the found text verified as a quotation, a citation after its artifact was released, and an
upload's integrity checked (T-413, T-414, T-415, A-G04).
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

pytestmark = [pytest.mark.integration, pytest.mark.gate("A-G04")]

REGISTRY = ToolRegistry.load()
TOKEN = "evidence-tools-test-token-" + "a" * 32
PERMISSIONS = (
    "capabilities_get",
    "artifact_get",
    "artifact_release",
    "upload",
    "document_find",
    "citation_get",
    "quotation_verify",
    "source_verify",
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


async def upload(http: Any) -> dict[str, Any]:
    uploaded = await http.post(
        "/api/v1/uploads",
        content=fx.xlsx_rich(),
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/octet-stream"},
    )
    assert uploaded.status_code == 201, uploaded.text
    return dict(uploaded.json()["artifact"])


async def call(consumer: IndependentClient, over: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if over == "mcp":
        return valid(tool, await consumer.mcp(tool, arguments))
    status, envelope = await consumer.rest(tool, arguments)
    assert status == 200, envelope
    return valid(tool, envelope)


@pytest.mark.parametrize("over", ["rest", "mcp"])
async def test_find_then_citation_get_then_quotation_verify(tmp_path: Path, over: str) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact = await upload(http)
        base_url = str(http.base_url).rstrip("/")
        async with IndependentClient(base_url, TOKEN, service.material.ca_file) as consumer:
            found = await call(consumer, over, "document_find", {"artifact_uri": artifact["uri"], "query": "Pens"})
            assert found["status"] == "completed", found["issues"]
            (match,) = found["result"]["matches"]
            citation = match["citation"]
            resolved = await call(consumer, over, "citation_get", {"citation_id": citation["citation_id"]})
            assert resolved["status"] == "completed", resolved["issues"]
            assert resolved["result"]["citation"] == citation
            assert resolved["result"]["citation"]["availability"] == "available"
            verified = await call(
                consumer, over, "quotation_verify", {"artifact_uri": artifact["uri"], "quotation": match["text"]}
            )
            assert verified["status"] == "completed", verified["issues"]
            assert verified["result"]["finding"] == "exact_match"
            assert verified["result"]["matches"][0]["citation"]["citation_id"] == citation["citation_id"]


async def test_citation_after_release_over_rest(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact = await upload(http)
        base_url = str(http.base_url).rstrip("/")
        async with IndependentClient(base_url, TOKEN, service.material.ca_file) as consumer:
            found = await call(consumer, "rest", "document_find", {"artifact_uri": artifact["uri"], "query": "Pens"})
            citation = found["result"]["matches"][0]["citation"]
            released = await call(consumer, "rest", "artifact_release", {"artifact_uri": artifact["uri"]})
            assert released["status"] == "completed", released["issues"]
            resolved = await call(consumer, "rest", "citation_get", {"citation_id": citation["citation_id"]})
    assert resolved["result"]["citation"]["availability"] == "unavailable"
    assert "excerpt" not in resolved["result"]["citation"]


async def test_source_verify_integrity_over_mcp(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact = await upload(http)
        base_url = str(http.base_url).rstrip("/")
        async with IndependentClient(base_url, TOKEN, service.material.ca_file) as consumer:
            checked = await call(
                consumer, "mcp", "source_verify", {"mode": "integrity", "artifact_uri": artifact["uri"]}
            )
    assert checked["status"] == "completed", checked["issues"]
    assert checked["result"]["finding"] == "match"
    assert checked["result"]["actual_sha256"] == artifact["sha256"]


async def test_every_public_tool_is_implemented(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        base_url = str(http.base_url).rstrip("/")
        async with IndependentClient(base_url, TOKEN, service.material.ca_file) as consumer:
            reported = await call(consumer, "rest", "capabilities_get", {"tools": list(REGISTRY.tool_names)})
    statuses = {entry["name"]: entry["status"] for entry in reported["result"]["capabilities"]}
    assert len(statuses) == 33
    assert [name for name, status in statuses.items() if status == "unsupported"] == []
