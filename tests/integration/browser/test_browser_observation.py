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
import logging
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from retrieval_fixtures import limits
from test_browser_provider import FIXED, Lab, execution, in_lab, lifecycle, open_session

from grenslan.browser.controller import DOM_LIMIT_MESSAGE, UNDETERMINED_MESSAGE, UNOBSERVED_MESSAGE
from grenslan.browser.observation import (
    ROLE_ACTIONS,
    SHADOW_CHECK_MAX_CHARS,
    SHADOW_CHECK_MAX_DEPTH,
    SHADOW_CHECK_MAX_ELEMENTS,
    SHADOW_CHECK_MAX_NODES,
)
from grenslan.providers.contract import (
    BrowserProfile,
    Navigation,
    Observation,
    ObservationRequest,
    StagedResource,
)
from grenslan.service.artifacts import ArtifactSettings, ArtifactStore
from grenslan.service.browser_capture import CaptureStaging
from grenslan.service.budget import ByteBudget
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

from browser_fixtures import CollectingResources, png_size

pytestmark = pytest.mark.browser

EVERYTHING: tuple[Any, ...] = ("text", "headings", "links", "elements")
SHORT_DEADLINE_S = 3.0
# A profile whose device pixels are CSS pixels, so a screenshot's size is its clip's.
UNSCALED = BrowserProfile("unscaled", "chromium", (1280, 720))
PASSWORD = "hunter2-secret"  # noqa: S105 - a fixture value the observation must never show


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
            "observation": result.value,
            "seconds": elapsed,
            "staged": resources.staged,
            "content": (await page.content()).encode() if "dom" in include else None,
            "elements": dict(controller._elements.get(session.handle, {})),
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
    assert (result["outcome"], result["codes"]) == ("completed", [])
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
    # Each listed element has a handle of this page state, kept by the controller as a backendNodeId.
    handles = [element.handle for element in observation.elements]
    assert set(result["elements"]) == set(handles)
    assert all(handle.startswith(f"{observation.page.page_state}:") for handle in handles)
    assert all(isinstance(node, int) for node in result["elements"].values())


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
    assert result["outcome"] == "completed", result["messages"]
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
    assert result["outcome"] == "completed", result["messages"]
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
def test_a_closed_shadow_root_is_reported() -> None:
    body = (
        b'<!doctype html><title>shadow</title><body><p>Light</p><div id="host"></div><script>'
        b"document.getElementById('host').attachShadow({mode: 'closed'}).innerHTML = '<button>Hidden away</button>';"
        b"</script></body>"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await observe(lab, body)

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("partial", ["unsupported_capability"])
    assert result["messages"] == [UNOBSERVED_MESSAGE]
    assert result["observation"].page.complete is False


# The parser makes six elements of this page (html, head, title, body, the host and the script) before the script
# adds ``wide`` empty divs to the body and nests ``deep`` divs under the body, the innermost of which becomes the
# host of a closed shadow root. The shadow root's content is invisible to the extraction's count.
BOUNDED_PAGE = """<!doctype html><title>bounded</title><body><div id="host"></div><script>
const wide = {wide}, deep = {deep};
for (let i = 0; i < wide; i++) document.body.appendChild(document.createElement("div"));
let parent = document.body, host = document.getElementById("host");
for (let i = 0; i < deep; i++) {{ const div = document.createElement("div"); parent.appendChild(div); parent = div; }}
parent.appendChild(host);
host.attachShadow({{mode: "closed"}}).innerHTML = "<button>Hidden away</button>";
</script></body>"""
PARSED_ELEMENTS = 6
# What the controller logs when it does not make the whole-document read for a page beyond the check's bounds.
NOT_READ_LOG = "the page is too large for the shadow-root check"


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize(
    ("wide", "deep", "message", "read"),
    [
        (SHADOW_CHECK_MAX_ELEMENTS - PARSED_ELEMENTS, 0, UNOBSERVED_MESSAGE, True),
        (SHADOW_CHECK_MAX_ELEMENTS - PARSED_ELEMENTS + 1, 0, UNDETERMINED_MESSAGE, False),
        (0, 100, UNOBSERVED_MESSAGE, True),
        (0, SHADOW_CHECK_MAX_DEPTH - 3, UNDETERMINED_MESSAGE, True),
        (0, SHADOW_CHECK_MAX_DEPTH - 2, UNDETERMINED_MESSAGE, False),
    ],
    ids=["at_the_element_bound", "one_element_over", "103_levels", "at_the_depth_bound", "one_level_over"],
)
def test_a_closed_shadow_root_is_found_up_to_the_check_s_bounds(wide: int, deep: int, message: str, read: bool) -> None:
    """A page of exactly ``SHADOW_CHECK_MAX_ELEMENTS`` elements, or one whose closed shadow root's host is 103 levels
    deep (html 1, body 2, ``deep`` divs, the host), is read whole and its closed shadow root reported unobserved;
    one element more, or a host one level deeper than ``SHADOW_CHECK_MAX_DEPTH``, and the read is not made and the
    check is reported undetermined. A host exactly ``SHADOW_CHECK_MAX_DEPTH`` levels deep is read, but the browser
    cannot serialize a document tree that deep, so the check is undetermined there too. Either way the observation
    is partial and incomplete and never shows the shadow root's content. Whether the read was made is taken from
    the controller's log."""
    body = BOUNDED_PAGE.format(wide=wide, deep=deep).encode()

    async def scenario(lab: Lab) -> dict[str, Any]:
        records: list[str] = []
        handler = logging.Handler(logging.INFO)
        handler.emit = lambda record: records.append(record.getMessage())  # type: ignore[method-assign]
        logged = logging.getLogger("grenslan.browser.controller")
        logged.setLevel(logging.INFO)
        logged.addHandler(handler)
        try:
            observed = await observe(lab, body, include=("text",))
        finally:
            logged.removeHandler(handler)
        observed["logs"] = records
        return observed

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("partial", ["unsupported_capability"])
    assert result["messages"] == [message]
    assert result["observation"].page.complete is False
    assert "Hidden away" not in repr(result["observation"])
    assert any(NOT_READ_LOG in line for line in result["logs"]) is not read, result["logs"]


# The parser makes nine nodes of this page before its script runs: the doctype, html, head, title and its text,
# body, the host, and the script and its text. The script then appends ``comments`` empty comments to the body,
# sets a ``data-x`` attribute of ``attribute`` characters on the body when ``attribute`` is positive, appends a
# text node of ``text`` characters when ``text`` is positive, and gives the host a closed shadow root, whose content
# the walk cannot see. COUNTED_CHARS gives the characters the walk counts before any of those additions.
COUNTED_SCRIPT = """
const comments = {comments}, attribute = {attribute}, text = {text};
for (let i = 0; i < comments; i++) document.body.appendChild(document.createComment(""));
if (attribute > 0) document.body.setAttribute("data-x", "a".repeat(attribute));
if (text > 0) document.body.appendChild(document.createTextNode("a".repeat(text)));
document.getElementById("host").attachShadow({{mode: "closed"}}).innerHTML = "<button>Hidden away</button>";
"""
PARSED_NODES = 9


def counted_page(*, comments: int = 0, attribute: int = 0, text: int = 0) -> bytes:
    script = COUNTED_SCRIPT.format(comments=comments, attribute=attribute, text=text)
    return f'<!doctype html><title>counted</title><body><div id="host"></div><script>{script}</script></body>'.encode()


def counted_chars(script: str) -> int:
    """The characters the walk counts for ``counted_page`` before its script adds anything: the doctype's name,
    the element names html, head, title, body, div and script, the title's text, the host's ``id`` attribute and
    the script's text."""
    return len("html") + len("htmlheadtitlebodydivscript") + len("counted") + len("idhost") + len(script)


def script_of(**counts: int) -> str:
    return COUNTED_SCRIPT.format(**{"comments": 0, "attribute": 0, "text": 0, **counts})


# The attribute's name, data-x, is counted with its value; the text node is counted by its data alone. The digits
# of each count are part of the script's text, so each value is sized against the script that carries it.
AT_THE_CHARACTER_BOUND_BY_ATTRIBUTE = (
    SHADOW_CHECK_MAX_CHARS - len("data-x") - counted_chars(script_of(attribute=8_000_000))
)
AT_THE_CHARACTER_BOUND_BY_TEXT = SHADOW_CHECK_MAX_CHARS - counted_chars(script_of(text=8_000_000))


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize(
    ("counts", "message", "read"),
    [
        ({"comments": SHADOW_CHECK_MAX_NODES - PARSED_NODES}, UNOBSERVED_MESSAGE, True),
        ({"comments": SHADOW_CHECK_MAX_NODES - PARSED_NODES + 1}, UNDETERMINED_MESSAGE, False),
        ({"attribute": AT_THE_CHARACTER_BOUND_BY_ATTRIBUTE}, UNOBSERVED_MESSAGE, True),
        ({"attribute": AT_THE_CHARACTER_BOUND_BY_ATTRIBUTE + 1}, UNDETERMINED_MESSAGE, False),
        ({"text": AT_THE_CHARACTER_BOUND_BY_TEXT}, UNOBSERVED_MESSAGE, True),
        ({"text": AT_THE_CHARACTER_BOUND_BY_TEXT + 1}, UNDETERMINED_MESSAGE, False),
    ],
    ids=[
        "comments_at_the_node_bound",
        "comments_one_node_over",
        "attribute_at_the_character_bound",
        "attribute_one_character_over",
        "text_at_the_character_bound",
        "text_one_character_over",
    ],
)
def test_comments_attributes_and_text_count_toward_the_shadow_root_check_s_bounds(
    counts: dict[str, int], message: str, read: bool
) -> None:
    """A page of one element and many comments, or of one very large attribute or text node, is read whole and its
    closed shadow root reported unobserved up to ``SHADOW_CHECK_MAX_NODES`` nodes and ``SHADOW_CHECK_MAX_CHARS``
    characters; one node or one character more and the read is not made and the check is reported undetermined.
    Whether the read was made is taken from the controller's log."""
    body = counted_page(**counts)
    if "comments" not in counts:
        # The sizes above assume a count of seven digits in the script.
        assert counted_chars(script_of(**counts)) == counted_chars(script_of(attribute=8_000_000)), counts

    async def scenario(lab: Lab) -> dict[str, Any]:
        records: list[str] = []
        handler = logging.Handler(logging.INFO)
        handler.emit = lambda record: records.append(record.getMessage())  # type: ignore[method-assign]
        logged = logging.getLogger("grenslan.browser.controller")
        logged.setLevel(logging.INFO)
        logged.addHandler(handler)
        try:
            observed = await observe(lab, body, include=("headings",))
        finally:
            logged.removeHandler(handler)
        observed["logs"] = records
        return observed

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("partial", ["unsupported_capability"])
    assert result["messages"] == [message]
    assert result["observation"].page.complete is False
    assert "Hidden away" not in repr(result["observation"])
    assert any(NOT_READ_LOG in line for line in result["logs"]) is not read, result["logs"]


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
    assert (result["outcome"], result["codes"]) == ("completed", [])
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
    assert result["outcome"] == "completed", result["messages"]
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
    assert result["outcome"] == "completed", result["messages"]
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
    assert result["outcome"] == "completed", result["messages"]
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
    assert (result["outcome"], result["codes"]) == ("completed", [])
    observation: Observation = result["observation"]
    assert [item.representation for item in observation.staged] == ["html"]
    ((media_type, data),) = result["staged"]
    assert media_type == "text/html"
    assert observation.staged[0].staged.media_type == "text/html"
    assert b'<p id="late">Inserted</p>' in data
    assert b"Served" in data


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
    assert result["codes"] == ["resource_limit"]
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
    assert result["outcome"] == "completed", result["messages"]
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
    assert (result["outcome"], result["codes"]) == ("completed", [])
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
    assert (result["outcome"], result["codes"]) == ("completed", [])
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
    assert result["codes"] == ["resource_limit"]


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
                    store, invocation, requested_url=url, final_url=url, outputs=frozenset({"dom"})
                )
                context = dataclasses.replace(execution(), resources=staging, limits=limits(max_temp_bytes=temp_bytes))
                result = await controller.observe(ObservationRequest(session.handle, ("dom",), 16000), context)
                assert result.value is not None, result.issues
                artifacts, issues = staging.reconcile(result.value.staged, provider_id="browser")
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
    # The staging limit is the smaller: the provider refuses before anything is staged, and says why. The core,
    # which never received the DOM, says only that it was not produced, which cannot contradict the provider.
    controller = result["staging limit"]
    assert (controller["outcome"], controller["provider"]) == ("partial", [("resource_limit", DOM_LIMIT_MESSAGE)])
    assert controller["core"] == [
        {
            "code": "extraction_failed",
            "message": "the dom was requested but the browser did not produce it",
            "provider": "browser",
        }
    ]
    for run in (core, controller):
        assert (run["artifacts"], run["live"], run["used"], run["files"]) == (0, 0, 0, [])
