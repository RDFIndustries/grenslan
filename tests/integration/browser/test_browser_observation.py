"""Observation of a browser session's page over the real confined Chromium (gates R-G06 and R-G07).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``). Each runs in the lab of
``test_browser_provider``: a private user and network namespace with an HTTPS
fixture at ``allowed.test:8443`` and a sentinel at a private address that must
stay untouched. A session is opened through ``BrowserProvider``, its page loaded
through ``PlaywrightController.navigate`` and then read through
``PlaywrightController.observe``.

The extraction runs in an isolated JavaScript world of the main frame, so a
page that replaces the built-ins it calls is still read correctly; a page that
blocks its own main thread is cut off by the deadline.
"""

from __future__ import annotations

import asyncio
import dataclasses
import resource
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from retrieval_fixtures import limits
from test_browser_provider import FIXED, Lab, execution, in_lab, lifecycle, open_session

from grenslan.browser.controller import (
    ADDRESS_TOO_LONG_MESSAGE,
    DOM_LIMIT_MESSAGE,
    SHADOW_UNREAD_MESSAGE,
    UNOBSERVED_MESSAGE,
)
from grenslan.browser.observation import ELEMENT_PROPERTY, OPEN_SHADOW_SEARCH_MAX_NODES, ROLE_ACTIONS
from grenslan.providers.contract import (
    BrowserProfile,
    Navigation,
    Observation,
    ObservationRequest,
    StagedResource,
)
from grenslan.search.urls import MAX_URL_CHARS
from grenslan.service.artifacts import ArtifactSettings, ArtifactStore
from grenslan.service.browser_capture import CaptureStaging
from grenslan.service.budget import ByteBudget
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

from browser_fixtures import CollectingResources, browser_connected, png_size, renderer_crashed

pytestmark = pytest.mark.browser

EVERYTHING: tuple[Any, ...] = ("text", "headings", "links", "elements")
SHORT_DEADLINE_S = 3.0
# A profile whose device pixels are CSS pixels, so a screenshot's size is its clip's.
UNSCALED = BrowserProfile("unscaled", "chromium", (1280, 720))
PASSWORD = "hunter2-secret"  # noqa: S105 - a fixture value the observation must never show
# What an observation of a page without frames or an open shadow root answers when nothing else is wrong: closed
# shadow roots cannot be located with bounded CDP replies, so whether the page has any is undetermined. The provider
# reports that only as the observation's ``shadow_roots_undetermined``, not as an issue (PC-067).
UNDETERMINED: tuple[str, list[str], bool] = ("completed", [], True)
# Reads a listed element's tag name through its wrapper, in the isolated world, as a later action reaches it.
LOCAL_NAME = f"function () {{ return this.{ELEMENT_PROPERTY}.localName; }}"
HREF = f"function () {{ return this.{ELEMENT_PROPERTY}.getAttribute('href'); }}"


async def through_wrappers(controller: Any, handle: str, function: str) -> list[object]:
    """What ``function`` answers for each current element handle of ``handle``, called on the element's wrapper in
    the CDP session that holds it."""
    cdp = controller._element_sessions[handle]
    answers: list[object] = []
    for wrapper in controller._elements[handle].values():
        answer = await cdp.send(
            "Runtime.callFunctionOn", {"functionDeclaration": function, "objectId": wrapper, "returnByValue": True}
        )
        answers.append(answer["result"].get("value"))
    return answers


async def observe(
    lab: Lab,
    body: bytes,
    *,
    seconds: float | None = None,
    again_after: float | None = None,
    include: tuple[Any, ...] = EVERYTHING,
    max_screenshot_pixels: int = 10_000_000,
    profile: BrowserProfile = FIXED,
    resources_for: Callable[[Any], CollectingResources] | None = None,
) -> dict[str, Any]:
    """Open a session, load ``body`` and observe it, a second time after ``again_after`` seconds if given."""
    provider, _, controller = lab.provider([profile], max_screenshot_pixels=max_screenshot_pixels)
    try:
        started = await provider.initialize(lifecycle())
        assert started.outcome == "completed", started.issues
        session = await open_session(provider, profile)
        loaded = await controller.navigate(Navigation(session.handle, lab.page("/observed", body), "load"), execution())
        assert loaded.value is not None, loaded.issues
        request = ObservationRequest(session.handle, include, 16000)
        page = controller._pages[session.handle]
        resources = CollectingResources() if resources_for is None else resources_for(page)
        context = dataclasses.replace(execution(), resources=resources)
        if seconds is not None:
            context = dataclasses.replace(context, deadline_monotonic=time.monotonic() + seconds)
        begun = time.monotonic()
        result = await controller.observe(request, context)
        elapsed = time.monotonic() - begun
        observed: dict[str, Any] = {
            "outcome": result.outcome,
            "codes": [issue.code for issue in result.issues],
            "messages": [issue.message for issue in result.issues],
            "undetermined": None if result.value is None else result.value.shadow_roots_undetermined,
            "observation": result.value,
            "seconds": elapsed,
            "staged": resources.staged,
            "content": (await page.content()).encode() if "dom" in include else None,
            "elements": dict(controller._elements.get(session.handle, {})),
            "local_names": await through_wrappers(controller, session.handle, LOCAL_NAME)
            if controller._elements.get(session.handle)
            else [],
        }
        if again_after is not None:
            await asyncio.sleep(again_after)
            later = await controller.observe(request, execution())
            observed["later"] = later.value
            observed["later_elements"] = dict(controller._elements.get(session.handle, {}))
        return observed
    finally:
        await provider.shutdown(lifecycle())


