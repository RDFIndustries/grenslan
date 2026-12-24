"""The ``browser_authenticate`` permission: granted per credential, narrowed by profiles, never a tool (TC-059)."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.config.provider_config import ConfigValidationError
from grenslan.config.service_config import ServiceConfig, validate_service_config
from grenslan.contracts.registry import ToolRegistry
from grenslan.server.deployment import build_credentials
from grenslan.service.profiles import AUTHENTICATE_PERMISSION, PROFILES

from service_fixtures import service_data

TOOLS = frozenset(ToolRegistry.load().tool_names)


def configured(data: dict[str, Any]) -> ServiceConfig:
    return validate_service_config(data, tool_names=TOOLS)


def granted(profile: str | None, permissions: list[str] | None = None) -> frozenset[str]:
    data = service_data()
    entry = data["credentials"]["qor"]
    entry["permissions"] = permissions or ["browser_interact", "browser_authenticate"]
    if profile is None:
        entry.pop("profile", None)
    else:
        entry["profile"] = profile
    (credential,) = [c for c in build_credentials(configured(data)) if c.credential_id == "qor"]
    return credential.permissions


def test_a_credential_may_be_granted_browser_authenticate() -> None:
    assert AUTHENTICATE_PERMISSION in granted(None)


def test_an_unknown_permission_name_is_still_refused() -> None:
    data = service_data()
    data["credentials"]["qor"]["permissions"] = ["browser_interact", "browser_authenticat"]
    with pytest.raises(ConfigValidationError) as excinfo:
        configured(data)
    found = {problem.location: problem.message for problem in excinfo.value.problems}
    assert found["/credentials/qor/permissions/1"] == "not a registered tool"


@pytest.mark.parametrize("profile", ["basic", "technical"])
def test_a_profile_without_browser_authenticate_removes_it(profile: str) -> None:
    assert AUTHENTICATE_PERMISSION not in granted(profile)


@pytest.mark.parametrize("profile", ["advanced", "full"])
def test_the_browser_profiles_keep_browser_authenticate(profile: str) -> None:
    assert AUTHENTICATE_PERMISSION in granted(profile)


def test_a_custom_profile_may_list_browser_authenticate() -> None:
    data = service_data()
    data["tools"]["custom_profiles"]["logins"] = ["browser_interact", "browser_authenticate"]
    data["credentials"]["qor"]["permissions"] = ["browser_interact", "browser_authenticate"]
    data["credentials"]["qor"]["profile"] = "logins"
    (credential,) = [c for c in build_credentials(configured(data)) if c.credential_id == "qor"]
    assert AUTHENTICATE_PERMISSION in credential.permissions


def test_a_profile_never_grants_browser_authenticate() -> None:
    assert AUTHENTICATE_PERMISSION not in granted("full", ["browser_interact"])


def test_browser_authenticate_is_not_a_tool() -> None:
    assert AUTHENTICATE_PERMISSION not in TOOLS
    assert AUTHENTICATE_PERMISSION in PROFILES["full"]
