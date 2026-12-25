"""Browser download settings: defaults, the egress allowance and the artifact store bound."""

from __future__ import annotations

import copy
import dataclasses
import io
from pathlib import Path
from typing import Any

import pytest
import yaml

from grenslan.browser import provider as browser_provider
from grenslan.browser.remote import RemoteController
from grenslan.cli import check_config
from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import ConfigValidationError, validate_provider_config
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import StartupBounded
from grenslan.providers.registry import InstanceSettings

from service_fixtures import service_data, write_service_file
from tls_fixtures import make_tls_material

pytestmark = pytest.mark.gate("I-G02")

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
LOCATION = "/cache/max_artifact_bytes"


def with_browser(**browser: Any) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    data["network_scopes"]["browser_web"] = {"public_web": True, "allow_outbound_http": False, "destinations": []}
    data["disclosure_scopes"]["browser_pages"] = {
        "allow_query": False,
        "allow_document_content": False,
        "allow_images": False,
        "allow_credentials": False,
        "allow_external": True,
    }
    data["browser_profiles"] = {"desktop": {"engine": "chromium", "viewport": {"width": 1280, "height": 800}}}
    data["providers"]["browser_main"] = {
        "family": "browser",
        "implementation": "browser",
        "enabled": True,
        "network_scope": "browser_web",
        "disclosure_scope": "browser_pages",
        "limits": {"max_temp_bytes": 64 * 1024 * 1024},
        "browser": {
            "engine": "chromium",
            "controller": "playwright",
            "max_sessions": 2,
            "session_lifetime_ms": 300_000,
            "max_interactions": 50,
            "max_pages": 10,
            "max_screenshot_pixels": 10_000_000,
            "profile_selection": "default",
            "allowed_profiles": ["desktop"],
            "default_profile": "desktop",
            **browser,
        },
    }
    data["routing"]["browser"] = ["browser_main"]
    return data


def environment(tmp_path: Path, data: dict[str, Any]) -> dict[str, str]:
    material = make_tls_material(tmp_path)
    service = write_service_file(tmp_path / "service.yaml", service_data(), material)
    providers = tmp_path / "providers.yaml"
    providers.write_text(yaml.safe_dump(data), encoding="utf-8")
    return {"GRENSLAN_SERVICE_CONFIG": str(service), "GRENSLAN_PROVIDER_CONFIG": str(providers)}


def smaller_store(data: dict[str, Any], artifact_bytes: int, download_bytes: int) -> dict[str, Any]:
    data["cache"]["max_artifact_bytes"] = artifact_bytes
    data["cache"].pop("max_artifact_bytes_per_application", None)
    data["cache"]["max_bytes"] = max(data["cache"]["max_bytes"], artifact_bytes)
    data["providers"]["browser_main"]["limits"]["max_download_bytes"] = download_bytes
    return data


def instance(**browser: Any) -> InstanceSettings:
    provider = with_browser(**browser)["providers"]["browser_main"]
    return InstanceSettings(
        "browser",
        provider,
        network_scope={"public_web": True, "allow_outbound_http": False, "destinations": []},
        limits={"max_temp_bytes": 64 * 1024 * 1024},
        browser_profiles={"desktop": {"engine": "chromium", "viewport": {"width": 1280, "height": 800}}},
        resolver=system_resolver,
    )


def settings(provider: browser_provider.BrowserProvider) -> dict[str, Any]:
    """The settings the provider sends each worker's controller host to build its controller from."""
    controller = provider._controller
    assert isinstance(controller, RemoteController)
    return controller._settings


def test_defaults_apply_when_download_limits_are_absent() -> None:
    provider = browser_provider.create(instance())
    assert settings(provider)["max_downloads_per_action"] == 8
    assert provider._engine._settings.max_bytes == 268_435_456
    assert settings(provider)["max_action_bytes"] == 268_435_456


def test_download_limits_are_taken_from_the_settings() -> None:
    provider = browser_provider.create(instance(max_downloads_per_action=3, max_action_bytes=1_048_576))
    assert settings(provider)["max_downloads_per_action"] == 3
    assert provider._engine._settings.max_bytes == 1_048_576
    assert settings(provider)["max_action_bytes"] == 1_048_576


def test_artifact_store_smaller_than_a_download_is_refused() -> None:
    data = smaller_store(with_browser(), 1_000_000, 2_000_000)
    with pytest.raises(ConfigValidationError) as excinfo:
        validate_provider_config(data, builtin_registry().specs())
    [problem] = excinfo.value.problems
    assert problem.location == LOCATION
    assert "2000000" in problem.message


def test_artifact_store_equal_to_a_download_is_accepted() -> None:
    data = smaller_store(with_browser(), 2_000_000, 2_000_000)
    validate_provider_config(data, builtin_registry().specs())


def test_check_config_reports_the_same_problem(tmp_path: Path) -> None:
    environ = environment(tmp_path, smaller_store(with_browser(), 1_000_000, 2_000_000))
    err = io.StringIO()
    assert check_config(environ, io.StringIO(), err) == 1
    assert f"{environ['GRENSLAN_PROVIDER_CONFIG']}: {LOCATION}" in err.getvalue()


def test_background_write_hosts_default_to_none() -> None:
    provider = browser_provider.create(instance())
    assert settings(provider)["background_write_hosts"] == []


def test_background_write_hosts_reach_the_controller() -> None:
    provider = browser_provider.create(instance(background_write_hosts=["a1.api.bbc.com"]))
    assert settings(provider)["background_write_hosts"] == ["a1.api.bbc.com"]


def with_adapter(**adapter: Any) -> InstanceSettings:
    created = instance()
    return dataclasses.replace(created, settings={**created.settings, "adapter_settings": adapter})


def test_a_browser_worker_may_take_thirty_seconds_to_start_unless_configured() -> None:
    provider = browser_provider.create(instance())
    assert provider._engine._settings.startup_timeout_s == 30
    # The browser started to read its identity, the probe worker, the time to stop it and the margin for its checks.
    assert provider.startup_timeout_seconds == 2 * 30 + 1 + 15
    assert isinstance(provider, StartupBounded)


def test_the_browser_start_up_limit_is_taken_from_the_adapter_settings() -> None:
    provider = browser_provider.create(with_adapter(startup_timeout_ms=120000))
    assert provider._engine._settings.startup_timeout_s == 120
    assert provider.startup_timeout_seconds == 2 * 120 + 1 + 15


def test_only_a_desktop_profile_adds_a_browser_start_to_the_start_up_allowance() -> None:
    """A profile with ``identity: engine`` needs no browser started to read what the engine reports of itself."""
    created = instance()
    profiles = {name: {**profile, "identity": "engine"} for name, profile in created.browser_profiles.items()}
    provider = browser_provider.create(dataclasses.replace(created, browser_profiles=profiles))
    assert provider.startup_timeout_seconds == 30 + 1 + 15


@pytest.mark.parametrize("value", [999, 600001, "30000", 1500.5])
def test_a_browser_start_up_limit_outside_its_range_is_refused(value: Any) -> None:
    data = with_browser()
    data["providers"]["browser_main"]["adapter_settings"] = {"startup_timeout_ms": value}
    with pytest.raises(ConfigValidationError) as excinfo:
        validate_provider_config(data, builtin_registry().specs())
    assert excinfo.value.problems[0].location.startswith("/providers/browser_main/adapter_settings")
