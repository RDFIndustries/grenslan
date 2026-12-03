"""A clean environment installs the locked prerequisites and serves a search (T-384, T-434, T-494).

A fresh virtual environment gets only the hash-pinned runtime dependencies
from ``uv.lock`` and the built Grenslan wheel, with no network access (uv
installs from its local cache). The installed ``grenslan`` command then checks
its configuration and serves a search over HTTPS from an approved external
SearXNG fixture, reached with a private CA from the secrets directory. Nothing
in the lock is a GPU, model, vector-index or database package, and nothing in
the configuration names one.

If the cache cannot supply a locked wheel, the install test is reported as
BLOCKED, never as passed.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import signal
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from deployment_fixtures import free_port
from outbound_fixtures import FixtureServer, fixture_server

from grenslan.config.loader import read_config_data

from service_fixtures import QOR_TOKEN, service_data, write_service_file
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.gate("F-G01")]

ROOT = Path(__file__).parents[3]
SAMPLE = ROOT / "examples" / "providers.yaml"
INSTALL_TIMEOUT_SECONDS = 600
START_TIMEOUT_SECONDS = 30
NOT_REQUIRED = {
    "torch", "tensorflow", "jax", "jaxlib", "cupy", "onnxruntime", "onnxruntime-gpu", "transformers",
    "openai", "anthropic", "langchain", "llama-index", "pgvector", "psycopg", "psycopg2", "psycopg2-binary",
    "sqlalchemy", "chromadb", "faiss-cpu", "faiss-gpu", "sentence-transformers", "tesseract", "redis",
}  # fmt: skip
PAGE = {
    "results": [
        {
            "url": "https://synthetic.example/clean",
            "title": "Clean install result",
            "engine": "duckduckgo",
            "category": "general",
        }
    ]
}


def run(
    command: list[str], *, cwd: Path = ROOT, timeout: float = INSTALL_TIMEOUT_SECONDS, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603


def locked_requirements(directory: Path) -> Path:
    requirements = directory / "requirements.txt"
    exported = run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--format",
            "requirements-txt",
            "-o",
            str(requirements),
        ]
    )
    assert exported.returncode == 0, exported.stderr
    return requirements


def distributions(requirements: Path) -> set[str]:
    names = set()
    for line in requirements.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==", line)
        if match:
            names.add(re.sub(r"[-_.]+", "-", match[1]).lower())
    return names


def test_the_lock_needs_no_gpu_llm_vector_or_database_package(tmp_path: Path) -> None:
    names = distributions(locked_requirements(tmp_path))
    assert names, "the export listed no distributions"
    assert names & NOT_REQUIRED == set()
    assert not any(name.startswith("nvidia-") for name in names)


@pytest.fixture
def material(tmp_path: Path) -> TlsMaterial:
    return make_tls_material(tmp_path)


@pytest.fixture
def searxng(material: TlsMaterial) -> Iterator[FixtureServer]:
    with fixture_server(tls=material) as running:
        running.routes.responses["/searxng/search"] = (
            200,
            [("Content-Type", "application/json")],
            json.dumps(PAGE).encode(),
        )
        running.routes.responses["/searxng/healthz"] = (200, [], b"OK")
        yield running


def installed(directory: Path) -> Path:
    """A fresh virtual environment with the locked dependencies and the built wheel; its grenslan command."""
    requirements = locked_requirements(directory)
    built = run(["uv", "build", "--wheel", "--offline", "--out-dir", str(directory / "dist")])
    if built.returncode != 0:
        pytest.skip(f"BLOCKED: the wheel could not be built offline: {built.stderr.strip()[-300:]}")
    venv = directory / "venv"
    created = run(["uv", "venv", "--offline", "--python", "3.15", str(venv)])
    assert created.returncode == 0, created.stderr
    python = str(venv / "bin" / "python")
    dependencies = run(
        ["uv", "pip", "install", "--python", python, "--offline", "--require-hashes", "-r", str(requirements)]
    )
    if dependencies.returncode != 0:
        pytest.skip(f"BLOCKED: a locked wheel is not available offline: {dependencies.stderr.strip()[-300:]}")
    (wheel,) = (directory / "dist").glob("grenslan-*.whl")
    package = run(["uv", "pip", "install", "--python", python, "--offline", "--no-deps", str(wheel)])
    assert package.returncode == 0, package.stderr
    return venv / "bin" / "grenslan"


def provider_config(searxng: FixtureServer) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    data["network_scopes"]["external_searxng"] = {
        "public_web": False,
        "allow_outbound_http": False,
        "destinations": [{"scheme": "https", "host": "localhost", "port": searxng.port, "allow_private_address": True}],
    }
    data["providers"] = {
        "searxng_external": {
            "family": "search",
            "implementation": "searxng",
            "enabled": True,
            "endpoint": {"url": f"https://localhost:{searxng.port}/searxng", "private_ca_ref": "searxng_ca"},
            "network_scope": "external_searxng",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": 10_000},
            "search": {"deployment": "external", "upstream_engines": ["duckduckgo"]},
            "adapter_settings": {"categories": ["general"], "engine_timeout_ms": 3000},
        }
    }
    data["routing"] = {family: [] for family in data["routing"]}
    data["routing"]["search"] = ["searxng_external"]
    return data


def environment(directory: Path, material: TlsMaterial, searxng: FixtureServer, port: int) -> dict[str, str]:
    secrets = directory / "secrets"
    secrets.mkdir(mode=0o755)
    secrets.chmod(0o755)
    (secrets / "searxng_ca").write_bytes(material.ca_file.read_bytes())
    (secrets / "searxng_ca").chmod(0o400)
    service = write_service_file(
        directory / "service.yaml", service_data(secrets={"directory": str(secrets)}), material
    )
    providers = directory / "providers.yaml"
    providers.write_text(yaml.safe_dump(provider_config(searxng)), encoding="utf-8")
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(directory),
        "GRENSLAN_SERVICE_CONFIG": str(service),
        "GRENSLAN_PROVIDER_CONFIG": str(providers),
        "GRENSLAN_LISTEN_PORT": str(port),
    }


async def searched(port: int, material: TlsMaterial) -> dict[str, Any]:
    async with httpx2.AsyncClient(verify=material.client_context(), trust_env=False) as client:
        for _ in range(START_TIMEOUT_SECONDS * 10):
            try:
                response = await client.post(
                    f"https://localhost:{port}/api/v1/tools/web_search",
                    json={"query": "clean install"},
                    headers={"Authorization": f"Bearer {QOR_TOKEN}"},
                )
            except httpx2.TransportError:
                await asyncio.sleep(0.1)
                continue
            assert response.status_code == 200
            body: dict[str, Any] = response.json()
            return body
    raise AssertionError("the installed service did not answer")


async def test_a_clean_install_serves_a_search(tmp_path: Path, material: TlsMaterial, searxng: FixtureServer) -> None:
    """The installed command starts with no GPU, model, vector index or database, and serves the fixture result."""
    command = installed(tmp_path / "install")
    port = free_port()
    environ = environment(tmp_path, material, searxng, port)
    checked = run([str(command), "check-config"], cwd=tmp_path, timeout=60, env=environ)
    assert checked.returncode == 0, checked.stderr
    with open(tmp_path / "serve.log", "w", encoding="utf-8") as log:
        service = subprocess.Popen([str(command), "serve"], cwd=tmp_path, env=environ, stdout=log, stderr=log)  # noqa: S603
    try:
        envelope = await searched(port, material)
    finally:
        service.send_signal(signal.SIGTERM)
        code = service.wait(timeout=30)
    assert envelope["status"] == "completed", envelope["issues"]
    assert [item["url"] for item in envelope["result"]["results"]] == ["https://synthetic.example/clean"]
    assert code == 0, (tmp_path / "serve.log").read_text(encoding="utf-8")
    assert searxng.routes.seen[-1].path == "/searxng/search"
