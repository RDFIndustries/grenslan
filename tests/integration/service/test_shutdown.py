"""SIGTERM over the configured service: drain, interrupt, then close (EXECUTION-DESIGN.md E7, AD-414, TC-046)."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from deployment_fixtures import Deployment

from grenslan.providers.contract import Discovery

from fixture_providers import FixtureBehaviour, FixtureSet, fixture_config
from service_fixtures import QOR_TOKEN, service_data

pytestmark = [pytest.mark.integration, pytest.mark.gate("F-G18")]

FAST = FixtureBehaviour(results=(Discovery(original_rank=1, url="https://example.org/a", title="Fast"),))
SLOW = FixtureBehaviour(search_delay=20.0)
OPERATION_TOOLS = ["operation_status", "operation_results", "operation_cancel"]


@pytest.fixture(autouse=True)
def harmless_sigterm() -> Iterator[None]:
    """SIGTERM must never reach the test process's default handler, whatever the service does with it."""
    previous = signal.signal(signal.SIGTERM, lambda _signal, _frame: None)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def deployment(tmp_path: Path, fixtures: FixtureSet) -> Deployment:
    deployed = Deployment(tmp_path, fixtures, tuple(fixtures.behaviours))
    deployed.provider_path.write_text(
        yaml.safe_dump(fixture_config(*fixtures.behaviours, timeout_ms=25_000)), encoding="utf-8"
    )
    data = service_data()
    data["credentials"]["qor"]["permissions"] = [*data["credentials"]["qor"]["permissions"], *OPERATION_TOOLS]
    deployed.write(data)
    return deployed


async def post(client: httpx2.AsyncClient, tool: str, arguments: dict[str, Any]) -> httpx2.Response:
    return await client.post(
        f"/api/v1/tools/{tool}", json=arguments, headers={"Authorization": f"Bearer {QOR_TOKEN}"}, timeout=30
    )


async def until_called(fixtures: FixtureSet, provider_id: str) -> None:
    for _ in range(500):
        if fixtures.calls[provider_id].searched:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"{provider_id} was never asked")


async def test_sigterm_interrupts_an_inflight_sync_call_with_its_envelope(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviours={"fast": FAST, "slow": SLOW})
    deployed = deployment(tmp_path, fixtures)
    async with deployed.running() as client:
        call = asyncio.create_task(post(client, "web_search", {"query": "grenslan"}))
        await until_called(fixtures, "slow")
        await asyncio.sleep(0.05)
        os.kill(os.getpid(), signal.SIGTERM)
        response = await asyncio.wait_for(call, 10)
        shut_down_when_answered = fixtures.calls["slow"].shut_down
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "interrupted"
    assert "interrupted" in [issue["code"] for issue in body["issues"]]
    assert [record["title"] for record in body["result"]["results"]] == ["Fast"]
    assert shut_down_when_answered == 0


async def test_sigterm_stops_the_service_and_shuts_providers_down(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviours={"slow": SLOW})
    deployed = deployment(tmp_path, fixtures)
    async with deployed.running() as client:
        call = asyncio.create_task(post(client, "web_search", {"query": "grenslan"}))
        await until_called(fixtures, "slow")
        os.kill(os.getpid(), signal.SIGTERM)
        response = await asyncio.wait_for(call, 10)
        assert response.json()["status"] == "interrupted"
        await asyncio.wait_for(deployed.stopped(), 10)
        assert fixtures.calls["slow"].shut_down == 1


async def test_restart_makes_earlier_operation_ids_not_found(tmp_path: Path) -> None:
    fixtures = FixtureSet(behaviours={"slow": SLOW})
    deployed = deployment(tmp_path, fixtures)
    async with deployed.running() as client:
        accepted = await post(client, "web_search", {"query": "grenslan", "execution": {"mode": "async"}})
        assert accepted.status_code == 202
        operation_id = accepted.json()["operation"]["operation_id"]
        await until_called(fixtures, "slow")
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(deployed.stopped(), 10)
    async with deployed.running() as client:
        answer = await post(client, "operation_status", {"operation_id": operation_id})
    assert answer.status_code == 404
    assert [issue["code"] for issue in answer.json()["issues"]] == ["not_found"]