def elements_of(observation: Observation) -> list[tuple[str | None, str | None, str | None, tuple[str, ...]]]:
    return [(element.role, element.name, element.text, element.actions) for element in observation.elements]


@pytest.mark.gate("R-G06")
def test_observe_returns_title_text_headings_links_and_elements() -> None:
    body = (
        b'<!doctype html><title>obs</title><body><h1>One</h1><h3>Three</h3><a href="/next">Next</a>'
        b'<button>Go</button><input aria-label="Query" type="search">'
        b'<select aria-label="Pick"><option>a</option></select></body>'
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        observed = await observe(lab, body)
        observed["next"] = lab.page("/next")
        return observed

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"], result["undetermined"]) == ("completed", [], True)
    observation: Observation = result["observation"]
    assert observation.page.complete is True
    assert observation.page.title == "obs"
    assert observation.text is not None
    assert "One" in observation.text
    assert [(heading.level, heading.title) for heading in observation.headings] == [(1, "One"), (3, "Three")]
    assert [(link.original_url, link.resolved_url, link.anchor_text) for link in observation.links] == [
        ("/next", result["next"], "Next")
    ]
    roles = {element.role or "": element for element in observation.elements}
    assert set(roles) == {"button", "searchbox", "combobox", "link"}
    for role, element in roles.items():
        assert element.actions == ROLE_ACTIONS[role]
    assert (roles["searchbox"].name, roles["combobox"].name, roles["button"].name) == ("Query", "Pick", "Go")
    # Each listed element has a handle of this page state, kept by the controller as the remote object ID of the
    # element's wrapper, through which the element is reached in the isolated world.
    handles = [element.handle for element in observation.elements]
    assert set(result["elements"]) == set(handles)
    assert all(handle.startswith(f"{observation.page.page_state}:") for handle in handles)
    assert all(isinstance(wrapper, str) and wrapper for wrapper in result["elements"].values())
    assert result["local_names"] == ["a", "button", "input", "select"]


@pytest.mark.gate("R-G06")
def test_hidden_and_disabled_elements_are_skipped() -> None:
    body = (
        b"<!doctype html><title>hidden</title><body>"
        b'<button style="display:none">None</button><button style="visibility:hidden">Invisible</button>'
        b'<div aria-hidden="true"><button>AriaHidden</button></div><button disabled>Disabled</button>'
        b'<button aria-disabled="true">AriaDisabled</button><fieldset disabled><button>InFieldset</button></fieldset>'
        b"<button>Shown</button></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body)

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    assert [element.name for element in result["observation"].elements] == ["Shown"]


@pytest.mark.gate("R-G06")
def test_password_fields_never_show_a_value() -> None:
    body = (
        b'<!doctype html><title>login</title><body><input type="password" id="pw" aria-label="Password">'
        b"<script>document.getElementById('pw').value = '" + PASSWORD.encode() + b"';</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body)

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    observation = result["observation"]
    assert PASSWORD not in repr(observation)
    assert elements_of(observation) == [("textbox", "Password", None, ("press",))]


@pytest.mark.gate("R-G06")
def test_a_page_with_an_iframe_is_partially_observed() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.page("/inner", b"<!doctype html><title>inner</title><body><button>Inside</button></body>")
        return await observe(
            lab, b'<!doctype html><title>outer</title><body><p>Outer</p><iframe src="/inner"></iframe></body>'
        )

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("partial", ["unsupported_capability"])
    assert result["messages"] == [UNOBSERVED_MESSAGE]
    observation = result["observation"]
    assert observation.page.complete is False
    assert "Outer" in observation.text
    assert "Inside" not in repr(observation)


@pytest.mark.gate("R-G06")
def test_a_closed_shadow_root_is_reported_undetermined() -> None:
    """A closed shadow root is invisible to the extraction and is never located over CDP, so the page answers
    partial, with whether it has content in shadow roots undetermined, and its content never appears."""
    body = (
        b'<!doctype html><title>shadow</title><body><p>Light</p><div id="host"></div><script>'
        b"document.getElementById('host').attachShadow({mode: 'closed'}).innerHTML = '<button>Hidden away</button>';"
        b"</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body)

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"], result["undetermined"]) == ("completed", [], True)
    assert result["observation"].page.complete is True
    assert "Light" in result["observation"].text
    assert "Hidden away" not in repr(result["observation"])


# The parser makes the doctype, html, head, title and its text, body, and the script and its text. The search visits
# the document's children (the doctype, html), then html's (head, body), then body's (the script, then what the
# script appends) before head's, so the host it appends after ``comments`` comments is the search's
# (comments + 6)th node. The host's open shadow root holds a button the observation must not show.
OPEN_ROOT_PAGE = """<!doctype html><title>open</title><body><script>
for (let i = 0; i < {comments}; i++) document.body.appendChild(document.createComment(""));
const host = document.createElement("div");
document.body.appendChild(host);
host.attachShadow({{mode: "open"}}).innerHTML = "<button>Hidden away</button>";
</script></body>"""
NODES_BEFORE_THE_HOST = 5


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize(
    ("comments", "read", "unread"),
    [
        (0, True, False),
        (OPEN_SHADOW_SEARCH_MAX_NODES - NODES_BEFORE_THE_HOST - 1, True, True),
        (OPEN_SHADOW_SEARCH_MAX_NODES - NODES_BEFORE_THE_HOST, False, False),
        (1_000_000, False, False),
    ],
    ids=["first", "at_the_search_bound", "one_node_past_the_bound", "a_million_nodes_past"],
)
def test_an_open_shadow_root_within_the_search_bound_is_read(comments: int, read: bool, unread: bool) -> None:
    """An open shadow root found within ``OPEN_SHADOW_SEARCH_MAX_NODES`` nodes is read as part of the page, and its
    elements are not listed; when the page has more nodes than the search visited, more open shadow content may lie
    beyond it, which is an issue. A host that is the next node past the bound, or far past it, is not found, and the
    page is reported undetermined, as a fact rather than an issue."""
    body = OPEN_ROOT_PAGE.format(comments=comments).encode()

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, include=("text", "elements"))

    result = in_lab(scenario)
    if unread:
        assert (result["outcome"], result["messages"]) == ("partial", [SHADOW_UNREAD_MESSAGE])
    else:
        assert (result["outcome"], result["codes"], result["undetermined"]) == UNDETERMINED
    assert ("Hidden away" in result["observation"].text) is read
    assert elements_of(result["observation"]) == []


def test_open_shadow_content_beyond_the_search_bound_is_reported_unread() -> None:
    """A page that has an open shadow root and more nodes than the search reads may hold more open shadow content
    the observation did not read; that is an issue, and the content that was found is still read."""
    body = (
        "<!doctype html><title>open</title><body><script>"
        'const host = document.createElement("div"); document.body.appendChild(host);'
        'host.attachShadow({mode: "open"}).innerHTML = "<p>Found first</p>";'
        f"for (let i = 0; i < {OPEN_SHADOW_SEARCH_MAX_NODES + 10}; i++)"
        ' document.body.appendChild(document.createComment(""));'
        "</script></body>"
    ).encode()

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, include=("text",))

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"]) == ("partial", [SHADOW_UNREAD_MESSAGE])
    assert "Found first" in result["observation"].text


async def page_inner_text(lab: Lab, body: bytes) -> tuple[dict[str, Any], str]:
    """``body`` observed, and the page's own ``document.body.innerText`` read from a second load of it."""
    observed = await observe(lab, body)
    provider, _, controller = lab.provider([FIXED])
    try:
        await provider.initialize(lifecycle())
        session = await open_session(provider, FIXED)
        await controller.navigate(Navigation(session.handle, lab.page("/again", body), "load"), execution())
        inner = await controller._pages[session.handle].evaluate("document.body.innerText")
    finally:
        await provider.shutdown(lifecycle())
    return observed, inner


def test_text_without_shadow_roots_is_the_page_s_inner_text() -> None:
    body = (
        b"<!doctype html><title>plain</title><body><h1>Title</h1><p>One <b>bold</b> line</p>"
        b"<ul><li>a</li><li>b</li></ul><table><tr><td>x</td><td>y</td></tr></table>"
        b'<a href="/next">Next</a><div style="display:none">gone</div></body>'
    )

    async def scenario(lab: Lab) -> tuple[dict[str, Any], str]:
        return await page_inner_text(lab, body)

    observed, inner = in_lab(scenario)
    assert observed["observation"].text == inner


SHADOW_PAGE = b"""<!doctype html><html lang="en"><title>shadow</title><body>
<p>Updated <x-time id="time"></x-time> by Ann</p>
<x-card id="card"><span>Slotted</span></x-card>
<x-style id="style"></x-style>
<x-nav id="nav"></x-nav>
<script>
time.attachShadow({mode: "open"}).innerHTML = "7 minutes ago";
card.attachShadow({mode: "open"}).innerHTML = "<div>Card: <slot></slot> end</div>";
style.attachShadow({mode: "open"}).innerHTML = "<style>:host { color: red }</style>";
nav.attachShadow({mode: "open"}).innerHTML =
  '<h2>Shadow heading</h2><a href="/shadow-link">Shadow link</a><button>Shadow button</button>';
</script></body>"""


def test_open_shadow_text_is_read_in_place_and_slotted_text_once() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, SHADOW_PAGE)

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("completed", [])
    text = result["observation"].text
    assert "Updated 7 minutes ago by Ann" in text
    assert "Card: Slotted end" in text
    assert text.count("Slotted") == 1
    assert "color" not in text


def test_headings_and_links_in_open_shadow_roots_are_read_and_elements_are_not() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, SHADOW_PAGE)

    observation = in_lab(scenario)["observation"]
    assert [heading.title for heading in observation.headings] == ["Shadow heading"]
    assert [link.original_url for link in observation.links] == ["/shadow-link"]
    assert "Shadow button" not in [element.name for element in observation.elements]


