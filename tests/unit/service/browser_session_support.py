"""Shared fixtures for browser session tests: a fake browser provider and its configuration."""

from __future__ import annotations

import asyncio
import copy
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import anyio
from png_fixtures import png_image

from grenslan.config.provider_config import ProviderConfig, validate_provider_config
from grenslan.providers import contract as pc
from grenslan.providers.registry import Implementation, ImplementationRegistry, InstanceSettings

from config_fixtures import connected_config

FIXTURE_BROWSER = "fixture_browser"
FIXTURE_BROWSER_MANIFEST = Path(__file__).parents[2] / "support" / "manifests" / "fixture_browser.json"
PROVIDER = "browser_a"
PROFILE = pc.BrowserProfile("desktop", "chromium", (1280, 800))
PAGE_STATE = "provider.page.1"
"""The provider-internal page state every fake navigation answers with."""
OBSERVED_AT = "2026-12-02T10:00:00Z"
OBSERVED_PAGE_STATE = "provider.page.2"
"""The provider-internal page state of the fake's default observation."""
NAVIGATED_PAGE_STATE = "provider.page.3"
"""The provider-internal page state of a fake interaction that navigated."""
LIFETIME_MS = 300_000
SCREENSHOT_PNG = png_image(3, 2)
WALL = 1_800_000_000.0


StagedOutput = tuple[str, AsyncIterator[bytes]] | tuple[str, AsyncIterator[bytes], tuple[str, bool]]
"""An output a fake observation stages: its media type and byte stream, and for a frame's DOM the frame's URL and
whether the frame is inline."""


BROWSER_CAPABILITIES: tuple[pc.Capability, ...] = (
    "browser.session",
    "browser.navigate",
    "browser.observe",
    "browser.interact",
    "browser.screenshot",
)


