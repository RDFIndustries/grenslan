"""The Playwright controller gives each engine handle one context built from the session's profile.

These tests need no browser: a stand-in engine hands out a stand-in browser
that records the options it creates contexts with.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from typing import Any, cast

import pytest

from grenslan.browser.controller import (
    CONTROLLER_ID,
    IDENTITY_URL,
    SUPPORTED_ENGINES,
    SUPPORTED_PROFILE_PROPERTIES,
    PlaywrightController,
    context_options,
)
from grenslan.browser.engine import ChromiumEngine
from grenslan.browser.profiles import ObservedIdentity
from grenslan.providers.contract import (
    BrowserController,
    BrowserProfile,
    BrowserSessionRequest,
    EngineHandle,
    InteractionRequest,
    Navigation,
    ObservationRequest,
    ProviderExecutionContext,
    ProviderResult,
    ScreenshotRequest,
)

FULL = BrowserProfile(
    "full",
    "chromium",
    (1280, 800),
    screen=(1920, 1080),
    user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
    locale="de-DE",
    timezone="Europe/Berlin",
    device_scale_factor=2.0,
)
MINIMAL = BrowserProfile("minimal", "chromium", (800, 600))
HEADLESS_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/141.0.0.0 Safari/537.36"
)
CONTEXT = cast(ProviderExecutionContext, None)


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


class FakeRoute:
    def __init__(self) -> None:
        self.fulfilled: list[dict[str, Any]] = []

    async def fulfill(self, **response: Any) -> None:
        self.fulfilled.append(response)


class FakeContext:
    def __init__(self, hint_result: object) -> None:
        self.hint_result = hint_result
        self.closed: list[str] = []
        self.pages: list[FakePage] = []

    async def new_page(self) -> FakePage:
        page = FakePage(self.hint_result, self.closed)
        self.pages.append(page)
        return page

    async def close(self) -> None:
        self.closed.append("context")


class FakeBrowser:
    def __init__(self, hint_result: object = None, failure: Exception | None = None) -> None:
        self.hint_result = hint_result
        self.failure = failure
        self.options: list[dict[str, Any]] = []
        self.contexts: list[FakeContext] = []

    async def new_context(self, **options: Any) -> FakeContext:
        if self.failure is not None:
            raise self.failure
        self.options.append(options)
        created = FakeContext(self.hint_result)
        self.contexts.append(created)
        return created


class FakeEngine:
    def __init__(self, **browsers: FakeBrowser) -> None:
        self.browsers = browsers

    def browser(self, handle: str) -> FakeBrowser:
        return self.browsers[handle]


def controller_for(**browsers: FakeBrowser) -> PlaywrightController:
    return PlaywrightController(cast(ChromiumEngine, FakeEngine(**browsers)))


def request(profile: BrowserProfile = MINIMAL) -> BrowserSessionRequest:
    return BrowserSessionRequest(profile, lifetime_ms=1000, transient=True)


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
    )
    controller: BrowserController = controller_for()
    assert controller is not None


def test_context_options_carry_exactly_the_profile_s_set_properties() -> None:
    assert context_options(FULL) == {
        "viewport": {"width": 1280, "height": 800},
        "accept_downloads": False,
        "screen": {"width": 1920, "height": 1080},
        "device_scale_factor": 2.0,
        "user_agent": FULL.user_agent,
        "locale": "de-DE",
        "timezone_id": "Europe/Berlin",
    }
    assert context_options(MINIMAL) == {"viewport": {"width": 800, "height": 600}, "accept_downloads": False}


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


async def test_identity_reads_the_client_hints_of_a_real_page_and_closes_it() -> None:
    hints: dict[str, Any] = {
        "ua": HEADLESS_UA,
        "data": {
            "brands": [{"brand": "HeadlessChrome", "version": "141"}, {"brand": "Not;A=Brand", "version": "99"}],
            "platform": "Linux",
            "mobile": False,
        },
    }
    browser = FakeBrowser(hints)
    controller = controller_for(h1=browser)
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)

    observed = await controller.identity("h1")

    assert observed == ObservedIdentity(
        user_agent=hints["ua"],
        brands=(("HeadlessChrome", "141"), ("Not;A=Brand", "99")),
        platform="Linux",
        mobile=False,
    )
    page = browser.contexts[0].pages[0]
    # navigator.userAgentData exists only in a secure context, so the page is an https one served by the browser.
    assert page.routes == [IDENTITY_URL]
    assert page.visited == [IDENTITY_URL]
    assert IDENTITY_URL.startswith("https://")
    assert IDENTITY_URL.split("/")[2].endswith(".invalid")
    fulfilled = FakeRoute()
    await page.handlers[0](fulfilled)
    assert fulfilled.fulfilled[0]["status"] == 200
    assert fulfilled.fulfilled[0]["content_type"] == "text/html"
    assert page.closed == ["page"]


async def test_identity_without_client_hints_reports_nothing_rather_than_inventing_values() -> None:
    browser = FakeBrowser({"ua": "Mozilla/5.0 test", "data": None})
    controller = controller_for(h1=browser)
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    assert await controller.identity("h1") == ObservedIdentity("Mozilla/5.0 test", (), "", False)


async def test_identity_closes_the_page_when_the_evaluation_fails() -> None:
    browser = FakeBrowser(RuntimeError("boom"))
    controller = controller_for(h1=browser)
    await controller.attach(EngineHandle("h1"), request(), CONTEXT)
    with pytest.raises(RuntimeError):
        await controller.identity("h1")
    assert browser.contexts[0].pages[0].closed == ["page"]


async def test_unimplemented_operations_report_unsupported_capability() -> None:
    controller = controller_for()
    results: list[ProviderResult[Any]] = [
        await controller.navigate(Navigation("h1", "https://example.test/", "load"), CONTEXT),
        await controller.observe(cast(ObservationRequest, object()), CONTEXT),
        await controller.interact(cast(InteractionRequest, object()), CONTEXT),
        await controller.screenshot(cast(ScreenshotRequest, object()), CONTEXT),
    ]
    for name, result in zip(["navigate", "observe", "interact", "screenshot"], results, strict=True):
        assert (result.outcome, result.value) == ("failed", None)
        assert [i.code for i in result.issues] == ["unsupported_capability"]
        assert result.issues[0].message == f"{name} is not implemented by this controller"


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
