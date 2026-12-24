"""Controlled fixture search, retrieval and browser providers, registered only by tests (PRP-001 F04).

Production code never registers these, so test data can never reach a real
deployment or stand in for a missing provider.
"""

from __future__ import annotations

import asyncio
import copy
import secrets
import urllib.parse
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from grenslan.config.provider_config import validate_provider_config
from grenslan.network.backend import system_resolver
from grenslan.providers.contract import (
    BrowserPage,
    BrowserRepresentation,
    BrowserSession,
    BrowserSessionRequest,
    CapabilityDeclaration,
    Category,
    ConstraintDisposition,
    Discovery,
    Element,
    ElementFacts,
    FormFacts,
    Heading,
    Health,
    InteractionRequest,
    InteractionResult,
    Issue,
    LifecycleContext,
    Link,
    Locator,
    Navigation,
    Observation,
    ObservationRequest,
    Outcome,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    ProviderState,
    RetrievalRequest,
    Screenshot,
    ScreenshotRequest,
    SearchRequest,
    SearchResult,
)
from grenslan.providers.registry import Implementation, ImplementationRegistry, InstanceSettings
from grenslan.providers.runtime import ProviderSet
from grenslan.service.execution import LEDGER, BudgetExhausted

from config_fixtures import connected_config

FIXTURE_IMPLEMENTATION = "fixture_search"
FIXTURE_MANIFEST = Path(__file__).with_name("manifests") / "fixture.json"
Behavior = Literal["ok", "fail", "raise", "hang"]


@dataclass
class FixtureBehavior:
    initial_state: ProviderState = "ready"
    initialize: Behavior = "ok"
    health: Behavior = "ok"
    health_state: ProviderState = "ready"
    shutdown: Behavior = "ok"
    failure_message: str = "fixture initialization failed"
    describe_overrides: Mapping[str, Any] = field(default_factory=dict)
    results: tuple[Discovery, ...] = ()
    # When set, the provider pages: continuation "N" asks for pages[N], and the last page has no continuation.
    pages: tuple[tuple[Discovery, ...], ...] = ()
    categories: tuple[Category, ...] = ("general",)
    search_outcome: Outcome = "completed"
    search_issues: tuple[Issue, ...] = ()
    constraints: tuple[ConstraintDisposition, ...] = ()
    search_delay: float = 0.0
    search_raises: bool = False
    # Bytes the provider charges to the invocation's shared download budget before answering.
    download_charge: int = 0
    # Seconds initialization takes before it answers, and the start-up allowance the provider declares, if any.
    initialize_delay: float = 0.0
    startup_timeout_seconds: float | None = None


@dataclass
class Calls:
    initialized: int = 0
    health: int = 0
    shut_down: int = 0
    searched: list[str] = field(default_factory=list)
    requests: list[SearchRequest] = field(default_factory=list)
    contexts: list[ProviderExecutionContext] = field(default_factory=list)
    charged: int = 0


FAILURE_DETAIL_TEXT = "fixture-secret-detail"


