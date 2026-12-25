"""The Playwright controller gives each engine handle one context built from the session's profile.

These tests need no browser: a stand-in engine hands out a stand-in browser
that records the options it creates contexts with.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from download_fakes import FakeDownload, Staging

from grenslan.browser import controller as controller_module
from grenslan.browser.controller import (
    _CALL_FAILED,
    ADDRESS_TOO_LONG_MESSAGE,
    BOX_FAILED_MESSAGE,
    CDP_CLEANUP_S,
    CONTROLLER_ID,
    DEFAULT_MAX_ACTION_BYTES,
    ERROR_PAGE_WAIT_S,
    IDENTITY_URL,
    LOGIN_DOM_MESSAGE,
    LOGIN_SCREENSHOT_MESSAGE,
    NO_BOX_MESSAGE,
    POPUP_MESSAGE,
    SHADOW_UNREAD_MESSAGE,
    STALE_ELEMENT_MESSAGE,
    SUPPORTED_ENGINES,
    SUPPORTED_PROFILE_PROPERTIES,
    TITLE_CHARS,
    TITLE_SCRIPT,
    UNREAD_FRAMES_MESSAGE,
    ControllerEngine,
    PlaywrightController,
    _plan_frames,
    context_options,
    element_rect,
    utf16_length,
)
from grenslan.browser.observation import (
    COLLECT_LIMIT,
    DOM_SERIALIZE_SCRIPT,
    DOM_SIZE_SCRIPT,
    DOM_SLICE_SCRIPT,
    DOM_SLICE_UNITS,
    EXTRACTION_SCRIPT,
    FRAME_PLACE_SCRIPT,
    FramePlace,
    Rect,
)
from grenslan.browser.profiles import ObservedIdentity
from grenslan.browser.write_guard import Refusal
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import (
    BrowserController,
    BrowserPersona,
    BrowserProfile,
    BrowserSessionRequest,
    ElementFacts,
    EngineHandle,
    Heading,
    InteractionRequest,
    Issue,
    Link,
    Locator,
    Navigation,
    ObservationRequest,
    ProviderExecutionContext,
    ProviderResult,
    ScreenshotRequest,
    StagedResource,
)
from grenslan.providers.effects import Allowed, encode_effect_handle
from grenslan.search.urls import MAX_URL_CHARS

from browser_fixtures import CollectingResources

FULL = BrowserProfile(
    "full",
    "chromium",
    (1280, 800),
    screen=(1920, 1080),
    user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
    locale="de-DE",
    timezone="Europe/Berlin",
    device_scale_factor=2.0,
    identity="engine",
)
MINIMAL = BrowserProfile("minimal", "chromium", (800, 600), identity="engine")
HEADLESS_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/141.0.0.0 Safari/537.36"
)
CONTEXT = cast(ProviderExecutionContext, None)
SCREENSHOT_MAX = (1280, 16384)
MAX_SCREENSHOT_PIXELS = 10_000_000
ALLOWED = "https://allowed.test:8443"
OTHER_ALLOWED = "https://other.test:8443"
POLICY = NetworkPolicy.from_scope(
    {
        "destinations": [
            {"scheme": "https", "host": "allowed.test", "port": 8443},
            {"scheme": "https", "host": "other.test", "port": 8443},
        ],
        "public_web": False,
        "allow_outbound_http": False,
    },
    retrieval=True,
)


class FakePage:
    def __init__(self, result: object, closed: list[str]) -> None:
        self.result = result
        self.closed = closed
        self.visited: list[str] = []
        self.scripts: list[str] = []
        self.routes: list[str] = []
        self.handlers: list[Any] = []

    async def route(self, url: str, handler: Any) -> None:
        self.routes.append(url)
        self.handlers.append(handler)

    async def goto(self, url: str) -> None:
        self.visited.append(url)

    async def evaluate(self, script: str) -> object:
        self.scripts.append(script)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def close(self) -> None:
        self.closed.append("page")


class IdentityRequest:
    async def all_headers(self) -> dict[str, str]:
        return {"user-agent": HEADLESS_UA, "sec-ch-ua": '"HeadlessChrome";v="141"'}


class FakeRoute:
    def __init__(self) -> None:
        self.fulfilled: list[dict[str, Any]] = []
        self.request = IdentityRequest()

    async def fulfill(self, **response: Any) -> None:
        self.fulfilled.append(response)


class FakeContext:
    def __init__(self, hint_result: object, route_failure: Exception | None = None) -> None:
        self.hint_result = hint_result
        self.closed: list[str] = []
        self.pages: list[FakePage] = []
        self.routes: list[tuple[object, Any]] = []
        self.socket_routes: list[tuple[object, Any]] = []
        self.route_failure = route_failure
        self.listeners: dict[str, list[Any]] = {}

    def on(self, event: str, listener: Any) -> None:
        self.listeners.setdefault(event, []).append(listener)

    async def route(self, url: object, handler: Any) -> None:
        if self.route_failure is not None:
            raise self.route_failure
        self.routes.append((url, handler))

    async def route_web_socket(self, url: object, handler: Any) -> None:
        self.socket_routes.append((url, handler))

    async def new_page(self) -> FakePage:
        page = FakePage(self.hint_result, self.closed)
        self.pages.append(page)
        return page

    async def close(self) -> None:
        self.closed.append("context")


class BrowserCdp:
    """A browser-level CDP session: it records what is sent and lets a test raise target events."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.listeners: dict[str, list[Any]] = {}
        self.detached = False

    def on(self, event: str, listener: Any) -> None:
        self.listeners.setdefault(event, []).append(listener)

    async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.sent.append((method, params or {}))
        return {}

    async def detach(self) -> None:
        self.detached = True

    def emit(self, event: str, params: dict[str, Any]) -> None:
        for listener in self.listeners.get(event, []):
            listener(params)


class FakeBrowser:
    def __init__(
        self, hint_result: object = None, failure: Exception | None = None, route_failure: Exception | None = None
    ) -> None:
        self.hint_result = hint_result
        self.failure = failure
        self.route_failure = route_failure
        self.options: list[dict[str, Any]] = []
        self.contexts: list[FakeContext] = []
        self.cdp = BrowserCdp()

    async def new_browser_cdp_session(self) -> BrowserCdp:
        return self.cdp

    async def new_context(self, **options: Any) -> FakeContext:
        if self.failure is not None:
            raise self.failure
        self.options.append(options)
        created = FakeContext(self.hint_result, self.route_failure)
        self.contexts.append(created)
        return created


class FakeEngine:
    def __init__(self, **browsers: Any) -> None:
        self.browsers = browsers
        # Each handle's downloads directory, empty, so the controller's watch of it finds nothing.
        self.directory = Path(tempfile.mkdtemp(prefix="grenslan-downloads-"))
        self.allowances: list[tuple[str, int]] = []
        self.remaining = 1

    def browser(self, handle: str) -> Any:
        return self.browsers[handle]

    def downloads_directory(self, handle: str) -> Path:
        if handle not in self.browsers:
            raise KeyError(handle)
        return self.directory

    async def renew_egress(self, handle: str, allowance: int) -> None:
        self.allowances.append((handle, allowance))

    async def egress_remaining(self, handle: str) -> int:
        return self.remaining


# Set while the controller reads a page's title, so the scripted browser marks the CDP sessions opened for it. The
# browser creates a session in a task started within that read, which copies this context.
OPENING_TITLE_SESSION: ContextVar[bool] = ContextVar("opening_title_session", default=False)


def marking_title_sessions(controller: PlaywrightController) -> PlaywrightController:
    """``controller``, its title reads marked so the scripted browser knows which CDP sessions they open."""
    read = controller._title

    async def marked(page: Any, end: float) -> str | None:
        token = OPENING_TITLE_SESSION.set(True)
        try:
            return await read(page, end)
        finally:
            OPENING_TITLE_SESSION.reset(token)

    controller._title = marked  # type: ignore[method-assign]
    return controller


def controller_for(**browsers: Any) -> PlaywrightController:
    return marking_title_sessions(
        PlaywrightController(
            cast(ControllerEngine, FakeEngine(**browsers)),
            policy=POLICY,
            navigation_timeout_s=30,
            screenshot_max=SCREENSHOT_MAX,
            max_screenshot_pixels=MAX_SCREENSHOT_PIXELS,
        )
    )


def request(profile: BrowserProfile = MINIMAL, *, transient: bool = True) -> BrowserSessionRequest:
    return BrowserSessionRequest(profile, lifetime_ms=1000, transient=transient)


def test_the_controller_identifies_itself_and_the_engines_it_drives() -> None:
    assert CONTROLLER_ID == "playwright"
    assert set(SUPPORTED_ENGINES) == {"chromium"}
    assert SUPPORTED_PROFILE_PROPERTIES == (
        "viewport",
        "screen",
        "device_scale_factor",
        "user_agent",
        "locale",
        "timezone",
        "identity",
        "hardware_concurrency",
    )
    controller: BrowserController = controller_for()
    assert controller is not None


def test_a_persona_profile_leaves_language_and_time_zone_to_the_engine() -> None:
    persona = BrowserProfile(
        "persona", "chromium", (1280, 800), locale="de-DE", timezone="UTC", persona=BrowserPersona(1001, "windows")
    )
    options = context_options(persona)
    assert "locale" not in options
    assert "timezone_id" not in options
    assert options["viewport"] == {"width": 1280, "height": 800}


def test_context_options_carry_exactly_the_profile_s_set_properties() -> None:
    assert context_options(FULL) == {
        "viewport": {"width": 1280, "height": 800},
        "accept_downloads": True,
        "service_workers": "block",
        "screen": {"width": 1920, "height": 1080},
        "device_scale_factor": 2.0,
        "user_agent": FULL.user_agent,
        "locale": "de-DE",
        "timezone_id": "Europe/Berlin",
    }
    assert context_options(MINIMAL) == {
        "viewport": {"width": 800, "height": 600},
        "accept_downloads": True,
        "service_workers": "block",
    }


def test_a_desktop_profile_without_a_screen_reports_a_desktop_screen_larger_than_its_window() -> None:
    desktop = BrowserProfile("desktop", "chromium", (1280, 800))
    assert context_options(desktop)["screen"] == {"width": 1920, "height": 1080}
    own = dataclasses.replace(desktop, screen=(2560, 1440))
    assert context_options(own)["screen"] == {"width": 2560, "height": 1440}
    larger = BrowserProfile("large", "chromium", (2560, 1440))
    assert "screen" not in context_options(larger)


async def test_attach_creates_one_context_and_a_second_attach_conflicts() -> None:
    browser = FakeBrowser()
    controller = controller_for(h1=browser)

    first = await controller.attach(EngineHandle("h1"), request(FULL), CONTEXT)
    assert first.outcome == "completed"
    assert first.value is not None
    assert (first.value.handle, first.value.state, first.value.profile_id) == ("h1", "open", "full")
    assert browser.options == [context_options(FULL)]
    assert cast(object, controller.context("h1")) is browser.contexts[0]

    second = await controller.attach(EngineHandle("h1"), request(FULL), CONTEXT)
    assert (second.outcome, second.value, [i.code for i in second.issues]) == ("failed", None, ["conflict"])
    assert len(browser.contexts) == 1


async def test_attach_to_an_unknown_engine_handle_is_not_found() -> None:
    result = await controller_for().attach(EngineHandle("missing"), request(), CONTEXT)
    assert (result.outcome, [i.code for i in result.issues]) == ("failed", ["not_found"])


async def test_a_context_that_cannot_be_created_makes_the_provider_unavailable() -> None:
    browser = FakeBrowser(failure=RuntimeError("Browser has been closed\n  extra detail\n  call log"))
    controller = controller_for(h1=browser)
    result = await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    assert (result.outcome, [i.code for i in result.issues]) == ("failed", ["provider_unavailable"])
    assert "Browser has been closed" in result.issues[0].message
    assert "extra detail" not in result.issues[0].message
    with pytest.raises(KeyError):
        controller.context("h1")


async def test_detach_closes_the_context_and_is_idempotent() -> None:
    browser = FakeBrowser()
    controller = controller_for(h1=browser)
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)

    first = await controller.detach("h1", CONTEXT)
    again = await controller.detach("h1", CONTEXT)
    unknown = await controller.detach("never-attached", CONTEXT)

    assert [first.outcome, again.outcome, unknown.outcome] == ["completed"] * 3
    assert browser.contexts[0].closed == ["context"]
    with pytest.raises(KeyError):
        controller.context("h1")


async def test_detach_gives_up_on_a_context_close_that_hangs_and_drops_the_context() -> None:
    browser = FakeBrowser()
    controller = controller_for(h1=browser)
    controller.close_seconds = 0.05
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    hung = asyncio.Event()

    async def hang() -> None:
        hung.set()
        await asyncio.Event().wait()

    browser.contexts[0].close = hang  # type: ignore[method-assign]
    started = time.monotonic()
    result = await asyncio.wait_for(controller.detach("h1", CONTEXT), 5)

    assert result.outcome == "completed"
    assert hung.is_set()
    assert time.monotonic() - started < 1
    with pytest.raises(KeyError):
        controller.context("h1")


def test_the_context_close_bound_is_the_worker_close_bound() -> None:
    from grenslan.browser.worker import CLOSE_SECONDS

    assert controller_for().close_seconds == CLOSE_SECONDS


def identity_reading(**worker_changes: Any) -> dict[str, Any]:
    """What the identity script returns: a page's reading and, unless ``worker`` is given, an identical worker's."""
    page: dict[str, Any] = {
        "ua": HEADLESS_UA,
        "data": {
            "brands": [{"brand": "HeadlessChrome", "version": "141"}, {"brand": "Not;A=Brand", "version": "99"}],
            "platform": "Linux",
            "mobile": False,
        },
        "navigator_platform": "Linux x86_64",
        "languages": ["en-US"],
        "time_zone": "UTC",
    }
    worker = worker_changes.pop("worker", {**page, **worker_changes})
    return {**page, "worker": worker}


async def test_identity_reads_the_client_hints_of_a_real_page_and_closes_it() -> None:
    hints = identity_reading()
    browser = FakeBrowser(hints)
    controller = controller_for(h1=browser)
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)

    observed = await controller.identity("h1")

    assert observed == ObservedIdentity(
        user_agent=hints["ua"],
        brands=(("HeadlessChrome", "141"), ("Not;A=Brand", "99")),
        platform="Linux",
        mobile=False,
        navigator_platform="Linux x86_64",
        languages=("en-US",),
        time_zone="UTC",
        worker_agrees=True,
    )
    page = browser.contexts[0].pages[0]
    # navigator.userAgentData exists only in a secure context, so the page has a loopback name, served by the browser.
    assert page.routes == [IDENTITY_URL]
    assert page.visited == [IDENTITY_URL]
    assert IDENTITY_URL.startswith("http://")
    assert IDENTITY_URL.split("/")[2].endswith(".localhost")
    fulfilled = FakeRoute()
    await page.handlers[0](fulfilled)
    assert fulfilled.fulfilled[0]["status"] == 200
    assert fulfilled.fulfilled[0]["content_type"] == "text/html"
    assert page.closed == ["page"]


async def test_identity_without_client_hints_reports_nothing_rather_than_inventing_values() -> None:
    reading: dict[str, Any] = {
        "ua": "Mozilla/5.0 test",
        "data": None,
        "navigator_platform": "",
        "languages": [],
        "time_zone": "",
    }
    browser = FakeBrowser({**reading, "worker": None})
    controller = controller_for(h1=browser)
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    assert await controller.identity("h1") == ObservedIdentity("Mozilla/5.0 test", (), "", False)


@pytest.mark.parametrize(
    ("worker_changes", "agrees"),
    [({"time_zone": "Europe/Berlin"}, False), ({"navigator_platform": "Win32"}, False), ({"worker": None}, None)],
)
async def test_identity_says_whether_a_dedicated_worker_reports_the_same(
    worker_changes: dict[str, Any], agrees: bool | None
) -> None:
    browser = FakeBrowser(identity_reading(**worker_changes))
    controller = controller_for(h1=browser)
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    assert (await controller.identity("h1")).worker_agrees is agrees


async def test_identity_closes_the_page_when_the_evaluation_fails() -> None:
    browser = FakeBrowser(RuntimeError("boom"))
    controller = controller_for(h1=browser)
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    with pytest.raises(RuntimeError):
        await controller.identity("h1")
    assert browser.contexts[0].pages[0].closed == ["page"]


def test_importing_the_controller_needs_no_playwright() -> None:
    code = (
        "import sys\n"
        "sys.modules['playwright'] = None\n"
        "import grenslan.browser.controller\n"
        "assert 'grenslan.browser.worker' not in sys.modules\n"
    )
    completed = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert completed.returncode == 0, completed.stderr


# Navigation, against a scripted page: each navigation sends its hops as main-frame requests, then commits or fails.


class FakeRequest:
    def __init__(self, url: str, frame: object, navigation: bool = True) -> None:
        self.url = url
        self.frame = frame
        self.navigation = navigation

    def is_navigation_request(self) -> bool:
        return self.navigation


