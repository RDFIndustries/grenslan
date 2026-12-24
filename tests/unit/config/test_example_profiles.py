"""The example deployment profiles in examples/profiles/ (ARCHITECTURE.md §16.5; T-473, T-474).

Each validates as it is published, declares the mode its name says, and keeps within
that mode: the offline profile reaches no network at all, and the internal-only one
no public destination, with its internal services verified by the private CA.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import ConfigValidationError, validate_provider_config
from grenslan.providers.builtin import builtin_registry

pytestmark = pytest.mark.gate("I-G03")

PROFILES = Path(__file__).parents[3] / "examples" / "profiles"
MODES = {"offline": "offline", "connected": "connected", "restricted": "restricted", "internal-only": "internal_only"}


def profile(name: str) -> dict[str, Any]:
    return read_config_data(PROFILES / f"{name}.yaml")


def test_the_profiles_are_the_four_modes() -> None:
    assert sorted(path.stem for path in PROFILES.glob("*.yaml")) == sorted(MODES)


@pytest.mark.parametrize("name", sorted(MODES))
def test_each_profile_validates_in_its_mode(name: str) -> None:
    data = profile(name)
    assert data["deployment_mode"] == MODES[name]
    validate_provider_config(data, builtin_registry().specs())


def test_the_offline_profile_reaches_no_network() -> None:
    data = profile("offline")
    assert data["network_scopes"] == {}
    assert all("network_scope" not in provider for provider in data["providers"].values())


def test_the_restricted_profile_names_each_destination() -> None:
    data = profile("restricted")
    assert not any(scope["public_web"] for scope in data["network_scopes"].values())


def test_the_internal_only_profile_verifies_its_services_with_the_private_ca() -> None:
    data = profile("internal-only")
    assert not any(scope["public_web"] for scope in data["network_scopes"].values())
    providers = data["providers"]
    assert providers["searxng_internal"]["endpoint"]["private_ca_ref"] == "internal_ca.pem"
    assert providers["direct"]["adapter_settings"]["private_ca_ref"] == "internal_ca.pem"
    assert providers["browser"]["browser"]["private_ca_ref"] == "internal_ca.pem"


@pytest.mark.parametrize("name", ["offline", "internal-only"])
def test_an_isolated_profile_refuses_a_public_web_scope(name: str) -> None:
    data = profile(name)
    data["network_scopes"]["public"] = {"public_web": True, "allow_outbound_http": False, "destinations": []}
    provider = next(iter(data["providers"]))
    data["providers"][provider]["network_scope"] = "public"
    with pytest.raises(ConfigValidationError) as raised:
        validate_provider_config(data, builtin_registry().specs())
    assert f"/providers/{provider}/network_scope" in [problem.location for problem in raised.value.problems]
