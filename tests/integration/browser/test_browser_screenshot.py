"""Screenshots of a page state over the real confined Chromium (gate R-G09: T-394).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``), in the lab of ``test_browser_provider``.
A page is loaded through ``PlaywrightController.navigate`` and observed, and
each screenshot is taken through ``PlaywrightController.screenshot`` with
resources that keep what is staged, so its PNG's size and digest can be read.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from test_browser_interact import LOGIN, LOGIN_PAGE, Browsing, browse
from test_browser_provider import FIXED, OTHER, Lab, execution, in_lab, lifecycle, open_session

from grenslan.browser.controller import CUT_MESSAGE, LOGIN_SCREENSHOT_MESSAGE
from grenslan.providers.contract import (
    BrowserProfile,
    Element,
    FillLogin,
    Navigation,
    Observation,
    ObservationRequest,
    ProviderResult,
    Region,
    Screenshot,
    ScreenshotRequest,
)

from browser_fixtures import CollectingResources, HostedSide, png_size

pytestmark = [pytest.mark.browser, pytest.mark.gate("R-G09")]

# The page counts its own scroll and resize events in its title, so a screenshot that moved it would show.
PAGE = (
    b"<!doctype html><title>scrolls=0 resizes=0</title><style>body{margin:0}</style><body>"
    b'<div style="height:3000px"></div>'
    b'<button style="position:absolute;left:40px;top:1500px;width:120px;height:40px;border:0">Shot</button>'
    b'<button style="position:absolute;left:0;top:200px;width:100px;height:30px;border:0;'
    b'transform:translateX(-50px)">Off</button>'
    b"<script>let s=0,r=0;const show=()=>{document.title='scrolls='+s+' resizes='+r};"
    b"addEventListener('scroll',()=>{s++;show()},true);addEventListener('resize',()=>{r++;show()});</script>"
)
# The same page in two colors, red above 1000 CSS pixels and blue below, so where a capture was taken shows.
BANDED = PAGE.replace(
    b"<style>body{margin:0}</style>",
    b"<style>body{margin:0;background:linear-gradient(#f00 0 1000px,#00f 1000px)}</style>",
)
# A page without a doctype, which the browser lays out in quirks mode, three viewports tall.
QUIRKS = (
    b"<html><head><title>quirks</title></head><body style='margin:0'><div style='height:3000px'></div></body></html>"
)
# A page without scripts, so nothing in it changes when the viewport is enlarged. Its Edge button reaches 40 CSS
# pixels past the right edge inside a box that clips it, so the page is no wider than the viewport.
STILL = (
    b"<!doctype html><title>still</title><style>body{margin:0}</style><body><div style='height:3000px'></div>"
    b'<button style="position:absolute;left:40px;top:1500px;width:120px;height:40px;border:0">Shot</button>'
    b'<div style="position:absolute;left:0;top:200px;width:100%;height:30px;overflow:hidden">'
    b'<button style="position:absolute;right:-40px;top:0;width:100px;height:30px;border:0">Edge</button></div>'
)
TALL = b"<!doctype html><title>tall</title><style>body{margin:0}</style><body><div style='height:30000px'></div>"


@dataclasses.dataclass
class Shooting:
    lab: Lab
    controller: HostedSide
    handle: str
    observation: Observation
    page_state: str = ""

    def __post_init__(self) -> None:
        self.page_state = self.page_state or self.observation.page.page_state

    def element(self, name: str) -> Element:
        found = [element for element in self.observation.elements if element.name == name]
        assert found, f"no element named {name!r}"
        return found[0]

    async def shoot(
        self,
        target: Any,
        *,
        region: Region | None = None,
        element: str | None = None,
        page_state: str | None = None,
    ) -> tuple[ProviderResult[Screenshot], list[tuple[str, bytes]]]:
        resources = CollectingResources()
        request = ScreenshotRequest(self.handle, page_state or self.page_state, target, region, element)
        result = await self.controller.screenshot(request, dataclasses.replace(execution(), resources=resources))
        if result.value is not None:
            self.page_state = result.value.page.page_state
        return result, resources.staged

    async def evaluate(self, script: str) -> Any:
        return await self.controller._pages[self.handle].evaluate(script)


def shooting(body: bytes, scenario: Callable[[Shooting], Awaitable[Any]], profile: BrowserProfile = OTHER) -> Any:
    """Load ``body`` in a new session with ``profile``, observe it, and run ``scenario`` on it."""

    async def run(lab: Lab) -> Any:
        provider, _, controller = lab.hosted_provider([profile])
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, profile)
            loaded = await controller.navigate(Navigation(session.handle, lab.page("/shot", body), "load"), execution())
            assert loaded.value is not None, loaded.issues
            observed = await controller.observe(ObservationRequest(session.handle, ("elements",), 16000), execution())
            assert observed.value is not None, observed.issues
            return await scenario(Shooting(lab, controller, session.handle, observed.value))
        finally:
            await provider.shutdown(lifecycle())

    return in_lab(run)


def image_of(result: ProviderResult[Screenshot], staged: list[tuple[str, bytes]]) -> bytes:
    assert result.value is not None, result.issues
    ((media_type, data),) = staged
    assert media_type == "image/png"
    assert result.value.image.sha256 == hashlib.sha256(data).hexdigest()
    assert result.value.image.size_bytes == len(data)
    return data


@pytest.mark.gate("R-G06")
def test_a_viewport_screenshot_is_the_viewport() -> None:
    async def scenario(s: Shooting) -> Any:
        size = await s.evaluate("[document.documentElement.clientWidth, document.documentElement.clientHeight]")
        return size, await s.shoot("viewport"), s.observation.page.page_state

    size, (result, staged), page_state = shooting(PAGE, scenario)
    assert result.outcome == "completed", result.issues
    assert png_size(image_of(result, staged)) == tuple(size)
    assert result.value is not None
    assert result.value.page.page_state == page_state


def test_a_full_page_screenshot_over_the_limits_is_clipped_and_partial() -> None:
    async def scenario(s: Shooting) -> Any:
        return await s.evaluate("document.documentElement.scrollWidth"), await s.shoot("full_page")

    width, (result, staged) = shooting(TALL, scenario)
    assert result.outcome == "partial"
    assert [issue.code for issue in result.issues] == ["resource_limit"]
    # The lab's limits: each side at most 16 384 device pixels, and at most 10 000 000 pixels in all.
    assert png_size(image_of(result, staged)) == (width, min(16384, 10_000_000 // width))


@pytest.mark.gate("R-G06")
def test_a_region_in_each_coordinate_space_has_its_size() -> None:
    async def scenario(s: Shooting) -> Any:
        page = await s.evaluate("[document.documentElement.scrollWidth, document.documentElement.scrollHeight]")
        points = await s.shoot("region", region=Region("points", 10, 10, 100, 50))
        pixels = await s.shoot("region", region=Region("pixels", 20, 20, 200, 100))
        normalized = await s.shoot("region", region=Region("normalized", 0, 0, 0.25, 0.01))
        return page, points, pixels, normalized

    page, points, pixels, normalized = shooting(PAGE, scenario, FIXED)
    scale = FIXED.device_scale_factor
    assert scale is not None
    assert png_size(image_of(*points)) == (100 * scale, 50 * scale)
    assert png_size(image_of(*pixels)) == (200, 100)
    expected = (-(-page[0] * 25 // 100) * scale, -(-page[1] // 100) * scale)
    assert png_size(image_of(*normalized)) == expected
    for result, _ in (points, pixels, normalized):
        assert result.outcome == "completed", result.issues


def test_a_region_outside_the_page_is_invalid() -> None:
    async def scenario(s: Shooting) -> Any:
        return await s.shoot("region", region=Region("normalized", 1.0, 0, 0.5, 0.5))

    result, staged = shooting(PAGE, scenario)
    assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["invalid_request"])
    assert staged == []


@pytest.mark.gate("R-G06")
def test_an_element_screenshot_is_the_elements_box() -> None:
    async def scenario(s: Shooting) -> Any:
        return await s.shoot("element", element=s.element("Shot").handle)

    result, staged = shooting(PAGE, scenario)
    assert result.outcome == "completed", result.issues
    assert png_size(image_of(result, staged)) == (120, 40)


def test_an_element_partly_off_the_page_is_cut_and_partial() -> None:
    async def scenario(s: Shooting) -> Any:
        return await s.shoot("element", element=s.element("Off").handle)

    result, staged = shooting(PAGE, scenario)
    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("resource_limit", CUT_MESSAGE.format(target="element", width=50, height=30, x=0, y=200))
    ]
    assert png_size(image_of(result, staged)) == (50, 30)


def test_no_target_scrolls_the_page() -> None:
    async def scenario(s: Shooting) -> Any:
        results = [
            await s.shoot("viewport"),
            await s.shoot("element", element=s.element("Shot").handle),
            await s.shoot("region", region=Region("points", 0, 2000, 300, 300)),
            await s.shoot("full_page"),
        ]
        return results, await s.evaluate("[document.title, scrollX, scrollY]")

    results, state = shooting(PAGE, scenario)
    for result, _ in results:
        assert result.value is not None, result.issues
    # The capture enlarges the viewport, which the page may notice as resize events; it never scrolls.
    title, scroll_x, scroll_y = state
    assert title.startswith("scrolls=0 ")
    assert (scroll_x, scroll_y) == (0, 0)


def test_a_viewport_screenshot_of_a_page_without_a_doctype_is_the_viewport() -> None:
    async def scenario(s: Shooting) -> Any:
        size = await s.evaluate("[innerWidth, innerHeight, document.scrollingElement.clientHeight]")
        return size, await s.shoot("viewport")

    (_, inner_height, client_height), (result, staged) = shooting(QUIRKS, scenario)
    assert result.outcome == "completed", result.issues
    height = png_size(image_of(result, staged))[1]
    assert height == client_height
    assert height <= inner_height


def test_a_scrolled_page_is_captured_where_it_is_and_stays_there() -> None:
    async def scenario(s: Shooting) -> Any:
        await s.evaluate("scrollTo(0, 1000)")
        # The scroll event arrives with the next frame; the counter is read after it.
        await s.evaluate("new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")
        viewport = await s.evaluate(
            "[scrollX, scrollY, document.scrollingElement.clientWidth, document.scrollingElement.clientHeight]"
        )
        before = await s.evaluate("document.title")
        _, _, width, height = viewport
        in_view = [
            await s.shoot("viewport"),
            await s.shoot("region", region=Region("points", 0, 1000, width, height)),
            await s.shoot("element", element=s.element("Shot").handle),
        ]
        between = await s.evaluate("[document.title, scrollX, scrollY]")
        beyond = [
            await s.shoot("region", region=Region("points", 0, 0, width, height)),
            await s.shoot("full_page"),
        ]
        after = await s.evaluate("[document.title, scrollX, scrollY]")
        return viewport, before, in_view, between, beyond, after

    viewport, before, in_view, between, beyond, after = shooting(BANDED, scenario)
    assert viewport[:2] == [0, 1000]
    here, at_scroll, _ = [image_of(*shot) for shot in in_view]
    at_top = image_of(*beyond[0])
    assert here == at_scroll
    assert here != at_top
    # A capture inside the viewport neither scrolls nor resizes the page.
    assert between == [before, 0, 1000]
    # A capture beyond the viewport enlarges it, which the page may see as resize events; it never scrolls.
    assert beyond[1][0].value is not None, beyond[1][0].issues
    title, scroll_x, scroll_y = after
    assert title.startswith(before.split(" ")[0] + " ")
    assert (scroll_x, scroll_y) == (0, 1000)


def test_a_page_that_reacts_to_the_enlarged_viewport_moves_to_a_new_page_state() -> None:
    async def scenario(s: Shooting) -> Any:
        observed = s.page_state
        button = s.element("Shot").handle
        inside = await s.shoot("viewport")
        beyond = await s.shoot("full_page")
        old_element = await s.shoot("element", element=button)
        older = await s.shoot("viewport", page_state=observed)
        return observed, inside, beyond, old_element, older

    observed, inside, beyond, old_element, older = shooting(PAGE, scenario)
    assert inside[0].value is not None, inside[0].issues
    assert inside[0].value.page.page_state == observed
    # PAGE writes its resize count into its title, so the enlarged viewport changes it.
    assert beyond[0].value is not None, beyond[0].issues
    assert beyond[0].value.page.page_state != observed
    assert image_of(*beyond)
    for result, staged in (old_element, older):
        assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["stale_handle"])
        assert staged == []


def test_a_page_that_does_not_react_keeps_its_page_state_and_elements() -> None:
    async def scenario(s: Shooting) -> Any:
        observed = s.page_state
        shots = [
            await s.shoot("full_page"),
            await s.shoot("region", region=Region("points", 0, 2000, 300, 300)),
            await s.shoot("element", element=s.element("Shot").handle),
        ]
        return observed, shots

    observed, shots = shooting(STILL, scenario)
    for result, staged in shots:
        assert result.value is not None, result.issues
        assert result.value.page.page_state == observed
        assert image_of(result, staged)


def test_an_element_past_the_right_edge_is_cut_and_partial() -> None:
    async def scenario(s: Shooting) -> Any:
        width = await s.evaluate("document.scrollingElement.scrollWidth")
        return width, await s.shoot("element", element=s.element("Edge").handle)

    width, (result, staged) = shooting(STILL, scenario)
    assert result.outcome == "partial"
    assert [(issue.code, issue.message) for issue in result.issues] == [
        ("resource_limit", CUT_MESSAGE.format(target="element", width=60, height=30, x=width - 60, y=200))
    ]
    assert png_size(image_of(result, staged)) == (60, 30)


def test_a_pixels_region_is_captured_at_its_exact_size() -> None:
    async def scenario(s: Shooting) -> Any:
        return await s.shoot("region", region=Region("pixels", 21, 21, 201, 101))

    result, staged = shooting(STILL, scenario, FIXED)
    assert result.outcome == "completed", result.issues
    assert png_size(image_of(result, staged)) == (201, 101)


@pytest.mark.gate("R-G06")
def test_an_older_page_state_and_a_removed_element_are_stale() -> None:
    async def scenario(s: Shooting) -> Any:
        button = s.element("Shot").handle
        await s.evaluate("document.querySelectorAll('button')[0].remove()")
        removed = await s.shoot("element", element=button)
        older = await s.shoot("viewport", page_state="p0")
        return removed, older

    removed, older = shooting(PAGE, scenario)
    for result, staged in (removed, older):
        assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["stale_handle"])
        assert staged == []


def test_no_screenshot_is_taken_while_a_typed_login_is_on_the_page() -> None:
    async def scenario(b: Browsing) -> Any:
        await b.act(FillLogin(b.element("Username").handle, LOGIN.login_id, "username"), login=LOGIN)
        assert b.observation is not None
        resources = CollectingResources()
        request = ScreenshotRequest(b.handle, b.observation.page.page_state, "viewport")
        shot = await b.controller.screenshot(request, dataclasses.replace(execution(), resources=resources))
        return shot, resources.staged

    shot, staged = browse("/login", LOGIN_PAGE, scenario)
    assert [(issue.code, issue.message) for issue in shot.issues] == [
        ("unsupported_capability", LOGIN_SCREENSHOT_MESSAGE)
    ]
    assert shot.outcome == "failed"
    assert staged == []