class FakeResponse:
    def __init__(self, status: int, headers: dict[str, str] | None = None, url: str = "", frame: object = None) -> None:
        self.status = status
        self.headers = headers or {}
        self.url = url
        self.frame = frame
        self.request = FakeRequest(url, frame)
        # Seconds headers_array() takes to answer.
        self.delay = 0.0
        # The header lines in order, repeated headers included; None makes headers_array() fail.
        self.lines: list[tuple[str, str]] | None = list(self.headers.items())

    async def headers_array(self) -> list[dict[str, str]]:
        await asyncio.sleep(self.delay)
        if self.lines is None:
            raise RuntimeError("headers are unreadable")
        return [{"name": name, "value": value} for name, value in self.lines]


class FakeHandle:
    def __init__(self) -> None:
        self.disposed = False

    async def dispose(self) -> None:
        self.disposed = True


class FakeFrame:
    def __init__(self, url: str = "about:blank") -> None:
        self.url = url


def extraction() -> dict[str, Any]:
    """What the extraction function returns for a small page, by value."""
    return {
        "title": "obs",
        "text": "One\nNext\nGo",
        "headings": [{"level": 1, "text": "One"}],
        "links": [{"href": "/next", "resolved": f"{ALLOWED}/next", "text": "Next"}],
        "elements": [
            {"role": "link", "name": "Next", "text": "Next", "actions": ["click"], "password": False},
            {
                "role": "button",
                "name": "Go",
                "text": "Go",
                "actions": ["click"],
                "password": False,
                "facts": {"tag": "button", "frame_origin": ALLOWED, "aria_expanded": False, "is_submit": False},
            },
        ],
        "size": [1024, 2000],
        "open_shadow_root": False,
    }


def utf8(text: str) -> bytes:
    """What the browser's TextEncoder makes of ``text``: a lone surrogate becomes U+FFFD."""
    units = text.encode("utf-16-le", "surrogatepass")
    return units.decode("utf-16-le", "replace").encode()


def slice_of(html: str, start: int, stop: int) -> dict[str, Any]:
    """What DOM_SLICE_SCRIPT answers for ``html``, over its UTF-16 units: a slice never ends inside a pair."""
    raw = html.encode("utf-16-le", "surrogatepass")
    total = len(raw) // 2
    end = min(stop, total)
    if end < total and end > start + 1:
        last = int.from_bytes(raw[2 * (end - 1) : 2 * end], "little")
        if 0xD800 <= last <= 0xDBFF:
            end -= 1
    text = raw[2 * start : 2 * end].decode("utf-16-le", "surrogatepass")
    return {"text": text, "next": end}


class FakeCdp:
    """A CDP session of a scripted page that answers the calls of an observation as Chromium does.

    The page's ``cdp_failure`` names a method that raises, with text that must never reach an issue,
    ``cdp_hang`` one that never answers and ``cdp_disconnects`` one during which the browser disconnects.
    """

    def __init__(self, page: ScriptedPage) -> None:
        self.page = page
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.detached = False
        # Whether the session was opened by a navigation's title read.
        self.for_title = OPENING_TITLE_SESSION.get()
        self.listeners: dict[str, list[Any]] = {}

    def on(self, event: str, listener: Any) -> None:
        self.listeners.setdefault(event, []).append(listener)

    async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        self.sent.append((method, params))
        page = self.page
        if method == page.cdp_disconnects:
            page.browser.connected = False
        if method == page.cdp_hang:
            await asyncio.Event().wait()
        if method == page.cdp_failure:
            raise RuntimeError("Protocol error: secret 10.0.0.1 <p>page text</p>")
        if method == "Target.getTargetInfo":
            info = {"targetId": "MAIN", "type": "page", "title": "", "url": page.url, "attached": True}
            return {"targetInfo": info}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": page.frame_worlds.get(params["frameId"], 7)}
        if method == "Runtime.callFunctionOn":
            declaration = params["functionDeclaration"]
            if declaration == TITLE_SCRIPT:
                await asyncio.sleep(page.title_delay)
                # The fixed function cuts document.title to the code points its argument names; a Python string
                # counts code points, a lone surrogate as one.
                if page.title_reply_raw is not None:
                    return page.title_reply_raw
                if page.title_reply is not None:
                    return {"result": {"type": "string", "value": page.title_reply}}
                limit = params["arguments"][0]["value"]
                return {"result": {"type": "string", "value": page.title_text[:limit]}}
            if declaration == FRAME_PLACE_SCRIPT:
                place = page.frame_places.get(
                    params["executionContextId"], {"path": [], "url": page.url, "error": False, "shown": []}
                )
                return {"result": {"type": "object", "value": place}}
            if declaration == DOM_SERIALIZE_SCRIPT:
                page.dom_calls.append("serialize")
                if page.dom_failure == "serialize":
                    raise RuntimeError("Protocol error: secret 10.0.0.1 <p>page text</p>")
                return {"result": {"type": "object", "objectId": "dom"}}
            if declaration == DOM_SIZE_SCRIPT:
                page.dom_calls.append("size")
                if page.dom_html is None:
                    return {"result": {"type": "object", "subtype": "null", "value": None}}
                units = page.dom_html.encode("utf-16-le", "surrogatepass")
                size = {"length": len(units) // 2, "bytes": len(utf8(page.dom_html))}
                return {"result": {"type": "object", "value": size}}
            if declaration == DOM_SLICE_SCRIPT:
                page.dom_calls.append("slice")
                if page.dom_failure == "slice_hang":
                    await asyncio.Event().wait()
                if page.dom_failure == "slice":
                    raise RuntimeError("Protocol error: secret 10.0.0.1 <p>page text</p>")
                assert page.dom_html is not None
                start, stop = (argument["value"] for argument in params["arguments"])
                return {"result": {"type": "object", "value": slice_of(page.dom_html, start, stop)}}
            if "executionContextId" in params:
                if params["executionContextId"] in page.hanging_worlds:
                    await asyncio.Event().wait()
                if page.script_error:
                    return {"result": {"type": "object"}, "exceptionDetails": {"text": "Uncaught secret page text"}}
                return {"result": {"type": "object", "objectId": "extracted"}}
            if "this.data" in params["functionDeclaration"]:
                return {"result": {"type": "object", "value": page.extraction}}
            return {"result": {"type": "object", "subtype": "array", "objectId": "nodes"}}
        if method == "Runtime.getProperties":
            assert params["objectId"] == "nodes", params
            wrapper = {"type": "object", "className": "Object", "description": "Object"}
            entries = [
                {"name": str(index), "value": {**wrapper, "objectId": object_id}}
                for index, object_id in enumerate(page.wrappers)
            ]
            return {"result": [*entries, {"name": "length", "value": {"type": "number", "value": len(entries)}}]}
        if method == "Runtime.releaseObjectGroup":
            return {}
        if method == "Runtime.enable":
            # Chromium reports every execution context of the session's frames before it answers.
            for described in page.frame_contexts:
                for listener in self.listeners.get("Runtime.executionContextCreated", []):
                    listener({"context": described})
            return {}
        if method in {"Runtime.disable", "Runtime.discardConsoleEntries"}:
            return {}
        if method.startswith("Input."):
            page.inputs.append((method, params))
            if page.on_input is not None:
                page.on_input()
            return {}
        raise AssertionError(f"unexpected CDP call {method}")

    async def detach(self) -> None:
        self.detached = True

    def methods(self) -> list[str]:
        return [method for method, _ in self.sent]


class ScriptedPage:
    """A page whose next navigation follows ``hops`` and then commits with ``status`` or raises ``failure``.

    After a ``failure`` the main frame commits Chromium's error page ``error_page_after`` seconds later, as the
    browser does after a failed load, or never when that is None.
    """

    def __init__(self, browser: ScriptedBrowser) -> None:
        self.browser = browser
        self.main_frame = FakeFrame()
        self.error_page_after: float | None = 0.0
        self.url = "about:blank"
        self.closed = False
        self.listeners: dict[str, list[Any]] = {}
        self.hops: list[str] | None = None
        self.final: str | None = None
        self.status: int | None = 200
        # The lower-cased headers of the response the next navigation commits with.
        self.response_headers: dict[str, str] = {}
        # Seconds the response's headers_array() takes, and, when set, the header lines it lists.
        self.response_delay = 0.0
        self.response_lines: list[tuple[str, str]] | None = None
        self.failure: Exception | None = None
        self.title_text = "page"
        # What the title read answers instead of the cut title, as a misbehaving browser might.
        self.title_reply: str | None = None
        # The whole reply of the title read, in place of a well-formed one.
        self.title_reply_raw: dict[str, Any] | None = None
        self.selector_valid: object = True
        self.readiness_failure: Exception | None = None
        # Seconds the readiness wait takes before it fails, and the title read takes before it replies.
        self.readiness_delay = 0.0
        self.title_delay = 0.0
        # Seconds a navigation takes before it commits.
        self.goto_delay = 0.0
        self.gotos: list[tuple[str, dict[str, Any]]] = []
        self.waits: list[tuple[str, dict[str, Any]]] = []
        self.evaluated: list[tuple[str, object]] = []
        self.handles: list[FakeHandle] = []
        self.hold: asyncio.Event | None = None
        self.context: ScriptedContext | None = None
        self.frames: list[FakeFrame] = [self.main_frame]
        # The execution contexts Runtime.enable reports, as CDP describes them.
        self.frame_contexts: list[dict[str, Any]] = []
        # The isolated world created for each frame ID, the placement each world reports, and the worlds whose
        # extraction never answers.
        self.frame_worlds: dict[str, int] = {}
        self.frame_places: dict[int, dict[str, Any]] = {}
        self.hanging_worlds: set[int] = set()
        # What the CDP sessions of this page answer; see FakeCdp.
        self.extraction: dict[str, Any] = extraction()
        # The remote object IDs of the plain objects the extraction wraps each listed element in.
        self.wrappers: list[str] = ["wrapper-1", "wrapper-2"]
        self.script_error = False
        self.cdp_failure: str | None = None
        self.cdp_hang: str | None = None
        self.cdp_disconnects: str | None = None
        # Seconds the browser takes to create a CDP session for this page.
        self.cdp_session_delay = 0.0
        # Every CDP session of this page, in the order the browser created them.
        self.opened_cdp_sessions: list[FakeCdp] = []
        # The rendered DOM the CDP sessions hold for a DOM request (None: the document has no root element), the
        # CDP calls of a DOM request, and what page.screenshot() answers or raises.
        self.dom_html: str | None = "<!DOCTYPE html><html><body>rendered</body></html>"
        self.dom_failure: str | None = None
        self.dom_calls: list[str] = []
        self.screenshot_png = b"\x89PNG-bytes"
        self.screenshot_failure: Exception | None = None
        self.screenshots: list[dict[str, Any]] = []
        # The trusted input an action sent, and what the page does as it receives it.
        self.inputs: list[tuple[str, dict[str, Any]]] = []
        self.on_input: Callable[[], None] | None = None
        # What the page does once its navigation's requests were sent, before it commits or fails.
        self.on_goto: Callable[[], None] | None = None
        # What the page does while the readiness wait runs, as a page's own script might.
        self.on_ready: Callable[[], None] | None = None
        self.viewport_size: dict[str, int] | None = None

    @property
    def cdp_sessions(self) -> list[FakeCdp]:
        """The CDP sessions of this page other than those a navigation opened to read the title."""
        return [session for session in self.opened_cdp_sessions if not session.for_title]

    @property
    def title_sessions(self) -> list[FakeCdp]:
        """The CDP sessions a navigation opened to read the title."""
        return [session for session in self.opened_cdp_sessions if session.for_title]

    async def screenshot(self, **options: Any) -> bytes:
        self.screenshots.append(options)
        if self.screenshot_failure is not None:
            raise self.screenshot_failure
        return self.screenshot_png

    def on(self, event: str, listener: Any) -> None:
        self.listeners.setdefault(event, []).append(listener)

    def remove_listener(self, event: str, listener: Any) -> None:
        self.listeners[event].remove(listener)

    def crash(self) -> None:
        """Report that the page's renderer crashed, as Playwright's ``crash`` event does."""
        for listener in list(self.listeners.get("crash", [])):
            listener(self)

    def is_closed(self) -> bool:
        return self.closed

    async def goto(self, url: str, **options: Any) -> FakeResponse | None:
        self.gotos.append((url, options))
        for hop in [url] if self.hops is None else self.hops:
            for listener in list(self.listeners.get("request", [])):
                listener(FakeRequest(hop, self.main_frame))
        # A subresource request is no hop, even to a refused destination.
        for listener in list(self.listeners.get("request", [])):
            listener(FakeRequest("https://127.0.0.1/pixel.png", self.main_frame, navigation=False))
        if self.hold is not None:
            await self.hold.wait()
        await asyncio.sleep(self.goto_delay)
        if self.on_goto is not None:
            self.on_goto()
        if self.failure is not None:
            if self.error_page_after is not None:
                asyncio.get_running_loop().call_later(self.error_page_after, self.commit_error_page)
            raise self.failure
        self.url = self.final or url
        if self.status is None:
            return None
        response = FakeResponse(self.status, self.response_headers, self.url, self.main_frame)
        response.delay = self.response_delay
        if self.response_lines is not None:
            response.lines = self.response_lines
        self.emit_response(response)
        return response

    def emit_response(self, response: FakeResponse) -> None:
        """Report a received response, as Playwright's ``response`` event does."""
        for listener in list(self.listeners.get("response", [])):
            listener(response)

    def navigate_by_script(self, url: str, status: int | None, headers: dict[str, str] | None = None) -> None:
        """Move the page to ``url`` as its own script would; with a status, the new document's response arrives."""
        self.url = self.main_frame.url = url
        if status is not None:
            self.emit_response(FakeResponse(status, headers, url, self.main_frame))

    def commit_error_page(self) -> None:
        self.url = self.main_frame.url = "chrome-error://chromewebdata/"
        for listener in list(self.listeners.get("framenavigated", [])):
            listener(self.main_frame)

    async def _wait_ready(self, options: Mapping[str, Any]) -> None:
        """Wait ``readiness_delay`` seconds, then fail with ``readiness_failure`` if set; as Playwright's waits
        do, it gives up at the ``timeout`` it was given (in milliseconds) with a timeout error."""
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        timeout = options.get("timeout")
        limit = self.readiness_delay if timeout is None else min(self.readiness_delay, max(0.0, timeout / 1000))
        await asyncio.sleep(limit)
        if limit < self.readiness_delay:
            raise PlaywrightTimeoutError(f"Timeout {timeout}ms exceeded.")
        if self.readiness_failure is not None:
            raise self.readiness_failure

    async def wait_for_load_state(self, state: str, **options: Any) -> None:
        self.waits.append((state, options))
        if self.on_ready is not None:
            self.on_ready()
        await self._wait_ready(options)

    async def evaluate(self, script: str, arg: object = None) -> object:
        self.evaluated.append((script, arg))
        return self.selector_valid

    async def wait_for_function(self, script: str, **options: Any) -> FakeHandle:
        self.waits.append((script, options))
        await self._wait_ready(options)
        handle = FakeHandle()
        self.handles.append(handle)
        return handle

    async def title(self) -> str:
        raise AssertionError("page.title() transfers the whole document.title")

    async def close(self) -> None:
        self.closed = True


class ScriptedContext:
    def __init__(self, browser: ScriptedBrowser) -> None:
        self.browser = browser
        self.pages: list[ScriptedPage] = []
        self.events: dict[str, list[Any]] = {}
        self.guard_routes: list[Any] = []

    @property
    def listeners(self) -> list[Any]:
        """The context's ``page`` listeners."""
        return self.events.setdefault("page", [])

    def on(self, event: str, listener: Any) -> None:
        self.events.setdefault(event, []).append(listener)

    def emit(self, event: str, value: object) -> None:
        for listener in list(self.events.get(event, [])):
            listener(value)

    async def route(self, url: object, handler: Any) -> None:
        self.guard_routes.append(handler)

    async def route_web_socket(self, url: object, handler: Any) -> None:
        pass

    async def new_page(self) -> ScriptedPage:
        return self.open()

    async def new_cdp_session(self, page: ScriptedPage) -> FakeCdp:
        if page.cdp_session_delay:
            # The browser creates the session even if the caller stops waiting for it.
            await asyncio.shield(asyncio.sleep(page.cdp_session_delay))
        session = FakeCdp(page)
        page.opened_cdp_sessions.append(session)
        return session

    def open(self) -> ScriptedPage:
        page = ScriptedPage(self.browser)
        page.context = self
        self.pages.append(page)
        for listener in self.listeners:
            listener(page)
        return page

    async def close(self) -> None:
        pass


class ScriptedBrowser:
    def __init__(self) -> None:
        self.connected = True
        self.contexts: list[ScriptedContext] = []
        self.cdp = BrowserCdp()

    async def new_browser_cdp_session(self) -> BrowserCdp:
        return self.cdp

    def is_connected(self) -> bool:
        return self.connected

    async def new_context(self, **options: Any) -> ScriptedContext:
        created = ScriptedContext(self)
        self.contexts.append(created)
        return created


class Cancel:
    """A provider call's cancellation signal, set by the test."""

    def __init__(self) -> None:
        self.event = asyncio.Event()

    def requested(self) -> bool:
        return self.event.is_set()

    async def wait(self) -> None:
        await self.event.wait()

    def cancel(self) -> None:
        self.event.set()


def execution(
    seconds: float = 60,
    cancellation: Cancel | None = None,
    resources: object | None = None,
    max_temp_bytes: int = 10_000_000,
    max_download_bytes: int = 50_000_000,
) -> ProviderExecutionContext:
    return cast(
        ProviderExecutionContext,
        SimpleNamespace(
            deadline_monotonic=time.monotonic() + seconds,
            cancellation=Cancel() if cancellation is None else cancellation,
            resources=resources,
            limits=SimpleNamespace(max_temp_bytes=max_temp_bytes, max_download_bytes=max_download_bytes),
        ),
    )


async def attached(timeout_s: float = 30) -> tuple[PlaywrightController, ScriptedBrowser]:
    browser = ScriptedBrowser()
    controller = marking_title_sessions(
        PlaywrightController(
            cast(ControllerEngine, FakeEngine(h1=browser)),
            policy=POLICY,
            navigation_timeout_s=timeout_s,
            screenshot_max=SCREENSHOT_MAX,
            max_screenshot_pixels=MAX_SCREENSHOT_PIXELS,
        )
    )
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    return controller, browser


async def first_page(controller: PlaywrightController, browser: ScriptedBrowser) -> ScriptedPage:
    """The session's page, created by a first navigation that loads the allowed origin."""
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/first", "load"), execution())
    assert result.outcome == "completed", result.issues
    return browser.contexts[0].pages[0]


def codes(result: ProviderResult[Any]) -> list[str]:
    return [issue.code for issue in result.issues]


async def test_navigate_without_a_context_is_interrupted() -> None:
    result = await controller_for().navigate(Navigation("h1", f"{ALLOWED}/", "load"), execution())
    assert (result.outcome, result.value, codes(result)) == ("interrupted", None, ["interrupted"])
    assert result.issues[0].message == "the browser session's browser was lost"


async def test_a_navigation_reaching_load_completes_with_a_new_page_state() -> None:
    controller, browser = await attached()
    before = datetime.now(UTC).replace(microsecond=0)
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    again = await controller.navigate(Navigation("h1", f"{ALLOWED}/b", "load"), execution())

    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert (result.value.session, result.value.url, result.value.title) == ("h1", f"{ALLOWED}/a", "page")
    assert result.value.complete is True
    assert result.value.observed_at.endswith("Z")
    assert datetime.fromisoformat(result.value.observed_at) >= before
    assert again.value is not None
    assert (result.value.page_state, again.value.page_state) == ("p1", "p2")
    # One page serves every navigation of the session, and each commits before readiness is waited for.
    page = browser.contexts[0].pages[0]
    assert len(browser.contexts[0].pages) == 1
    assert [(url, options["wait_until"]) for url, options in page.gotos] == [
        (f"{ALLOWED}/a", "commit"),
        (f"{ALLOWED}/b", "commit"),
    ]
    assert [state for state, _ in page.waits] == ["load", "load"]
    assert page.listeners["request"] == []


async def test_page_states_are_never_reused_across_sessions_of_a_controller() -> None:
    controller, browser = await attached()
    await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    await controller.detach("h1", CONTEXT)
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.page_state == "p2"
    # Detaching dropped the old page; the new context has a page of its own.
    assert [len(created.pages) for created in browser.contexts] == [1, 1]


async def test_dom_ready_waits_for_dom_content_loaded() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "dom_ready"), execution())
    assert result.outcome == "completed"
    assert page.waits[-1][0] == "domcontentloaded"


