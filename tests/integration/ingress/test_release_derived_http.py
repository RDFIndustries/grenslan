"""Artifact release with document and generated artifacts, over real local HTTPS through REST and MCP, with the
real confined parser worker and a stand-in model server (A-G07; T-508 to T-513).

Three kinds of artifact are released: an uploaded PDF, a page of it rendered by ``document_render``, and a
model's summary kept by ``document_read``. For each, only its owner may release it, and every other caller gets
an answer identical to an unknown artifact's; afterwards every delivery path answers it as unknown; a repeat is
answered ``released``; its bytes leave the store at once. A large uploaded document released while it streams
over HTTPS is delivered whole, and an inline ``artifact_get`` released while its bytes are verified reports
``released``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import binary_fixtures as fx
import httpx2
import pytest
from artifact_hold import hold_measure, until
from deployment_fixtures import Deployment
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS

from grenslan.extraction import families
from grenslan.extraction import provider as native_text
from grenslan.intelligence import ollama
from grenslan.server.auth import token_digest
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

from fixture_providers import FixtureSet, fixture_config
from intelligence_fixtures import add_intelligence
from model_fixtures import ModelServer, Reply, model_server
from service_fixtures import service_data

pytestmark = [pytest.mark.integration, pytest.mark.gate("A-G07")]

MCP_VERSION = "2026-07-28"
UNKNOWN = "grenslan://artifacts/art_" + "A" * 43
TEXT = "The river rose overnight.\n\nThe bridge held.\n\nNo one was hurt."
WORK = ("capabilities_get", "artifact_get", "upload", "document_read", "document_render", "intelligence")
LIMITS = {"max_input_bytes": 104_857_600, "max_memory_bytes": 1_073_741_824}
KINDS = ("upload", "render", "generated")


def token(name: str) -> str:
    return f"release-derived-token-{name}-" + "a" * 32


def credential(application: str, user: str, permissions: tuple[str, ...]) -> dict[str, Any]:
    return {
        "application_id": application,
        "token_sha256": "",
        "permissions": list(permissions),
        "delegation": False,
        "identity": {"user_id": user, "agent_id": "agent"},
    }


CREDENTIALS = {
    "owner": credential("app-x", "user", (*WORK, "artifact_release")),
    "other-user": credential("app-x", "other", (*WORK, "artifact_release")),
    "other-app": credential("app-y", "user", (*WORK, "artifact_release")),
    "no-release": credential("app-x", "user", WORK),
}
for _name, _entry in CREDENTIALS.items():
    _entry["token_sha256"] = token_digest(token(_name)).hex()


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


@pytest.fixture
def model() -> Iterator[ModelServer]:
    with model_server("ollama") as server:
        yield server


def deployment(tmp_path: Path, model: ModelServer) -> Deployment:
    implementations = [
        native_text.implementation(),
        families.implementation(families.PDF),
        ollama.implementation(),
    ]
    running = Deployment(tmp_path, FixtureSet(), implementations=implementations)
    providers = fixture_config()
    providers["limits"].update(LIMITS)
    for name, implementation in (("text", "native-text"), ("pdf", "pdf")):
        providers["providers"][name] = {
            "family": "content",
            "implementation": implementation,
            "enabled": True,
            "limits": {},
        }
    providers["routing"]["content"] = ["text", "pdf"]
    add_intelligence(providers, {"model": (model, "ollama")})
    running.write_providers(providers)
    running.write(service_data(credentials=CREDENTIALS))
    return running


def headers(name: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(name)}"}


async def tool(http: httpx2.AsyncClient, name: str, arguments: dict[str, Any], caller: str = "owner") -> Any:
    return await http.post(f"/api/v1/tools/{name}", json=arguments, headers=headers(caller))


def answer(response: Any) -> tuple[int, Any]:
    """A REST answer without its request ID, to compare answers that must not differ."""
    body = response.json()
    if isinstance(body, dict):
        body = {key: value for key, value in body.items() if key != "request_id"}
    return response.status_code, body


async def uploaded(http: httpx2.AsyncClient, data: bytes) -> dict[str, Any]:
    response = await http.post(
        "/api/v1/uploads", content=data, headers={**headers("owner"), "Content-Type": "application/octet-stream"}
    )
    assert response.status_code == 201, response.text
    return dict(response.json()["artifact"])


async def made(kind: str, http: httpx2.AsyncClient, model: ModelServer) -> dict[str, Any]:
    """An artifact of ``kind``, owned by ``owner``."""
    if kind == "upload":
        return await uploaded(http, fx.pdf(3))
    if kind == "render":
        pdf = await uploaded(http, fx.pdf(3))
        response = await tool(http, "document_render", {"artifact_uri": pdf["uri"], "selection": {"pages": [2]}})
        assert response.status_code == 200, response.text
        rendered = response.json()
        assert rendered["status"] == "completed", rendered["issues"]
        (artifact,) = rendered["result"]["artifacts"]
        assert artifact["media_type"] == "image/png"
        return dict(artifact)
    text = await uploaded(http, TEXT.encode())
    model.script(Reply.text("A river flooded; nobody was hurt."))
    arguments = {"artifact_uri": text["uri"], "interpretation": {"capability": "summarization"}}
    response = await tool(http, "document_read", arguments)
    assert response.status_code == 200, response.text
    read = response.json()
    assert read["status"] == "completed", read["issues"]
    (generated,) = [item for item in read["result"]["content"] if item["processing"]["kind"] == "generated"]
    return dict(generated["artifact"])


def retained_files(service: Deployment) -> list[Path]:
    assert service.artifacts is not None
    # The store's own directory, so that no other store in this process is counted; it has no public reading.
    return list(service.artifacts._directory.iterdir())


def stored_bytes(service: Deployment) -> int:
    assert service.artifacts is not None
    # The store's total budget has no public reading.
    return int(service.artifacts._budget.used)


async def mcp_read_error(service: Deployment, caller: str, uri: str) -> tuple[int, str, Any]:
    async with httpx2.AsyncClient(
        verify=service.material.client_context(), trust_env=False, headers=headers(caller)
    ) as http:
        transport = streamable_http_client(
            f"https://localhost:{service.port}/mcp", http_client=http, terminate_on_close=False
        )
        async with Client(transport, mode=MCP_VERSION) as client:
            with pytest.raises(MCPError) as excinfo:
                await client.read_resource(uri, cache_mode="bypass")
    error = excinfo.value
    return error.code, error.message, error.data


@pytest.mark.parametrize("kind", KINDS)
async def test_only_the_owner_releases_and_it_is_then_unknown_everywhere(
    tmp_path: Path, model: ModelServer, kind: str
) -> None:
    service = deployment(tmp_path, model)
    async with service.running() as http:
        artifact = await made(kind, http, model)
        uri = artifact["uri"]
        download = f"/api/v1/artifacts/{artifact['artifact_id']}"
        unknown_download = "/api/v1/artifacts/" + UNKNOWN.rsplit("/", 1)[1]

        # T-508: every other context, and an unknown reference, get one identical answer.
        others = [
            await tool(http, "artifact_release", {"artifact_uri": uri}, name) for name in ("other-user", "other-app")
        ]
        others.append(await tool(http, "artifact_release", {"artifact_uri": UNKNOWN}))
        unpermitted = [await tool(http, "artifact_release", {"artifact_uri": u}, "no-release") for u in (uri, UNKNOWN)]
        before = await http.get(download, headers=headers("owner"))
        assert before.status_code == 200
        assert hashlib.sha256(before.content).hexdigest() == artifact["sha256"]
        held_bytes = stored_bytes(service)
        held_files = len(retained_files(service))

        released = await tool(http, "artifact_release", {"artifact_uri": uri})
        # T-512: the bytes leave the store's budget at once.
        after_bytes = stored_bytes(service)
        after_files = len(retained_files(service))
        again = await tool(http, "artifact_release", {"artifact_uri": uri})

        # T-509: every delivery path answers the released reference as an unknown one.
        got = await tool(http, "artifact_get", {"artifact_uri": uri})
        got_unknown = await tool(http, "artifact_get", {"artifact_uri": UNKNOWN})
        fetched = await http.get(download, headers=headers("owner"))
        fetched_unknown = await http.get(unknown_download, headers=headers("owner"))
        read_error = await mcp_read_error(service, "owner", uri)
        read_unknown = await mcp_read_error(service, "owner", UNKNOWN)

    assert [response.status_code for response in others] == [404, 404, 404]
    assert len({str(answer(response)) for response in others}) == 1
    assert [issue["code"] for issue in others[0].json()["issues"]] == ["not_found"]
    assert answer(unpermitted[0]) == answer(unpermitted[1])
    assert unpermitted[0].status_code == 403

    # T-511: a repeat while the record is remembered is answered released, like the first.
    for response in (released, again):
        assert response.status_code == 200
        assert response.json()["result"] == {"artifact_uri": uri, "state": "released"}
    assert after_bytes == held_bytes - artifact["size_bytes"]
    assert after_files == held_files - 1

    assert answer(got) == answer(got_unknown)
    assert got.status_code == 404
    assert answer(fetched) == answer(fetched_unknown)
    assert fetched.status_code == 404
    assert read_error[0] == read_unknown[0] == INVALID_PARAMS
    assert read_error[1] == read_unknown[1] == "resource not found"


async def test_a_large_document_released_while_it_streams_is_delivered_whole(
    tmp_path: Path, model: ModelServer
) -> None:
    """T-510 and T-512: the transfer completes with the verified bytes, which leave the store when it ends."""
    data = fx.large_pdf(60)
    service = deployment(tmp_path, model)
    async with service.running() as http:
        artifact = await uploaded(http, data)
        url = f"/api/v1/artifacts/{artifact['artifact_id']}"
        async with http.stream("GET", url, headers=headers("owner")) as response:
            assert response.status_code == 200
            chunks = response.aiter_bytes()
            body = bytearray(await chunks.__anext__())
            released = await tool(http, "artifact_release", {"artifact_uri": artifact["uri"]})
            after = await http.get(url, headers=headers("owner"))
            held_during = len(retained_files(service))
            async for chunk in chunks:
                body.extend(chunk)
        await until(lambda: not retained_files(service))
        left = stored_bytes(service)
    assert released.json()["result"]["state"] == "released"
    assert after.status_code == 404
    assert held_during == 1
    assert bytes(body) == data
    assert left == 0


@pytest.mark.parametrize("kind", KINDS)
async def test_an_inline_get_released_while_verified_reports_released(
    tmp_path: Path, model: ModelServer, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-513: the answer has the verified bytes and the artifact's availability is ``released``."""
    service = deployment(tmp_path, model)
    async with service.running() as http:
        artifact = await made(kind, http, model)
        held = hold_measure(monkeypatch)
        get = asyncio.create_task(tool(http, "artifact_get", {"artifact_uri": artifact["uri"], "delivery": "inline"}))
        await until(held.measuring.is_set)
        released = await tool(http, "artifact_release", {"artifact_uri": artifact["uri"]})
        held.resume.set()
        response = await asyncio.wait_for(get, 10)
    assert released.json()["result"]["state"] == "released"
    assert response.status_code == 200
    envelope = response.json()
    assert envelope["status"] == "completed", envelope["issues"]
    assert envelope["result"]["artifact"]["availability"] == "released"
    (content,) = envelope["result"]["content"]
    data = base64.b64decode(content["inline_base64"]) if "inline_base64" in content else content["text"].encode()
    assert hashlib.sha256(data).hexdigest() == artifact["sha256"]
