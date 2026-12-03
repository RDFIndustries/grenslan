"""Shared fixtures for browser session tests: a fake browser provider and its configuration."""

from __future__ import annotations

import asyncio
import copy
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

import anyio

from grenslan.config.provider_config import ProviderConfig, validate_provider_config
from grenslan.providers import contract as pc
from grenslan.providers.registry import Implementation, ImplementationRegistry, InstanceSettings

from config_fixtures import connected_config

FIXTURE_BROWSER = "fixture_browser"
FIXTURE_BROWSER_MANIFEST = Path(__file__).parents[2] / "support" / "manifests" / "fixture_browser.json"
PROVIDER = "browser_a"
PROFILE = pc.BrowserProfile("desktop", "chromium", (1280, 800))
PAGE_STATE = "p1"
"""The provider-internal page state every fake navigation answers with."""
OBSERVED_AT = "2026-12-02T10:00:00Z"
LIFETIME_MS = 300_000
WALL = 1_800_000_000.0


class FakeBrowser:
    """A browser provider that records its calls and can be held, failed, made to report a lost browser or not ready.

    A navigation answers with the requested URL as a fully rendered page, or an incomplete one with
    ``incomplete_pages``, titled ``page_title``; one on a handle in ``lost`` answers ``interrupted``.

    With ``honour_cancellation`` a held create or navigate also ends, as ``cancelled``, when its cancellation is
    requested.
    """

    def __init__(self) -> None:
        self.created: list[tuple[pc.BrowserSessionRequest, pc.ProviderExecutionContext]] = []
        self.closed: list[str] = []
        self.handles: list[str] = []
        self.lost: set[str] = set()
        self.create_gate: asyncio.Event | None = None
        self.close_gate: asyncio.Event | None = None
        self.navigations: list[tuple[pc.Navigation, pc.ProviderExecutionContext]] = []
        self.navigate_gate: asyncio.Event | None = None
        self.incomplete_pages = False
        self.page_title: str | None = "Fixture page"
        self.fail_create = False
        self.fail_close = False
        self.honour_cancellation = False
        self.state: pc.ProviderState = "ready"

    def describe(self) -> pc.ProviderDescription:
        return pc.ProviderDescription(
            implementation_id=FIXTURE_BROWSER,
            family="browser",
            contract_version="1.0",
            implementation_version="0-test",
            capabilities=(pc.CapabilityDeclaration(capability="browser.session"),),
            supported_platforms=("any",),
            dependency_manifest_id=FIXTURE_BROWSER,
        )

    async def initialize(self, context: pc.LifecycleContext) -> pc.ProviderResult[pc.Health]:
        return pc.ProviderResult("completed", pc.Health(state=self.state))

    async def health(self, context: pc.LifecycleContext) -> pc.Health:
        return pc.Health(state=self.state)

    async def shutdown(self, context: pc.LifecycleContext) -> pc.ProviderResult[None]:
        return pc.ProviderResult("completed", None)

    async def create_session(
        self, request: pc.BrowserSessionRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.BrowserSession]:
        self.created.append((request, context))
        if self.create_gate is not None:
            if self.honour_cancellation:
                await _first(self.create_gate.wait, context.cancellation.wait)
            else:
                await self.create_gate.wait()
        if self.honour_cancellation and context.cancellation.requested():
            return pc.ProviderResult("cancelled", None, (pc.Issue("cancelled", "the fake browser was stopped"),))
        if self.fail_create:
            return pc.ProviderResult("failed", None, (pc.Issue("internal_error", "the fake browser failed"),))
        handle = secrets.token_hex(16)
        self.handles.append(handle)
        return pc.ProviderResult("completed", pc.BrowserSession(handle, "open", request.profile.profile_id))

    async def close_session(
        self, session: str, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.BrowserSession]:
        self.closed.append(session)
        if self.close_gate is not None:
            await self.close_gate.wait()
        if self.fail_close:
            raise RuntimeError("the fake browser could not close the session")
        state: Literal["closed", "interrupted"] = "interrupted" if session in self.lost else "closed"
        return pc.ProviderResult("completed", pc.BrowserSession(session, state, PROFILE.profile_id))

    async def navigate(
        self, request: pc.Navigation, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.BrowserPage]:
        self.navigations.append((request, context))
        if self.navigate_gate is not None:
            if self.honour_cancellation:
                await _first(self.navigate_gate.wait, context.cancellation.wait)
            else:
                await self.navigate_gate.wait()
        if self.honour_cancellation and context.cancellation.requested():
            return pc.ProviderResult("cancelled", None, (pc.Issue("cancelled", "the fake browser was stopped"),))
        if request.session in self.lost:
            return pc.ProviderResult("interrupted", None, (pc.Issue("interrupted", "the fake browser was lost"),))
        page = pc.BrowserPage(
            request.session, PAGE_STATE, request.url, OBSERVED_AT, not self.incomplete_pages, self.page_title
        )
        return pc.ProviderResult("completed", page)


async def _first(*waits: Callable[[], Awaitable[object]]) -> None:
    """Return as soon as any of ``waits`` returns."""
    async with anyio.create_task_group() as group:

        async def finish(wait: Callable[[], Awaitable[object]]) -> None:
            await wait()
            group.cancel_scope.cancel()

        for wait in waits:
            group.start_soon(finish, wait)


def browser_settings(**overrides: Any) -> dict[str, Any]:
    return {
        "engine": "chromium",
        "controller": "playwright",
        "max_sessions": 8,
        "session_lifetime_ms": LIFETIME_MS,
        "max_interactions": 50,
        "max_pages": 10,
        "max_screenshot_pixels": 8_000_000,
        "profile_selection": "default",
        "allowed_profiles": ["desktop"],
        "default_profile": "desktop",
        **overrides,
    }


def browser_config(browsers: dict[str, dict[str, Any]], *, disabled: tuple[str, ...] = ()) -> dict[str, Any]:
    config = copy.deepcopy(connected_config())
    config["browser_profiles"]["desktop"] = {"engine": "chromium", "viewport": {"width": 1280, "height": 800}}
    config["providers"] = {}
    config["routing"] = {family: [] for family in config["routing"]}
    for provider_id, settings in browsers.items():
        config["providers"][provider_id] = {
            "family": "browser",
            "implementation": FIXTURE_BROWSER,
            "enabled": provider_id not in disabled,
            "network_scope": "public_web",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": 2000},
            "browser": settings,
        }
    config["routing"]["browser"] = list(browsers)
    return config


def registry(fake: FakeBrowser) -> ImplementationRegistry:
    def create(settings: InstanceSettings) -> FakeBrowser:
        return fake

    return ImplementationRegistry(
        [
            Implementation(
                implementation_id=FIXTURE_BROWSER, family="browser", factory=create, manifest=FIXTURE_BROWSER_MANIFEST
            )
        ]
    )


def validated(config: dict[str, Any], fake: FakeBrowser) -> ProviderConfig:
    return validate_provider_config(config, registry(fake).specs())