async def test_an_empty_title_is_none() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.title_text = ""
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.title is None


@pytest.mark.gate("R-G06")
async def test_the_title_is_read_in_the_isolated_world_cut_one_over_the_core_s_bound() -> None:
    """``page.title()`` would transfer the whole ``document.title``; the title is read instead by a fixed function
    in an isolated world of the main frame, which cuts it to ``TITLE_CHARS`` code points in the page, one more than
    the core's 1 024, so the core can still tell that it was cut."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.title_text = "t" * 10_000_000
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    await settled(controller)

    assert TITLE_CHARS == 1025
    assert result.value is not None
    assert result.value.title == "t" * TITLE_CHARS
    reads = page.title_sessions[-1]
    worlds = [params for method, params in reads.sent if method == "Page.createIsolatedWorld"]
    assert worlds == [{"frameId": "MAIN", "worldName": "grenslan-observe", "grantUniveralAccess": False}]
    calls = [params for method, params in reads.sent if method == "Runtime.callFunctionOn"]
    assert calls == [
        {
            "functionDeclaration": TITLE_SCRIPT,
            "executionContextId": 7,
            "arguments": [{"value": TITLE_CHARS}],
            "returnByValue": True,
        }
    ]
    assert reads.detached is True
    assert_no_document_read(page)


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize(
    ("title", "expected"),
    [
        pytest.param("\U0001f600" * 4000, "\U0001f600" * TITLE_CHARS, id="astral"),
        pytest.param("a\ud800b", "a\ud800b", id="lone_surrogate"),
    ],
)
async def test_the_title_is_cut_by_code_points(title: str, expected: str) -> None:
    """A title of characters outside the BMP is cut to ``TITLE_CHARS`` code points, so the core sees a title over
    its bound; a lone surrogate reaches the core as one code point, which the core replaces."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.title_text = title
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.title == expected


async def test_a_title_reply_over_the_limit_is_cut_in_the_service_too() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.title_reply = "r" * 5000
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.title == "r" * TITLE_CHARS


@pytest.mark.parametrize("failure", ["Runtime.callFunctionOn", "Page.createIsolatedWorld"])
async def test_a_title_that_cannot_be_read_is_none(failure: str) -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_failure = failure
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    await settled(controller)
    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert result.value.title is None
    assert all(cdp.detached for cdp in page.opened_cdp_sessions)


async def test_a_title_read_that_never_answers_ends_at_the_navigation_deadline() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_hang = "Runtime.callFunctionOn"
    began = time.monotonic()
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution(seconds=0.5))
    assert time.monotonic() - began < 0.5 + 0.2
    assert result.value is not None
    assert result.value.title is None
    await settled(controller)
    assert all(cdp.detached for cdp in page.opened_cdp_sessions)


@pytest.mark.parametrize("reply", [{}, {"result": "not an object"}, {"result": None}])
async def test_a_malformed_title_reply_is_no_title(reply: dict[str, Any]) -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.title_reply_raw = reply
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    await settled(controller)
    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert result.value.title is None
    assert all(cdp.detached for cdp in page.title_sessions)


async def test_a_title_session_that_fails_before_the_read_is_still_a_title_session() -> None:
    """A title read whose isolated world cannot be created never sends the title function; its CDP session is
    still told apart from an observation's by how it was opened."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_failure = "Page.createIsolatedWorld"
    await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    await settled(controller)
    assert page.cdp_sessions == []
    assert len(page.title_sessions) == 2
    assert "Runtime.callFunctionOn" not in page.title_sessions[-1].methods()


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize("stopped_by", ["cancellation", "crash"])
async def test_a_title_read_stopped_by_a_cancellation_or_a_crash_detaches_its_session(stopped_by: str) -> None:
    """A navigation canceled, or whose renderer crashes, while the title is read answers at once, and the title
    read's CDP session is still detached."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_hang = "Runtime.callFunctionOn"
    cancel = Cancel()
    stop = cancel.cancel if stopped_by == "cancellation" else page.crash
    asyncio.get_running_loop().call_later(0.2, stop)
    began = time.monotonic()
    result = await controller.navigate(
        Navigation("h1", f"{ALLOWED}/a", "load"), execution(seconds=30, cancellation=cancel)
    )
    assert time.monotonic() - began < 1.0
    expected = ("cancelled", ["cancelled"]) if stopped_by == "cancellation" else ("interrupted", ["interrupted"])
    assert (result.outcome, codes(result)) == expected
    await settled(controller)
    reads = page.title_sessions[-1]
    assert ("Runtime.callFunctionOn", TITLE_SCRIPT) in [
        (method, params.get("functionDeclaration")) for method, params in reads.sent
    ]
    assert reads.detached is True


def overlong(prefix: str = f"{ALLOWED}/") -> str:
    """An address one character over ``MAX_URL_CHARS``."""
    return prefix + "a" * (MAX_URL_CHARS + 1 - len(prefix))


def assert_address_too_long(result: ProviderResult[Any]) -> None:
    assert (result.outcome, result.value) == ("failed", None)
    assert [(issue.code, issue.message) for issue in result.issues] == [("retrieval_failed", ADDRESS_TOO_LONG_MESSAGE)]


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize("where", ["committed", "after_readiness", "hop", "failed_load_hop"])
async def test_a_navigation_to_an_address_over_the_url_bound_is_a_failed_retrieval(where: str) -> None:
    """An address longer than ``MAX_URL_CHARS``, whether the page committed it, moved to it while readiness was
    awaited or reached it as a main-frame hop, is never passed on: the navigation fails ``retrieval_failed`` with a
    message that does not carry the address."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    target = f"{ALLOWED}/a"
    if where == "committed":
        page.final = overlong()
    elif where == "after_readiness":
        original = page.wait_for_load_state

        async def moved(state: str, **options: Any) -> None:
            await original(state, **options)
            page.url = overlong()

        page.wait_for_load_state = moved  # type: ignore[method-assign]
    else:
        page.hops = [target, overlong(), f"{ALLOWED}/b"]
        page.final = f"{ALLOWED}/b"
        if where == "failed_load_hop":
            page.failure = RuntimeError("net::ERR_FAILED secret 10.0.0.1")
            page.error_page_after = None
    result = await controller.navigate(Navigation("h1", target, "load"), execution())
    assert_address_too_long(result)
    assert_no_internal_detail(result)


@pytest.mark.parametrize("where", ["committed", "hop"])
async def test_an_address_at_the_url_bound_is_passed_on(where: str) -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    bounded = overlong()[:-1]
    assert len(bounded) == MAX_URL_CHARS
    if where == "committed":
        page.final = bounded
    else:
        page.hops = [f"{ALLOWED}/a", bounded]
        page.final = f"{ALLOWED}/b"
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert result.value.url == page.final


async def test_an_error_page_address_over_the_url_bound_is_not_taken_for_the_error_page() -> None:
    """A committed main-frame address is checked against the URL bound before it is compared with the error
    page's prefix; an over-long one is no error page, so a failed load waits only the error-page bound."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.failure = RuntimeError("net::ERR_FAILED")
    page.error_page_after = None

    def commit_overlong() -> None:
        page.url = page.main_frame.url = overlong("chrome-error://chromewebdata/")
        for listener in list(page.listeners.get("framenavigated", [])):
            listener(page.main_frame)

    asyncio.get_running_loop().call_later(0.05, commit_overlong)
    began = time.monotonic()
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert time.monotonic() - began >= ERROR_PAGE_WAIT_S - 0.05
    assert (result.outcome, codes(result)) == ("failed", ["network_error"])


async def test_the_navigation_deadline_is_capped_by_the_navigation_timeout() -> None:
    controller, browser = await attached(timeout_s=2)
    page = await first_page(controller, browser)
    await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution(seconds=600))
    assert 0 < page.gotos[-1][1]["timeout"] <= 2000
    assert 0 < page.waits[-1][1]["timeout"] <= 2000
    await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution(seconds=1))
    assert 0 < page.gotos[-1][1]["timeout"] <= 1000


async def test_a_deadline_already_passed_times_out_without_navigating() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution(seconds=-1))
    assert (result.outcome, codes(result)) == ("timed_out", ["timeout"])
    assert len(page.gotos) == 1


async def test_no_commit_before_the_deadline_is_timed_out() -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.failure = PlaywrightTimeoutError("Timeout 30000ms exceeded. navigating to https://10.0.0.5/")
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/slow", "load"), execution())
    assert (result.outcome, result.value, codes(result)) == ("timed_out", None, ["timeout"])
    assert "10.0.0.5" not in result.issues[0].message


async def test_a_failed_load_through_a_refused_hop_is_access_restricted_without_the_error_text() -> None:
    from playwright.async_api import Error

    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.hops = [f"{ALLOWED}/redirect", "https://10.0.0.5:9443/"]
    page.failure = Error("net::ERR_TUNNEL_CONNECTION_FAILED at https://10.0.0.5:9443/")
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/redirect", "load"), execution())
    assert (result.outcome, result.value, codes(result)) == ("failed", None, ["access_restricted"])
    assert result.issues[0].message == "the destination is not permitted"


async def test_any_other_failed_load_is_a_network_error_without_the_error_text() -> None:
    from playwright.async_api import Error

    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.failure = Error("net::ERR_CONNECTION_REFUSED at https://allowed.test:8443/ via proxy 127.0.0.1:41000")
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/down", "load"), execution())
    assert (result.outcome, result.value, codes(result)) == ("failed", None, ["network_error"])
    assert result.issues[0].message == "the page could not be loaded"


async def test_a_failed_load_answers_once_the_error_page_is_committed() -> None:
    """The error page Chromium commits after a failed load arrives before the answer, so it cannot interrupt the
    session's next navigation."""
    from playwright.async_api import Error

    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.failure = Error("net::ERR_TUNNEL_CONNECTION_FAILED")
    page.error_page_after = 0.3
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/down", "load"), execution())
    assert codes(result) == ["network_error"]
    assert page.url.startswith("chrome-error:")
    assert page.listeners["framenavigated"] == []


async def test_a_failed_load_without_an_error_page_waits_only_the_bound() -> None:
    from playwright.async_api import Error

    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.failure = Error("net::ERR_ABORTED")
    page.error_page_after = None
    began = time.monotonic()
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/down", "load"), execution())
    assert codes(result) == ["network_error"]
    assert time.monotonic() - began < ERROR_PAGE_WAIT_S + 0.5


async def test_a_failed_load_after_the_browser_disconnected_is_interrupted() -> None:
    from playwright.async_api import Error

    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.failure = Error("Target page, context or browser has been closed")
    browser.connected = False
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert (result.outcome, codes(result)) == ("interrupted", ["interrupted"])


async def test_a_closed_page_is_interrupted() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.closed = True
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert (result.outcome, codes(result)) == ("interrupted", ["interrupted"])


async def test_a_committed_redirect_to_a_refused_destination_is_access_restricted() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.hops = [f"{ALLOWED}/redirect", "https://127.0.0.1/"]
    page.final = "https://127.0.0.1/"
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/redirect", "load"), execution())
    assert (result.outcome, result.value, codes(result)) == ("failed", None, ["access_restricted"])


async def test_a_subresource_request_is_not_a_hop() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    # Every scripted navigation also requests https://127.0.0.1/pixel.png as a subresource.
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.outcome == "completed"


async def test_a_final_address_that_is_not_http_fails() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.hops = []
    page.final = "about:blank"
    page.status = None
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert (result.outcome, result.value, codes(result)) == ("failed", None, ["retrieval_failed"])


@pytest.mark.parametrize("status", [200, 401, 403, 404, 407, 429, 503])
async def test_navigate_reports_status_as_a_fact(status: int) -> None:
    """The provider reports the document's final status and adds no issue for it; the core maps it (PC-067)."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = status
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert (result.value.url, result.value.http_status, result.value.retry_after_ms) == (f"{ALLOWED}/a", status, None)
    assert result.value.complete is True


async def test_navigate_without_a_document_response_reports_no_status() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = None
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert (result.value.http_status, result.value.retry_after_ms) == (None, None)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("30", 30_000),
        ("0", 0),
        ("soon", None),
        ("-5", None),
        ("Wed, 21 Oct 2015 07:28:00 GMT", None),
        ("Fri, 31 Dec 9999 23:59:59 GMT", "future"),
    ],
    ids=["seconds", "zero", "unparseable", "negative", "past_date", "future_date"],
)
async def test_navigate_reads_retry_after_from_the_document_response(value: str, expected: int | str | None) -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 429
    page.response_headers = {"retry-after": value}
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert result.value.http_status == 429
    if expected == "future":
        assert result.value.retry_after_ms is not None
        assert result.value.retry_after_ms > 0
    else:
        assert result.value.retry_after_ms == expected


async def test_navigate_reports_the_challenge_signal_headers() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 403
    page.response_headers = {"cf-mitigated": "challenge", "server": "cloudflare"}
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.signal_headers == (("cf-mitigated", "challenge"),)


async def test_a_script_navigation_to_another_origin_reports_no_status_of_the_first() -> None:
    """A page that answers 503 with a long Retry-After and sends the browser elsewhere cannot have its status
    reported for the other origin's page."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 503
    page.response_headers = {"retry-after": "600", "cf-mitigated": "challenge"}
    page.on_ready = lambda: page.navigate_by_script(f"{OTHER_ALLOWED}/victim", None)
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.url == f"{OTHER_ALLOWED}/victim"
    assert (result.value.http_status, result.value.retry_after_ms, result.value.signal_headers) == (None, None, ())


