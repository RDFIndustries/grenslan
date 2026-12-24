"""A large document delivered by reference, over real local HTTPS through REST and MCP, with the real confined
parser worker (A-G05; T-417, T-463, T-487, T-497, T-498).

A PDF of about 33 MiB is uploaded. Opening and reading it answer a resolvable URI, the original's size, digest
and media type, the document's metadata and the selected page's text, with no byte of the original in any
answer. Its bytes stream back over HTTPS exactly, to its owner only. With no PDF processor configured, the same
document is still delivered as its original: every document capability is reported unsupported for it, and nothing
of its contents is claimed.
"""

from __future__ import annotations

import hashlib
import json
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

pytestmark = [pytest.mark.integration, pytest.mark.gate("A-G05")]

REGISTRY = ToolRegistry.load()
TOKEN = "large-documents-test-token-" + "a" * 32
OTHER_TOKEN = "large-documents-other-app-" + "b" * 32
PERMISSIONS = ("capabilities_get", "artifact_get", "upload", "document_open", "document_read")
PAGES = 80
MIN_SIZE = 30 * 1024 * 1024
ANSWER_BOUND = 64 * 1024
"""No answer about the large document may come near the size of one of its pages' images."""
LIMITS = {"max_input_bytes": 104_857_600, "max_memory_bytes": 1_073_741_824}
"""The PDF instance's input and memory limits in ``examples/providers.yaml``, set as the global limits, which an
instance's own limits may only lower."""


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


@pytest.fixture(scope="module")
def large_pdf() -> bytes:
    data = fx.large_pdf(PAGES)
    assert len(data) >= MIN_SIZE
    return data


def credential(application: str, token: str) -> dict[str, Any]:
    return {
        "application_id": application,
        "token_sha256": token_digest(token).hex(),
        "permissions": list(PERMISSIONS),
        "delegation": False,
        "identity": {"user_id": "user", "agent_id": "agent"},
    }


def deployment(tmp_path: Path, *, pdf_processor: bool = True) -> Deployment:
    implementations = [families.implementation(families.PDF)] if pdf_processor else []
    running = Deployment(tmp_path, FixtureSet(), implementations=implementations)
    providers = fixture_config()
    providers["limits"].update(LIMITS)
    if pdf_processor:
        providers["providers"]["pdf"] = {"family": "content", "implementation": "pdf", "enabled": True, "limits": {}}
        providers["routing"]["content"] = ["pdf"]
    running.write_providers(providers)
    credentials = {"owner": credential("app-x", TOKEN), "other": credential("app-y", OTHER_TOKEN)}
    running.write(service_data(credentials=credentials))
    return running


def valid(tool: str, envelope: dict[str, Any]) -> dict[str, Any]:
    validator = Draft202012Validator(REGISTRY.output_schema(tool), format_checker=FormatChecker())
    assert list(validator.iter_errors(envelope)) == [], tool
    return envelope


def small(envelope: dict[str, Any]) -> dict[str, Any]:
    """The answer is a reference: bounded, and with no inline bytes anywhere in it."""
    text = json.dumps(envelope)
    assert len(text.encode()) < ANSWER_BOUND, len(text)
    assert "inline_base64" not in text
    return envelope


