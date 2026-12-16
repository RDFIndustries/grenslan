"""Direct uploads over real local HTTPS by ``POST /api/v1/uploads`` (TC-024, TC-052, D-G06).

The service runs from files on disk with the real confined detection worker.
Every refused, interrupted or revoked upload leaves no file in the artifact
store's directories.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import binary_fixtures as fixtures
import httpx2
import pytest
from deployment_fixtures import Deployment
from jsonschema import Draft202012Validator, FormatChecker

from grenslan.contracts.registry import ToolRegistry
from grenslan.server.auth import token_digest
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

from fixture_providers import FixtureSet, fixture_config
from service_fixtures import service_data

pytestmark = [pytest.mark.integration, pytest.mark.gate("D-G06")]

REGISTRY = ToolRegistry.load()
UPLOAD = "/api/v1/uploads"
OCTET = {"Content-Type": "application/octet-stream"}
CSV = b"river,flow\nRhine,2300\n"


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


def token(name: str, generation: int = 0) -> str:
    return f"upload-test-token-{name}-{generation}-" + "a" * 32


def credential(
    application: str, user: str = "user", *, name: str, permissions: tuple[str, ...], generation: int = 0
) -> dict[str, Any]:
    return {
        "application_id": application,
        "token_sha256": token_digest(token(name, generation)).hex(),
        "permissions": list(permissions),
        "delegation": False,
        "identity": {"user_id": user, "agent_id": "agent"},
    }


UPLOADER = ("capabilities_get", "artifact_get", "upload")
CREDENTIALS = {
    "owner": credential("app-x", name="owner", permissions=UPLOADER),
    "other-user": credential("app-x", "other", name="other-user", permissions=UPLOADER),
    "other-app": credential("app-y", name="other-app", permissions=UPLOADER),
    "no-upload": credential("app-x", name="no-upload", permissions=("capabilities_get", "artifact_get")),
    "no-get": credential("app-x", name="no-get", permissions=("capabilities_get", "upload")),
}


def deployment(tmp_path: Path, **uploads: int) -> Deployment:
    tmp_path.mkdir(parents=True, exist_ok=True)
    running = Deployment(tmp_path, FixtureSet())
    running.write_providers(fixture_config())
    sections: dict[str, Any] = {"credentials": CREDENTIALS}
    if uploads:
        sections["uploads"] = uploads
    running.write(service_data(**sections))
    return running


def headers(name: str, generation: int = 0, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(name, generation)}", **OCTET, **extra}


def stored_files() -> set[Path]:
    root = Path(tempfile.gettempdir())
    return {
        path
        for directory in root.glob(f"grenslan-artifacts-{os.getpid()}-*")
        if directory.is_dir()
        for path in directory.iterdir()
    }


UPLOAD_RESULT = Draft202012Validator(REGISTRY.upload_result_schema(), format_checker=FormatChecker())


def assert_upload_result(response: httpx2.Response) -> dict[str, Any]:
    body: dict[str, Any] = response.json()
    assert list(UPLOAD_RESULT.iter_errors(body)) == []
    return body


def issue_codes(response: httpx2.Response) -> list[str]:
    return [issue["code"] for issue in response.json()["issues"]]


async def test_upload_returns_201_with_an_upload_result(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        response = await http.post(UPLOAD, content=CSV, headers={**headers("owner"), "Grenslan-File-Name": "flows.csv"})
    assert response.status_code == 201
    body = assert_upload_result(response)
    assert body["status"] == "completed"
    assert body["artifact"]["media_type"] == "text/csv"
    assert body["capture"]["origin"] == "supplied"
    assert body["capture"]["supplied_label"] == "flows.csv"
    assert body["capture"]["retrieval_conditions"] == ["format_from_label"]


async def test_the_owner_downloads_the_exact_bytes(tmp_path: Path) -> None:
    pdf = fixtures.pdf(2)
    service = deployment(tmp_path)
    async with service.running() as http:
        uploaded = await http.post(UPLOAD, content=pdf, headers=headers("owner"))
        artifact_id = uploaded.json()["artifact"]["artifact_id"]
        download = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))
    assert uploaded.json()["artifact"]["media_type"] == "application/pdf"
    assert download.status_code == 200
    assert download.content == pdf


async def test_another_contexts_upload_is_not_found(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        uploaded = await http.post(UPLOAD, content=CSV, headers=headers("owner"))
        artifact = uploaded.json()["artifact"]
        unknown_id = "art_" + "A" * 43
        downloads = [
            await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers(name))
            for artifact_id, name in (
                (artifact["artifact_id"], "other-user"),
                (artifact["artifact_id"], "other-app"),
                (unknown_id, "owner"),
            )
        ]
        lookups = [
            await http.post("/api/v1/tools/artifact_get", json={"artifact_uri": uri}, headers=headers(name))
            for uri, name in (
                (artifact["uri"], "other-user"),
                (artifact["uri"], "other-app"),
                ("grenslan://artifacts/" + unknown_id, "owner"),
            )
        ]
    assert [answer.status_code for answer in downloads] == [404, 404, 404]
    for answers in (downloads, lookups):
        bodies = {
            json.dumps({key: value for key, value in answer.json().items() if key != "request_id"}, sort_keys=True)
            for answer in answers
        }
        assert len(bodies) == 1


async def test_a_non_octet_stream_body_is_415(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    before = stored_files()
    async with service.running() as http:
        response = await http.post(
            UPLOAD, content=CSV, headers={**headers("owner"), "Content-Type": "multipart/form-data; boundary=x"}
        )
    assert response.status_code == 415
    assert stored_files() == before


async def test_without_upload_permission_is_403(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        no_upload = await http.post(UPLOAD, content=CSV, headers=headers("no-upload"))
        no_get = await http.post(UPLOAD, content=CSV, headers=headers("no-get"))
        missing = await http.post(UPLOAD, content=CSV, headers=OCTET)
    assert no_upload.status_code == 403
    assert issue_codes(no_upload) == ["unauthorized"]
    assert no_get.status_code == 403
    assert missing.status_code == 401


async def test_only_post_is_served(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        response = await http.get(UPLOAD, headers=headers("owner"))
    assert response.status_code == 405


async def test_oversize_and_unsupported_uploads_leave_nothing(tmp_path: Path) -> None:
    service = deployment(tmp_path, max_bytes=1024)
    before = stored_files()
    async with service.running() as http:
        declared = await http.post(UPLOAD, content=b"x" * 2048, headers=headers("owner"))

        async def streamed() -> AsyncIterator[bytes]:
            for _ in range(4):
                yield b"x" * 512

        counted = await http.post(UPLOAD, content=streamed(), headers=headers("owner"))
        unsupported = await http.post(UPLOAD, content=b"\x7fELF\x02\x01\x01" + b"\x00" * 64, headers=headers("owner"))
    assert declared.status_code == 413
    assert issue_codes(declared) == ["resource_limit"]
    assert counted.status_code == 413
    assert unsupported.status_code == 415
    assert issue_codes(unsupported) == ["unsupported_capability"]
    assert stored_files() == before


async def test_a_stalled_upload_is_aborted_and_leaves_nothing(tmp_path: Path) -> None:
    service = deployment(tmp_path, stall_ms=300)
    before = stored_files()
    async with service.running() as http:

        async def stalls() -> AsyncIterator[bytes]:
            yield b"river,flow\n"
            await asyncio.sleep(2)
            yield b"Rhine,2300\n"

        try:
            response = await http.post(UPLOAD, content=stalls(), headers=headers("owner"))
        except httpx2.HTTPError:
            response = None
        await asyncio.sleep(0.2)
        assert stored_files() == before
    assert response is not None
    assert response.status_code == 408


async def test_revocation_mid_upload_leaves_nothing(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    before = stored_files()
    async with service.running() as http:
        revoked = asyncio.Event()

        async def slow() -> AsyncIterator[bytes]:
            yield b"river,flow\n"
            await revoked.wait()
            yield b"Rhine,2300\n"

        async def revoke() -> None:
            await asyncio.sleep(0.3)
            rotated = {**CREDENTIALS, "owner": credential("app-x", name="owner", permissions=UPLOADER, generation=1)}
            service.write(service_data(credentials=rotated))
            os.kill(os.getpid(), signal.SIGHUP)
            for _ in range(250):
                answer = await http.post("/api/v1/tools/capabilities_get", json={}, headers=headers("owner"))
                if answer.status_code == 401:
                    break
                await asyncio.sleep(0.02)
            revoked.set()

        task = asyncio.create_task(revoke())
        try:
            response = await http.post(UPLOAD, content=slow(), headers=headers("owner"))
        except httpx2.HTTPError:
            response = None
        await task
        assert stored_files() == before
    assert response is not None
    assert response.status_code == 401
