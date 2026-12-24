"""The health report built from provider states, and the ``health`` permission (TC-064)."""

from __future__ import annotations

import pytest

from grenslan.config.service_config import ServiceConfig
from grenslan.server.deployment import build_credentials
from grenslan.server.health import provider_health
from grenslan.service.profiles import HEALTH_PERMISSION, PERMISSION_NAMES, PROFILES

from service_fixtures import service_data

pytestmark = pytest.mark.gate("I-G03")


class States:
    """Stands in for the provider set: fixed states, and search served by the instances named."""

    def __init__(self, states: dict[str, str], search: tuple[str, ...] = ()) -> None:
        self._states = states
        self._search = search

    def states(self) -> dict[str, str]:
        return dict(self._states)

    def eligible(self, family: str, capability: str) -> tuple[str, ...]:
        assert (family, capability) == ("search", "search.query")
        return self._search


@pytest.mark.parametrize(
    ("states", "status"),
    [
        ({"a": "ready", "b": "unavailable"}, "serving"),
        ({"a": "degraded", "b": "initializing"}, "serving"),
        ({"a": "initializing", "b": "unavailable"}, "starting"),
        ({"a": "uninitialized", "b": "disabled"}, "starting"),
        ({"a": "unavailable", "b": "disabled"}, "unavailable"),
        ({"a": "stopping", "b": "stopped"}, "unavailable"),
        ({}, "unavailable"),
    ],
)
def test_the_status_follows_the_instance_states(states: dict[str, str], status: str) -> None:
    report = provider_health(States(states))  # type: ignore[arg-type]
    assert report(False) == {"status": status, "search": False}


def test_search_is_reported_apart_from_the_status() -> None:
    serving_search = provider_health(States({"web": "ready", "pdf": "ready"}, search=("web",)))  # type: ignore[arg-type]
    without_search = provider_health(States({"web": "unavailable", "pdf": "ready"}))  # type: ignore[arg-type]
    assert serving_search(False) == {"status": "serving", "search": True}
    assert without_search(False) == {"status": "serving", "search": False}


def test_the_detailed_report_adds_only_names_and_states() -> None:
    report = provider_health(States({"web": "ready", "browser": "unavailable"}, search=("web",)))  # type: ignore[arg-type]
    assert report(True) == {
        "status": "serving",
        "search": True,
        "providers": [{"name": "browser", "state": "unavailable"}, {"name": "web", "state": "ready"}],
    }


def test_a_credentials_profile_leaves_a_granted_health_permission_in_place() -> None:
    data = service_data()
    data["credentials"]["qor"].update(permissions=["web_search", "web_open", "health"], profile="search_only")
    data["credentials"]["zygos"]["profile"] = "search_only"
    granted = {c.credential_id: c.permissions for c in build_credentials(ServiceConfig(data))}
    assert HEALTH_PERMISSION in PERMISSION_NAMES
    assert not any(HEALTH_PERMISSION in tools for tools in PROFILES.values())
    assert granted["qor"] == {"web_search", "health"}
    assert HEALTH_PERMISSION not in granted["zygos"]