class FakeBrowser:
    """A browser provider that records its calls and can be held, failed, made to report a lost browser or not ready.

    A navigation answers with the requested URL as a fully rendered page, or an incomplete one with
    ``incomplete_pages``, titled ``page_title`` and reporting ``http_status``, ``retry_after_ms`` and
    ``signal_headers`` as the facts of its document response, after ``navigate_seconds``; one on a handle in
    ``lost`` answers ``interrupted``.

    An observation answers ``observation`` when one is set, with ``observation_issues`` making it partial;
    otherwise it answers ``default_observation`` of the page last navigated to. It is held while ``observe_gate``
    is set and not yet released.

    An observation stages each of ``stage_outputs`` (media type and byte stream, and for a frame's DOM the
    frame's URL and inline flag) through
    ``context.resources`` in order and lists what was staged in its ``staged``, unless ``list_staged`` is
    false. A stage that raises drops that output, as the browser provider's does; ``stage_results`` records
    each stage's resource or exception. With ``stage_gate`` set, every stream is held after its first chunk
    until the gate is released, and ``stage_held`` is set while it waits. A session found lost after staging
    answers ``interrupted``.

    With ``honor_cancellation`` a held create, navigate or observe also ends, as ``cancelled``, when its
    cancellation is requested.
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
        self.navigate_seconds = 0.0
        self.observations: list[tuple[pc.ObservationRequest, pc.ProviderExecutionContext]] = []
        self.observe_gate: asyncio.Event | None = None
        self.observation: pc.Observation | None = None
        # The refused background writes (TC-059) every observation and screenshot page reports.
        self.background_writes = 0
        self.observation_issues: tuple[pc.Issue, ...] = ()
        self.page_urls: dict[str, str] = {}
        self.stage_outputs: list[StagedOutput] = []
        self.stage_results: list[pc.StagedResource | Exception] = []
        self.stage_gate: asyncio.Event | None = None
        self.stage_held = asyncio.Event()
        self.list_staged = True
        self.incomplete_pages = False
        self.http_status: int | None = None
        self.retry_after_ms: int | None = None
        self.signal_headers: tuple[tuple[str, str], ...] = ()
        self.no_store = False
        self.private_response = False
        self.page_title: str | None = "Fixture page"
        self.fail_create = False
        # The instances whose session creation fails with an internal error.
        self.fail_create_for: set[str] = set()
        self.fail_close = False
        self.honor_cancellation = False
        self.state: pc.ProviderState = "ready"
        self.interactions: list[tuple[pc.InteractionRequest, pc.ProviderExecutionContext]] = []
        self.interact_gate: asyncio.Event | None = None
        self.interact_result: pc.ProviderResult[pc.InteractionResult] | None = None
        self.interact_navigates = False
        self.screenshots: list[tuple[pc.ScreenshotRequest, pc.ProviderExecutionContext]] = []
        self.screenshot_gate: asyncio.Event | None = None
        self.screenshot_url: str | None = None
        self.screenshot_page_state: str | None = None
        self.screenshot_result: pc.ProviderResult[pc.Screenshot] | None = None
        self.screenshot_image = SCREENSHOT_PNG
        # The capabilities the fake declares when its instance is created.
        self.declared: tuple[pc.Capability, ...] = BROWSER_CAPABILITIES

    def describe(self) -> pc.ProviderDescription:
        return pc.ProviderDescription(
            implementation_id=FIXTURE_BROWSER,
            family="browser",
            contract_version="1.0",
            implementation_version="0-test",
            capabilities=tuple(pc.CapabilityDeclaration(capability=capability) for capability in self.declared),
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
            if self.honor_cancellation:
                await _first(self.create_gate.wait, context.cancellation.wait)
            else:
                await self.create_gate.wait()
        if self.honor_cancellation and context.cancellation.requested():
            return pc.ProviderResult("cancelled", None, (pc.Issue("cancelled", "the fake browser was stopped"),))
        if self.fail_create or context.provider_id in self.fail_create_for:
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
            if self.honor_cancellation:
                await _first(self.navigate_gate.wait, context.cancellation.wait)
            else:
                await self.navigate_gate.wait()
        if self.honor_cancellation and context.cancellation.requested():
            return pc.ProviderResult("cancelled", None, (pc.Issue("cancelled", "the fake browser was stopped"),))
        if self.navigate_seconds:
            await asyncio.sleep(self.navigate_seconds)
        if request.session in self.lost:
            return pc.ProviderResult("interrupted", None, (pc.Issue("interrupted", "the fake browser was lost"),))
        page = pc.BrowserPage(
            request.session,
            PAGE_STATE,
            request.url,
            OBSERVED_AT,
            not self.incomplete_pages,
            self.page_title,
            http_status=self.http_status,
            retry_after_ms=self.retry_after_ms,
            signal_headers=self.signal_headers,
            no_store=self.no_store,
            private_response=self.private_response,
        )
        self.page_urls[request.session] = request.url
        return pc.ProviderResult("completed", page)

    async def observe(
        self, request: pc.ObservationRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.Observation]:
        self.observations.append((request, context))
        if self.observe_gate is not None:
            if self.honor_cancellation:
                await _first(self.observe_gate.wait, context.cancellation.wait)
            else:
                await self.observe_gate.wait()
        if self.honor_cancellation and context.cancellation.requested():
            return pc.ProviderResult("cancelled", None, (pc.Issue("cancelled", "the fake browser was stopped"),))
        if request.session in self.lost:
            return pc.ProviderResult("interrupted", None, (pc.Issue("interrupted", "the fake browser was lost"),))
        if request.session not in self.page_urls:
            return pc.ProviderResult("failed", None, (pc.Issue("invalid_request", "the session has no page"),))
        observation = self.observation or default_observation(self.page_urls[request.session], self.page_title)
        if self.background_writes:
            observation = replace(
                observation, page=replace(observation.page, background_writes_refused=self.background_writes)
            )
        staged: list[pc.BrowserRepresentation] = []
        for output in self.stage_outputs:
            media_type, chunks = output[0], output[1]
            try:
                resource = await context.resources.stage(self._held(chunks), media_type)
            except Exception as error:  # noqa: BLE001 - a failed stage drops the output, as the real provider's does
                self.stage_results.append(error)
                continue
            self.stage_results.append(resource)
            if len(output) == 3:
                frame_url, frame_inline = output[2]
                staged.append(pc.BrowserRepresentation("frame_html", resource, frame_url, frame_inline))
            else:
                staged.append(pc.BrowserRepresentation("html" if media_type == "text/html" else "image", resource))
        if request.session in self.lost:
            return pc.ProviderResult("interrupted", None, (pc.Issue("interrupted", "the fake browser was lost"),))
        if self.list_staged:
            observation = replace(observation, staged=tuple(staged))
        return pc.ProviderResult(
            "partial" if self.observation_issues else "completed", observation, self.observation_issues
        )

    async def interact(
        self, request: pc.InteractionRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.InteractionResult]:
        """Answer ``interact_result`` when set; otherwise an observed effect on the same page state, or on
        ``NAVIGATED_PAGE_STATE`` with ``interact_navigates``. A lost session answers ``interrupted``."""
        self.interactions.append((request, context))
        if self.interact_gate is not None:
            await self.interact_gate.wait()
        if request.session in self.lost:
            issue = pc.Issue("interrupted", "the action's effect is uncertain: the browser was lost")
            return pc.ProviderResult("interrupted", None, (issue,))
        if self.interact_result is not None:
            return self.interact_result
        state = NAVIGATED_PAGE_STATE if self.interact_navigates else request.page_state
        url = self.page_urls.get(request.session, "https://example.org/")
        page = pc.BrowserPage(request.session, state, url, OBSERVED_AT, True, self.page_title)
        return pc.ProviderResult("completed", pc.InteractionResult(page, "observed", False))

    async def screenshot(
        self, request: pc.ScreenshotRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.Screenshot]:
        """Stage ``screenshot_image`` and answer the requested page state at the page's URL, or at
        ``screenshot_url`` and ``screenshot_page_state`` when set; ``screenshot_result`` replaces the answer. It is
        held while ``screenshot_gate`` is set and not yet released, and ``stage_gate`` holds its stream."""
        self.screenshots.append((request, context))
        if self.screenshot_gate is not None:
            if self.honor_cancellation:
                await _first(self.screenshot_gate.wait, context.cancellation.wait)
            else:
                await self.screenshot_gate.wait()
        if self.honor_cancellation and context.cancellation.requested():
            return pc.ProviderResult("cancelled", None, (pc.Issue("cancelled", "the fake browser was stopped"),))
        if request.session in self.lost:
            return pc.ProviderResult("interrupted", None, (pc.Issue("interrupted", "the fake browser was lost"),))
        if self.screenshot_result is not None:
            return self.screenshot_result
        if request.session not in self.page_urls:
            return pc.ProviderResult("failed", None, (pc.Issue("invalid_request", "the session has no page"),))

        async def image() -> AsyncIterator[bytes]:
            yield self.screenshot_image

        try:
            resource = await context.resources.stage(self._held(image()), "image/png")
        except Exception as error:  # noqa: BLE001 - a failed stage is reported as the real provider reports it
            self.stage_results.append(error)
            issue = pc.Issue("extraction_failed", "the screenshot could not be taken")
            return pc.ProviderResult("failed", None, (issue,))
        self.stage_results.append(resource)
        page = pc.BrowserPage(
            request.session,
            self.screenshot_page_state or request.page_state,
            self.screenshot_url or self.page_urls[request.session],
            OBSERVED_AT,
            True,
            self.page_title,
            background_writes_refused=self.background_writes,
        )
        return pc.ProviderResult("completed", pc.Screenshot(page, resource))

    async def _held(self, chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        """``chunks``, held after the first one while ``stage_gate`` is set and not yet released."""
        first = True
        async for chunk in chunks:
            yield chunk
            if first and self.stage_gate is not None:
                first = False
                self.stage_held.set()
                await self.stage_gate.wait()


def default_observation(url: str, title: str | None = "Fixture page", *, complete: bool = True) -> pc.Observation:
    """A small observation of ``url``: text, one heading, two links and two elements."""
    return pc.Observation(
        page=pc.BrowserPage("handle", OBSERVED_PAGE_STATE, url, OBSERVED_AT, complete, title),
        text="Fixture text",
        headings=(pc.Heading("Fixture heading", pc.Locator(type="element"), 1),),
        links=(
            pc.Link("/next", "https://example.test/next", "unknown", "Next"),
            pc.Link("https://other.test/", "https://other.test/", "unknown", "Elsewhere"),
        ),
        elements=(
            pc.Element(f"{OBSERVED_PAGE_STATE}:e1", "link", "Next", "Next", ("click",)),
            pc.Element(f"{OBSERVED_PAGE_STATE}:e2", "textbox", "Query", None, ("fill", "press")),
        ),
    )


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
