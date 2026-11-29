"""An operator-installed provider extension, registered the way EXTENSIONS.md describes (PC-004, T-461).

``government_extension`` is a synthetic government-records adapter that is not
shipped with Grenslan. It is added beside the built-in implementations through
the launcher pattern, selected by configuration, and searched next to another
provider through the same public tool. Every record it returns is synthetic.
"""

from __future__ import annotations

import copy
import io
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from deployment_fixtures import Deployment

from grenslan.cli import check_config
from grenslan.providers.builtin import builtin_implementations
from grenslan.providers.contract import Discovery
from grenslan.providers.registry import ImplementationRegistry

import government_extension
from fixture_providers import FixtureBehaviour, FixtureSet, fixture_config
from service_fixtures import QOR_TOKEN

pytestmark = [pytest.mark.integration, pytest.mark.gate("F-G09")]

WEB = (Discovery(original_rank=1, url="https://example.org/web", title="Web result"),)


def configuration(**adapter: Any) -> dict[str, Any]:
    data = copy.deepcopy(fixture_config("primary"))
    data["providers"]["records"] = {
        "family": "search",
        "implementation": government_extension.IMPLEMENTATION_ID,
        "enabled": True,
        "network_scope": "public_web",
        "disclosure_scope": "search_queries",
        "limits": {"timeout_ms": 2000},
        "search": {"deployment": "internal"},
        "adapter_settings": adapter or {"agency": "Example Records Office"},
    }
    data["routing"]["search"] = ["primary", "records"]
    return data


def registry(fixtures: FixtureSet, manifest: Path | None = None) -> ImplementationRegistry:
    extension = government_extension.implementation(manifest or government_extension.MANIFEST)
    return ImplementationRegistry([*builtin_implementations(), fixtures.implementation(), extension])


def deployment(tmp_path: Path, manifest: Path | None = None) -> Deployment:
    fixtures = FixtureSet(behaviours={"primary": FixtureBehaviour(results=WEB, categories=("general", "government"))})
    running = Deployment(tmp_path, fixtures)
    running.registry = registry(fixtures, manifest)
    running.provider_path.write_text(yaml.safe_dump(configuration()), encoding="utf-8")
    return running


def test_the_extension_registers_through_the_operator_path(tmp_path: Path) -> None:
    running = deployment(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert check_config(running.environ, out, err, running.registry) == 0, err.getvalue()
    without = ImplementationRegistry([*builtin_implementations(), FixtureSet().implementation()])
    assert check_config(running.environ, io.StringIO(), err, without) == 1
    assert "/providers/records" in err.getvalue()


def test_the_extension_settings_are_validated_by_its_schema(tmp_path: Path) -> None:
    running = deployment(tmp_path)
    running.provider_path.write_text(yaml.safe_dump(configuration(agency="X", unknown=True)), encoding="utf-8")
    err = io.StringIO()
    assert check_config(running.environ, io.StringIO(), err, running.registry) == 1
    assert "/providers/records/adapter_settings" in err.getvalue()


@pytest.mark.gate("F-G15")
def test_a_modified_extension_manifest_is_refused(tmp_path: Path) -> None:
    """A manifest that no longer matches the extension's declaration stops registration."""
    manifest = tmp_path / "manifest.json"
    data = json.loads(government_extension.MANIFEST.read_text(encoding="utf-8"))
    manifest.write_text(json.dumps(data | {"implementation_version": "9.9.9"}), encoding="utf-8")
    (tmp_path / government_extension.NOTICE.name).write_text("notice", encoding="utf-8")
    running = deployment(tmp_path, manifest)
    err = io.StringIO()
    assert check_config(running.environ, io.StringIO(), err, running.registry) == 1
    assert "provider 'records'" in err.getvalue()
    assert "manifest implementation version does not match" in err.getvalue()


async def test_the_extension_is_searched_beside_another_provider(tmp_path: Path) -> None:
    running = deployment(tmp_path)
    async with running.running() as client:
        response = await client.post(
            "/api/v1/tools/web_search",
            json={"query": "permits", "category": "government"},
            headers={"Authorization": f"Bearer {QOR_TOKEN}"},
        )
    assert response.status_code == 200
    envelope = response.json()
    assert envelope["status"] == "completed", envelope["issues"]
    by_provider: dict[str, list[dict[str, Any]]] = {}
    for item in envelope["result"]["results"]:
        for attribution in item["attribution"]:
            by_provider.setdefault(attribution["provider"], []).append(item)
    assert set(by_provider) == {"primary", "records"}
    records = by_provider["records"]
    assert records
    assert all(item["title"].startswith("Synthetic record") for item in records)
    assert all("permits" in item["title"] for item in records)