# 200 links, each with an id, a class list and a data attribute of 1 Mi characters. The browser keeps one copy of
# the value; a CDP reply that described each link by its id and class, or by its attributes, would carry it about
# a thousand times.
MEGABYTE_ATTRIBUTE_LINKS = b"""<!doctype html><title>large attributes</title><body><script>
const large = 'a'.repeat(1024 * 1024);
for (let index = 0; index < 200; index++) {
  const link = document.createElement('a');
  link.href = '/link-' + index; link.textContent = 'link ' + index;
  link.id = large; link.className = large; link.setAttribute('data-large', large);
  document.body.appendChild(link);
}
</script></body>"""
# The peak RSS of the service process may grow by less than this while those links are listed.
LISTED_PEAK_RSS_KIB = 32 * 1024


@pytest.mark.gate("R-G06")
def test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them() -> None:
    """A page of 200 links whose id, class list and a data attribute each hold 1 Mi characters is observed within a
    tenth of the deadline, with the peak RSS of the service process grown by less than ``LISTED_PEAK_RSS_KIB``.
    Each link's handle reaches its link through the wrapper; once a later observation replaces the page state,
    the session that held the earlier wrappers is released and detached, so they answer nothing, and a navigation
    drops the handles and their CDP session. The duration
    and the change in the peak RSS are printed for the record."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, _, controller = lab.provider([FIXED])
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            url = lab.page("/large-attributes", MEGABYTE_ATTRIBUTE_LINKS)
            loaded = await controller.navigate(Navigation(session.handle, url, "load"), execution())
            assert loaded.outcome == "completed", loaded.issues
            request = ObservationRequest(session.handle, EVERYTHING, 16000)
            peak_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            began = time.monotonic()
            first = await controller.observe(request, execution())
            seconds = time.monotonic() - began
            peak_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            earlier = list(controller._elements[session.handle].values())
            holder = controller._element_sessions[session.handle]
            hrefs = await through_wrappers(controller, session.handle, HREF)
            second = await controller.observe(request, execution())
            # The replaced page state's wrappers are released in the background with the session that held them.
            await asyncio.gather(*controller._releases)
            replaced = controller._element_sessions[session.handle] is not holder
            stale: list[str] = []
            for wrapper in earlier[:3]:
                try:
                    call = {"functionDeclaration": HREF, "objectId": wrapper, "returnByValue": True}
                    await holder.send("Runtime.callFunctionOn", call)
                except Exception as error:  # noqa: BLE001 - the protocol error is what the test expects
                    stale.append(type(error).__name__)
            renavigated = await controller.navigate(Navigation(session.handle, lab.page("/small"), "load"), execution())
            return {
                "deadline": controller._navigation_timeout_s,
                "first": first,
                "second": second,
                "seconds": seconds,
                "peak_rss_kib_before": peak_before,
                "peak_rss_kib_change": peak_after - peak_before,
                "hrefs": hrefs,
                "stale": stale,
                "replaced": replaced,
                "renavigated": renavigated.outcome,
                "elements_after_navigation": dict(controller._elements.get(session.handle, {})),
                "kept_after_navigation": session.handle in controller._element_sessions,
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    print(
        f"200 links with 1 Mi-character id, class and attribute: observe {result['first'].outcome} in "
        f"{result['seconds']:.3f} s, peak RSS {result['peak_rss_kib_before']} KiB before, "
        f"change {result['peak_rss_kib_change']} KiB"
    )
    first, second = result["first"], result["second"]
    assert (first.outcome, [issue.message for issue in first.issues], first.value.shadow_roots_undetermined) == (
        UNDETERMINED
    )
    assert len(first.value.elements) == 200
    assert [element.name for element in first.value.elements] == [f"link {index}" for index in range(200)]
    assert result["seconds"] < result["deadline"] / 10, result["seconds"]
    assert result["peak_rss_kib_change"] < LISTED_PEAK_RSS_KIB, result["peak_rss_kib_change"]
    assert result["hrefs"] == [f"/link-{index}" for index in range(200)]
    assert len(second.value.elements) == 200
    # The session that held the earlier wrappers is detached, so a call through it is refused as closed.
    assert (result["replaced"], result["stale"]) == (True, ["TargetClosedError"] * 3)
    assert result["renavigated"] == "completed"
    assert (result["elements_after_navigation"], result["kept_after_navigation"]) == ({}, False)


@pytest.mark.gate("R-G06")
def test_a_wrapper_from_a_destroyed_world_reaches_no_element() -> None:
    """When the page replaces its own document after an observation, the isolated world that held the elements'
    wrappers is destroyed with it, so a kept handle reaches no element: it is stale."""
    body = b'<!doctype html><title>leaving</title><body><a href="/gone">Gone</a></body>'

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, _, controller = lab.provider([FIXED])
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            gone = lab.page("/gone")
            leaving = lab.page("/leaving", body)
            loaded = await controller.navigate(Navigation(session.handle, leaving, "load"), execution())
            assert loaded.outcome == "completed", loaded.issues
            observed = await controller.observe(ObservationRequest(session.handle, EVERYTHING, 16000), execution())
            before = await through_wrappers(controller, session.handle, HREF)
            page = controller._pages[session.handle]
            async with page.expect_navigation(url=gone):
                await page.evaluate("location.href = '/gone'")
            try:
                after: object = await through_wrappers(controller, session.handle, HREF)
            except Exception as error:  # noqa: BLE001 - the protocol error is what the test expects
                after = type(error).__name__
            undetermined = None if observed.value is None else observed.value.shadow_roots_undetermined
            return {"observed": (observed.outcome, undetermined), "before": before, "after": after}
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result == {"observed": ("completed", True), "before": ["/gone"], "after": "Error"}


@pytest.mark.gate("R-G06")
def test_a_page_whose_address_grew_to_sixty_four_mebi_characters_is_not_observed() -> None:
    """After a navigation, the page pushes an address of 64 Mi characters. The observation answers a failed
    retrieval within a tenth of the deadline, because the address is longer than ``MAX_URL_CHARS``; the message
    does not carry it and no element handle is kept. Navigating away from that address crashes the page's renderer:
    the page reports its ``crash`` event while the browser stays connected, and the session's next navigation
    answers that the browser was lost rather than waiting for its deadline. The address does reach the service
    through Playwright's own channel, which is a known limitation. The duration, the crash event and the browser's
    connection are printed for the record."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, _, controller = lab.provider([FIXED])
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            body = b"<!doctype html><title>growing</title><body><a href='/next'>Next</a></body>"
            growing = lab.page("/growing", body)
            loaded = await controller.navigate(Navigation(session.handle, growing, "load"), execution())
            assert loaded.outcome == "completed", loaded.issues
            page = controller._pages[session.handle]
            await page.evaluate("history.pushState(null, '', '/' + 'a'.repeat(64 * 1024 * 1024))")
            address_chars = len(page.url)
            began = time.monotonic()
            result = await controller.observe(
                ObservationRequest(session.handle, (*EVERYTHING, "dom", "screenshot"), 16000),
                dataclasses.replace(execution(), resources=CollectingResources()),
            )
            seconds = time.monotonic() - began
            crashed_before = renderer_crashed(controller, session.handle)
            after = await controller.navigate(Navigation(session.handle, lab.page("/small"), "load"), execution())
            return {
                "address_chars": address_chars,
                "outcome": result.outcome,
                "observation": result.value,
                "issues": [(issue.code, issue.message) for issue in result.issues],
                "seconds": seconds,
                "deadline": controller._navigation_timeout_s,
                "elements": session.handle in controller._elements,
                "after": (after.outcome, [(issue.code, issue.message) for issue in after.issues]),
                "crashed_before": crashed_before,
                "crashed_after": renderer_crashed(controller, session.handle),
                "connected_after": browser_connected(controller, session.handle),
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    print(
        f"64 Mi-character pushState address ({result['address_chars']} characters in page.url): observe "
        f"{result['outcome']} in {result['seconds']:.3f} s; next navigation {result['after'][0]}, crash event before "
        f"it {result['crashed_before']}, after it {result['crashed_after']}, browser connected after it "
        f"{result['connected_after']}"
    )
    assert result["address_chars"] > MAX_URL_CHARS
    assert (result["outcome"], result["observation"]) == ("failed", None)
    assert result["issues"] == [("retrieval_failed", ADDRESS_TOO_LONG_MESSAGE)]
    assert result["seconds"] < result["deadline"] / 10, result["seconds"]
    assert result["elements"] is False
    assert result["after"] == ("interrupted", [("interrupted", "the browser session's browser was lost")])
    # The loss is the renderer's crash, not a closed page or a disconnected browser.
    assert (result["crashed_before"], result["crashed_after"], result["connected_after"]) == (False, True, True)


@pytest.mark.gate("R-G06")
def test_a_page_that_overrides_built_ins_is_still_observed_correctly() -> None:
    body = (
        b"<!doctype html><title>tampered</title><body><h1>Heading</h1><p>Real text</p>"
        b'<a href="/elsewhere">Elsewhere</a><button>Go</button>'
        b'<input type="password" id="pw" aria-label="Password"><script>'
        b"document.getElementById('pw').value = '" + PASSWORD.encode() + b"';"
        b"Document.prototype.querySelectorAll = function () { throw new Error('refused'); };"
        b"Element.prototype.querySelectorAll = function () { throw new Error('refused'); };"
        b"Object.defineProperty(HTMLElement.prototype, 'innerText', {get() { return 'FAKE'; }, configurable: true});"
        b"Element.prototype.getAttribute = function () { return null; };"
        b"const type = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'type');"
        b"Object.defineProperty(HTMLInputElement.prototype, 'type', "
        b"{get() { return 'text'; }, set: type.set, configurable: true});"
        b"</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        observed = await observe(lab, body)
        observed["elsewhere"] = lab.page("/elsewhere")
        return observed

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    observation = result["observation"]
    assert "FAKE" not in repr(observation)
    assert PASSWORD not in repr(observation)
    assert "Real text" in observation.text
    assert [(heading.level, heading.title) for heading in observation.headings] == [(1, "Heading")]
    assert [(link.original_url, link.resolved_url) for link in observation.links] == [
        ("/elsewhere", result["elsewhere"])
    ]
    assert elements_of(observation) == [
        ("link", "Elsewhere", "Elsewhere", ("click",)),
        ("button", "Go", "Go", ("click",)),
        ("textbox", "Password", None, ("press",)),
    ]


@pytest.mark.gate("R-G06")
def test_a_page_that_blocks_its_main_thread_is_cut_off_by_the_deadline() -> None:
    body = (
        b"<!doctype html><title>busy</title><body><p>Busy</p><script>"
        b"addEventListener('load', () => setTimeout(() => { while (true) {} }, 0));"
        b"</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, seconds=SHORT_DEADLINE_S)

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("timed_out", ["timeout"])
    assert result["observation"] is None
    assert result["seconds"] < 2 * SHORT_DEADLINE_S


@pytest.mark.gate("R-G07")
def test_a_mutation_then_observe_gives_a_new_page_state() -> None:
    body = (
        b"<!doctype html><title>late</title><body><button>Early</button><script>"
        b"addEventListener('load', () => setTimeout(() => { const b = document.createElement('button');"
        b" b.textContent = 'Late'; document.body.appendChild(b); }, 2000));"
        b"</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, again_after=3.0)

    result = in_lab(scenario)
    first, later = result["observation"], result["later"]
    assert first.page.page_state != later.page.page_state
    assert [element.name for element in first.elements] == ["Early"]
    assert [element.name for element in later.elements] == ["Early", "Late"]
    first_handles = {element.handle for element in first.elements}
    later_handles = {element.handle for element in later.elements}
    assert first_handles.isdisjoint(later_handles)
    # Only the current page state's handles are kept.
    assert set(result["later_elements"]) == later_handles


@pytest.mark.gate("R-G06")
def test_a_password_input_with_another_role_is_still_a_textbox() -> None:
    body = (
        b'<!doctype html><title>role</title><body><input type="password" role="searchbox" id="pw" aria-label="Secret">'
        b"<script>document.getElementById('pw').value = '" + PASSWORD.encode() + b"';</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body)

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    assert PASSWORD not in repr(result["observation"])
    assert elements_of(result["observation"]) == [("textbox", "Secret", None, ("press",))]


@pytest.mark.gate("R-G06")
def test_hidden_headings_and_links_are_not_reported() -> None:
    body = (
        b"<!doctype html><title>hidden</title><body>"
        b'<h1>Shown heading</h1><h2 style="display:none">Hidden heading</h2>'
        b'<a href="/shown">Shown link</a><a href="/invisible" style="visibility:hidden">Invisible link</a>'
        b'<div aria-hidden="true"><a href="/aria">Aria link</a></div>'
        b'<a href="/offscreen" style="position:absolute; left:-10000px">Offscreen link</a>'
        b"</body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body)

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    observation = result["observation"]
    assert [heading.title for heading in observation.headings] == ["Shown heading"]
    hrefs = [link.original_url for link in observation.links]
    assert "/shown" in hrefs
    assert not {"/invisible", "/aria"} & set(hrefs)
    # checkVisibility does not count an off-screen element as hidden; the run records which way it went.
    print("offscreen link reported:", "/offscreen" in hrefs)


@pytest.mark.gate("R-G06")
def test_masked_and_password_autocomplete_fields_never_show_a_value() -> None:
    secrets = [f"{PASSWORD}-{n}" for n in range(3)]
    body = (
        b"<!doctype html><title>masked</title><body>"
        b'<input type="text" id="a" aria-label="Current" autocomplete="current-password">'
        b'<input id="b" aria-label="New" autocomplete="username new-password">'
        b'<input type="text" id="c" aria-label="Masked" style="-webkit-text-security:disc">'
        b"<script>"
        + "".join(
            f"document.getElementById('{key}').value = '{secret}';" for key, secret in zip("abc", secrets, strict=True)
        ).encode()
        + b"</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body)

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    observation = result["observation"]
    assert not any(secret in repr(observation) for secret in secrets)
    assert elements_of(observation) == [
        ("textbox", "Current", None, ("press",)),
        ("textbox", "New", None, ("press",)),
        ("textbox", "Masked", None, ("press",)),
    ]


@pytest.mark.gate("R-G06")
def test_the_dom_is_the_rendered_dom() -> None:
    body = (
        b"<!doctype html><title>dom</title><body><p>Served</p><script>"
        b"const late = document.createElement('p'); late.id = 'late'; late.textContent = 'Inserted';"
        b"document.body.appendChild(late);</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, include=("dom",))

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    observation: Observation = result["observation"]
    assert [item.representation for item in observation.staged] == ["html"]
    ((media_type, data),) = result["staged"]
    assert media_type == "text/html"
    assert observation.staged[0].staged.media_type == "text/html"
    assert b'<p id="late">Inserted</p>' in data
    assert b"Served" in data


def test_the_dom_includes_open_shadow_roots_as_declarative_templates() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, SHADOW_PAGE, include=("dom",))

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"]) == ("completed", [])
    ((_, data),) = result["staged"]
    assert data.count(b'<template shadowrootmode="open">') == 4
    assert b"7 minutes ago" in data
    assert b"<h2>Shadow heading</h2>" in data
    assert data.startswith(b'<!DOCTYPE html><html lang="en"><head>')
    assert data.endswith(b"</html>")


def test_open_shadow_roots_beyond_the_search_bound_leave_the_dom_partial() -> None:
    body = (
        "<!doctype html><title>open</title><body><script>"
        'const host = document.createElement("div"); document.body.appendChild(host);'
        'host.attachShadow({mode: "open"}).innerHTML = "<p>Found " + "first</p>";'
        f"for (let i = 0; i < {OPEN_SHADOW_SEARCH_MAX_NODES + 10}; i++)"
        ' document.body.appendChild(document.createComment(""));'
        "</script></body>"
    ).encode()

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, include=("dom",))

    result = in_lab(scenario)
    assert result["messages"].count(SHADOW_UNREAD_MESSAGE) == 1
    ((_, data),) = result["staged"]
    assert b"Found first" in data


@pytest.mark.gate("R-G06")
def test_the_screenshot_is_a_png_clipped_to_the_limits() -> None:
    body = b"<!doctype html><title>tall</title><body style='margin:0'><div style='height:30000px'>Tall</div></body>"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(
            lab, body, include=("screenshot",), max_screenshot_pixels=4_000_000, seconds=60, profile=UNSCALED
        )

    result = in_lab(scenario)
    observation: Observation = result["observation"]
    assert [item.representation for item in observation.staged] == ["image"]
    ((media_type, data),) = result["staged"]
    assert media_type == "image/png"
    assert png_size(data) == (1280, 3125)
    assert (result["codes"], result["undetermined"]) == (["resource_limit"], True)
    assert result["outcome"] == "partial"
    assert observation.page.complete is False


@pytest.mark.gate("R-G06")
def test_a_password_value_is_not_in_the_dom() -> None:
    # The value is assembled by the script, so the secret is not in the page's own source either.
    half = len(PASSWORD) // 2
    body = (
        b'<!doctype html><title>login</title><body><input type="password" id="pw" aria-label="Password">'
        b"<script>document.getElementById('pw').value = '"
        + PASSWORD[:half].encode()
        + b"' + '"
        + PASSWORD[half:].encode()
        + b"';</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, include=("dom",))

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    ((_, data),) = result["staged"]
    assert b'id="pw"' in data
    assert PASSWORD.encode() not in data


DOM_PREFIX = "<!DOCTYPE html><html><head></head><body><p>"


@pytest.mark.gate("R-G06")
def test_a_dom_of_many_slices_is_byte_identical_to_the_pages_own_serialization() -> None:
    # A surrogate pair at units 65535 and 65536 straddles the end of the first 64 Ki-unit slice.
    pad = "a" * (65535 - len(DOM_PREFIX))
    text = pad + "\U0001f600" + "é" * 100_000 + "<&>" + "\U0001f680" * 5000
    body = ("<!doctype html><body><p>" + text + "</p></body>").encode()

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, include=("dom",))

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    ((media_type, data),) = result["staged"]
    assert media_type == "text/html"
    assert len(data) > 2 * 65536
    assert data == result["content"]
    assert "\U0001f600".encode() in data
    assert data.decode().startswith(DOM_PREFIX + pad + "\U0001f600")


class MutatingResources(CollectingResources):
    """Resources whose stage lets the page change its DOM after the first chunk has been read."""

    def __init__(self, page: Any) -> None:
        super().__init__()
        self.page = page

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        async def mutating() -> AsyncIterator[bytes]:
            first = True
            async for chunk in chunks:
                yield chunk
                if first:
                    first = False
                    await self.page.evaluate(
                        "document.body.firstChild.textContent = 'MUTATED'; document.title = 'MUTATED'"
                    )

        return await super().stage(mutating(), media_type)


@pytest.mark.gate("R-G06")
def test_a_page_script_changing_the_dom_during_the_transfer_does_not_change_the_staged_bytes() -> None:
    body = ("<!doctype html><title>t</title><body><p>" + "a" * 200_000 + "</p></body>").encode()

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, include=("dom",), resources_for=MutatingResources)

    result = in_lab(scenario)
    assert (result["outcome"], result["messages"], result["undetermined"]) == UNDETERMINED, result["messages"]
    ((_, data),) = result["staged"]
    assert b"MUTATED" not in data
    assert b"a" * 200_000 in data
    # The page did change afterwards: the mutation was real.
    assert b"MUTATED" in result["content"]


@pytest.mark.gate("R-G06")
def test_a_screenshot_of_a_scaled_profile_stays_within_both_limits_in_device_pixels() -> None:
    body = (
        b"<!doctype html><title>big</title><body style='margin:0'>"
        b"<div style='width:3000px;height:30000px'>x</div></body>"
    )
    pixels = 4_000_000

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, include=("screenshot",), max_screenshot_pixels=pixels, seconds=60)

    result = in_lab(scenario)
    ((_, data),) = result["staged"]
    width, height = png_size(data)
    assert width <= 1280
    assert height <= 16384
    assert width * height <= pixels
    assert (result["codes"], result["undetermined"]) == (["resource_limit"], True)


@pytest.mark.gate("R-G06")
def test_a_page_script_that_removes_the_root_element_does_not_stop_the_extraction() -> None:
    body = b"<!doctype html><title>gone</title><body><script>document.documentElement.remove();</script></body>"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body, include=("text", "headings", "dom", "screenshot"))

    result = in_lab(scenario)
    observation: Observation = result["observation"]
    assert observation.text == ""
    assert observation.headings == ()
    assert result["staged"] == []
    assert sorted(result["codes"]) == ["extraction_failed", "extraction_failed"]
    assert sorted(result["messages"]) == [
        "the page has no root element, so its DOM could not be serialized",
        "the page size could not be read",
    ]
    assert result["undetermined"] is True
    assert observation.page.complete is False


async def published_under(lab: Lab, body: bytes, *, artifact_bytes: int, temp_bytes: int) -> dict[str, Any]:
    """Observe ``body``'s DOM into an artifact store of ``artifact_bytes`` under a staging limit of ``temp_bytes``."""
    provider, _, controller = lab.provider([FIXED])
    try:
        started = await provider.initialize(lifecycle())
        assert started.outcome == "completed", started.issues
        session = await open_session(provider, FIXED)
        loaded = await controller.navigate(Navigation(session.handle, lab.page("/budget", body), "load"), execution())
        assert loaded.value is not None, loaded.issues
        with tempfile.TemporaryDirectory(prefix="grenslan-capture-test-") as root:
            budget = ByteBudget(artifact_bytes)
            store = ArtifactStore(
                budget, ArtifactSettings(600.0, None, artifact_bytes, None), fetchable=lambda _: True, root=Path(root)
            )
            try:
                caller = InvocationContext("app", "user", "agent", "instance")
                invocation = Invocation(
                    request_id="req_capture", tool="browser_observe", arguments={}, context=caller, principal="p"
                )
                url = loaded.value.url
                staging = CaptureStaging(
                    store,
                    invocation,
                    requested_url=url,
                    final_url=url,
                    browser_session_id="bs_probe",
                    outputs=frozenset({"dom"}),
                )
                context = dataclasses.replace(execution(), resources=staging, limits=limits(max_temp_bytes=temp_bytes))
                result = await controller.observe(ObservationRequest(session.handle, ("dom",), 16000), context)
                assert result.value is not None, result.issues
                explained = frozenset(output for issue in result.issues for output in issue.outputs)
                artifacts, issues = staging.reconcile(result.value.staged, provider_id="browser", explained=explained)
                return {
                    "outcome": result.outcome,
                    "provider": [(issue.code, issue.message) for issue in result.issues],
                    "core": [issue.to_wire() for issue in issues],
                    "artifacts": len(artifacts),
                    "live": len(store._live),
                    "used": budget.used,
                    "files": sorted(path.name for path in store._directory.iterdir()),
                }
            finally:
                await store.shutdown(drain_seconds=0)
    finally:
        await provider.shutdown(lifecycle())


@pytest.mark.gate("R-G06")
def test_a_dom_refused_for_its_size_is_reported_by_whichever_limit_refused_it() -> None:
    body = b"<!doctype html><title>budget</title><body><p>" + b"a" * 20_000 + b"</p></body>"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return {
            "artifact budget": await published_under(lab, body, artifact_bytes=4096, temp_bytes=1_000_000),
            "staging limit": await published_under(lab, body, artifact_bytes=1_000_000, temp_bytes=4096),
        }

    result = in_lab(scenario)
    # The artifact budget is the smaller: the provider stages without an issue of its own, and the core reports.
    core = result["artifact budget"]
    assert (core["outcome"], core["provider"]) == ("completed", [])
    assert core["core"] == [
        {
            "code": "resource_limit",
            "message": "the dom was not published: the artifact storage limit is reached; retry later",
            "retryable": True,
        }
    ]
    # The staging limit is the smaller: the provider refuses before anything is staged, says why and names the DOM
    # as the output its issue explains, so the core adds no issue of its own for it (PC-058, T-520).
    controller = result["staging limit"]
    assert (controller["outcome"], controller["provider"]) == ("partial", [("resource_limit", DOM_LIMIT_MESSAGE)])
    assert controller["core"] == []
    for run in (core, controller):
        assert (run["artifacts"], run["live"], run["used"], run["files"]) == (0, 0, 0, [])