async def test_a_script_navigation_reports_the_new_document_response() -> None:
    """A challenge whose script moves on to the cleared page is reported with the cleared page's response."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 403
    page.response_headers = {"cf-mitigated": "challenge"}
    page.on_ready = lambda: page.navigate_by_script(f"{ALLOWED}/cleared#top", 200, {"content-type": "text/html"})
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert (result.value.http_status, result.value.retry_after_ms, result.value.signal_headers) == (200, None, ())


async def test_a_response_for_another_address_of_the_page_origin_stands_in_for_the_page() -> None:
    """A page that changed its address with the history API is reported with its origin's latest response."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 429
    page.response_headers = {"retry-after": "5"}
    page.on_ready = lambda: page.navigate_by_script(f"{ALLOWED}/elsewhere", None)
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.http_status == 429
    assert result.value.retry_after_ms == 5000


async def test_a_response_still_arriving_for_another_address_does_not_replace_the_page_own() -> None:
    """A later navigation's response that has not replaced the page leaves the page's own response reported."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 200

    def later() -> None:
        page.emit_response(FakeResponse(503, {"retry-after": "600"}, f"{ALLOWED}/next", page.main_frame))

    page.on_ready = later
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert (result.value.http_status, result.value.retry_after_ms) == (200, None)


async def test_a_subframe_or_subresource_response_is_no_document_of_the_page() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 200

    def others() -> None:
        page.emit_response(FakeResponse(503, {"retry-after": "600"}, f"{ALLOWED}/a", FakeFrame()))
        resource = FakeResponse(429, {"retry-after": "600"}, f"{ALLOWED}/a", page.main_frame)
        resource.request = FakeRequest(f"{ALLOWED}/a", page.main_frame, navigation=False)
        page.emit_response(resource)

    page.on_ready = others
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert (result.value.http_status, result.value.retry_after_ms) == (200, None)


async def test_signal_headers_are_read_after_a_readiness_timeout_alongside_the_title() -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 403
    page.response_headers = {"cf-mitigated": "challenge"}
    page.response_delay = 0.12
    page.title_delay = 0.12
    page.title_text = "Just a moment"
    page.readiness_failure = PlaywrightTimeoutError("Timeout exceeded.")
    page.readiness_delay = 1.8
    # A navigation slowed by a busy host still leaves the reserve kept back from the readiness wait for the reads.
    page.goto_delay = 0.15
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "selector", "#never"), execution(2.0))
    assert (result.outcome, codes(result)) == ("partial", ["timeout"])
    assert result.value is not None
    assert result.value.signal_headers == (("cf-mitigated", "challenge"),)
    assert result.value.title == "Just a moment"


async def test_navigate_reports_the_marked_value_of_a_repeated_header() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 403
    page.response_lines = [("cf-mitigated", "other"), ("cf-mitigated", "challenge")]
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.signal_headers == (("cf-mitigated", "challenge"),)


async def test_navigate_without_signal_headers_reports_none() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 200
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.signal_headers == ()


async def test_navigate_without_a_document_response_reports_no_signal_headers() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = None
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.signal_headers == ()


async def test_navigate_with_unreadable_headers_reports_no_signal_headers() -> None:
    response = FakeResponse(403, {"cf-mitigated": "challenge"})
    response.lines = None
    assert await controller_module._document_headers(response, 0.5) == ((), False, True)


async def test_a_repeated_signal_header_reports_the_marked_value() -> None:
    response = FakeResponse(403)
    response.lines = [("cf-mitigated", "other"), ("CF-Mitigated", "challenge")]
    assert await controller_module._document_headers(response, 0.5) == ((("cf-mitigated", "challenge"),), False, False)


async def test_a_slow_header_read_reports_no_signal_headers() -> None:
    class Slow(FakeResponse):
        async def headers_array(self) -> list[dict[str, str]]:
            await asyncio.sleep(5)
            return []

    assert await controller_module._document_headers(Slow(403), 0.01) == ((), False, True)


async def test_selector_readiness_polls_the_fixed_function_with_the_selector_as_argument() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "selector", "main > p.late"), execution())
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.complete is True
    script, options = page.waits[-1]
    assert script == "(s) => document.querySelector(s) !== null"
    assert (options["arg"], options["polling"]) == ("main > p.late", 100)
    assert page.evaluated == [
        ("(s) => { try { document.querySelector(s); return true } catch { return false } }", "main > p.late")
    ]
    assert page.handles[0].disposed is True


async def test_a_selector_the_browser_rejects_is_invalid_request() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.selector_valid = False
    waits = len(page.waits)
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "selector", "div["), execution())
    assert (result.outcome, result.value, codes(result)) == ("failed", None, ["invalid_request"])
    assert result.issues[0].message == "the selector is not valid CSS"
    assert len(page.waits) == waits


async def test_readiness_not_reached_by_the_deadline_is_partial_and_incomplete() -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.readiness_failure = PlaywrightTimeoutError("Timeout 3000ms exceeded.")
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "selector", "#never"), execution())
    assert (result.outcome, codes(result)) == ("partial", ["timeout"])
    assert result.value is not None
    assert result.value.complete is False
    assert result.issues[0].message == "the page did not become ready before the deadline"


async def test_a_readiness_check_the_page_breaks_is_partial_and_incomplete() -> None:
    from playwright.async_api import Error

    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.readiness_failure = Error("TypeError: document.querySelector is not a function")
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "selector", "#x"), execution())
    assert (result.outcome, codes(result)) == ("partial", ["extraction_failed"])
    assert result.value is not None
    assert result.value.complete is False
    assert "querySelector" not in result.issues[0].message


async def test_a_popup_is_closed_and_reported_once() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    popup = browser.contexts[0].open()
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    later = await controller.navigate(Navigation("h1", f"{ALLOWED}/b", "load"), execution())

    assert popup.closed is True
    assert page.closed is False
    assert (result.outcome, codes(result)) == ("partial", ["unsupported_capability"])
    assert result.value is not None
    assert result.value.complete is False
    assert "popup" in result.issues[0].message
    assert (later.outcome, later.issues) == ("completed", ())


async def test_a_page_already_open_in_the_context_is_adopted_rather_than_duplicated() -> None:
    controller, browser = await attached()
    # As left by a page creation that an earlier deadline cut off after the browser had opened the page.
    left = browser.contexts[0].open()
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert (result.outcome, result.issues) == ("completed", ())
    assert browser.contexts[0].pages == [left]
    assert left.gotos[0][0] == f"{ALLOWED}/a"


@pytest.mark.gate("R-G06")
async def test_a_cancellation_during_the_load_answers_canceled_long_before_the_deadline() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.hold = asyncio.Event()
    stop = Cancel()
    began = time.monotonic()
    navigating = asyncio.ensure_future(
        controller.navigate(Navigation("h1", f"{ALLOWED}/slow", "load"), execution(seconds=60, cancellation=stop))
    )
    while len(page.gotos) < 2:
        await asyncio.sleep(0.005)
    stop.cancel()
    result = await asyncio.wait_for(navigating, 5)
    assert (result.outcome, result.value, codes(result)) == ("cancelled", None, ["cancelled"])
    assert result.issues[0].message == "the navigation was canceled"
    assert time.monotonic() - began < 5
    assert (page.listeners["request"], page.listeners["framenavigated"]) == ([], [])
    # The page stays the session's page and serves the next navigation.
    page.hold = None
    again = await controller.navigate(Navigation("h1", f"{ALLOWED}/b", "load"), execution())
    assert (again.outcome, again.issues) == ("completed", ())
    assert browser.contexts[0].pages == [page]


async def test_a_navigation_already_canceled_does_not_load() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    stop = Cancel()
    stop.cancel()
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution(cancellation=stop))
    assert (result.outcome, result.value, codes(result)) == ("cancelled", None, ["cancelled"])
    assert len(page.gotos) == 1


# Observation, against the scripted page and its CDP sessions.

EVERYTHING: tuple[Any, ...] = ("text", "headings", "links", "elements")
INTERNAL = ("secret", "10.0.0.1", "page text", "Protocol", "Uncaught", "RuntimeError")


def observation(include: tuple[Any, ...] = EVERYTHING, max_chars: int = 16000) -> ObservationRequest:
    return ObservationRequest("h1", include, max_chars)


def assert_no_internal_detail(result: ProviderResult[Any]) -> None:
    for issue in result.issues:
        assert not any(detail in issue.message for detail in INTERNAL), issue.message


def assert_no_document_read(page: ScriptedPage) -> None:
    """The observation sends no DOM command at all: none that reads, searches, describes or pushes the document's
    nodes, whose replies would carry what the page put in them. Nor does it read the frame tree."""
    for cdp in page.cdp_sessions:
        dom = [method for method in cdp.methods() if method.startswith("DOM.") or method == "Page.getFrameTree"]
        assert dom == [], dom


def kept_session(controller: PlaywrightController) -> object:
    """The CDP session that holds the wrappers of session h1's current element handles, if any."""
    return controller._element_sessions.get("h1")


async def settled(controller: PlaywrightController) -> None:
    """Wait for the controller's background releases of CDP sessions to finish."""
    while controller._releases:
        await asyncio.gather(*controller._releases)


async def test_observe_without_a_context_is_interrupted() -> None:
    result = await controller_for().observe(observation(), execution())
    assert (result.outcome, result.value, codes(result)) == ("interrupted", None, ["interrupted"])


async def test_observe_without_a_page_is_invalid_request() -> None:
    controller, _ = await attached()
    result = await controller.observe(observation(), execution())
    assert (result.outcome, result.value, codes(result)) == ("failed", None, ["invalid_request"])
    assert result.issues[0].message == "the session has no page"


async def test_a_screenshot_without_a_context_is_interrupted() -> None:
    result = await controller_for().screenshot(ScreenshotRequest("h1", "p1", "viewport"), execution())
    assert (result.outcome, result.value, codes(result)) == ("interrupted", None, ["interrupted"])


async def test_a_screenshot_without_a_page_is_invalid_request() -> None:
    controller, _ = await attached()
    result = await controller.screenshot(ScreenshotRequest("h1", "p1", "viewport"), execution())
    assert (result.outcome, result.value, codes(result)) == ("failed", None, ["invalid_request"])
    assert result.issues[0].message == "the session has no page"


@pytest.mark.parametrize(
    ("reply", "code", "message"),
    [
        (None, "stale_handle", STALE_ELEMENT_MESSAGE),
        (_CALL_FAILED, "extraction_failed", BOX_FAILED_MESSAGE),
        ([0, 0, 0, 10], "invalid_request", NO_BOX_MESSAGE),
        ("x", "extraction_failed", BOX_FAILED_MESSAGE),
    ],
)
def test_an_unusable_element_box_reply_says_why(reply: object, code: str, message: str) -> None:
    found = element_rect(reply)
    assert isinstance(found, ProviderResult)
    assert (found.outcome, [(issue.code, issue.message) for issue in found.issues]) == (
        "failed",
        [(code, message)],
    )


def test_an_element_box_reply_with_an_area_is_its_rect() -> None:
    assert element_rect([1.5, 2, 3, 4]) == Rect(1, 2, 4, 4)


async def test_a_screenshot_of_an_older_page_state_is_stale() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    result = await controller.screenshot(ScreenshotRequest("h1", "not-the-current-state", "viewport"), execution())
    assert (result.outcome, result.value, codes(result)) == ("failed", None, ["stale_handle"])


async def test_observe_reports_the_page_s_title_text_headings_links_and_elements() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    result = await controller.observe(observation(), execution())

    assert (result.outcome, result.issues) == ("completed", ())
    observed = result.value
    assert observed is not None
    # Closed shadow roots cannot be located with bounded CDP replies, so whether they hold content is reported
    # undetermined, as a fact rather than an issue.
    assert observed.shadow_roots_undetermined is True
    state = observed.page
    assert (state.session, state.url, state.title, state.complete) == ("h1", f"{ALLOWED}/first", "obs", True)
    assert state.observed_at.endswith("Z")
    assert observed.text == "One\nNext\nGo"
    assert observed.headings == (Heading("One", Locator(type="element"), 1),)
    assert observed.links == (Link("/next", f"{ALLOWED}/next", "unknown", "Next"),)
    assert [(e.handle, e.role, e.name, e.text, e.actions) for e in observed.elements] == [
        (f"{state.page_state}:e1", "link", "Next", "Next", ("click",)),
        (f"{state.page_state}:e2", "button", "Go", "Go", ("click",)),
    ]
    assert controller._elements["h1"] == {f"{state.page_state}:e1": "wrapper-1", f"{state.page_state}:e2": "wrapper-2"}
    assert [e.facts for e in observed.elements] == [None, ElementFacts(tag="button", frame_origin=ALLOWED)]
    assert observed.staged == ()
    # The session that holds the handles stays attached while they are the current page state's.
    assert kept_session(controller) is page.cdp_sessions[0]
    assert page.cdp_sessions[0].detached is False


async def test_observe_reports_the_writes_refused_since_the_last_answer_once() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    controller._guards["h1"].refuse("POST", f"{ALLOWED}/beacon?secret=1")
    reported = await controller.observe(observation(), execution())
    again = await controller.observe(observation(), execution())
    message = f"the browser refused 1 request(s) that would change data on a server: POST {ALLOWED}"
    assert reported.issues == (Issue("access_restricted", message),)
    assert again.issues == ()


async def test_observe_returns_only_what_was_included() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    result = await controller.observe(observation(("headings",)), execution())
    assert result.value is not None
    assert (result.value.text, result.value.links, result.value.elements) == (None, (), ())
    assert len(result.value.headings) == 1
    assert controller._elements.get("h1", {}) == {}
    assert "h1" not in controller._element_sessions
    assert all(cdp.detached for cdp in page.cdp_sessions)


async def test_observe_mints_a_new_controller_page_state_and_drops_the_previous_handles() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    first = await controller.observe(observation(), execution())
    page.wrappers = ["wrapper-3", "wrapper-4"]
    second = await controller.observe(observation(), execution())

    assert first.value is not None
    assert second.value is not None
    assert first.value.page.page_state != second.value.page.page_state
    before = {element.handle for element in first.value.elements}
    after = {element.handle for element in second.value.elements}
    assert before.isdisjoint(after)
    assert controller._elements["h1"] == dict(zip(sorted(after), ["wrapper-3", "wrapper-4"], strict=True))


async def test_a_navigation_drops_the_observed_handles() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    observed = await controller.observe(observation(), execution())
    assert observed.value is not None
    assert controller._elements["h1"]
    navigated = await controller.navigate(Navigation("h1", f"{ALLOWED}/b", "load"), execution())
    assert navigated.outcome == "completed"
    assert controller._elements.get("h1", {}) == {}


async def test_a_failed_navigation_drops_the_observed_handles() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    await controller.observe(observation(), execution())
    assert controller._elements["h1"]
    page.failure = RuntimeError("net::ERR_CONNECTION_REFUSED")
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/b", "load"), execution())
    assert (result.outcome, codes(result)) == ("failed", ["network_error"])
    assert controller._elements.get("h1", {}) == {}


async def test_a_canceled_navigation_drops_the_observed_handles() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    await controller.observe(observation(), execution())
    assert controller._elements["h1"]
    page.hold = asyncio.Event()
    stop = Cancel()
    navigating = asyncio.ensure_future(
        controller.navigate(Navigation("h1", f"{ALLOWED}/slow", "load"), execution(cancellation=stop))
    )
    while len(page.gotos) < 2:
        await asyncio.sleep(0.005)
    stop.cancel()
    result = await asyncio.wait_for(navigating, 5)
    assert result.outcome == "cancelled"
    assert controller._elements.get("h1", {}) == {}


async def test_detach_drops_the_observed_handles() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    await controller.observe(observation(), execution())
    await controller.detach("h1", CONTEXT)
    assert "h1" not in controller._elements


async def test_extraction_runs_in_the_isolated_world_of_the_main_frame() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    evaluated = len(page.evaluated)
    await controller.observe(observation(max_chars=500), execution())

    cdp = page.cdp_sessions[0]
    worlds = [params for method, params in cdp.sent if method == "Page.createIsolatedWorld"]
    assert worlds == [{"frameId": "MAIN", "worldName": "grenslan-observe", "grantUniveralAccess": False}]
    script = next(params for method, params in cdp.sent if method == "Runtime.callFunctionOn")
    assert script["functionDeclaration"] == EXTRACTION_SCRIPT
    assert script["executionContextId"] == 7
    assert script["arguments"] == [{"value": {"max_chars": 500, "limit": COLLECT_LIMIT, "withhold_values": 0}}]
    assert script["objectGroup"] == "grenslan-observe"
    assert script["returnByValue"] is False
    # Nothing runs in the page's own world, and nothing is evaluated by expression.
    assert len(page.evaluated) == evaluated
    assert "Runtime.evaluate" not in cdp.methods()
    by_reference = [params for method, params in cdp.sent if method == "Runtime.callFunctionOn"][1:]
    assert all("executionContextId" not in params and params["objectId"] for params in by_reference)


