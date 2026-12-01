"""The Playwright controller: one browser context per engine handle, built from the session's profile.

The controller drives browsers that ``ChromiumEngine`` launched; it asks the
engine for the connected browser of a handle and creates exactly one context
on it. Client hints, platform and brands are never rewritten: the context
options carry only the profile properties Playwright applies natively, and
``identity`` reports what a real page observes so callers can check it.

Playwright is imported only for type checking, so this module imports
without the optional ``browser`` extra.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, cast

from grenslan.browser.profiles import ObservedIdentity
from grenslan.providers.contract import (
    MAX_ISSUE_MESSAGE_CHARS,
    BrowserPage,
    BrowserProfile,
    BrowserSession,
    BrowserSessionRequest,
    EngineHandle,
    Identifier,
    InteractionRequest,
    InteractionResult,
    Issue,
    IssueCode,
    Navigation,
    Observation,
    ObservationRequest,
    Outcome,
    ProviderExecutionContext,
    ProviderResult,
    Screenshot,
    ScreenshotRequest,
)

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Route

    from grenslan.browser.engine import ChromiumEngine

CONTROLLER_ID = "playwright"
SUPPORTED_ENGINES = frozenset({"chromium"})
SUPPORTED_PROFILE_PROPERTIES = ("viewport", "screen", "device_scale_factor", "user_agent", "locale", "timezone")

# navigator.userAgentData exists only in a secure context, which about:blank is not. Identity is therefore read
# on an https page under a reserved name (RFC 6761) that the browser serves to itself, so no request leaves it.
IDENTITY_URL = "https://identity.invalid/"
_IDENTITY_PAGE = "<!doctype html><title>identity</title>"

logger = logging.getLogger(__name__)

_IDENTITY_SCRIPT = (
    "({ua: navigator.userAgent, data: navigator.userAgentData ? "
    "{brands: navigator.userAgentData.brands, platform: navigator.userAgentData.platform, "
    "mobile: navigator.userAgentData.mobile} : null})"
)


def context_options(profile: BrowserProfile) -> dict[str, object]:
    """The Playwright context options for a profile: the viewport and no downloads, plus what the profile sets."""
    options: dict[str, object] = {
        "viewport": {"width": profile.viewport[0], "height": profile.viewport[1]},
        "accept_downloads": False,
    }
    if profile.screen is not None:
        options["screen"] = {"width": profile.screen[0], "height": profile.screen[1]}
    if profile.device_scale_factor is not None:
        options["device_scale_factor"] = profile.device_scale_factor
    if profile.user_agent is not None:
        options["user_agent"] = profile.user_agent
    if profile.locale is not None:
        options["locale"] = profile.locale
    if profile.timezone is not None:
        options["timezone_id"] = profile.timezone
    return options


def _failed(code: IssueCode, message: str, outcome: Outcome = "failed") -> ProviderResult[Any]:
    return ProviderResult(outcome, None, (Issue(code, message[:MAX_ISSUE_MESSAGE_CHARS] or code),))


def _unsupported(operation: str) -> ProviderResult[Any]:
    return _failed("unsupported_capability", f"{operation} is not implemented by this controller")


async def _serve_identity_page(route: Route) -> None:
    await route.fulfill(status=200, content_type="text/html", body=_IDENTITY_PAGE)


class PlaywrightController:
    """Holds one Playwright context per attached engine handle."""

    def __init__(self, engine: ChromiumEngine, *, close_seconds: float | None = None) -> None:
        self._engine = engine
        self._close_seconds = close_seconds
        self._contexts: dict[str, BrowserContext] = {}
        self._attaching: set[str] = set()

    @property
    def close_seconds(self) -> float:
        """How long ``detach`` waits for a context to close; by default the worker's own close bound."""
        if self._close_seconds is None:
            from grenslan.browser.worker import CLOSE_SECONDS

            return CLOSE_SECONDS
        return self._close_seconds

    @close_seconds.setter
    def close_seconds(self, seconds: float) -> None:
        self._close_seconds = seconds

    async def attach(
        self, engine: EngineHandle, request: BrowserSessionRequest, context: ProviderExecutionContext | None
    ) -> ProviderResult[BrowserSession]:
        """Create the handle's one context. ``context`` is not used, so a lifecycle call passes ``None``."""
        handle = engine.handle
        if handle in self._contexts or handle in self._attaching:
            return _failed("conflict", "the engine handle already has a browser context")
        try:
            browser = self._engine.browser(handle)
        except KeyError:
            return _failed("not_found", "the engine handle is not a running browser")
        self._attaching.add(handle)
        try:
            created = await browser.new_context(**cast("dict[str, Any]", context_options(request.profile)))
        except Exception as error:  # noqa: BLE001 - a failing context creation is reported, never raised
            lines = str(error).splitlines()
            return _failed("provider_unavailable", lines[0] if lines else type(error).__name__)
        finally:
            self._attaching.discard(handle)
        self._contexts[handle] = created
        return ProviderResult("completed", BrowserSession(handle, "open", request.profile.profile_id))

    def context(self, handle: str) -> BrowserContext:
        """The context of an attached handle; ``KeyError`` for an unknown or detached one."""
        return self._contexts[handle]

    async def identity(self, handle: str) -> ObservedIdentity:
        """What a fresh secure page of the handle's context reports about the browser, unmodified."""
        page = await self.context(handle).new_page()
        try:
            await page.route(IDENTITY_URL, _serve_identity_page)
            await page.goto(IDENTITY_URL)
            observed = await page.evaluate(_IDENTITY_SCRIPT)
        finally:
            await page.close()
        data = observed["data"]
        if data is None:
            return ObservedIdentity(observed["ua"], (), "", False)
        brands = tuple((entry["brand"], entry["version"]) for entry in data["brands"])
        return ObservedIdentity(observed["ua"], brands, data["platform"], bool(data["mobile"]))

    async def detach(self, session: Identifier, context: ProviderExecutionContext | None) -> ProviderResult[None]:
        """Close the handle's context. An unknown or already detached handle completes as well.

        A wedged browser can leave the close hanging, so it is given ``close_seconds``; past that the
        context is dropped anyway, and terminating the handle's worker ends the browser that holds it.
        ``context`` is not used, so a lifecycle call or a background cleanup passes ``None``.
        """
        created = self._contexts.pop(session, None)
        if created is not None:
            try:
                await asyncio.wait_for(created.close(), self.close_seconds)
            except TimeoutError:
                logger.warning("a browser context did not close within %.1f s; it was dropped", self.close_seconds)
        return ProviderResult("completed", None)

    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]:
        return _unsupported("navigate")

    async def observe(
        self, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]:
        return _unsupported("observe")

    async def interact(
        self, request: InteractionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[InteractionResult]:
        return _unsupported("interact")

    async def screenshot(
        self, request: ScreenshotRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Screenshot]:
        return _unsupported("screenshot")