async def call(consumer: IndependentClient, over: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if over == "mcp":
        return small(valid(tool, await consumer.mcp(tool, arguments)))
    status, envelope = await consumer.rest(tool, arguments)
    assert status == 200, envelope
    return small(valid(tool, envelope))


async def not_found(consumer: IndependentClient, over: str, tool: str, arguments: dict[str, Any]) -> None:
    """The call fails as ``not_found``: over REST with HTTP 404, over MCP in the tool result."""
    if over == "mcp":
        envelope = small(valid(tool, await consumer.mcp(tool, arguments)))
    else:
        status, envelope = await consumer.rest(tool, arguments)
        assert status == 404, envelope
        small(valid(tool, envelope))
    assert envelope["status"] == "failed"
    assert [issue["code"] for issue in envelope["issues"]] == ["not_found"]


async def upload(http: Any, data: bytes) -> dict[str, Any]:
    uploaded = await http.post(
        "/api/v1/uploads",
        content=data,
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/octet-stream"},
    )
    assert uploaded.status_code == 201, uploaded.text
    return dict(uploaded.json()["artifact"])


@pytest.mark.parametrize("over", ["rest", "mcp"])
async def test_a_large_document_is_delivered_by_reference(tmp_path: Path, large_pdf: bytes, over: str) -> None:
    digest = hashlib.sha256(large_pdf).hexdigest()
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact = await upload(http, large_pdf)
        assert artifact["sha256"] == digest
        assert artifact["size_bytes"] == len(large_pdf)
        base_url = str(http.base_url).rstrip("/")
        async with IndependentClient(base_url, TOKEN, service.material.ca_file) as consumer:
            opened = await call(consumer, over, "document_open", {"artifact_uri": artifact["uri"]})
            assert opened["status"] == "completed", opened["issues"]
            result = opened["result"]
            assert result["detected_format"] == "pdf"
            original = result["original"]
            assert (original["uri"], original["sha256"], original["size_bytes"]) == (
                artifact["uri"],
                digest,
                len(large_pdf),
            )
            assert original["media_type"] == "application/pdf"
            assert result["metadata"]["title"] == "Large report"
            assert result["metadata"]["page_count"] == PAGES

            read = await call(
                consumer, over, "document_read", {"artifact_uri": artifact["uri"], "selection": {"pages": [57]}}
            )
            # The page's own text is read; without an OCR processor its picture is said to be unread.
            assert read["status"] == "partial"
            assert [issue["code"] for issue in read["issues"]] == ["provider_unavailable"]
            text = json.dumps(read["result"])
            assert "Marker page 57" in text
            assert "Marker page 56" not in text
            assert "Marker page 58" not in text

            described = await call(consumer, over, "artifact_get", {"artifact_uri": artifact["uri"]})
            assert described["status"] == "completed", described["issues"]
            assert described["result"]["artifact"]["sha256"] == digest
            assert "content" not in described["result"]
            arguments = {"artifact_uri": artifact["uri"], "delivery": "download"}
            fetched = await call(consumer, over, "artifact_get", arguments)
            download_url = fetched["result"]["download_url"]
            status, body = await consumer.fetch_artifact(download_url)
            assert status == 200
            assert hashlib.sha256(body).hexdigest() == digest
            assert body == large_pdf

        async with IndependentClient(base_url, OTHER_TOKEN, service.material.ca_file) as stranger:
            await not_found(stranger, over, "artifact_get", {"artifact_uri": artifact["uri"]})
            await not_found(stranger, over, "document_open", {"artifact_uri": artifact["uri"]})
            status, body = await stranger.fetch_artifact(download_url)
            assert status == 404
            assert large_pdf[:4096] not in body


async def test_without_a_pdf_processor_the_original_is_delivered_with_its_limitation(
    tmp_path: Path, large_pdf: bytes
) -> None:
    digest = hashlib.sha256(large_pdf).hexdigest()
    service = deployment(tmp_path, pdf_processor=False)
    async with service.running() as http:
        artifact = await upload(http, large_pdf)
        base_url = str(http.base_url).rstrip("/")
        async with IndependentClient(base_url, TOKEN, service.material.ca_file) as consumer:
            opened = await call(consumer, "rest", "document_open", {"artifact_uri": artifact["uri"]})
            read = await call(
                consumer, "mcp", "document_read", {"artifact_uri": artifact["uri"], "selection": {"pages": [1]}}
            )
            arguments = {"artifact_uri": artifact["uri"], "delivery": "download"}
            fetched = await call(consumer, "rest", "artifact_get", arguments)
            status, body = await consumer.fetch_artifact(fetched["result"]["download_url"])
    assert opened["status"] == "completed", opened["issues"]
    assert opened["result"]["original"]["sha256"] == digest
    assert opened["result"]["detected_format"] == "pdf"
    assert {entry["status"] for entry in opened["result"]["capabilities"]} == {"unsupported"}
    assert "content" not in opened["result"]
    assert "metadata" not in opened["result"]
    assert "Marker page" not in json.dumps(opened)
    assert read["status"] == "failed"
    assert [issue["code"] for issue in read["issues"]] == ["unsupported_capability"]
    assert "Marker page" not in json.dumps(read)
    assert (status, hashlib.sha256(body).hexdigest()) == (200, digest)