async def test_the_object_group_is_released_and_the_cdp_session_detached_on_every_path() -> None:
    """The extraction's own objects are released before observe answers. A session that lists elements is kept,
    holding only the elements' group, until the next page state replaces it; every other session is detached."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    observed = await controller.observe(observation(), execution())
    kept = page.cdp_sessions[0]
    assert ("Runtime.releaseObjectGroup", {"objectGroup": "grenslan-observe"}) in kept.sent
    assert ("Runtime.releaseObjectGroup", {"objectGroup": "grenslan-elements"}) not in kept.sent
    assert kept.detached is False
    page.script_error = True
    failed = await controller.observe(observation(), execution())
    page.script_error = False
    page.cdp_hang = "Runtime.getProperties"
    timed_out = await controller.observe(observation(), execution(seconds=0.3))
    await settled(controller)

    assert [observed.outcome, failed.outcome, timed_out.outcome] == ["completed", "partial", "timed_out"]
    assert observed.issues == ()
    assert codes(failed) == ["extraction_failed"]
    assert len(page.cdp_sessions) == 3
    for cdp in page.cdp_sessions:
        assert ("Runtime.releaseObjectGroup", {"objectGroup": "grenslan-observe"}) in cdp.sent
        assert ("Runtime.releaseObjectGroup", {"objectGroup": "grenslan-elements"}) in cdp.sent
        assert cdp.detached is True
    assert "h1" not in controller._element_sessions


async def test_an_observation_past_its_deadline_is_timed_out() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_hang = "Runtime.callFunctionOn"
    began = time.monotonic()
    result = await controller.observe(observation(), execution(seconds=0.3))
    assert (result.outcome, result.value, codes(result)) == ("timed_out", None, ["timeout"])
    assert result.issues[0].message == "the page was not observed before the deadline"
    assert time.monotonic() - began < 3


async def test_the_observation_deadline_is_capped_by_the_navigation_timeout() -> None:
    controller, browser = await attached(timeout_s=0.3)
    page = await first_page(controller, browser)
    page.cdp_hang = "Page.createIsolatedWorld"
    result = await asyncio.wait_for(controller.observe(observation(), execution(seconds=60)), 5)
    assert (result.outcome, codes(result)) == ("timed_out", ["timeout"])


async def test_an_extraction_error_is_partial_extraction_failed() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.script_error = True
    result = await controller.observe(observation(), execution())

    assert (result.outcome, codes(result)) == ("partial", ["extraction_failed"])
    assert result.issues[0].message == "the page's contents could not be extracted"
    assert result.issues[0].outputs == ("text", "headings", "links", "elements")
    observed = result.value
    assert observed is not None
    assert observed.page.complete is False
    assert (observed.text, observed.headings, observed.links, observed.elements) == (None, (), (), ())
    assert_no_internal_detail(result)


async def test_an_unextracted_page_attributes_only_the_requested_parts() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.script_error = True
    result = await controller.observe(observation(("links", "text", "dom", "screenshot")), execution())

    # The screenshot is sized from the extraction, so it is not taken either; the DOM is staged regardless.
    assert [(issue.code, issue.outputs) for issue in result.issues] == [
        ("extraction_failed", ("text", "links", "screenshot"))
    ]


async def test_a_cdp_error_or_malformed_data_is_partial_extraction_failed() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_failure = "Runtime.getProperties"
    failed = await controller.observe(observation(), execution())
    page.cdp_failure = None
    page.extraction = {"title": "only a title"}
    malformed = await controller.observe(observation(), execution())

    for result in (failed, malformed):
        assert (result.outcome, codes(result)) == ("partial", ["extraction_failed"])
        assert result.value is not None
        assert result.value.elements == ()
        assert_no_internal_detail(result)
    assert controller._elements.get("h1", {}) == {}


@pytest.mark.gate("R-G06")
async def test_a_frame_the_page_s_session_does_not_account_for_is_named_unread() -> None:
    """A frame the browser lists but whose document the page's session reports no context for (one in another
    process, or one between documents) cannot be read; it is named by origin, and the page itself is still read."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.frames = [page.main_frame, FakeFrame("https://frames.test:8443/framed")]
    result = await controller.observe(observation(), execution())

    assert (result.outcome, codes(result)) == ("partial", ["unsupported_capability"])
    assert result.issues[0].message == UNREAD_FRAMES_MESSAGE.format(origins="https://frames.test:8443")
    assert result.value is not None
    assert result.value.page.complete is False
    assert result.value.text == "One\nNext\nGo"
    assert result.value.shadow_roots_undetermined is True
    assert_no_document_read(page)
    assert kept_session(controller) is page.cdp_sessions[0]


async def test_a_page_with_an_open_shadow_root_is_read_and_complete() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.extraction = {**extraction(), "open_shadow_root": True}
    result = await controller.observe(observation(), execution())

    assert (result.outcome, codes(result)) == ("completed", [])
    assert result.value is not None
    assert result.value.page.complete is True
    assert result.value.shadow_roots_undetermined is True
    assert_no_document_read(page)


async def test_open_shadow_content_beyond_the_read_limit_is_reported() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.extraction = {**extraction(), "open_shadow_root": True, "shadow_unread": True}
    result = await controller.observe(observation(), execution())

    assert (result.outcome, codes(result)) == ("partial", ["unsupported_capability"])
    assert result.issues[0].message == SHADOW_UNREAD_MESSAGE
    assert result.value is not None
    assert result.value.page.complete is False


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize(
    "reported",
    [
        {"open_shadow_root": False},
        {"open_shadow_root": None},
        {"open_shadow_root": "true"},
        {"open_shadow_root": 1},
        {"open_shadow_root": False, "tree": {"elements": 12, "depth": 5, "nodes": 30, "chars": 400}},
    ],
    ids=["no_open_root", "no_answer", "a_string", "a_number", "a_small_page_s_node_count"],
)
async def test_closed_shadow_roots_are_undetermined_and_the_document_is_never_read(reported: dict[str, Any]) -> None:
    """No CDP command locates closed shadow roots with replies bounded independently of the page, so the browser
    is never asked for the document's nodes, however small the page reports itself: unless the extraction reports
    content in open shadow roots beyond what it read, whether the page has content in shadow roots is reported
    undetermined. Only ``true`` reports an open root. That is reported as a fact, not as an issue: the core decides
    what it means (PC-067)."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.extraction = {**extraction(), **reported}
    result = await controller.observe(observation(), execution())

    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert result.value.shadow_roots_undetermined is True
    assert result.value.page.complete is True
    assert len(result.value.elements) == 2
    assert_no_document_read(page)
    assert kept_session(controller) is page.cdp_sessions[0]


async def test_a_popup_is_reported_by_the_next_observation() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    popup = browser.contexts[0].open()
    result = await controller.observe(observation(), execution())
    assert popup.closed is True
    assert (result.outcome, codes(result)) == ("partial", ["unsupported_capability"])
    assert "popup" in result.issues[0].message
    assert result.value is not None
    assert result.value.page.complete is False


async def test_a_cancellation_during_observe_answers_canceled() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_hang = "Runtime.getProperties"
    stop = Cancel()
    observing = asyncio.ensure_future(controller.observe(observation(), execution(seconds=60, cancellation=stop)))

    async def reached() -> None:
        while not page.cdp_sessions or "Runtime.getProperties" not in page.cdp_sessions[0].methods():
            await asyncio.sleep(0.005)

    await asyncio.wait({observing, asyncio.ensure_future(reached())}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
    stop.cancel()
    result = await asyncio.wait_for(observing, 5)

    assert (result.outcome, result.value, codes(result)) == ("cancelled", None, ["cancelled"])
    assert result.issues[0].message == "the observation was canceled"
    assert page.cdp_sessions[0].detached is True
    assert ("Runtime.releaseObjectGroup", {"objectGroup": "grenslan-observe"}) in page.cdp_sessions[0].sent


async def test_an_observation_already_canceled_does_not_extract() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    stop = Cancel()
    stop.cancel()
    result = await controller.observe(observation(), execution(cancellation=stop))
    assert (result.outcome, codes(result)) == ("cancelled", ["cancelled"])
    assert page.cdp_sessions == []


async def test_observe_after_the_browser_disconnected_is_interrupted() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    browser.connected = False
    result = await controller.observe(observation(), execution())
    assert (result.outcome, result.value, codes(result)) == ("interrupted", None, ["interrupted"])
    assert page.cdp_sessions == []


async def test_a_cdp_error_after_the_browser_disconnected_is_interrupted() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_failure = page.cdp_disconnects = "Page.createIsolatedWorld"
    result = await controller.observe(observation(), execution())
    assert (result.outcome, result.value, codes(result)) == ("interrupted", None, ["interrupted"])


async def test_a_closed_page_is_interrupted_on_observe() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.closed = True
    result = await controller.observe(observation(), execution())
    assert (result.outcome, codes(result)) == ("interrupted", ["interrupted"])


@pytest.mark.gate("R-G06")
async def test_a_crashed_page_is_interrupted_at_once_and_its_handle_can_be_detached() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.crash()

    began = time.monotonic()
    observed = await controller.observe(observation(), execution())
    navigated = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert time.monotonic() - began < 0.5
    assert (observed.outcome, observed.value, codes(observed)) == ("interrupted", None, ["interrupted"])
    assert (navigated.outcome, navigated.value, codes(navigated)) == ("interrupted", None, ["interrupted"])
    assert page.cdp_sessions == []
    assert len(page.gotos) == 1

    assert (await controller.detach("h1", None)).outcome == "completed"
    assert "h1" not in controller._pages
    assert "h1" not in controller._crashes
    after = await controller.observe(observation(), execution())
    assert (after.outcome, codes(after)) == ("interrupted", ["interrupted"])


@pytest.mark.gate("R-G06")
async def test_object_releases_that_never_answer_are_bounded_by_the_deadline_and_two_cleanup_steps() -> None:
    """A page that blocks its main thread right after the extraction leaves the release of the extraction's objects
    unanswered: the observation stops at its deadline, and its cleanup releases both object groups in one bounded
    step before detaching, so it answers within the deadline plus two cleanup steps."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_hang = "Runtime.releaseObjectGroup"

    began = time.monotonic()
    result = await controller.observe(observation(), execution(seconds=0.3))
    elapsed = time.monotonic() - began
    assert (result.outcome, result.value, codes(result)) == ("timed_out", None, ["timeout"])
    assert elapsed < 0.3 + 2 * CDP_CLEANUP_S + 0.2, elapsed
    assert page.cdp_sessions[0].detached is True
    assert "h1" not in controller._element_sessions


@pytest.mark.gate("R-G06")
async def test_a_crash_during_an_observe_stops_its_wait() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_hang = "Runtime.callFunctionOn"
    asyncio.get_running_loop().call_later(0.2, page.crash)

    began = time.monotonic()
    result = await controller.observe(observation(), execution(seconds=30))
    elapsed = time.monotonic() - began
    assert (result.outcome, result.value, codes(result)) == ("interrupted", None, ["interrupted"])
    assert elapsed < 0.2 + 2 * CDP_CLEANUP_S + 0.5, elapsed
    assert all(cdp.detached for cdp in page.cdp_sessions)
    assert_no_internal_detail(result)


@pytest.mark.gate("R-G06")
async def test_a_crash_during_a_navigate_stops_its_wait() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.hold = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, page.crash)

    began = time.monotonic()
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution(seconds=30))
    assert (result.outcome, result.value, codes(result)) == ("interrupted", None, ["interrupted"])
    assert time.monotonic() - began < 1.0
    assert page.listeners.get("request") == []
    assert page.listeners.get("framenavigated") == []


async def test_no_crash_record_is_made_for_a_detached_or_unknown_handle() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    assert (await controller.detach("h1", None)).outcome == "completed"
    for handle in ("h1", "h-unknown"):
        observed = await controller.observe(ObservationRequest(handle, EVERYTHING, 16000), execution())
        navigated = await controller.navigate(Navigation(handle, f"{ALLOWED}/a", "load"), execution())
        assert (observed.outcome, navigated.outcome) == ("interrupted", "interrupted")
    assert controller._crashes == {}


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize("url", ["about:blank", "blob:https://allowed.test/0b5e", "chrome-error://chromewebdata/"])
async def test_a_page_that_left_the_web_is_not_observed(url: str) -> None:
    """A page can navigate itself away from the web after the session's last navigation; it is not observed,
    and the answer says so instead of carrying a page that is not a web page."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.url = url
    result = await controller.observe(observation(), execution())
    assert (result.outcome, result.value) == ("failed", None)
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("retrieval_failed", "the session's page is not a web page; navigate it to observe it")
    ]
    assert page.cdp_sessions == []


@pytest.mark.gate("R-G06")
async def test_a_page_whose_address_grew_over_the_url_bound_is_not_observed() -> None:
    """A page can lengthen its own address with ``pushState`` after the session's last navigation; an address
    longer than ``MAX_URL_CHARS`` is never passed on, and the observation fails before anything is extracted."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.url = overlong()
    result = await controller.observe(observation(), execution(resources=CollectingResources()))
    assert_address_too_long(result)
    assert page.cdp_sessions == []
    assert "h1" not in controller._elements


@pytest.mark.gate("R-G06")
async def test_an_address_that_grows_over_the_url_bound_during_an_observation_keeps_nothing() -> None:
    """An address that grows over the URL bound while the page is observed fails the observation when the page
    state would be minted; no element handle is kept and the extraction's CDP session is released."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    settle = controller._settle_popups

    async def grow(handle: str, end: float) -> None:
        page.url = overlong()
        await settle(handle, end)

    controller._settle_popups = grow  # type: ignore[method-assign]
    result = await controller.observe(observation(), execution())
    assert_address_too_long(result)
    assert ("h1" in controller._elements, kept_session(controller)) == (False, None)
    assert all(cdp.detached for cdp in page.cdp_sessions)


@pytest.mark.gate("R-G06")
async def test_a_detach_while_popups_settle_keeps_no_element_handle() -> None:
    """A detach that lands while an observation waits for popups to close leaves the handle lost: the observation
    answers ``interrupted`` and stores no element handle or CDP session for the detached handle, and the
    extraction's CDP session is released."""
    controller, browser = await attached()
    page = await first_page(controller, browser)

    async def detach_meanwhile(handle: str, end: float) -> None:
        await controller.detach(handle, None)

    controller._settle_popups = detach_meanwhile  # type: ignore[method-assign]
    result = await controller.observe(observation(), execution())
    await settled(controller)
    assert (result.outcome, result.value, codes(result)) == ("interrupted", None, ["interrupted"])
    assert ("h1" in controller._elements, "h1" in controller._element_sessions) == (False, False)
    assert all(cdp.detached for cdp in page.cdp_sessions)


@pytest.mark.gate("R-G06")
async def test_settle_waits_for_every_background_release() -> None:
    """The releases of replaced page states run in the background; ``settle`` waits for each, so none is left
    pending when the provider shuts down."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    await controller.observe(observation(), execution())
    kept = page.cdp_sessions[0]
    page.cdp_hang = "Runtime.releaseObjectGroup"
    await controller.detach("h1", None)
    assert controller._releases
    began = time.monotonic()
    await controller.settle()
    assert time.monotonic() - began < 2 * CDP_CLEANUP_S + 0.5
    assert controller._releases == set()
    assert kept.detached is True


async def test_a_cdp_session_created_after_the_deadline_is_detached() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_session_delay = 0.4
    result = await controller.observe(observation(), execution(seconds=0.1))
    assert (result.outcome, codes(result)) == ("timed_out", ["timeout"])
    await asyncio.sleep(0.8)
    assert len(page.cdp_sessions) == 1
    assert page.cdp_sessions[0].detached is True
    assert "Target.getTargetInfo" not in page.cdp_sessions[0].methods()


async def test_a_cdp_session_created_after_a_cancellation_is_detached() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.cdp_session_delay = 0.4
    stop = Cancel()
    observing = asyncio.ensure_future(controller.observe(observation(), execution(cancellation=stop)))
    await asyncio.sleep(0.1)
    stop.cancel()
    result = await asyncio.wait_for(observing, 5)
    assert result.outcome == "cancelled"
    await asyncio.sleep(0.8)
    assert len(page.cdp_sessions) == 1
    assert page.cdp_sessions[0].detached is True


async def test_no_more_than_the_collect_limit_is_read_or_returned() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    many = 1000
    page.wrappers = [f"wrapper-{index}" for index in range(1, many + 1)]
    page.extraction = {
        "title": "many",
        "text": "x",
        "headings": [{"level": 2, "text": f"h{i}"} for i in range(many)],
        "links": [{"href": f"/l{i}", "resolved": f"{ALLOWED}/l{i}", "text": "l"} for i in range(many)],
        "elements": [
            {"role": "button", "name": f"b{i}", "text": None, "actions": ["click"], "password": False}
            for i in range(many)
        ],
    }
    result = await controller.observe(observation(), execution())
    observed = result.value
    assert observed is not None
    assert_no_document_read(page)
    assert len(observed.headings) <= COLLECT_LIMIT
    assert len(observed.links) <= COLLECT_LIMIT
    assert len(observed.elements) <= COLLECT_LIMIT
    assert len(controller._elements["h1"]) <= COLLECT_LIMIT
    assert set(controller._elements["h1"].values()) <= set(page.wrappers[:COLLECT_LIMIT])


@pytest.mark.gate("R-G06")
async def test_listed_elements_are_never_described_and_their_handles_are_the_wrappers_object_ids() -> None:
    """A listed element's handle is the remote object ID of the plain object the extraction wrapped it in, read
    from the wrapper list without previews and kept in the elements' own object group. No DOM command is sent, so
    no reply carries an element's attributes, id or class list."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.wrappers = ["wrapper-a", "wrapper-b"]
    result = await controller.observe(observation(), execution())

    assert result.value is not None
    state = result.value.page.page_state
    assert controller._elements["h1"] == {f"{state}:e1": "wrapper-a", f"{state}:e2": "wrapper-b"}
    cdp = page.cdp_sessions[0]
    assert_no_document_read(page)
    listed = [
        params
        for method, params in cdp.sent
        if method == "Runtime.callFunctionOn" and params["functionDeclaration"] == "function () { return this.nodes; }"
    ]
    assert listed == [
        {
            "functionDeclaration": "function () { return this.nodes; }",
            "objectId": "extracted",
            "returnByValue": False,
            "generatePreview": False,
            "objectGroup": "grenslan-elements",
        }
    ]
    properties = [params for method, params in cdp.sent if method == "Runtime.getProperties"]
    assert properties == [{"objectId": "nodes", "ownProperties": True, "generatePreview": False}]
    # The wrappers themselves are never inspected.
    assert all(params["objectId"] == "nodes" for params in properties)


