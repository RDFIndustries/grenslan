"""A Grenslan deployment for the example clients: one delegating credential and an interacting fixture browser.

The fixture browser keeps its sessions in memory and stages a fixed DOM and
screenshot as real artifacts when an observation asks for them, so the example
clients run their whole flow through the public interfaces without a browser.
Its observations also list a login form, so a client can supply a login and
have it typed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from deployment_fixtures import Deployment

from grenslan.server.auth import token_digest

from fixture_providers import (
    FixtureBrowsers,
    FixtureSet,
    fixture_browser_settings,
    fixture_config,
    with_fixture_browsers,
)
from service_fixtures import service_data

TOKEN = "example-client-token-" + "c" * 32
"""The credential the example clients use; it may delegate user, agent and instance identities."""

PERMISSIONS = (
    "capabilities_get",
    "browser_session_create",
    "browser_session_close",
    "browser_navigate",
    "browser_observe",
    "browser_interact",
    "browser_authenticate",
    "artifact_get",
    "artifact_release",
)


def client_deployment(
    tmp_path: Path,
    *,
    cache: dict[str, Any] | None = None,
    limits: dict[str, Any] | None = None,
) -> Deployment:
    """A deployment whose artifacts keep a 60-second grace after delivery unless ``cache`` says otherwise."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    browsers = FixtureBrowsers(navigating=True, observing=True, interacting=True)
    running = Deployment(tmp_path, FixtureSet(), implementations=[browsers.implementation()])
    providers = with_fixture_browsers(fixture_config(), {"browser_a": fixture_browser_settings()})
    providers["cache"].update({"artifact_retain_after_delivery_ms": 60_000, **(cache or {})})
    providers["limits"].update(limits or {})
    running.write_providers(providers)
    credential = {
        "application_id": "example-app",
        "token_sha256": token_digest(TOKEN).hex(),
        "permissions": list(PERMISSIONS),
        "delegation": True,
    }
    running.write(service_data(credentials={"example-client": credential}))
    return running