class FixtureSearchProvider:
    def __init__(self, provider_id: str, behavior: FixtureBehavior, calls: Calls) -> None:
        self.provider_id = provider_id
        self.behavior = behavior
        self.calls = calls

    def describe(self) -> ProviderDescription:
        values: dict[str, Any] = {
            "implementation_id": FIXTURE_IMPLEMENTATION,
            "family": "search",
            "contract_version": "1.0",
            "implementation_version": "0-test",
            "capabilities": (CapabilityDeclaration(capability="search.query", categories=self.behavior.categories),),
            "supported_platforms": ("any",),
            "dependency_manifest_id": "fixture",
        }
        values.update(self.behavior.describe_overrides)
        return ProviderDescription(**values)

    async def _act(self, behavior: Behavior) -> None:
        if behavior == "raise":
            raise RuntimeError(FAILURE_DETAIL_TEXT)
        if behavior == "hang":
            await asyncio.sleep(3600)

    @property
    def startup_timeout_seconds(self) -> float | None:
        return self.behavior.startup_timeout_seconds

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        self.calls.initialized += 1
        await asyncio.sleep(self.behavior.initialize_delay)
        await self._act(self.behavior.initialize)
        if self.behavior.initialize == "fail":
            issue = Issue(code="provider_unavailable", message=self.behavior.failure_message)
            return ProviderResult(outcome="failed", value=None, issues=(issue,))
        return ProviderResult(outcome="completed", value=Health(state=self.behavior.initial_state))

    async def health(self, context: LifecycleContext) -> Health:
        self.calls.health += 1
        await self._act(self.behavior.health)
        return Health(state=self.behavior.health_state)

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        self.calls.shut_down += 1
        await self._act(self.behavior.shutdown)
        return ProviderResult(outcome="completed", value=None)

    async def search(self, request: SearchRequest, context: ProviderExecutionContext) -> ProviderResult[SearchResult]:
        self.calls.searched.append(request.query)
        self.calls.requests.append(request)
        self.calls.contexts.append(context)
        behavior = self.behavior
        if behavior.search_delay:
            await asyncio.sleep(behavior.search_delay)
        if behavior.search_raises:
            raise RuntimeError(FAILURE_DETAIL_TEXT)
        if behavior.download_charge:
            try:
                LEDGER.charge(context.budget_handle, behavior.download_charge)
            except BudgetExhausted:
                issue = Issue(code="resource_limit", message="the download budget is exhausted")
                return ProviderResult(outcome="failed", value=None, issues=(issue,))
            self.calls.charged += behavior.download_charge
        if behavior.search_outcome in ("failed", "cancelled", "timed_out", "interrupted"):
            return ProviderResult(outcome=behavior.search_outcome, value=None, issues=behavior.search_issues)
        items, continuation = behavior.results, None
        if behavior.pages:
            index = int(request.continuation or "0")
            items = behavior.pages[index]
            continuation = str(index + 1) if index + 1 < len(behavior.pages) else None
        result = SearchResult(
            items=items,
            constraints=behavior.constraints,
            observed_at="2026-11-27T00:00:00Z",
            continuation=continuation,
        )
        return ProviderResult(outcome=behavior.search_outcome, value=result, issues=behavior.search_issues)


class NoSearchMethod(FixtureSearchProvider):
    """Declares search.query but has no callable search method."""

    search = None  # type: ignore[assignment]


@dataclass
class FixtureSet:
    behaviors: dict[str, FixtureBehavior] = field(default_factory=dict)
    calls: dict[str, Calls] = field(default_factory=dict)
    provider_class: type[FixtureSearchProvider] = FixtureSearchProvider
    manifest: Path = FIXTURE_MANIFEST

    def implementation(self) -> Implementation:
        def create(settings: InstanceSettings) -> FixtureSearchProvider:
            behavior = self.behaviors.setdefault(settings.provider_id, FixtureBehavior())
            calls = self.calls.setdefault(settings.provider_id, Calls())
            return self.provider_class(settings.provider_id, behavior, calls)

        return Implementation(
            implementation_id=FIXTURE_IMPLEMENTATION, family="search", factory=create, manifest=self.manifest
        )


def fixture_config(*provider_ids: str, disabled: tuple[str, ...] = (), timeout_ms: int = 2000) -> dict[str, Any]:
    """A connected provider configuration routing search through fixture instances in order."""
    config = copy.deepcopy(connected_config())
    config["providers"] = {
        provider_id: {
            "family": "search",
            "implementation": FIXTURE_IMPLEMENTATION,
            "enabled": provider_id not in disabled,
            "network_scope": "public_web",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": timeout_ms},
            "search": {"deployment": "internal"},
        }
        for provider_id in provider_ids
    }
    config["routing"] = {family: [] for family in config["routing"]}
    config["routing"]["search"] = list(provider_ids)
    return config


# Retrieval

FIXTURE_RETRIEVAL_IMPLEMENTATION = "fixture_retrieval"
FIXTURE_RETRIEVAL_MANIFEST = Path(__file__).with_name("manifests") / "fixture_retrieval.json"
RetrievalBehavior = Callable[[RetrievalRequest, ProviderExecutionContext], Awaitable[Any]]