@pytest.mark.gate("R-G06")
async def test_a_listing_that_is_not_one_wrapper_per_element_is_extraction_failed() -> None:
    """A wrapper list whose entries are not objects, or skip a position, cannot be aligned with the extracted
    elements, so the observation keeps no handle and reports the extraction failed."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    original = FakeCdp.send

    async def gapped(self: FakeCdp, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        answer = await original(self, method, params)
        if method == "Runtime.getProperties":
            answer["result"] = [entry for entry in answer["result"] if entry["name"] != "0"]
        return answer

    FakeCdp.send = gapped  # type: ignore[method-assign]
    try:
        result = await controller.observe(observation(), execution())
    finally:
        FakeCdp.send = original  # type: ignore[method-assign]
    await settled(controller)

    assert (result.outcome, codes(result)) == ("partial", ["extraction_failed"])
    assert result.value is not None
    assert result.value.elements == ()
    assert controller._elements.get("h1", {}) == {}
    assert page.cdp_sessions[0].detached is True


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize("replaced_by", ["observe", "navigate", "detach"])
async def test_element_handles_are_released_when_the_page_state_is_replaced(replaced_by: str) -> None:
    """The handles of a page state live in its extraction's CDP session and object group. When a later observation
    or navigation replaces the page state, or the session is detached, the group is released and the CDP session
    detached, and the handles are dropped."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    await controller.observe(observation(), execution())
    kept = page.cdp_sessions[0]
    assert kept_session(controller) is kept

    if replaced_by == "observe":
        page.wrappers = ["wrapper-3", "wrapper-4"]
        again = await controller.observe(observation(), execution())
        assert again.value is not None
        assert set(controller._elements["h1"].values()) == {"wrapper-3", "wrapper-4"}
        assert kept_session(controller) is page.cdp_sessions[1]
    elif replaced_by == "navigate":
        navigated = await controller.navigate(Navigation("h1", f"{ALLOWED}/b", "load"), execution())
        assert navigated.outcome == "completed"
        assert "h1" not in controller._element_sessions
    else:
        await controller.detach("h1", CONTEXT)
        assert "h1" not in controller._element_sessions
    await settled(controller)

    assert ("Runtime.releaseObjectGroup", {"objectGroup": "grenslan-elements"}) in kept.sent
    assert kept.detached is True
    assert "wrapper-1" not in controller._elements.get("h1", {}).values()


@pytest.mark.gate("R-G06")
async def test_the_main_frame_is_named_by_its_target_never_by_the_frame_tree() -> None:
    """The frame tree carries every frame's name and URL, which a page can make as large as it likes; the page
    target's own description is bounded by the browser's URL and title limits, and its ID is the main frame's."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    result = await controller.observe(
        observation(("text", "elements", "dom")), execution(resources=CollectingResources())
    )

    assert result.value is not None
    assert len(page.cdp_sessions) == 2
    for cdp in page.cdp_sessions:
        assert "Page.getFrameTree" not in cdp.methods()
        assert ("Target.getTargetInfo", {}) in cdp.sent
        worlds = [params for method, params in cdp.sent if method == "Page.createIsolatedWorld"]
        assert worlds == [{"frameId": "MAIN", "worldName": "grenslan-observe", "grantUniveralAccess": False}]


# Staging the rendered DOM and a screenshot.


class RefusingResources(CollectingResources):
    """Resources whose staging raises ``failure`` after reading ``reads`` chunks."""

    def __init__(self, failure: Exception, reads: int = 0) -> None:
        super().__init__()
        self.failure = failure
        self.reads = reads

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        for _ in range(self.reads):
            await anext(chunks)
        raise self.failure


class ChunkSizes(CollectingResources):
    """Resources that record the size of every chunk they are given."""

    def __init__(self) -> None:
        super().__init__()
        self.sizes: list[int] = []

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        async def counted() -> AsyncIterator[bytes]:
            async for chunk in chunks:
                self.sizes.append(len(chunk))
                yield chunk

        return await super().stage(counted(), media_type)


async def test_the_dom_is_staged_as_text_html_in_slices_of_64_ki_units() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_html = "<p>é</p>" + "x" * (150 * 1024)
    resources = ChunkSizes()
    result = await controller.observe(observation(("dom",)), execution(resources=resources))

    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert [(item.representation, item.staged.media_type) for item in result.value.staged] == [("html", "text/html")]
    assert resources.staged == [("text/html", page.dom_html.encode())]
    assert len(resources.sizes) == 3
    assert resources.sizes[0] == DOM_SLICE_UNITS + 1  # the first slice holds one two-byte character
    assert page.dom_calls == ["serialize", "size", "slice", "slice", "slice"]
    assert page.cdp_sessions[-1].detached is True
    assert result.value.staged[0].staged.size_bytes == len(page.dom_html.encode())
    assert page.screenshots == []


async def test_no_dom_or_screenshot_is_captured_while_a_typed_login_is_on_the_page() -> None:
    """A page can copy a typed value into the document (a React input's value attribute), so neither the
    serialized DOM nor a picture of the page is taken while a login typed into it is there."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    controller._typed_logins.add("h1")
    resources = CollectingResources()
    result = await controller.observe(observation(("text", "dom", "screenshot")), execution(resources=resources))

    assert result.value is not None
    assert result.value.staged == ()
    assert resources.staged == []
    assert page.dom_calls == []
    assert page.screenshots == []
    refused = [(issue.code, issue.message, issue.outputs) for issue in result.issues if issue.outputs]
    assert refused == [
        ("unsupported_capability", LOGIN_DOM_MESSAGE, ("dom",)),
        ("unsupported_capability", LOGIN_SCREENSHOT_MESSAGE, ("screenshot",)),
    ]


async def test_field_values_are_withheld_from_the_extraction_while_a_typed_login_is_on_the_page() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    controller._typed_logins.add("h1")
    await controller.observe(observation(max_chars=500), execution())
    script = next(params for method, params in page.cdp_sessions[0].sent if method == "Runtime.callFunctionOn")
    assert script["arguments"] == [{"value": {"max_chars": 500, "limit": COLLECT_LIMIT, "withhold_values": 1}}]


def test_the_typed_length_counts_utf_16_units_as_the_page_does() -> None:
    assert utf16_length("abc") == 3
    assert utf16_length("p\N{GRINNING FACE}w") == 4
    assert utf16_length("\N{LATIN SMALL LETTER E WITH ACUTE}") == 1


async def test_a_shared_worker_is_closed_before_it_runs_and_reported() -> None:
    """A shared worker's requests do not pass the context's routes, so none is let run."""
    controller, browser = await attached()
    assert (
        "Target.setAutoAttach",
        {
            "autoAttach": True,
            "waitForDebuggerOnStart": True,
            "flatten": True,
            "filter": [{"type": "shared_worker", "exclude": False}, {"exclude": True}],
        },
    ) in browser.cdp.sent
    worker = {"targetId": "W1", "type": "shared_worker", "url": "https://example.org/w.js", "attached": True}
    browser.cdp.emit("Target.attachedToTarget", {"sessionId": "S1", "targetInfo": worker})
    browser.cdp.emit("Target.attachedToTarget", {"sessionId": "S2", "targetInfo": {**worker, "type": "page"}})
    await asyncio.sleep(0)
    assert [call for call in browser.cdp.sent if call[0] == "Target.closeTarget"] == [
        ("Target.closeTarget", {"targetId": "W1"})
    ]
    assert controller.refusals("h1") == ((Refusal("SHAREDWORKER", "https://example.org"),), 0)
    await controller.detach("h1", None)
    assert browser.cdp.detached is True


async def test_nothing_is_staged_for_what_was_not_asked_for() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    resources = CollectingResources()
    result = await controller.observe(observation(), execution(resources=resources))
    assert result.value is not None
    assert (result.value.staged, resources.staged, page.screenshots) == ((), [], [])


async def test_the_screenshot_is_a_full_page_png_clipped_to_the_page() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    resources = CollectingResources()
    result = await controller.observe(observation(("screenshot",)), execution(resources=resources))

    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert [(item.representation, item.staged.media_type) for item in result.value.staged] == [("image", "image/png")]
    assert resources.staged == [("image/png", page.screenshot_png)]
    (options,) = page.screenshots
    assert {key: options[key] for key in ("type", "full_page", "clip")} == {
        "type": "png",
        "full_page": True,
        "clip": {"x": 0, "y": 0, "width": 1024, "height": 2000},
    }
    assert 0 < options["timeout"] <= 60_000


async def test_a_screenshot_over_the_limits_is_clipped_and_says_so() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.extraction = {**extraction(), "size": [2000, 30000]}
    resources = CollectingResources()
    result = await controller.observe(observation(("screenshot",)), execution(resources=resources))

    assert page.screenshots[0]["clip"] == {"x": 0, "y": 0, "width": 1280, "height": 7812}
    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("resource_limit", "the screenshot was clipped to 1280x7812 CSS pixels by the browser's screenshot limits"),
    ]
    assert [issue.outputs for issue in result.issues] == [("screenshot",)]
    assert result.value is not None
    assert [item.representation for item in result.value.staged] == ["image"]
    assert result.value.page.complete is False


async def test_the_screenshot_clip_follows_the_profile_s_device_scale_factor() -> None:
    browser = ScriptedBrowser()
    controller = controller_for(h1=browser)
    await controller.attach(EngineHandle("h1"), request(FULL), CONTEXT)
    page = await first_page(controller, browser)
    page.extraction = {**extraction(), "size": [800, 20000]}
    await controller.observe(observation(("screenshot",)), execution(resources=CollectingResources()))
    assert page.screenshots[0]["clip"] == {"x": 0, "y": 0, "width": 640, "height": 3906}


async def test_the_dom_is_staged_before_the_screenshot() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    resources = CollectingResources()
    result = await controller.observe(observation(("dom", "screenshot")), execution(resources=resources))
    assert result.value is not None
    assert [media for media, _ in resources.staged] == ["text/html", "image/png"]
    assert [item.representation for item in result.value.staged] == ["html", "image"]


async def test_a_stage_that_raises_drops_the_output_without_an_issue() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    refusing = RefusingResources(PermissionError("internal detail 10.0.0.1"))
    result = await controller.observe(observation(("text", "dom", "screenshot")), execution(resources=refusing))

    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert result.value.staged == ()
    assert result.value.text == "One\nNext\nGo"
    assert len(page.screenshots) == 1


async def test_a_stage_that_fails_while_reading_drops_the_output_without_an_issue() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    refusing = RefusingResources(RuntimeError("store failed"), reads=1)
    result = await controller.observe(observation(("dom",)), execution(resources=refusing))
    assert (result.outcome, result.issues) == ("completed", ())
    assert result.value is not None
    assert result.value.staged == ()


async def test_a_failing_serialization_is_extraction_failed() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_failure = "serialize"
    resources = CollectingResources()
    result = await controller.observe(observation(("dom", "screenshot")), execution(resources=resources))

    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("extraction_failed", "the dom could not be serialized"),
    ]
    assert [issue.outputs for issue in result.issues] == [("dom",)]
    assert_no_internal_detail(result)
    assert result.value is not None
    assert [item.representation for item in result.value.staged] == ["image"]
    assert result.value.page.complete is False


async def test_a_failing_screenshot_is_extraction_failed() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.screenshot_failure = RuntimeError("Protocol error: secret 10.0.0.1 <p>page text</p>")
    resources = CollectingResources()
    result = await controller.observe(observation(("dom", "screenshot")), execution(resources=resources))

    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("extraction_failed", "the screenshot could not be taken"),
    ]
    assert [issue.outputs for issue in result.issues] == [("screenshot",)]
    assert_no_internal_detail(result)
    assert result.value is not None
    assert [item.representation for item in result.value.staged] == ["html"]
    assert [media for media, _ in resources.staged] == ["text/html"]


async def test_a_browser_lost_while_staging_is_interrupted() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)

    class Losing(CollectingResources):
        async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
            browser.connected = False
            return await super().stage(chunks, media_type)

    result = await controller.observe(observation(("dom",)), execution(resources=Losing()))
    assert (result.outcome, result.value, codes(result)) == ("interrupted", None, ["interrupted"])


async def test_a_dom_over_the_limit_is_refused_and_nothing_is_transferred() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_html = "x" * 1000
    resources = CollectingResources()
    result = await controller.observe(
        observation(("dom", "screenshot")), execution(resources=resources, max_temp_bytes=999)
    )

    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("resource_limit", "the rendered DOM is larger than the DOM limit"),
    ]
    assert [issue.outputs for issue in result.issues] == [("dom",)]
    assert page.dom_calls == ["serialize", "size"]
    assert [media for media, _ in resources.staged] == ["image/png"]
    assert result.value is not None
    assert [item.representation for item in result.value.staged] == ["image"]
    assert all(session.detached for session in page.cdp_sessions)


async def test_a_dom_exactly_at_the_limit_is_staged() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_html = "é" * 500
    resources = CollectingResources()
    result = await controller.observe(observation(("dom",)), execution(resources=resources, max_temp_bytes=1000))
    assert (result.outcome, result.issues) == ("completed", ())
    assert resources.staged == [("text/html", page.dom_html.encode())]


async def test_slices_that_add_up_to_more_than_the_limit_stage_nothing_complete() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_html = "x" * (3 * DOM_SLICE_UNITS)
    resources = CollectingResources()

    original = browser.contexts[0].new_cdp_session

    async def lying(target: Any) -> Any:
        cdp = await original(target)
        send = cdp.send

        async def reporting(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            answer = await send(method, params)
            if params and params.get("functionDeclaration") == DOM_SIZE_SCRIPT:
                answer["result"]["value"]["bytes"] = 10  # the browser under-reports the size
            return answer

        cast(Any, cdp).send = reporting
        return cdp

    cast(Any, browser.contexts[0]).new_cdp_session = lying
    result = await controller.observe(
        observation(("dom",)), execution(resources=resources, max_temp_bytes=DOM_SLICE_UNITS + 5)
    )

    assert resources.staged == []
    assert result.value is not None
    assert result.value.staged == ()
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("resource_limit", "the rendered DOM is larger than the DOM limit"),
    ]


async def test_a_surrogate_pair_at_a_slice_boundary_is_not_split() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_html = "x" * (DOM_SLICE_UNITS - 1) + "\U0001f600" + "y" * 10
    resources = CollectingResources()
    result = await controller.observe(observation(("dom",)), execution(resources=resources))
    assert (result.outcome, result.issues) == ("completed", ())
    assert resources.staged == [("text/html", page.dom_html.encode())]
    assert page.dom_calls.count("slice") == 2


async def test_a_lone_surrogate_in_the_dom_becomes_a_replacement_character() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_html = "<p>a\ud800b</p>"
    resources = CollectingResources()
    result = await controller.observe(observation(("dom",)), execution(resources=resources))
    assert (result.outcome, result.issues) == ("completed", ())
    assert resources.staged == [("text/html", "<p>a\ufffdb</p>".encode())]


async def test_a_document_without_a_root_element_has_no_dom() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_html = None
    resources = CollectingResources()
    result = await controller.observe(observation(("dom",)), execution(resources=resources))
    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("extraction_failed", "the page has no root element, so its DOM could not be serialized"),
    ]
    assert resources.staged == []
    assert "slice" not in page.dom_calls


async def test_a_failing_slice_is_extraction_failed_and_stages_nothing_complete() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_failure = "slice"
    resources = CollectingResources()
    result = await controller.observe(observation(("dom",)), execution(resources=resources))
    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("extraction_failed", "the dom could not be serialized"),
    ]
    assert_no_internal_detail(result)
    assert resources.staged == []
    assert all(session.detached for session in page.cdp_sessions)


async def test_an_unknown_page_size_is_not_a_one_pixel_screenshot() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.extraction = {**extraction(), "size": None}
    resources = CollectingResources()
    result = await controller.observe(observation(("screenshot",)), execution(resources=resources))
    assert page.screenshots == []
    assert resources.staged == []
    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("extraction_failed", "the page size could not be read"),
    ]


