"""The configured service end to end: startup validation, HTTPS, and SIGHUP credential reload (D3, D6 to D8)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import signal
import socket
from pathlib import Path
from typing import Any

import httpx2
import pytest
from deployment_fixtures import Deployment

from grenslan.config.loader import ConfigLoadError
from grenslan.providers.contract import Discovery
from grenslan.providers.registry import ImplementationRegistry, ProviderRegistrationError
from grenslan.search.urls import source_id
from grenslan.server.runner import run_service

from fixture_providers import FixtureBehavior, FixtureSet, fixture_config
from service_fixtures import QOR_TOKEN, ZYGOS_TOKEN, service_data

pytestmark = pytest.mark.integration


async def search(client: httpx2.AsyncClient, token: str) -> int:
    response = await client.post(
        "/api/v1/tools/web_search",
        json={"query": "grenslan"},
        headers={"Authorization": f"Bearer {token}"},
    )
    return response.status_code


@pytest.mark.gate("F-G04")
async def test_configured_service_authenticates_consumers(tmp_path: Path) -> None:
    deployment = Deployment(tmp_path, FixtureSet())
    async with deployment.running() as client:
        assert await search(client, QOR_TOKEN) == 200
        assert await search(client, "not-a-credential-" + "x" * 30) == 401


@pytest.mark.gate("F-G05")
async def test_sighup_revokes_a_removed_credential_without_restart(tmp_path: Path) -> None:
    deployment = Deployment(tmp_path, FixtureSet())
    async with deployment.running() as client:
        assert await search(client, ZYGOS_TOKEN) == 200
        data = service_data()
        del data["credentials"]["zygos"]
        deployment.write(data)
        os.kill(os.getpid(), signal.SIGHUP)
        for _ in range(100):
            if await search(client, ZYGOS_TOKEN) == 401:
                break
            await asyncio.sleep(0.02)
        assert await search(client, ZYGOS_TOKEN) == 401
        assert await search(client, QOR_TOKEN) == 200


async def test_invalid_service_configuration_stops_startup_before_binding(tmp_path: Path) -> None:
    deployment = Deployment(tmp_path, FixtureSet())
    data = service_data()
    data["credentials"]["qor"]["permissions"] = ["not_a_tool"]
    deployment.write(data)
    with pytest.raises(ConfigLoadError):
        await run_service(deployment.environ, implementations=deployment.registry)
    with socket.create_server(("127.0.0.1", deployment.port)):
        pass


async def test_unknown_environment_setting_stops_startup(tmp_path: Path) -> None:
    deployment = Deployment(tmp_path, FixtureSet())
    with pytest.raises(ConfigLoadError, match="GRENSLAN_LISTEN_PROT"):
        await run_service({**deployment.environ, "GRENSLAN_LISTEN_PROT": "1"}, implementations=deployment.registry)


async def test_provider_declaration_mismatch_stops_startup(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(describe_overrides={"family": "retrieval"})})
    deployment = Deployment(tmp_path, fixtures, ("primary",))
    with pytest.raises(ProviderRegistrationError):
        await run_service(deployment.environ, implementations=deployment.registry)


@pytest.mark.gate("F-G15")
async def test_failed_provider_does_not_stop_startup_and_is_shut_down(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviors={"broken": FixtureBehavior(initialize="fail")})
    deployment = Deployment(tmp_path, fixtures, ("broken", "primary"))
    async with deployment.running() as client:
        assert await search(client, QOR_TOKEN) == 200
    assert fixtures.calls["broken"].shut_down == 1
    assert fixtures.calls["primary"].shut_down == 1


async def search_status(client: httpx2.AsyncClient) -> str:
    response = await client.post(
        "/api/v1/tools/web_search", json={"query": "grenslan"}, headers={"Authorization": f"Bearer {QOR_TOKEN}"}
    )
    return str(response.json()["status"])


@pytest.mark.gate("F-G15")
async def test_a_provider_that_failed_at_startup_serves_once_its_cause_is_gone(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    deployment = Deployment(tmp_path, fixtures, ("primary",))
    config = fixture_config("primary")
    config["health"] = {"check_interval_ms": 5000}
    deployment.write_providers(config)
    async with deployment.running() as client:
        assert await search_status(client) == "failed"
        fixtures.behaviors["primary"].initialize = "ok"
        async with asyncio.timeout(15):
            while await search_status(client) != "completed":
                await asyncio.sleep(0.2)
    assert fixtures.calls["primary"].initialized == 2
    assert fixtures.calls["primary"].shut_down == 1


@pytest.mark.gate("F-G15")
async def test_provider_checks_turned_off_leave_a_failed_provider_unavailable(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    deployment = Deployment(tmp_path, fixtures, ("primary",))
    config = fixture_config("primary")
    config["health"] = {"check_interval_ms": 0}
    deployment.write_providers(config)
    task_names = {task.get_coro().__qualname__ for task in asyncio.all_tasks()}  # type: ignore[union-attr]
    async with deployment.running():
        running = {task.get_coro().__qualname__ for task in asyncio.all_tasks()} - task_names  # type: ignore[union-attr]
    assert "ProviderSet.keep_checking" not in running
    assert fixtures.calls["primary"].initialized == 1


async def capabilities(client: httpx2.AsyncClient, token: str) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/tools/capabilities_get", json={}, headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    assert body["status"] == "completed"
    return dict(body["result"])


@pytest.mark.gate("F-G16")
async def test_capabilities_reflect_the_credential_and_configuration(tmp_path: Path) -> None:
    deployment = Deployment(tmp_path, FixtureSet(), ("primary",))
    async with deployment.running() as client:
        qor = await capabilities(client, QOR_TOKEN)
        zygos = await capabilities(client, ZYGOS_TOKEN)
    assert qor["profile"] == "full"
    assert {entry["name"]: entry["status"] for entry in qor["capabilities"]} == {
        "capabilities_get": "enabled",
        "web_search": "enabled",
        "image_search": "disabled",
        # This deployment has no direct HTTP retrieval, so search results cannot be read.
        "web_search.retrieve": "unavailable",
    }
    assert zygos["profile"] == "search_only"
    assert {entry["name"] for entry in zygos["capabilities"]} == {
        "capabilities_get",
        "web_search",
        "image_search",
        "web_search.retrieve",
    }
    assert "primary" not in json.dumps(qor)


@pytest.mark.gate("F-G02")
async def test_a_search_runs_end_to_end_through_the_configured_provider(tmp_path: Path) -> None:
    results = (Discovery(original_rank=1, url="https://example.org/a", title="Fixture result"),)
    deployment = Deployment(tmp_path, FixtureSet(behaviors={"primary": FixtureBehavior(results=results)}), ("primary",))
    async with deployment.running() as client:
        response = await client.post(
            "/api/v1/tools/web_search",
            json={"query": "grenslan", "include_domains": ["example.org"]},
            headers={"Authorization": f"Bearer {QOR_TOKEN}"},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["result"]["results"] == [
        {
            "source_id": source_id("https://example.org/a"),
            "url": "https://example.org/a",
            "title": "Fixture result",
            "attribution": [{"provider": "primary", "provider_rank": 1}],
        }
    ]
    assert {
        "name": "include_domains",
        "status": "locally_applied",
        "detail": "applied to the results the providers returned",
    } in body["result"]["constraints"]


async def test_the_running_service_removes_trackers_with_the_bundled_rules(tmp_path: Path) -> None:
    tracked = "https://example.org/a?utm_source=feed&id=7&fbclid=IwAR0"
    results = (Discovery(original_rank=1, url=tracked, title="Tracked"),)
    deployment = Deployment(tmp_path, FixtureSet(behaviors={"primary": FixtureBehavior(results=results)}), ("primary",))
    async with deployment.running() as client:
        response = await client.post(
            "/api/v1/tools/web_search", json={"query": "grenslan"}, headers={"Authorization": f"Bearer {QOR_TOKEN}"}
        )
        described = await capabilities(client, QOR_TOKEN)
    (record,) = response.json()["result"]["results"]
    assert record["url"] == "https://example.org/a?id=7"
    assert record["source_id"] == source_id("https://example.org/a?id=7")
    (entry,) = [entry for entry in described["capabilities"] if entry["name"] == "web_search"]
    assert any("bundled ClearURLs rules" in limitation for limitation in entry["limitations"])


@pytest.mark.gate("F-G07")
async def test_an_image_search_runs_end_to_end(tmp_path: Path) -> None:
    results = (
        Discovery(
            original_rank=1,
            image_url="https://cdn.example.org/a.jpg",
            source_page_url="https://example.org/a",
            width=800,
            height=600,
        ),
    )
    behavior = FixtureBehavior(results=results, categories=("general", "images"))
    deployment = Deployment(tmp_path, FixtureSet(behaviors={"primary": behavior}), ("primary",))
    async with deployment.running() as client:
        response = await client.post(
            "/api/v1/tools/image_search",
            json={"query": "grenslan", "min_width": 500},
            headers={"Authorization": f"Bearer {QOR_TOKEN}"},
        )
        capabilities_now = await capabilities(client, QOR_TOKEN)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["result"]["results"] == [
        {
            "source_id": source_id("https://cdn.example.org/a.jpg"),
            "image_url": "https://cdn.example.org/a.jpg",
            "source_page_url": "https://example.org/a",
            "width": 800,
            "height": 600,
            "attribution": [{"provider": "primary", "provider_rank": 1}],
        }
    ]
    assert {entry["name"]: entry["status"] for entry in capabilities_now["capabilities"]}["image_search"] == "enabled"


async def test_providers_are_given_the_configured_resolver(tmp_path: Path) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_text("10.9.9.9 build.lan\n", encoding="utf-8")
    deployment = Deployment(tmp_path, FixtureSet(), ("fixture_a", "fixture_b"))
    given: list[Any] = []
    implementation = deployment.fixtures.implementation()

    def recording(instance: Any) -> Any:
        given.append(instance.resolver)
        return implementation.factory(instance)

    deployment.registry = ImplementationRegistry([dataclasses.replace(implementation, factory=recording)])
    resolver = {"timeout_ms": 2000, "cache": {"max_entries": 16, "max_ttl_seconds": 60}, "hosts_file": str(hosts)}
    deployment.write(service_data(resolver=resolver))
    async with deployment.running():
        assert len(given) == 2  # both configured instances
        assert all(resolver is given[0] for resolver in given)
        assert await given[0]("build.lan", 443) == ["10.9.9.9"]
