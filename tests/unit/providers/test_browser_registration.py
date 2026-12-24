"""Registration of the browser provider (PC-004, PROVIDER-REGISTRATION R3).

The pinned browser binary exists only in the browser test image, so on other
hosts the registration that should succeed verifies the manifest with its
pinned files left out; everything else in it is still checked.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from grenslan.browser import provider as browser_provider
from grenslan.browser.provider import BrowserProvider
from grenslan.browser.remote import RemoteController
from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import ConfigValidationError, validate_provider_config
from grenslan.config.secrets import SecretStore, SecretUnavailable
from grenslan.network.backend import system_resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.providers import registry as registry_module
from grenslan.providers.builtin import builtin_implementations, builtin_registry
from grenslan.providers.contract import Provider
from grenslan.providers.manifest import Manifest, load_manifest, verify_manifest
from grenslan.providers.registry import ConfigurationProblem, InstanceSettings, ProviderRegistrationError

from tls_fixtures import make_tls_material

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
BINARY = load_manifest(browser_provider.MANIFEST).data["files"][0]["path"]


def with_browser(**browser: Any) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    data["network_scopes"]["browser_web"] = {
        "public_web": True,
        "allow_outbound_http": False,
        "destinations": [],
    }
    data["disclosure_scopes"]["browser_pages"] = {
        "allow_query": False,
        "allow_document_content": False,
        "allow_images": False,
        "allow_credentials": False,
        "allow_external": True,
    }
    data["browser_profiles"] = {
        "desktop": {"engine": "chromium", "viewport": {"width": 1280, "height": 800}},
    }
    data["providers"]["browser"] = {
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
    data["routing"]["browser"] = ["browser"]
    return data


def create(data: dict[str, Any]) -> tuple[Any, Any]:
    registry = builtin_registry()
    return registry.create("browser", validate_provider_config(data, registry.specs()), resolver=system_resolver)


@pytest.fixture
def pinned_files_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    if Path(BINARY).is_file():
        return

    def verify(manifest: Manifest, description: Any, *, platform: str) -> None:
        without_files = dataclasses.replace(manifest, data={**manifest.data, "files": []})
        verify_manifest(without_files, description, platform=platform)

    monkeypatch.setattr(registry_module, "verify_manifest", verify)


def test_listed_in_builtin_implementations() -> None:
    listed = {item.implementation_id: item for item in builtin_implementations()}
    assert listed["browser"].family == "browser"


@pytest.mark.usefixtures("pinned_files_left_out")
def test_builtin_registry_registers_the_browser_provider_from_config() -> None:
    provider, description = create(with_browser())
    assert isinstance(provider, BrowserProvider)
    assert [item.capability for item in description.capabilities] == [
        "browser.session",
        "browser.navigate",
        "browser.observe",
        "browser.interact",
        "browser.screenshot",
    ]
    assert provider.profile_selection(None).profile_id == "desktop"
    manifest = load_manifest(browser_provider.MANIFEST).data
    assert tuple(manifest["known_limitations"]) == description.capabilities[0].limitations


@pytest.mark.usefixtures("pinned_files_left_out")
def test_the_controller_classifies_with_the_instance_policy_and_navigation_timeout() -> None:
    """Each worker's controller host is sent the instance's scope and the engine's navigation timeout."""
    provider, _ = create(with_browser())
    controller = provider._controller
    assert isinstance(controller, RemoteController)
    settings = controller._settings
    assert NetworkPolicy.from_scope(settings["network_scope"], retrieval=settings["retrieval"]) == (
        provider._engine._policy
    )
    assert settings["navigation_timeout_s"] == provider._engine._settings.navigation_timeout_s