class HangingResources(CollectingResources):
    """Resources whose stage never finishes."""

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def test_a_deadline_during_the_dom_transfer_is_reported() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_failure = "slice_hang"
    resources = CollectingResources()
    result = await controller.observe(observation(("dom",)), execution(seconds=1, resources=resources))

    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("extraction_failed", "the dom could not be serialized"),
    ]
    assert resources.staged == []
    assert result.value is not None
    assert (result.value.staged, result.value.page.complete) == ((), False)
    assert all(session.detached for session in page.cdp_sessions)


async def test_a_deadline_while_a_screenshot_is_staged_is_reported() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    result = await controller.observe(observation(("screenshot",)), execution(seconds=1, resources=HangingResources()))

    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("extraction_failed", "the screenshot could not be taken"),
    ]
    assert result.value is not None
    assert (result.value.staged, result.value.page.complete) == ((), False)


async def test_a_deadline_before_the_screenshot_is_taken_is_reported() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)

    async def slow(**options: Any) -> bytes:
        await asyncio.Event().wait()
        return b""

    cast(Any, page).screenshot = slow
    result = await controller.observe(
        observation(("screenshot",)), execution(seconds=1, resources=CollectingResources())
    )
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("extraction_failed", "the screenshot could not be taken"),
    ]


async def test_a_cancellation_during_the_dom_transfer_still_cancels_the_observation() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.dom_failure = "slice_hang"
    stop = Cancel()
    asyncio.get_running_loop().call_later(0.3, stop.cancel)
    result = await controller.observe(
        observation(("dom",)), execution(resources=CollectingResources(), cancellation=stop)
    )
    assert (result.outcome, result.value, codes(result)) == ("cancelled", None, ["cancelled"])
    assert all(session.detached for session in page.cdp_sessions)


# The write guard (TC-059)


class GuardedRequest:
    def __init__(self, method: str, url: str) -> None:
        self.method = method
        self.url = url


class GuardedRoute:
    def __init__(self, method: str, url: str, failure: Exception | None = None) -> None:
        self.request = GuardedRequest(method, url)
        self.outcome: str | None = None
        self.failure = failure

    async def fallback(self) -> None:
        if self.failure is not None:
            raise self.failure
        self.outcome = "fallback"

    async def abort(self, error_code: str = "failed") -> None:
        if self.failure is not None:
            raise self.failure
        self.outcome = f"abort:{error_code}"


class FakeSocketRoute:
    def __init__(self, url: str) -> None:
        self.url = url
        self.closed = False
        self.connected = False

    async def close(self, code: int | None = None, reason: str | None = None) -> None:
        self.closed = True

    def connect_to_server(self) -> None:
        self.connected = True


async def guarded(transient: bool = False) -> tuple[Any, FakeContext]:
    browser = FakeBrowser()
    controller = controller_for(h1=browser)
    attached = await controller.attach(EngineHandle("h1"), request(FULL, transient=transient), CONTEXT)
    assert attached.outcome == "completed", attached.issues
    return controller, browser.contexts[0]


@pytest.mark.parametrize("transient", [False, True])
async def test_attach_installs_the_write_guard_on_every_context(transient: bool) -> None:
    _, created = await guarded(transient)
    assert len(created.routes) == 1
    assert len(created.socket_routes) == 1


async def test_the_guard_lets_reads_through_and_aborts_writes() -> None:
    controller, created = await guarded()
    (_, handler) = created.routes[0]
    read, write = GuardedRoute("GET", "https://example.org/a"), GuardedRoute("POST", "https://example.org/buy")
    await handler(read)
    await handler(write)
    assert (read.outcome, write.outcome) == ("fallback", "abort:blockedbyclient")
    assert controller.refusals("h1") == ((Refusal("POST", "https://example.org"),), 0)
    assert controller.refusals("h1") == ((), 0)


async def test_a_websocket_is_closed_without_reaching_the_server_and_recorded() -> None:
    controller, created = await guarded()
    (_, handler) = created.socket_routes[0]
    socket = FakeSocketRoute("wss://chat.example/live?room=1")
    await handler(socket)
    assert socket.closed
    assert not socket.connected
    assert controller.refusals("h1") == ((Refusal("WEBSOCKET", "wss://chat.example"),), 0)


async def test_a_route_that_fails_to_answer_is_not_raised() -> None:
    controller, created = await guarded()
    (_, handler) = created.routes[0]
    await handler(GuardedRoute("POST", "https://example.org/buy", RuntimeError("Target closed")))
    await handler(GuardedRoute("GET", "https://example.org/a", RuntimeError("Target closed")))
    assert controller.refusals("h1")[0] == (Refusal("POST", "https://example.org"),)


async def test_a_context_whose_guard_cannot_be_installed_is_closed_and_refused() -> None:
    browser = FakeBrowser(route_failure=RuntimeError("Target closed"))
    controller = controller_for(h1=browser)
    result = await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    assert (result.outcome, [i.code for i in result.issues]) == ("failed", ["provider_unavailable"])
    assert browser.contexts[0].closed == ["context"]
    with pytest.raises(KeyError):
        controller.context("h1")


async def test_detach_forgets_the_guard() -> None:
    controller, _ = await guarded()
    await controller.detach("h1", CONTEXT)
    assert controller.refusals("h1") == ((), 0)


# Actions (TC-059)


def interaction(action: Any, handle: str = "{}", secret: str | None = None) -> Any:

    return InteractionRequest("h1", "p1", action, handle, secret)


@pytest.mark.parametrize(
    "effect_handle",
    ["", "not json", '{"class": "submit"}', '{"class":"buy","method":null,"action_url":null,"login_origin":null}'],
)
async def test_interact_without_a_valid_effect_handle_is_refused(effect_handle: str) -> None:
    from grenslan.providers.contract import Scroll

    controller, created = await guarded()
    result = await controller.interact(interaction(Scroll("down", 10), effect_handle), execution())
    assert (result.outcome, [i.code for i in result.issues]) == ("failed", ["unauthorized"])
    assert created.pages == []


@pytest.mark.parametrize(
    ("action", "allowed", "secret"),
    [
        ("fill", Allowed("submit", method="GET", action_url="https://example.org/s"), None),
        ("fill", Allowed("read"), "a secret"),
        ("select", Allowed("authenticate", login_origin="https://example.org"), None),
        ("scroll", Allowed("navigate", action_url="https://example.org/"), None),
        ("fill_login", Allowed("read"), "a secret"),
        ("fill_login", Allowed("authenticate", login_origin="https://example.org"), None),
        ("fill_login", Allowed("authenticate"), "a secret"),
        ("click", Allowed("read"), "a secret"),
    ],
)
async def test_an_effect_handle_that_does_not_fit_the_action_is_refused(
    action: str, allowed: Allowed, secret: str | None
) -> None:
    from grenslan.providers.contract import Click, Fill, FillLogin, Scroll, Select

    actions = {
        "fill": Fill("p1:e1", "x"),
        "select": Select("p1:e1", "x"),
        "scroll": Scroll("down", 10),
        "fill_login": FillLogin("p1:e1", "lg_1", "password"),
        "click": Click("p1:e1"),
    }
    controller, created = await guarded()
    result = await controller.interact(interaction(actions[action], encode_effect_handle(allowed), secret), execution())
    assert (result.outcome, [i.code for i in result.issues]) == ("failed", ["unauthorized"])
    assert created.pages == []
    assert "a secret" not in repr(result)


def test_every_key_the_core_allows_can_be_pressed() -> None:
    from grenslan.browser.controller import KEYS
    from grenslan.service.interaction_policy import ALLOWED_KEYS

    assert set(KEYS) == ALLOWED_KEYS


# Downloads (TC-060)


def test_context_options_accept_downloads() -> None:
    assert context_options(MINIMAL)["accept_downloads"] is True


def engine_of(controller: PlaywrightController) -> Any:
    return controller._engine


def scroll(state: str = "p1") -> Any:
    from grenslan.providers.contract import Scroll

    return InteractionRequest("h1", state, Scroll("down", 10), encode_effect_handle(Allowed("read")), None)


async def test_an_action_s_downloads_are_listed_with_its_page_under_a_renewed_allowance() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    engine = engine_of(controller)
    engine.allowances.clear()
    download = FakeDownload(f"{ALLOWED}/report.pdf", b"%PDF-1.7", page=page)
    renewed_before_input: list[bool] = []

    def click() -> None:
        renewed_before_input.append(bool(engine.allowances))
        context.emit("download", download)
        download.complete()

    page.on_input = click
    staging = Staging()
    result = await controller.interact(scroll(), execution(resources=staging, max_download_bytes=5_000))

    assert result.outcome == "completed", result.issues
    assert result.value is not None
    (kept,) = result.value.page.downloads
    assert (kept.requested_url, kept.final_url, kept.filename) == (f"{ALLOWED}/report.pdf",) * 2 + ("report.pdf",)
    assert staging.staged[0]["data"] == b"%PDF-1.7"
    assert engine.allowances == [("h1", DEFAULT_MAX_ACTION_BYTES + 5_000)]
    assert renewed_before_input == [True]
    await controller._downloads["h1"].settle()
    assert download.deleted


async def test_a_download_after_the_action_is_reported_by_the_next_observation() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    late = FakeDownload("https://late.test/secret/file.zip", page=page)
    browser.contexts[0].emit("download", late)
    observed = await controller.observe(observation(("text",)), execution())
    await controller._downloads["h1"].settle()

    assert late.canceled
    assert late.deleted
    late_issues = [issue for issue in observed.issues if issue.code == "access_restricted"]
    assert [issue.message for issue in late_issues] == [
        "a download started while no action was running was not kept (https://late.test)"
    ]
    again = await controller.observe(observation(("text",)), execution())
    assert "access_restricted" not in codes(again)


class SlowlyDeletedDownload(FakeDownload):
    """A download whose deletion takes a few event-loop turns."""

    async def delete(self) -> None:
        for _ in range(20):
            await asyncio.sleep(0)
        await super().delete()


async def test_detach_waits_for_the_background_release_of_its_downloads() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    late = SlowlyDeletedDownload("https://late.test/file.zip", page=page)
    browser.contexts[0].emit("download", late)

    await controller.detach("h1", CONTEXT)

    assert late.canceled
    assert late.deleted


async def test_settle_waits_for_the_background_release_of_an_attached_handle_s_downloads() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    late = SlowlyDeletedDownload("https://late.test/file.zip", page=page)
    browser.contexts[0].emit("download", late)

    await controller.settle()

    assert late.canceled
    assert late.deleted


async def test_a_download_between_actions_is_reported_by_the_next_action() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    browser.contexts[0].emit("download", FakeDownload("https://late.test/file.zip", page=page))
    result = await controller.interact(scroll(), execution(resources=Staging()))
    assert result.value is not None
    assert result.value.page.downloads == ()
    assert any("no action was running" in issue.message for issue in result.issues)


async def test_a_navigation_to_an_attachment_keeps_the_page_and_its_state() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    download = FakeDownload(f"{ALLOWED}/data.csv", b"a,b\n1,2\n", name="data.csv", page=page)

    def attachment() -> None:
        context.emit("download", download)
        download.complete()

    page.on_goto = attachment
    page.failure = RuntimeError("Download is starting")
    page.error_page_after = None
    staging = Staging()
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/data.csv", "load"), execution(resources=staging))

    assert result.outcome == "completed", result.issues
    assert result.value is not None
    assert (result.value.page_state, result.value.url) == ("p1", f"{ALLOWED}/first")
    assert [d.final_url for d in result.value.downloads] == [f"{ALLOWED}/data.csv"]
    assert controller._states["h1"] == "p1"
    assert staging.staged[0]["data"] == b"a,b\n1,2\n"


async def test_a_first_navigation_to_an_attachment_answers_with_no_page() -> None:
    controller, browser = await attached()
    context = browser.contexts[0]

    def opened(page: ScriptedPage) -> None:
        download = FakeDownload(f"{ALLOWED}/data.csv", page=page)

        def attachment() -> None:
            context.emit("download", download)
            download.complete()

        page.on_goto = attachment
        page.failure = RuntimeError("Download is starting")
        page.error_page_after = None

    context.on("page", opened)
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/data.csv", "load"), execution(resources=Staging()))

    assert result.outcome == "completed", result.issues
    assert result.value is not None
    assert result.value.url == "about:blank"
    assert len(result.value.downloads) == 1
    assert "h1" not in controller._states


async def test_a_failed_navigation_without_a_download_is_still_a_network_error() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.failure = RuntimeError("net::ERR_FAILED")
    page.error_page_after = None
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/x", "load"), execution(resources=Staging()))
    assert (result.outcome, codes(result)) == ("failed", ["network_error"])


async def test_a_navigation_s_download_is_waited_for_until_the_call_deadline_not_the_navigation_timeout() -> None:
    controller, browser = await attached(timeout_s=0.3)
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    download = FakeDownload(f"{ALLOWED}/big.bin", page=page)

    def attachment() -> None:
        context.emit("download", download)
        asyncio.get_running_loop().call_later(0.8, download.complete)

    page.on_goto = attachment
    page.failure = RuntimeError("Download is starting")
    page.error_page_after = None
    result = await controller.navigate(
        Navigation("h1", f"{ALLOWED}/big.bin", "load"), execution(5, resources=Staging())
    )
    assert result.outcome == "completed", result.issues
    assert result.value is not None
    assert len(result.value.downloads) == 1


async def test_a_download_not_finished_by_the_call_deadline_makes_the_action_partial() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    download = FakeDownload(f"{ALLOWED}/slow.bin", page=page)
    page.on_input = lambda: browser.contexts[0].emit("download", download)
    result = await controller.interact(scroll(), execution(1.5, resources=Staging()))
    await controller._downloads["h1"].settle()
    assert result.outcome == "partial"
    assert "timeout" in codes(result)
    assert result.value is not None
    assert result.value.page.downloads == ()
    assert download.canceled
    assert download.deleted


async def test_a_popup_that_only_downloaded_is_closed_after_its_download() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    popups: list[ScriptedPage] = []

    class Watching(Staging):
        async def stage_download(self, chunks: AsyncIterator[bytes], **facts: Any) -> StagedResource:
            assert popups
            assert popups[0].closed is False
            return await super().stage_download(chunks, **facts)

    def click() -> None:
        popup = context.open()
        popups.append(popup)
        download = FakeDownload(f"{ALLOWED}/export.pdf", page=popup)
        context.emit("download", download)
        download.complete()

    page.on_input = click
    staging = Watching()
    result = await controller.interact(scroll(), execution(resources=staging))

    assert popups[0].closed is True
    assert page.closed is False
    assert result.outcome == "partial"
    assert result.value is not None
    assert len(result.value.page.downloads) == 1
    assert [issue.message for issue in result.issues if issue.code == "unsupported_capability"] == [
        "a new page opened by the action was closed after its download was captured"
    ]


async def test_a_popup_with_a_page_of_its_own_is_reported_as_a_popup() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    popups: list[ScriptedPage] = []

    def click() -> None:
        popup = context.open()
        popup.url = f"{ALLOWED}/elsewhere"
        popups.append(popup)

    page.on_input = click
    result = await controller.interact(scroll(), execution(resources=Staging()))
    assert popups[0].closed is True
    assert [issue.message for issue in result.issues if issue.code == "unsupported_capability"] == [POPUP_MESSAGE]


async def test_a_refused_navigation_with_a_page_generated_download_is_still_refused() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    blob = FakeDownload("blob:https://allowed.test:8443/5b9e", page=page)

    def timer() -> None:
        context.emit("download", blob)
        blob.complete()

    page.on_goto = timer
    page.failure = RuntimeError("net::ERR_TUNNEL_CONNECTION_FAILED")
    page.error_page_after = None
    staging = Staging()
    result = await controller.navigate(Navigation("h1", "https://127.0.0.1/", "load"), execution(resources=staging))
    await controller._downloads["h1"].settle()

    assert result.outcome == "failed"
    assert codes(result) == ["access_restricted", "retrieval_failed"]
    assert "not kept" in result.issues[1].message
    assert staging.staged == []
    assert blob.canceled
    assert blob.deleted


async def test_a_failed_navigation_with_an_unrelated_download_is_a_network_error() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    other = FakeDownload(f"{ALLOWED}/unrelated.csv", page=page)
    page.on_goto = lambda: context.emit("download", other)
    page.failure = RuntimeError("net::ERR_FAILED")
    page.error_page_after = None
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/x", "load"), execution(resources=Staging()))
    assert result.outcome == "failed"
    assert codes(result)[0] == "network_error"
    assert controller._states["h1"] == "p1"


async def test_a_popup_without_a_download_is_closed_when_the_action_settles() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    popups: list[ScriptedPage] = []
    closed_while_waiting: list[bool] = []
    slow = FakeDownload(f"{ALLOWED}/slow.pdf", page=page)

    class Watching(Staging):
        async def stage_download(self, chunks: AsyncIterator[bytes], **facts: Any) -> StagedResource:
            closed_while_waiting.append(popups[0].closed)
            return await super().stage_download(chunks, **facts)

    def click() -> None:
        popup = context.open()
        popup.url = f"{ALLOWED}/elsewhere"
        popups.append(popup)
        context.emit("download", slow)
        asyncio.get_running_loop().call_later(0.5, slow.complete)

    page.on_input = click
    result = await controller.interact(scroll(), execution(resources=Watching()))
    assert closed_while_waiting == [True]
    assert result.value is not None
    assert len(result.value.page.downloads) == 1
    assert [issue.message for issue in result.issues if issue.code == "unsupported_capability"] == [POPUP_MESSAGE]


