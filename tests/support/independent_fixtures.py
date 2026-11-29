"""A deployment with two fixture providers and two application credentials, for the independent client tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from deployment_fixtures import Deployment

from grenslan.providers.contract import Discovery
from grenslan.server.auth import token_digest

from fixture_providers import FixtureBehaviour, FixtureSet
from independent_client import IndependentClient
from service_fixtures import service_data

ENABLED = {
    "capabilities_get",
    "web_search",
    "image_search",
    "operation_status",
    "operation_results",
    "operation_cancel",
}
FULL_TOKEN = "independent-full-token-" + "f" * 40
LIMITED_TOKEN = "independent-limited-token-" + "l" * 40
WEB = (
    Discovery(original_rank=1, url="https://example.org/a", title="Alpha", snippet="First"),
    Discovery(original_rank=2, url="https://example.org/b", title="Beta", snippet="Second"),
)
OTHER = (
    Discovery(original_rank=1, url="https://example.org/b", title="Beta again"),
    Discovery(original_rank=2, url="https://example.net/c", title="Gamma"),
)
IMAGES = (
    Discovery(
        original_rank=1,
        image_url="https://img.example.org/1.png",
        source_page_url="https://example.org/gallery",
        title="Picture",
        width=640,
        height=480,
    ),
)


def credentials() -> dict[str, Any]:
    return {
        "independent": {
            "application_id": "independent",
            "token_sha256": token_digest(FULL_TOKEN).hex(),
            "permissions": sorted(ENABLED),
            "delegation": False,
        },
        "limited": {
            "application_id": "limited",
            "token_sha256": token_digest(LIMITED_TOKEN).hex(),
            "permissions": ["web_search"],
            "delegation": False,
        },
    }


def deployment(tmp_path: Path) -> Deployment:
    fixtures = FixtureSet(
        behaviours={
            "primary": FixtureBehaviour(results=WEB, categories=("general", "images")),
            "secondary": FixtureBehaviour(results=OTHER),
        }
    )
    running = Deployment(tmp_path, fixtures, ("primary", "secondary"))
    running.write(service_data(credentials=credentials()))
    return running


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[Deployment]:
    running = deployment(tmp_path)
    async with running.running():
        yield running


def client(service: Deployment, token: str = FULL_TOKEN) -> IndependentClient:
    return IndependentClient(f"https://localhost:{service.port}", token, service.material.ca_file)