class FixtureRetrievalProvider:
    """A retrieval provider whose ``retrieve`` is the test's own behavior."""

    def __init__(self, provider_id: str, behavior: RetrievalBehavior) -> None:
        self.provider_id = provider_id
        self.behavior = behavior

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=FIXTURE_RETRIEVAL_IMPLEMENTATION,
            family="retrieval",
            contract_version="1.0",
            implementation_version="0-test",
            capabilities=(CapabilityDeclaration(capability="retrieval.http"),),
            supported_platforms=("any",),
            dependency_manifest_id="fixture_retrieval",
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        return ProviderResult(outcome="completed", value=Health(state="ready"))

    async def health(self, context: LifecycleContext) -> Health:
        return Health(state="ready")

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        return ProviderResult(outcome="completed", value=None)

    async def retrieve(self, request: RetrievalRequest, context: ProviderExecutionContext) -> Any:
        return await self.behavior(request, context)


async def retrieval_providers(
    behaviors: Mapping[str, RetrievalBehavior], *, timeout_ms: int = 2000, max_concurrency: int | None = None
) -> ProviderSet:
    """Running fixture retrieval instances, one per behavior, routed in order."""

    def create(settings: InstanceSettings) -> FixtureRetrievalProvider:
        return FixtureRetrievalProvider(settings.provider_id, behaviors[settings.provider_id])

    registry = ImplementationRegistry(
        [
            Implementation(
                implementation_id=FIXTURE_RETRIEVAL_IMPLEMENTATION,
                family="retrieval",
                factory=create,
                manifest=FIXTURE_RETRIEVAL_MANIFEST,
            )
        ]
    )
    config = copy.deepcopy(connected_config())
    config["providers"] = {
        provider_id: {
            "family": "retrieval",
            "implementation": FIXTURE_RETRIEVAL_IMPLEMENTATION,
            "enabled": True,
            "network_scope": "public_web",
            "disclosure_scope": "search_queries",
            "limits": {
                "timeout_ms": timeout_ms,
                **({} if max_concurrency is None else {"max_concurrency": max_concurrency}),
            },
        }
        for provider_id in behaviors
    }
    config["routing"] = {family: [] for family in config["routing"]}
    config["routing"]["retrieval"] = list(behaviors)
    return await ProviderSet.start(
        validate_provider_config(config, registry.specs()), registry, resolver=system_resolver
    )


# Browser

FIXTURE_BROWSER_IMPLEMENTATION = "fixture_browser"
FIXTURE_BROWSER_MANIFEST = Path(__file__).with_name("manifests") / "fixture_browser.json"
FIXTURE_BROWSER_PROFILE = {"engine": "chromium", "viewport": {"width": 1280, "height": 800}}