@pytest.mark.usefixtures("pinned_files_left_out")
@pytest.mark.parametrize(
    ("browser", "location"),
    [
        ({"engine": "webkit"}, "/browser/engine"),
        ({"controller": "puppeteer"}, "/browser/controller"),
    ],
)
def test_unknown_engine_or_incompatible_controller_is_a_registration_error(
    browser: dict[str, Any], location: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = with_browser(**browser)
    data["browser_profiles"]["desktop"]["engine"] = data["providers"]["browser"]["browser"]["engine"]
    with pytest.raises(ProviderRegistrationError, match=location):
        create(data)
    monkeypatch.setattr(browser_provider, "_CONTROLLERS", {"playwright": frozenset({"webkit"})})
    with pytest.raises(ProviderRegistrationError, match="cannot drive"):
        create(with_browser())


@pytest.mark.parametrize(
    ("overrides", "location"),
    [
        ({"network_scope": None}, "/network_scope"),
        ({"settings": {"endpoint": {"url": "https://browser.example.org"}}}, "/endpoint"),
        ({"settings": {"credential_ref": "browser_login"}}, "/credential_ref"),
    ],
)
def test_the_factory_needs_a_network_scope_and_takes_no_endpoint_or_credential(
    overrides: dict[str, Any], location: str
) -> None:
    provider = with_browser()["providers"]["browser"]
    instance = InstanceSettings(
        "browser",
        {**provider, **overrides.pop("settings", {})},
        network_scope=overrides.pop(
            "network_scope", {"public_web": True, "allow_outbound_http": False, "destinations": []}
        ),
        limits={"max_temp_bytes": 1024 * 1024},
        resolver=system_resolver,
    )
    with pytest.raises(ConfigurationProblem, match=location):
        browser_provider.create(instance)


@pytest.mark.skipif(Path(BINARY).is_file(), reason="the pinned browser binary is installed on this host")
def test_enabled_browser_provider_without_the_binary_fails_registration_naming_the_file() -> None:
    with pytest.raises(ProviderRegistrationError, match=f"pinned file {BINARY} cannot be read"):
        create(with_browser())


def captured_instance(monkeypatch: pytest.MonkeyPatch, secrets: SecretStore | None, **browser: Any) -> InstanceSettings:
    """The ``InstanceSettings`` the registry hands the browser factory for a browser block."""
    seen: list[InstanceSettings] = []
    registry = builtin_registry()
    real = registry._by_id["browser"]

    def factory(instance: InstanceSettings) -> Provider:
        seen.append(instance)
        return real.factory(instance)

    registry._by_id["browser"] = dataclasses.replace(real, factory=factory)
    monkeypatch.setattr(registry_module, "verify_manifest", lambda *args, **kwargs: None)
    config = validate_provider_config(with_browser(**browser), registry.specs())
    registry.create("browser", config, secrets, resolver=system_resolver)
    return seen[0]


def test_registry_passes_a_browser_private_ca_reader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "tls").mkdir()
    pem = make_tls_material(tmp_path / "tls").ca_file.read_text()
    secrets_directory = tmp_path / "secrets"
    secrets_directory.mkdir(mode=0o700)
    (secrets_directory / "lab-ca").write_text(pem)
    (secrets_directory / "lab-ca").chmod(0o600)
    instance = captured_instance(monkeypatch, SecretStore(secrets_directory), private_ca_ref="lab-ca")
    assert instance.private_ca is not None
    assert instance.private_ca() == pem


def test_a_browser_private_ca_reader_reports_a_missing_secrets_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    instance = captured_instance(monkeypatch, None, private_ca_ref="lab-ca")
    assert instance.private_ca is not None
    with pytest.raises(SecretUnavailable, match="no secrets directory"):
        instance.private_ca()


def test_a_browser_without_a_private_ca_reference_has_no_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    assert captured_instance(monkeypatch, None).private_ca is None


def test_a_disabled_browser_provider_is_not_verified() -> None:
    data = with_browser()
    data["providers"]["browser"]["enabled"] = False
    registry = builtin_registry()
    registry.check(validate_provider_config(data, registry.specs()))


def test_importing_the_builtin_registry_needs_no_playwright() -> None:
    code = (
        "import sys\n"
        "sys.modules['playwright'] = None\n"
        "from grenslan.providers.builtin import builtin_registry\n"
        "builtin_registry()\n"
        "assert 'grenslan.browser.worker' not in sys.modules\n"
    )
    completed = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert completed.returncode == 0, completed.stderr


# An operator-selected executable and personas (PC-026, PC-028)

BROWSER = b"#!/bin/sh\necho browser\n"


def installed_browser(directory: Path) -> tuple[Path, str]:
    path = directory / "chrome"
    path.write_bytes(BROWSER)
    path.chmod(0o755)
    return path, hashlib.sha256(BROWSER).hexdigest()


def with_executable(directory: Path, **adapter: Any) -> dict[str, Any]:
    path, digest = installed_browser(directory)
    data = with_browser()
    data["providers"]["browser"]["adapter_settings"] = {
        "executable_path": str(path),
        "executable_sha256": digest,
        **adapter,
    }
    return data


