"""The Python SDK and consumer CLI against the service over real local HTTPS (CLIENTS.md; T-385, T-483, T-502).

They reach the service only through its public REST interface, give the same
results a plain HTTPS consumer gets, keep each identity's artifacts its own,
verify downloads, and refuse an unverified certificate or a plaintext URL
without ever falling back.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import binary_fixtures
import httpx2
import pytest
from deployment_fixtures import Deployment

from grenslan.client import (
    AsyncClient,
    AuthenticationError,
    Client,
    ConfigurationError,
    Profile,
    TransportError,
)
from grenslan.providers.contract import Discovery
from grenslan.server.auth import token_digest
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

from fixture_providers import FixtureBehavior, FixtureSet, fixture_config
from service_fixtures import service_data
from tls_fixtures import make_tls_material

pytestmark = [pytest.mark.integration, pytest.mark.gate("I-G04")]

TOKEN = "sdk-test-token-" + "s" * 40
OTHER_TOKEN = "sdk-other-token-" + "o" * 40
PERMISSIONS = [
    "capabilities_get",
    "web_search",
    "upload",
    "artifact_get",
    "artifact_release",
    "operation_status",
    "operation_results",
    "operation_cancel",
]
FAST = FixtureBehavior(results=(Discovery(original_rank=1, url="https://example.org/a", title="Result A"),))


@pytest.fixture
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


def deployment(tmp_path: Path) -> Deployment:
    tmp_path.mkdir(parents=True, exist_ok=True)
    deployed = Deployment(tmp_path, FixtureSet(behaviors={"fast": FAST}), ("fast",))
    deployed.write_providers(fixture_config("fast"))
    credentials = {
        "app": {
            "application_id": "sdk-app",
            "token_sha256": token_digest(TOKEN).hex(),
            "permissions": list(PERMISSIONS),
            "delegation": True,
        },
        "other": {
            "application_id": "sdk-other",
            "token_sha256": token_digest(OTHER_TOKEN).hex(),
            "permissions": list(PERMISSIONS),
            "delegation": False,
            "identity": {"user_id": "someone"},
        },
    }
    deployed.write(service_data(credentials=credentials))
    return deployed


def profile(deployed: Deployment, token: str = TOKEN, **identity: str) -> Profile:
    return Profile(url=f"https://localhost:{deployed.port}", token=token, ca_file=deployed.material.ca_file, **identity)


@asynccontextmanager
async def serving(tmp_path: Path) -> AsyncIterator[tuple[Deployment, httpx2.AsyncClient]]:
    deployed = deployment(tmp_path)
    async with deployed.running() as http:
        yield deployed, http


async def test_a_tool_call_gives_what_a_plain_https_consumer_gets(tmp_path: Path) -> None:
    arguments = {"query": "graphene"}
    async with serving(tmp_path) as (deployed, http), AsyncClient(profile(deployed)) as client:
        sdk = await client.call("web_search", arguments)
        plain = await http.post(
            "/api/v1/tools/web_search", json=arguments, headers={"Authorization": f"Bearer {TOKEN}"}
        )
    assert sdk.ok
    assert sdk.http_status == plain.status_code == 200
    body = plain.json()
    assert sdk.status == body["status"]
    assert [item["url"] for item in sdk.result["results"]] == [item["url"] for item in body["result"]["results"]]


async def test_the_synchronous_client_gives_the_same_result(tmp_path: Path) -> None:
    async with serving(tmp_path) as (deployed, _http):

        def search() -> list[str]:
            with Client(profile(deployed)) as client:
                return [item["url"] for item in client.call("web_search", {"query": "x"}).result["results"]]

        urls = await anyio.to_thread.run_sync(search)
    assert urls == ["https://example.org/a"]


async def test_an_asynchronous_call_is_waited_for(tmp_path: Path) -> None:
    async with serving(tmp_path) as (deployed, _http), AsyncClient(profile(deployed)) as client:
        accepted = await client.call("web_search", {"query": "x"}, mode="async")
        assert accepted.status == "accepted"
        finished = await client.wait(accepted, poll_interval=0.05, timeout=20)
    assert finished.ok
    assert finished.result["output"]["tool_name"] == "web_search"


@pytest.mark.usefixtures("namespaces_available")
async def test_an_upload_is_downloaded_verified_and_released(tmp_path: Path) -> None:
    pdf = binary_fixtures.pdf(2)
    target = tmp_path / "out" / "copy.pdf"
    target.parent.mkdir()
    async with serving(tmp_path) as (deployed, _http), AsyncClient(profile(deployed, user_id="u1")) as client:
        uploaded = (await client.upload(pdf, file_name="report.pdf")).raise_for_failure()
        assert uploaded.artifact is not None
        uri = uploaded.artifact["uri"]
        written = await client.download(uri, target)
        released = await client.release(uri)
        after = await client.call("artifact_get", {"artifact_uri": uri})
    assert written.read_bytes() == pdf
    assert [path.name for path in target.parent.iterdir()] == ["copy.pdf"]
    assert released.ok
    assert after.failed or (after.result or {}).get("artifact", {}).get("availability") != "available"


@pytest.mark.usefixtures("namespaces_available")
async def test_another_identity_cannot_read_an_artifact(tmp_path: Path) -> None:
    async with serving(tmp_path) as (deployed, _http):
        async with AsyncClient(profile(deployed, user_id="u1")) as owner:
            uri = (await owner.upload(b"river,flow\nRhine,2300\n", file_name="f.csv")).artifact["uri"]  # type: ignore[index]
        outcomes = []
        for other in (profile(deployed, user_id="u2"), profile(deployed, OTHER_TOKEN)):
            async with AsyncClient(other) as client:
                outcomes.append(await client.call("artifact_get", {"artifact_uri": uri}))
    assert [outcome.status for outcome in outcomes] == ["failed", "failed"]
    assert [outcome.issues[0]["code"] for outcome in outcomes] == ["not_found", "not_found"]


async def test_an_unknown_token_is_refused(tmp_path: Path) -> None:
    async with serving(tmp_path) as (deployed, _http), AsyncClient(profile(deployed, "wrong-" + "w" * 40)) as client:
        with pytest.raises(AuthenticationError):
            await client.call("capabilities_get")


async def test_an_untrusted_certificate_is_refused_and_never_retried_otherwise(tmp_path: Path) -> None:
    (tmp_path / "stranger").mkdir()
    stranger = make_tls_material(tmp_path / "stranger")
    async with serving(tmp_path / "service") as (deployed, _http):
        for untrusted in (
            Profile(url=f"https://localhost:{deployed.port}", token=TOKEN),
            Profile(url=f"https://localhost:{deployed.port}", token=TOKEN, ca_file=stranger.ca_file),
        ):
            async with AsyncClient(untrusted) as client:
                with pytest.raises(TransportError):
                    await client.call("capabilities_get")


def test_a_plaintext_url_is_refused_before_any_connection() -> None:
    for url in ("http://localhost:8443", "localhost:8443", "https://user:secret@localhost:8443"):
        with pytest.raises(ConfigurationError):
            Profile(url=url, token=TOKEN)


async def test_the_cli_calls_a_tool_through_a_profile(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n")
    token_file.chmod(0o600)
    async with serving(tmp_path / "service") as (deployed, _http):
        config = tmp_path / "client.toml"
        config.write_text(
            "[profiles.lab]\n"
            f'url = "https://localhost:{deployed.port}"\n'
            f'ca_file = "{deployed.material.ca_file}"\n'
            f'token_file = "{token_file}"\n'
        )
        environ = {key: value for key, value in os.environ.items() if not key.startswith("GRENSLAN_")}
        environ["GRENSLAN_CLIENT_CONFIG"] = str(config)

        def run(*arguments: str) -> subprocess.CompletedProcess[str]:
            command = [sys.executable, "-m", "grenslan.cli", *arguments]
            return subprocess.run(command, capture_output=True, text=True, env=environ, check=False, timeout=60)  # noqa: S603

        found = await anyio.to_thread.run_sync(lambda: run("call", "--profile", "lab", "web_search", '{"query": "x"}'))
        unknown = await anyio.to_thread.run_sync(lambda: run("call", "--profile", "lab", "no_such_tool"))
    assert found.returncode == 0, found.stderr
    envelope: dict[str, Any] = json.loads(found.stdout)
    assert [item["url"] for item in envelope["result"]["results"]] == ["https://example.org/a"]
    assert TOKEN not in found.stdout + found.stderr
    assert unknown.returncode == 3
    assert "404" in unknown.stderr