class FixtureBrowserProvider:
    """A browser provider whose sessions exist only in memory; no browser is started.

    ``events`` records session opens and closes and the provider's shutdown in
    order. ``lose(handle)`` makes a session behave as if its browser had crashed.
    With ``navigating`` it also declares ``browser.navigate``: a navigation
    answers the requested URL as a rendered page, after ``navigate_gate`` is set
    when one is given. With ``observing`` it also declares ``browser.observe``:
    an observation of a navigated session answers a small fixed page of text,
    one heading, one link and one button, and stages ``FIXTURE_DOM`` and
    ``FIXTURE_PNG`` through the context's resources when ``dom`` and
    ``screenshot`` are asked for; a stage that is refused drops that output.
    With ``interacting`` it also declares ``browser.interact``, its observations
    also list a login form (``Username``, ``Password`` and ``Sign in``) posting
    to the page's origin, and an action on a navigated session answers an
    observed effect on the same page state. With ``screenshotting`` it declares
    ``browser.screenshot`` for tests of what is advertised, and refuses every
    screenshot as ``unsupported_capability``.
    """

    def __init__(
        self,
        provider_id: str,
        state: ProviderState = "ready",
        *,
        navigating: bool = False,
        observing: bool = False,
        interacting: bool = False,
        screenshotting: bool = False,
    ) -> None:
        self.provider_id = provider_id
        self.state = state
        self.navigating = navigating
        self.observing = observing
        self.interacting = interacting
        self.screenshotting = screenshotting
        self.interactions: list[InteractionRequest] = []
        self.pages: dict[str, str] = {}
        self.events: list[tuple[str, str]] = []
        self.open: set[str] = set()
        self.lost: set[str] = set()
        self.navigate_gate: asyncio.Event | None = None

    def describe(self) -> ProviderDescription:
        capabilities = [CapabilityDeclaration(capability="browser.session")]
        if self.navigating:
            capabilities.append(CapabilityDeclaration(capability="browser.navigate"))
        if self.observing:
            capabilities.append(CapabilityDeclaration(capability="browser.observe"))
        if self.interacting:
            capabilities.append(CapabilityDeclaration(capability="browser.interact"))
        if self.screenshotting:
            capabilities.append(CapabilityDeclaration(capability="browser.screenshot"))
        return ProviderDescription(
            implementation_id=FIXTURE_BROWSER_IMPLEMENTATION,
            family="browser",
            contract_version="1.0",
            implementation_version="0-test",
            capabilities=tuple(capabilities),
            supported_platforms=("any",),
            dependency_manifest_id=FIXTURE_BROWSER_IMPLEMENTATION,
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        return ProviderResult(outcome="completed", value=Health(state=self.state))

    async def health(self, context: LifecycleContext) -> Health:
        return Health(state=self.state)

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        self.events.append(("shutdown", ""))
        return ProviderResult(outcome="completed", value=None)

    async def create_session(
        self, request: BrowserSessionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[BrowserSession]:
        handle = secrets.token_hex(16)
        self.open.add(handle)
        self.events.append(("create", handle))
        return ProviderResult(outcome="completed", value=BrowserSession(handle, "open", request.profile.profile_id))

    async def close_session(self, session: str, context: ProviderExecutionContext) -> ProviderResult[BrowserSession]:
        self.events.append(("close", session))
        self.open.discard(session)
        state: Literal["closed", "interrupted"] = "interrupted" if session in self.lost else "closed"
        return ProviderResult(outcome="completed", value=BrowserSession(session, state, "desktop"))

    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]:
        self.events.append(("navigate", request.session))
        if self.navigate_gate is not None:
            await self.navigate_gate.wait()
        page = BrowserPage(request.session, secrets.token_hex(8), request.url, "2026-12-02T10:00:00Z", True)
        self.pages[request.session] = request.url
        return ProviderResult(outcome="completed", value=page)

    async def observe(
        self, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]:
        self.events.append(("observe", request.session))
        url = self.pages.get(request.session)
        if url is None:
            return ProviderResult(
                outcome="failed", value=None, issues=(Issue("invalid_request", "the session has no page"),)
            )
        staged: list[BrowserRepresentation] = []
        for output, media_type, data, representation in (
            ("dom", "text/html", FIXTURE_DOM, "html"),
            ("screenshot", "image/png", FIXTURE_PNG, "image"),
        ):
            if output not in request.include:
                continue
            try:
                resource = await context.resources.stage(_pieces(data), media_type)
            except Exception:  # noqa: BLE001, S112 - a refused stage drops the output; the core reports it
                continue
            staged.append(BrowserRepresentation(representation, resource))  # type: ignore[arg-type]
        page_state = secrets.token_hex(8)
        page = BrowserPage(request.session, page_state, url, "2026-12-02T10:00:01Z", True, "Fixture page")
        observation = Observation(
            page=page,
            text="Fixture text" if "text" in request.include else None,
            headings=(Heading("Fixture heading", Locator(type="element"), 1),) if "headings" in request.include else (),
            links=(Link("/next", urllib.parse.urljoin(url, "/next"), "unknown", "Next"),)
            if "links" in request.include
            else (),
            elements=(
                Element(
                    f"{page_state}:e1",
                    "button",
                    "Go",
                    None,
                    ("click",),
                    ElementFacts("button", _origin(url)),
                ),
                *(_login_form(page_state, url) if self.interacting else ()),
            )
            if "elements" in request.include
            else (),
            staged=tuple(staged),
        )
        return ProviderResult(outcome="completed", value=observation)

    async def screenshot(
        self, request: ScreenshotRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Screenshot]:
        self.events.append(("screenshot", request.session))
        issue = Issue("unsupported_capability", "the fixture browser takes no screenshots")
        return ProviderResult(outcome="failed", value=None, issues=(issue,))

    async def interact(
        self, request: InteractionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[InteractionResult]:
        self.events.append(("interact", request.session))
        self.interactions.append(request)
        url = self.pages.get(request.session)
        if url is None:
            return ProviderResult(
                outcome="failed", value=None, issues=(Issue("invalid_request", "the session has no page"),)
            )
        page = BrowserPage(request.session, request.page_state, url, "2026-12-02T10:00:02Z", True, "Fixture page")
        return ProviderResult(outcome="completed", value=InteractionResult(page, "observed", False))

    def lose(self, handle: str) -> None:
        """Make ``handle``'s browser end as if it had crashed."""
        self.lost.add(handle)

    @property
    def closed(self) -> list[str]:
        return [handle for event, handle in self.events if event == "close"]


def _login_form(page_state: str, url: str) -> tuple[Element, ...]:
    origin = _origin(url)
    form = FormFacts(
        "post",
        f"{origin}/session",
        False,
        False,
        False,
        False,
        True,
        password_fields=1,
        has_username_field=True,
        form_key=f"{page_state}:form",
    )
    return (
        Element(
            f"{page_state}:e2",
            "textbox",
            "Username",
            None,
            ("fill", "press"),
            ElementFacts("input", origin, input_type="text", autocomplete="username", form=form),
        ),
        Element(
            f"{page_state}:e3",
            "textbox",
            "Password",
            None,
            ("press",),
            ElementFacts("input", origin, input_type="password", autocomplete="current-password", form=form),
        ),
        Element(
            f"{page_state}:e4",
            "button",
            "Sign in",
            None,
            ("click",),
            ElementFacts("button", origin, is_submit=True, form=form),
        ),
    )


def _origin(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


FIXTURE_DOM = b"<!DOCTYPE html><html><head><title>Fixture page</title></head><body><h1>Fixture</h1></body></html>"
FIXTURE_PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4


async def _pieces(data: bytes, size: int = 256) -> AsyncIterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


@dataclass
class FixtureBrowsers:
    """The fixture browser instances a registry creates, by provider ID; ``states`` sets an instance's health.

    With ``navigating`` every instance also declares ``browser.navigate``, with ``observing`` ``browser.observe``
    with ``interacting`` ``browser.interact`` and with ``screenshotting`` ``browser.screenshot``.
    """

    instances: dict[str, FixtureBrowserProvider] = field(default_factory=dict)
    states: dict[str, ProviderState] = field(default_factory=dict)
    navigating: bool = False
    observing: bool = False
    interacting: bool = False
    screenshotting: bool = False

    def implementation(self) -> Implementation:
        def create(settings: InstanceSettings) -> FixtureBrowserProvider:
            provider_id = settings.provider_id
            state = self.states.get(provider_id, "ready")
            return self.instances.setdefault(
                provider_id,
                FixtureBrowserProvider(
                    provider_id,
                    state,
                    navigating=self.navigating,
                    observing=self.observing,
                    interacting=self.interacting,
                    screenshotting=self.screenshotting,
                ),
            )

        return Implementation(
            implementation_id=FIXTURE_BROWSER_IMPLEMENTATION,
            family="browser",
            factory=create,
            manifest=FIXTURE_BROWSER_MANIFEST,
        )


def fixture_browser_settings(**overrides: Any) -> dict[str, Any]:
    """A browser provider's ``browser`` section offering the single ``desktop`` profile."""
    return {
        "engine": "chromium",
        "controller": "playwright",
        "max_sessions": 8,
        "session_lifetime_ms": 300_000,
        "max_interactions": 50,
        "max_pages": 10,
        "max_screenshot_pixels": 8_000_000,
        "profile_selection": "default",
        "allowed_profiles": ["desktop"],
        "default_profile": "desktop",
        **overrides,
    }


def with_fixture_browsers(
    config: dict[str, Any], browsers: Mapping[str, dict[str, Any]], *, disabled: tuple[str, ...] = ()
) -> dict[str, Any]:
    """``config`` with fixture browser instances added and routed in order; ``browsers`` maps ID to settings."""
    config = copy.deepcopy(config)
    config["browser_profiles"]["desktop"] = copy.deepcopy(FIXTURE_BROWSER_PROFILE)
    for provider_id, settings in browsers.items():
        config["providers"][provider_id] = {
            "family": "browser",
            "implementation": FIXTURE_BROWSER_IMPLEMENTATION,
            "enabled": provider_id not in disabled,
            "network_scope": "public_web",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": 2000},
            "browser": settings,
        }
    config["routing"]["browser"] = list(browsers)
    return config
