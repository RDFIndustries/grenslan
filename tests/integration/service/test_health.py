"""``GET /health`` and the ``health`` command against a configured, running service (TC-064)."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from deployment_fixtures import Deployment

from grenslan.cli import health
from grenslan.server.health import HealthUnknown, ask_service

from fixture_providers import FixtureBehavior, FixtureSet, fixture_config
from service_fixtures import QOR_TOKEN, ZYGOS_TOKEN, service_data
from tls_fixtures import make_tls_material

pytestmark = [pytest.mark.integration, pytest.mark.gate("I-G03")]

PRIVATE_DETAIL = ("fixture", "endpoint", "http://", "https://", "issue", "reason", "error", "implementation")


def observer(deployment: Deployment) -> None:
    """Give the ``qor`` credential the ``health`` permission; ``zygos`` stays without it."""
    data = service_data()
    data["credentials"]["qor"]["permissions"].append("health")
    deployment.write(data)


async def report(client: httpx2.AsyncClient, token: str | None = None) -> httpx2.Response:
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    return await client.get("/health", headers=headers)


async def test_health_is_answered_without_a_credential_and_names_nothing(tmp_path: Path) -> None:
    deployment = Deployment(tmp_path, FixtureSet(), ("primary",))
    async with deployment.running() as client:
        response = await report(client)
    assert response.status_code == 200
    assert response.json() == {"status": "serving", "search": True}
    assert response.headers["cache-control"] == "no-store"


async def test_instance_states_are_given_only_to_a_credential_that_holds_the_permission(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviors={"broken": FixtureBehavior(initialize="fail")})
    deployment = Deployment(tmp_path, fixtures)
    deployment.write_providers(fixture_config("primary", "broken", "spare", disabled=("spare",)))
    observer(deployment)
    async with deployment.running() as client:
        permitted = await report(client, QOR_TOKEN)
        other = await report(client, ZYGOS_TOKEN)
    assert permitted.status_code == 200
    assert permitted.json() == {
        "status": "serving",
        "search": True,
        "providers": [
            {"name": "broken", "state": "unavailable"},
            {"name": "primary", "state": "ready"},
            {"name": "spare", "state": "disabled"},
        ],
    }
    assert not any(word in permitted.text.lower() for word in PRIVATE_DETAIL)
    assert other.status_code == 200
    assert other.json() == {"status": "serving", "search": True}


async def test_a_wrong_credential_is_refused_and_not_answered_as_healthy(tmp_path: Path) -> None:
    deployment = Deployment(tmp_path, FixtureSet(), ("primary",))
    async with deployment.running() as client:
        response = await report(client, "not-a-credential-" + "x" * 30)
    assert response.status_code == 401
    assert "status" not in response.text


async def test_health_is_refused_for_a_host_the_ingress_does_not_allow_and_for_other_methods(tmp_path: Path) -> None:
    deployment = Deployment(tmp_path, FixtureSet(), ("primary",))
    async with deployment.running() as client:
        foreign = await client.get("/health", headers={"Host": "elsewhere.example"})
        posted = await client.post("/health", json={})
    assert foreign.status_code == 400
    assert foreign.json() == {"error": "host_not_allowed"}
    assert posted.status_code == 405


async def test_no_serving_provider_is_reported_unavailable_without_a_reason(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    deployment = Deployment(tmp_path, fixtures, ("primary",))
    config = fixture_config("primary")
    config["health"] = {"check_interval_ms": 0}
    deployment.write_providers(config)
    async with deployment.running() as client:
        response = await report(client)
    assert response.json() == {"status": "unavailable", "search": False}


def asked(deployment: Deployment, certificate: Path) -> dict[str, Any]:
    return ask_service("127.0.0.1", deployment.port, certificate, "localhost", 5.0)


async def test_the_command_asks_the_listener_that_presents_the_configured_certificate(tmp_path: Path) -> None:
    deployment = Deployment(tmp_path, FixtureSet(), ("primary",))
    (tmp_path / "other").mkdir()
    other = make_tls_material(tmp_path / "other")
    arguments = argparse.Namespace(json=True, timeout=5.0)
    async with deployment.running():
        body = await asyncio.to_thread(asked, deployment, deployment.material.cert_file)
        with pytest.raises(HealthUnknown, match="did not answer"):
            await asyncio.to_thread(asked, deployment, other.cert_file)
        out, err = io.StringIO(), io.StringIO()
        status = await asyncio.to_thread(health, arguments, deployment.environ, out, err)
    assert body == {"status": "serving", "search": True}
    assert (status, json.loads(out.getvalue()), err.getvalue()) == (0, body, "")


async def test_the_command_fails_when_nothing_serves_and_when_the_service_is_not_running(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    deployment = Deployment(tmp_path, fixtures, ("primary",))
    config = fixture_config("primary")
    config["health"] = {"check_interval_ms": 0}
    deployment.write_providers(config)
    arguments = argparse.Namespace(json=False, timeout=2.0)
    async with deployment.running():
        err = io.StringIO()
        while_unavailable = await asyncio.to_thread(health, arguments, deployment.environ, io.StringIO(), err)
    stopped_err = io.StringIO()
    after_stop = health(arguments, deployment.environ, io.StringIO(), stopped_err)
    assert (while_unavailable, err.getvalue()) == (1, "error: the service is unavailable\n")
    assert after_stop == 1
    assert stopped_err.getvalue().startswith("error: the service did not answer")
