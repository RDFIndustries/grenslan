"""Artifact reads and releases under OAuth access tokens, over real local HTTPS and MCP (TC-048, AD-435, T-491).

Two applications trust their own identity providers, and each issues a token for a user named ``alice``. An
upload made with one token belongs to that application's ``alice``: the other application's ``alice`` gets the
same answer as for an unknown artifact on every read path and cannot release it, exactly as with application
credentials.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from deployment_fixtures import Deployment
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from fixture_providers import FixtureSet, fixture_config
from jwt_fixtures import RESOURCE, SigningKey, claims, rsa_key
from service_fixtures import service_data, write_jwks

pytestmark = [pytest.mark.integration, pytest.mark.gate("I-G06")]

MCP_VERSION = "2026-07-28"
FILES = ["upload", "artifact_get", "artifact_release"]
ISSUERS = {"app-x": "https://idp-x.example", "app-y": "https://idp-y.example"}
PDF = b"%PDF-1.7\n" + bytes(range(256)) * 16


def deployment(tmp_path: Path, keys: dict[str, SigningKey]) -> Deployment:
    service = Deployment(tmp_path, FixtureSet())
    service.write_providers(fixture_config())
    issuers = {
        application: {
            "issuer": ISSUERS[application],
            "application_id": application,
            "jwks_file": str(write_jwks(tmp_path / f"{application}-jwks.json", key)),
            "scopes": {"grenslan.files": list(FILES)},
            "user_claim": "sub",
        }
        for application, key in keys.items()
    }
    oauth = {"resource": RESOURCE, "leeway_seconds": 30, "max_token_lifetime_seconds": 3600, "issuers": issuers}
    data = service_data(oauth=oauth)
    data["tools"]["profile"] = "full"
    service.write(data)
    return service


def token(keys: dict[str, SigningKey], application: str, user: str = "alice") -> dict[str, str]:
    signed = keys[application].sign(claims(iss=ISSUERS[application], sub=user, scope="grenslan.files"))
    return {"Authorization": f"Bearer {signed}"}


@contextlib.asynccontextmanager
async def mcp(service: Deployment, authorization: dict[str, str]) -> AsyncIterator[Client]:
    async with httpx2.AsyncClient(
        verify=service.material.client_context(), trust_env=False, headers=authorization
    ) as http:
        transport = streamable_http_client(f"https://localhost:{service.port}/mcp", http_client=http)
        async with Client(transport, mode=MCP_VERSION) as client:
            yield client


async def read_over_mcp(service: Deployment, authorization: dict[str, str], uri: str) -> object:
    async with mcp(service, authorization) as client:
        try:
            return (await client.read_resource(uri)).contents[0]
        except MCPError as error:
            return (error.code, error.message)


async def test_oauth_tokens_keep_artifacts_to_their_application_and_user(tmp_path: Path) -> None:
    keys = {"app-x": rsa_key("x"), "app-y": rsa_key("y")}
    service = deployment(tmp_path, keys)
    owner, stranger, colleague = token(keys, "app-x"), token(keys, "app-y"), token(keys, "app-x", "bob")
    async with service.running() as http:
        uploaded = await http.post(
            "/api/v1/uploads",
            content=PDF,
            headers={**owner, "Content-Type": "application/octet-stream", "Grenslan-File-Name": "report.pdf"},
        )
        assert uploaded.status_code == 201, uploaded.text
        uri = uploaded.json()["artifact"]["uri"]
        unknown = uri[:-6] + ("aaaaaa" if not uri.endswith("aaaaaa") else "bbbbbb")

        async def download(authorization: dict[str, str], target: str) -> tuple[int, Any]:
            answer = await http.post(
                "/api/v1/tools/artifact_get",
                json={"artifact_uri": target, "delivery": "download"},
                headers=authorization,
            )
            envelope = answer.json()
            if envelope.get("status") != "completed":
                return answer.status_code, [issue["code"] for issue in envelope.get("issues", [])]
            fetched = await http.get(envelope["result"]["download_url"], headers=authorization)
            return fetched.status_code, fetched.content

        assert await download(owner, uri) == (200, PDF)
        refused = await download(stranger, uri)
        assert refused == await download(stranger, unknown)
        assert refused[1] != PDF
        assert await download(colleague, uri) == await download(colleague, unknown)

        owned = await read_over_mcp(service, owner, uri)
        assert getattr(owned, "uri", None) == uri
        assert await read_over_mcp(service, stranger, uri) == await read_over_mcp(service, stranger, unknown)
        assert await read_over_mcp(service, colleague, uri) == await read_over_mcp(service, colleague, unknown)

        async def release(authorization: dict[str, str]) -> dict[str, Any]:
            answer = await http.post(
                "/api/v1/tools/artifact_release", json={"artifact_uri": uri}, headers=authorization
            )
            envelope: dict[str, Any] = answer.json()
            return envelope

        assert (await release(stranger))["status"] == "failed"
        assert (await release(colleague))["status"] == "failed"
        assert await download(owner, uri) == (200, PDF)
        assert (await release(owner))["status"] == "completed"
        assert (await download(owner, uri))[1] != PDF