class LoggedRequest:
    def __init__(self, url: str, redirected_from: LoggedRequest | None = None) -> None:
        self.url = url
        self.redirected_from = redirected_from


class LoggedResponse:
    def __init__(self, request: LoggedRequest, content_type: str) -> None:
        self.url = request.url
        self.request = request
        self.headers = {"content-type": content_type}


async def test_a_request_seen_before_the_action_never_attributes_its_download() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    earlier = LoggedRequest(f"{ALLOWED}/report.pdf", LoggedRequest(f"{ALLOWED}/old"))
    context.emit("request", earlier.redirected_from)
    context.emit("request", earlier)
    context.emit("response", LoggedResponse(earlier, "application/pdf"))
    download = FakeDownload(f"{ALLOWED}/report.pdf", b"%PDF-1.7", page=page)

    def click() -> None:
        context.emit("download", download)
        download.complete()

    page.on_input = click
    staging = Staging()
    result = await controller.interact(scroll(), execution(resources=staging))

    assert result.outcome == "completed", result.issues
    (staged,) = staging.staged
    assert (staged["requested_url"], staged["final_url"]) == (f"{ALLOWED}/report.pdf",) * 2
    assert staged["media_type"] == "application/octet-stream"


async def test_a_request_seen_during_the_action_attributes_its_download() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    download = FakeDownload(f"{ALLOWED}/report.pdf", b"%PDF-1.7", page=page)

    def click() -> None:
        final = LoggedRequest(f"{ALLOWED}/report.pdf", LoggedRequest(f"{ALLOWED}/redirect"))
        context.emit("request", final.redirected_from)
        context.emit("request", final)
        context.emit("response", LoggedResponse(final, "application/pdf"))
        context.emit("download", download)
        download.complete()

    page.on_input = click
    staging = Staging()
    await controller.interact(scroll(), execution(resources=staging))

    (staged,) = staging.staged
    assert (staged["requested_url"], staged["final_url"]) == (f"{ALLOWED}/redirect", f"{ALLOWED}/report.pdf")
    assert staged["media_type"] == "application/pdf"


async def test_a_blank_popup_whose_download_names_the_opener_is_reported_as_that_download() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]
    popups: list[ScriptedPage] = []

    def click() -> None:
        # Chromium names the opener as the page of a download a new tab turned into.
        download = FakeDownload(f"{ALLOWED}/report.pdf", page=page)
        context.emit("download", download)
        download.complete()
        popups.append(context.open())

    page.on_input = click
    result = await controller.interact(scroll(), execution(resources=Staging()))

    assert popups[0].closed is True
    assert result.value is not None
    assert len(result.value.page.downloads) == 1
    assert [issue.message for issue in result.issues if issue.code == "unsupported_capability"] == [
        "a new page opened by the action was closed after its download was captured"
    ]


async def test_a_blank_popup_in_an_action_without_a_download_is_reported_as_a_popup() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    context = browser.contexts[0]

    def click() -> None:
        context.open()

    page.on_input = click
    result = await controller.interact(scroll(), execution(resources=Staging()))
    assert [issue.message for issue in result.issues if issue.code == "unsupported_capability"] == [POPUP_MESSAGE]


async def test_an_unfinished_download_is_answered_before_the_call_deadline() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    download = FakeDownload(f"{ALLOWED}/slow.bin", page=page)
    page.on_input = lambda: browser.contexts[0].emit("download", download)
    context = execution(2, resources=Staging())
    result = await controller.interact(scroll(), context)
    answered = time.monotonic()
    await controller._downloads["h1"].settle()

    assert result.outcome == "partial"
    assert "timeout" in codes(result)
    assert result.value is not None
    assert answered < context.deadline_monotonic - 0.05


# Background writes (TC-059)


class ClassifiedRequest(GuardedRequest):
    def __init__(
        self,
        method: str,
        url: str,
        resource_type: str,
        page_url: str | None,
        navigation: bool = False,
        frame_url: str | None = None,
    ):
        super().__init__(method, url)
        self.resource_type = resource_type
        self._page_url = page_url
        self._navigation = navigation
        # The URL of the frame that made the request; its top-level page's URL is ``page_url``.
        self._frame_url = frame_url or page_url

    def is_navigation_request(self) -> bool:
        return self._navigation

    @property
    def frame(self) -> Any:
        if self._page_url is None:
            raise RuntimeError("the request has no frame")
        return SimpleNamespace(url=self._frame_url, page=SimpleNamespace(url=self._page_url))


def classified(
    method: str,
    url: str,
    resource_type: str,
    page_url: str | None,
    navigation: bool = False,
    frame_url: str | None = None,
) -> Any:
    route = GuardedRoute(method, url)
    route.request = ClassifiedRequest(method, url, resource_type, page_url, navigation, frame_url)
    return route


async def test_a_frame_s_request_is_judged_against_the_top_level_page_not_the_frame() -> None:
    controller, created = await guarded()
    (_, handler) = created.routes[0]
    page, frame = "https://www.example.org/article", "https://widgets.example.net/embed"
    # From a frame of another site to the top-level page's own site: reported, though cross-site for the frame.
    home = classified("POST", "https://api.example.org/q", "fetch", page, frame_url=frame)
    # From that frame to its own site: background, though same-site for the frame.
    away = classified("POST", "https://widgets.example.net/q", "fetch", page, frame_url=frame)
    for route in (home, away):
        await handler(route)
        assert route.outcome == "abort:blockedbyclient"
    assert controller.refusals("h1") == ((Refusal("POST", "https://api.example.org"),), 0)
    assert controller._guards["h1"].drain_background()[0] == 1


async def test_a_request_whose_facts_cannot_be_read_is_still_judged_and_never_background() -> None:
    controller, created = await guarded()
    (_, handler) = created.routes[0]
    read, write = GuardedRoute("GET", "https://example.org/a"), GuardedRoute("POST", "https://tracker.example/c")
    await handler(read)
    await handler(write)
    assert (read.outcome, write.outcome) == ("fallback", "abort:blockedbyclient")
    assert controller.refusals("h1") == ((Refusal("POST", "https://tracker.example"),), 0)


async def test_the_guard_reads_the_request_s_type_page_and_navigation() -> None:
    controller, created = await guarded()
    (_, handler) = created.routes[0]
    page = "https://www.example.org/article"
    beacon = classified("POST", "https://www.example.org/beacon", "ping", page)
    elsewhere = classified("POST", "https://tracker.example/c", "fetch", page)
    own = classified("POST", "https://api.example.org/q", "xhr", page)
    navigation = classified("POST", "https://tracker.example/form", "document", page, navigation=True)
    no_frame = classified("POST", "https://tracker.example/c", "ping", None)
    for route in (beacon, elsewhere, own, navigation, no_frame):
        await handler(route)
        assert route.outcome == "abort:blockedbyclient"
    assert controller.refusals("h1") == (
        (
            Refusal("POST", "https://api.example.org"),
            Refusal("POST", "https://tracker.example"),
            Refusal("POST", "https://tracker.example"),
        ),
        0,
    )
    assert controller._guards["h1"].drain_background()[0] == 2


async def test_observe_reports_background_writes_as_a_count_not_an_issue() -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    controller._guards["h1"].decide("POST", "https://tracker.example/c", resource_type="fetch", page_url=f"{ALLOWED}/")
    reported = await controller.observe(observation(), execution())
    again = await controller.observe(observation(), execution())
    assert reported.issues == ()
    assert reported.value is not None
    assert reported.value.page.background_writes_refused == 1
    assert again.value is not None
    assert again.value.page.background_writes_refused == 0


async def test_background_origins_are_logged_at_info_without_paths(caplog: pytest.LogCaptureFixture) -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    guard = controller._guards["h1"]
    guard.decide("POST", "https://tracker.example/c?id=secret", resource_type="fetch", page_url=f"{ALLOWED}/")
    guard.decide("POST", "https://consent.example/log", resource_type="fetch", page_url=f"{ALLOWED}/")
    with caplog.at_level(logging.INFO, logger="grenslan.browser.controller"):
        await controller.observe(observation(), execution())
    (record,) = [r for r in caplog.records if "background write" in r.getMessage()]
    assert record.levelno == logging.INFO
    assert record.getMessage() == (
        "the browser refused 2 background write(s) to https://tracker.example, https://consent.example"
    )


@pytest.mark.parametrize(
    ("url", "effect", "background"),
    [("https://tracker.example/c", "observed", 1), (f"{ALLOWED}/api", "uncertain", 0)],
)
async def test_interact_effect_ignores_background_refusals(
    monkeypatch: pytest.MonkeyPatch, url: str, effect: str, background: int
) -> None:
    controller, browser = await attached()
    await first_page(controller, browser)
    guard = controller._guards["h1"]
    original = FakeCdp.send

    async def send(self: FakeCdp, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if method == "Input.dispatchMouseEvent":
            guard.decide("POST", url, resource_type="fetch", page_url=f"{ALLOWED}/")
        return await original(self, method, params)

    async def counted(probe: Any, end: float) -> tuple[int, int]:
        return (1, 0)

    monkeypatch.setattr(FakeCdp, "send", send)
    monkeypatch.setattr(controller_module, "_read_probe", counted)
    result = await controller.interact(scroll(), execution(resources=Staging()))
    assert result.value is not None
    assert result.value.effect == effect
    assert result.value.page.background_writes_refused == background
    assert (result.issues == ()) is (background == 1)


def test_browser_page_rejects_a_negative_or_bool_background_count() -> None:
    from grenslan.providers.contract import BrowserPage

    for bad in (-1, True):
        with pytest.raises(ValueError, match="background_writes_refused"):
            BrowserPage("s", "p", "https://example.org/", "2026-12-10T00:00:00Z", True, background_writes_refused=bad)


def place(path: tuple[int, ...] | None, url: str, shown: dict[int, str] | None = None, error: bool = False) -> Any:
    return FramePlace(path, url, error, shown or {})


def test_the_frame_plan_takes_frames_in_document_order_each_before_the_frames_inside_it() -> None:
    top = place((), "https://a.example/", {0: "https://b.example/1", 1: "https://c.example/2"})
    children = {
        "B": (place((0,), "https://b.example/1", {0: "https://d.example/3"}), "https://b.example"),
        "C": (place((1,), "https://c.example/2"), "https://c.example"),
        "D": (place((0, 0), "about:srcdoc"), "https://b.example"),
    }
    plan = _plan_frames("https://a.example/", top, children)
    assert plan.reads == [
        ("B", "https://b.example/1", False),
        ("D", "https://b.example/1", True),
        ("C", "https://c.example/2", False),
    ]
    assert (plan.unread, plan.not_loaded) == ([], [])


def test_the_frame_plan_names_what_it_cannot_read_and_counts_what_did_not_load() -> None:
    top = place((), "https://a.example/", {0: "https://refused.example/x", 1: "https://gone.example/y", 2: ""})
    children = {
        "E": (place((0,), "chrome-error://chromewebdata/", error=True), "chrome-error://chromewebdata"),
        "H": (place((5,), "https://hidden.example/"), "https://hidden.example"),
        "S": (place(None, "https://shadowed.example/"), "https://shadowed.example"),
        "F": (None, "https://failed.example"),
    }
    plan = _plan_frames("https://a.example/", top, children)
    assert plan.reads == []
    assert plan.not_loaded == ["https://refused.example"]
    assert plan.unread == [
        "https://shadowed.example",
        "https://failed.example",
        "https://gone.example",
        "https://a.example",
    ]


def test_two_frames_placed_at_one_path_are_both_named_and_neither_is_read() -> None:
    """Frames reordered between their placements can claim the same place; which one the page shows there cannot be
    told, so both are named rather than one being read and the other lost."""
    top = place((), "https://a.example/", {0: "https://one.example/x"})
    children = {
        "A": (place((0,), "https://one.example/x"), "https://one.example"),
        "B": (place((0,), "https://two.example/y"), "https://two.example"),
        "C": (place((0, 0), "https://inner.example/z"), "https://inner.example"),
    }
    plan = _plan_frames("https://a.example/", top, children)
    assert plan.reads == []
    assert set(plan.unread) == {"https://one.example", "https://two.example", "https://inner.example"}


async def test_a_frame_whose_extraction_hangs_is_named_and_leaves_the_observation_time_to_answer() -> None:
    """Frames are read before an earlier deadline of their own, so a frame that never answers is named by origin
    and the page's own observation still answers, well before the call's deadline."""
    controller, browser = await attached()
    page = await first_page(controller, browser)
    framed = "https://frames.test:8443/framed"
    page.frames = [page.main_frame, FakeFrame(framed)]
    page.frame_contexts = [
        {"id": 1, "origin": "https://allowed.test", "auxData": {"isDefault": True, "frameId": "MAIN"}},
        {"id": 2, "origin": "https://frames.test:8443", "auxData": {"isDefault": True, "frameId": "CHILD"}},
    ]
    page.frame_worlds = {"MAIN": 7, "CHILD": 8}
    page.frame_places = {
        7: {"path": [], "url": page.url, "error": False, "shown": [{"index": 0, "src": framed}]},
        8: {"path": [0], "url": framed, "error": False, "shown": []},
    }
    page.hanging_worlds = {8}
    started = time.monotonic()
    result = await controller.observe(observation(), execution(seconds=3))
    took = time.monotonic() - started

    assert (result.outcome, codes(result)) == ("partial", ["unsupported_capability"])
    assert result.issues[0].message == UNREAD_FRAMES_MESSAGE.format(origins="https://frames.test:8443")
    assert result.value is not None
    assert result.value.text == "One\nNext\nGo"
    assert took < 2.8


async def test_navigate_reports_a_no_store_document_response() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 200
    page.response_lines = [("Cache-Control", "private"), ("cache-control", "No-Store")]
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.no_store is True


async def test_navigate_without_no_store_reports_false() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 200
    page.response_headers = {"cache-control": "max-age=60"}
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.no_store is False


async def test_unreadable_headers_report_no_no_store() -> None:
    response = FakeResponse(200, {"cache-control": "no-store"})
    response.lines = None
    assert await controller_module._document_headers(response, 0.5) == ((), False, True)


@pytest.mark.parametrize(
    "lines",
    [
        [("Cache-Control", "max-age=60"), ("cache-control", "PRIVATE")],
        [("Set-Cookie", "a=b")],
        [("Cache-Control", "x" * 1025)],
    ],
)
async def test_navigate_reports_a_document_response_private_to_its_visitor(lines: list[tuple[str, str]]) -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 200
    page.response_lines = lines
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.private_response is True


async def test_navigate_with_a_public_document_response_reports_not_private() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 200
    page.response_headers = {"cache-control": "max-age=60, public"}
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.private_response is False


async def test_navigate_with_a_cookie_on_a_public_document_response_reports_not_private() -> None:
    controller, browser = await attached()
    page = await first_page(controller, browser)
    page.status = 200
    page.response_lines = [("Cache-Control", "public, max-age=86400"), ("Set-Cookie", "__cf_bm=a")]
    result = await controller.navigate(Navigation("h1", f"{ALLOWED}/a", "load"), execution())
    assert result.value is not None
    assert result.value.private_response is False


async def test_no_document_response_reports_private() -> None:
    assert await controller_module._document_headers(None, 0.5) == ((), False, True)


class _Answered:
    """A document response as the controller reads one: its address and status."""

    def __init__(self, url: str, status: int) -> None:
        self.url = url
        self.status = status


def _hops(urls: list[str], *documents: _Answered) -> controller_module._Hops:
    hops = controller_module._Hops(urls=list(urls))
    hops.documents.extend(documents)
    return hops


def test_a_failed_navigation_s_error_response_is_the_one_that_answered_its_last_request() -> None:
    missing = _Answered("https://a.test/missing", 404)
    found = controller_module._error_without_body(_hops(["https://a.test/missing"], missing), "https://a.test/missing")
    assert found is missing
    after_redirect = controller_module._error_without_body(
        _hops(["https://a.test/old", "https://a.test/missing#part"], _Answered("https://a.test/old", 302), missing),
        "https://a.test/old",
    )
    assert after_redirect is missing


@pytest.mark.parametrize(
    ("urls", "documents"),
    [
        (["https://a.test/page"], []),
        (["https://a.test/page"], [_Answered("https://a.test/page", 200)]),
        (["https://a.test/page"], [_Answered("https://a.test/page", 302)]),
        (["https://a.test/page", "https://b.test/next"], [_Answered("https://a.test/page", 503)]),
        (["https://a.test/page"], [_Answered("https://a.test/page", 600)]),
        (["https://a.test/page"], [_Answered("https://a.test/page", True)]),
        (["https://a.test/page"], [_Answered("chrome-error://chromewebdata/", 404)]),
    ],
)
def test_a_failed_navigation_without_an_error_response_to_its_last_request_has_none(
    urls: list[str], documents: list[_Answered]
) -> None:
    assert controller_module._error_without_body(_hops(urls, *documents), urls[0]) is None