def windows_persona(data: dict[str, Any]) -> dict[str, Any]:
    data["browser_profiles"]["win"] = {
        "engine": "chromium",
        "viewport": {"width": 1280, "height": 800},
        "persona": {"seed": 1001, "platform": "windows"},
    }
    data["providers"]["browser"]["browser"]["allowed_profiles"] = ["desktop", "win"]
    return data


def worker_settings(provider: BrowserProvider) -> Any:
    return provider._engine._settings


@pytest.mark.usefixtures("pinned_files_left_out")
def test_without_adapter_settings_the_pinned_shell_is_launched() -> None:
    provider, _ = create(with_browser())
    assert worker_settings(provider).executable is None
    assert provider._engine._executable is None


@pytest.mark.usefixtures("pinned_files_left_out")
def test_a_configured_executable_is_pinned_and_launched(tmp_path: Path) -> None:
    provider, _ = create(with_executable(tmp_path))
    assert worker_settings(provider).executable == (tmp_path / "chrome").resolve()
    assert provider._engine._executable.verify() is None


@pytest.mark.usefixtures("pinned_files_left_out")
def test_a_persona_profile_is_accepted_where_personas_are_declared(tmp_path: Path) -> None:
    provider, _ = create(windows_persona(with_executable(tmp_path, personas=True)))
    assert isinstance(provider, BrowserProvider)


@pytest.mark.usefixtures("pinned_files_left_out")
def test_a_persona_profile_needs_declared_persona_support(tmp_path: Path) -> None:
    for data in (windows_persona(with_browser()), windows_persona(with_executable(tmp_path))):
        with pytest.raises(ProviderRegistrationError, match="/browser/allowed_profiles/1"):
            create(data)


@pytest.mark.usefixtures("pinned_files_left_out")
def test_personas_need_an_executable() -> None:
    data = with_browser()
    data["providers"]["browser"]["adapter_settings"] = {"personas": True}
    with pytest.raises(ProviderRegistrationError, match="/adapter_settings/personas"):
        create(data)


def declared(provider: Any) -> list[str]:
    return [declaration.capability for declaration in provider.describe().capabilities]


@pytest.mark.usefixtures("pinned_files_left_out")
def test_an_executable_declared_unable_to_interact_does_not_declare_interaction(tmp_path: Path) -> None:
    provider, description = create(with_executable(tmp_path, interact=False))
    assert "browser.interact" not in declared(provider)
    assert "browser.interact" not in [declaration.capability for declaration in description.capabilities]
    assert {"browser.session", "browser.navigate", "browser.observe", "browser.screenshot"} <= set(declared(provider))


@pytest.mark.usefixtures("pinned_files_left_out")
def test_a_browser_declares_interaction_unless_told_otherwise(tmp_path: Path) -> None:
    for data in (with_browser(), with_executable(tmp_path), with_executable(tmp_path, interact=True)):
        provider, _ = create(data)
        assert "browser.interact" in declared(provider)


def test_declining_interaction_needs_an_executable() -> None:
    data = with_browser()
    data["providers"]["browser"]["adapter_settings"] = {"interact": False}
    with pytest.raises(ProviderRegistrationError, match="/adapter_settings/interact"):
        create(data)


@pytest.mark.usefixtures("pinned_files_left_out")
def test_a_wrong_pin_is_a_registration_error(tmp_path: Path) -> None:
    data = with_executable(tmp_path)
    data["providers"]["browser"]["adapter_settings"]["executable_sha256"] = "0" * 64
    with pytest.raises(ProviderRegistrationError, match="/adapter_settings/executable_sha256"):
        create(data)


@pytest.mark.parametrize(
    "adapter",
    [
        {"executable_path": "/opt/browser/chrome"},
        {"executable_sha256": "0" * 64},
        {"executable_path": "relative/chrome", "executable_sha256": "0" * 64},
        {"executable_path": "/opt/browser/chrome", "executable_sha256": "ABC"},
        {"accept_third_party_terms": True},
        {"personas": "yes"},
        {"interact": "no"},
    ],
)
def test_malformed_adapter_settings_are_refused_at_load(adapter: dict[str, Any]) -> None:
    data = with_browser()
    data["providers"]["browser"]["adapter_settings"] = adapter
    registry = builtin_registry()
    with pytest.raises(ConfigValidationError) as refused:
        validate_provider_config(data, registry.specs())
    assert any(problem.location.startswith("/providers/browser/adapter_settings") for problem in refused.value.problems)
