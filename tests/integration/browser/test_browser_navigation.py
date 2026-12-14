"""Navigation of a browser session's one page over the real confined Chromium (gate R-G06).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``). Each runs in the lab of
``test_browser_provider``: a private user and network namespace with an HTTPS
fixture at ``allowed.test:8443`` and a sentinel at a private address that must
stay untouched. A session is opened through ``BrowserProvider`` and its page
driven through ``PlaywrightController.navigate``.

Readiness is bounded by the navigation deadline: ``load`` and ``dom_ready``
follow the page's own load states, and ``selector`` polls a fixed CSS query
in the main frame. Refusals are named from the network policy over every
main-frame hop, and no issue message carries Playwright's error text.
"""

from __future__ import annotations

import dataclasses
import resource
import time
from typing import Any, Literal

import pytest
from outbound_fixtures import add_redirect
from test_browser_provider import (
    FIXED,
    FORBIDDEN,
    HTML,
    ORIGIN,
    Lab,
    execution,
    in_lab,
    lifecycle,
    open_session,
)

from grenslan.browser.controller import ADDRESS_TOO_LONG_MESSAGE, TITLE_CHARS
from grenslan.browser.remote import RemoteController
from grenslan.browser.worker import WorkerSettings
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import Navigation

from browser_fixtures import HostedSide, refusal_log

pytestmark = pytest.mark.browser

# A port of allowed.test that the scope admits but where nothing listens, so a load there fails on the network.
CLOSED_PORT = 8444
CLOSED_POLICY = NetworkPolicy.from_scope(
    {
        "destinations": [
            {"scheme": "https", "host": "allowed.test", "port": 8443},
            {"scheme": "https", "host": "allowed.test", "port": CLOSED_PORT},
        ],
        "public_web": False,
        "allow_outbound_http": False,
    },
    retrieval=True,
)
# A request to this path is held this long before its headers are sent.
STALL_SECONDS = 20.0
SHORT_DEADLINE_S = 3.0
LATE_ELEMENT = b"""<!doctype html><title>late</title><body><script>
setTimeout(() => { const p = document.createElement('p'); p.id = 'late'; document.body.appendChild(p); }, 500);
</script></body>"""
HELLO = b"<!doctype html><title>hello</title><body><p>Hello</p></body>"
INTERNAL_DETAIL = ("net::", "ERR_", "proxy", "127.0.0.1", "10.0.0.5", "9.9.9.10", "Error", "Timeout")


async def navigate_once(
    lab: Lab,
    url: str,
    wait_until: Literal["dom_ready", "load", "selector"] = "load",
    selector: str | None = None,
    *,
    seconds: float | None = None,
    hosted: bool = False,
) -> dict[str, Any]:
    """Open a session, navigate it once and report the result and its duration.

    ``hosted`` runs the worker's controller host in the test process, so the pages left open are reported too.
    """
    controller: RemoteController | HostedSide
    if hosted:
        provider, _, controller = lab.hosted_provider([FIXED])
    else:
        provider, _, controller = lab.provider([FIXED])
    try:
        started = await provider.initialize(lifecycle())
        assert started.outcome == "completed", started.issues
        session = await open_session(provider, FIXED)
        context = execution()
        if seconds is not None:
            context = dataclasses.replace(context, deadline_monotonic=time.monotonic() + seconds)
        begun = time.monotonic()
        result = await controller.navigate(Navigation(session.handle, url, wait_until, selector), context)
        elapsed = time.monotonic() - begun
        return {
            "outcome": result.outcome,
            "codes": [issue.code for issue in result.issues],
            "messages": [issue.message for issue in result.issues],
            "page": result.value,
            "seconds": elapsed,
            "pages": len(controller.context(session.handle).pages) if isinstance(controller, HostedSide) else None,
            "handle": session.handle,
        }
    finally:
        await provider.shutdown(lifecycle())


@pytest.mark.gate("R-G06")
def test_load_readiness_completes() -> None:
    """Waiting for ``load`` on a plain page completes with its final URL and title."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await navigate_once(lab, lab.page("/plain"))

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("completed", [])
    page = result["page"]
    assert (page.url, page.title, page.complete) == (f"{ORIGIN}/plain", "page", True)
    assert page.observed_at.endswith("Z")


@pytest.mark.gate("R-G06")
def test_dom_ready_does_not_wait_for_a_slow_image() -> None:
    """``dom_ready`` completes while an image of the page is still held back by the server."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.server.routes.slow["/stall.png"] = (STALL_SECONDS, 0.0)
        url = lab.page("/with-image", b'<!doctype html><title>image</title><img src="/stall.png">')
        return await navigate_once(lab, url, "dom_ready")

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("completed", [])
    assert result["page"].complete is True
    assert result["seconds"] < 10


@pytest.mark.gate("R-G06")
def test_selector_readiness_waits_for_a_late_element() -> None:
    """Selector readiness completes once a script adds the element half a second after load."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await navigate_once(lab, lab.page("/late", LATE_ELEMENT), "selector", "body > p#late")

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("completed", [])
    assert (result["page"].title, result["page"].complete) == ("late", True)


@pytest.mark.gate("R-G06")
def test_a_selector_that_never_matches_is_partial_at_the_deadline() -> None:
    """A selector nothing matches gives the page as incomplete, with a timeout issue, at the deadline."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await navigate_once(lab, lab.page("/late", LATE_ELEMENT), "selector", "#never", seconds=SHORT_DEADLINE_S)

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("partial", ["timeout"])
    assert result["page"].complete is False
    assert result["page"].url == f"{ORIGIN}/late"
    assert result["seconds"] < 6


@pytest.mark.gate("R-G06")
def test_perpetual_background_work_cannot_block_past_the_deadline() -> None:
    """A page that never finishes loading and keeps fetching answers incomplete by the deadline."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.server.routes.slow["/stall.png"] = (STALL_SECONDS, 0.0)
        body = (
            b"<!doctype html><title>busy</title><img src='/stall.png'>"
            b"<script>setInterval(() => fetch('/tick').catch(() => {}), 50);</script>"
        )
        return await navigate_once(lab, lab.page("/busy", body), "load", seconds=SHORT_DEADLINE_S)

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("partial", ["timeout"])
    assert result["page"].complete is False
    assert result["seconds"] < 6


@pytest.mark.gate("R-G06")
def test_playwright_selector_engines_are_plain_css() -> None:
    """``text=Hello`` is not Playwright's text engine but invalid CSS, even on a page containing Hello."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await navigate_once(lab, lab.page("/hello", HELLO), "selector", "text=Hello")

    result = in_lab(scenario)
    assert (result["outcome"], result["page"], result["codes"]) == ("failed", None, ["invalid_request"])


@pytest.mark.gate("R-G06")
def test_an_invalid_selector_is_invalid_request() -> None:
    """A selector the browser cannot parse fails as an invalid request."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await navigate_once(lab, lab.page("/hello", HELLO), "selector", "div[")

    result = in_lab(scenario)
    assert (result["outcome"], result["page"], result["codes"]) == ("failed", None, ["invalid_request"])
    assert result["messages"] == ["the selector is not valid CSS"]


@pytest.mark.gate("R-G06")
def test_a_restricted_status_is_reported_as_a_fact() -> None:
    """A final HTTP 403 gives the page with its status and no issue: the core maps the status (PC-067)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.server.routes.responses["/forbidden"] = (403, HTML, b"<!doctype html><title>denied</title>")
        return await navigate_once(lab, f"{ORIGIN}/forbidden")

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("completed", [])
    assert (result["page"].url, result["page"].title) == (f"{ORIGIN}/forbidden", "denied")
    assert (result["page"].http_status, result["page"].retry_after_ms) == (403, None)


@pytest.mark.gate("R-G06")
def test_an_error_status_is_reported_as_a_fact() -> None:
    """A final HTTP 404 gives the page with its status and no issue: the core maps the status (PC-067)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.server.routes.responses["/missing"] = (404, HTML, b"<!doctype html><title>missing</title>")
        return await navigate_once(lab, f"{ORIGIN}/missing")

    result = in_lab(scenario)
    assert (result["outcome"], result["codes"]) == ("completed", [])
    assert result["page"].url == f"{ORIGIN}/missing"
    assert result["page"].http_status == 404


@pytest.mark.gate("R-G06")
def test_a_refused_destination_is_access_restricted() -> None:
    """A loopback destination is refused by the egress proxy and reported access-restricted with no page."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        with refusal_log() as log:
            result = await navigate_once(lab, "https://127.0.0.1/")
            result["refused"] = [refusal.host for refusal in log.refusals]
        return result

    result = in_lab(scenario)
    assert (result["outcome"], result["page"], result["codes"]) == ("failed", None, ["access_restricted"])
    assert "127.0.0.1" in result["refused"]


@pytest.mark.gate("R-G06")
def test_a_redirect_to_a_refused_destination_is_access_restricted() -> None:
    """A redirect from an allowed page to the sentinel's private address is refused and reported with no page."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        port = lab.watch.endpoint(FORBIDDEN)[1]
        add_redirect(lab.server.routes, "/away", f"https://{FORBIDDEN}:{port}/")
        return await navigate_once(lab, f"{ORIGIN}/away")

    result = in_lab(scenario)
    assert (result["outcome"], result["page"], result["codes"]) == ("failed", None, ["access_restricted"])


@pytest.mark.gate("R-G06")
def test_a_popup_is_closed_and_reported() -> None:
    """A window the page opens is closed, the session keeps one page and the navigation is incomplete."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.page("/popup", b"<!doctype html><title>popup</title>")
        # The page's load waits for this image, by which time the popup has been announced.
        lab.server.routes.slow["/later.png"] = (1.0, 0.0)
        body = b"<!doctype html><title>opener</title><script>window.open('/popup');</script><img src='/later.png'>"
        return await navigate_once(lab, lab.page("/opener", body), hosted=True)

    result = in_lab(scenario)
    assert result["pages"] == 1
    assert (result["outcome"], result["codes"]) == ("partial", ["unsupported_capability"])
    assert result["page"].complete is False
    assert result["page"].title == "opener"


@pytest.mark.gate("R-G06")
def test_navigation_errors_carry_no_internal_detail() -> None:
    """Refused and failed loads are reported with fixed messages: no browser error text, address or proxy."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, _, controller = lab.provider([FIXED], policy=CLOSED_POLICY)
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            results = {}
            for name, url in (
                ("refused", "https://127.0.0.1/"),
                ("network", f"https://allowed.test:{CLOSED_PORT}/"),
            ):
                result = await controller.navigate(Navigation(session.handle, url, "load"), execution())
                results[name] = (result.outcome, [(issue.code, issue.message) for issue in result.issues])
            return {"results": results, "handle": session.handle}
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["results"]["refused"] == ("failed", [("access_restricted", "the destination is not permitted")])
    assert result["results"]["network"] == ("failed", [("network_error", "the page could not be loaded")])
    for _, issues in result["results"].values():
        for _, message in issues:
            assert not any(detail in message for detail in INTERNAL_DETAIL), message
            assert result["handle"] not in message


@pytest.mark.gate("R-G06")
def test_a_navigation_after_a_failed_one_loads() -> None:
    """After a refused load and a network failure, the session's next navigation still completes.

    Chromium commits its own error page after a failed load; a navigation started before that commit would be
    interrupted by it and fail.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, _, controller = lab.provider([FIXED], policy=CLOSED_POLICY)
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            outcomes = []
            for url in ("https://127.0.0.1/", f"https://allowed.test:{CLOSED_PORT}/", lab.page("/after")):
                result = await controller.navigate(Navigation(session.handle, url, "load"), execution())
                outcomes.append((result.outcome, [issue.code for issue in result.issues]))
            return {"outcomes": outcomes, "seen": lab.count("/after")}
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["outcomes"] == [
        ("failed", ["access_restricted"]),
        ("failed", ["network_error"]),
        ("completed", []),
    ]
    assert result["seen"] == 1


# A page whose script sets a title of 10 Mi UTF-16 units, as ASCII letters or as pairs for one astral character each.
LONG_TITLE_UNITS = 10 * 1024 * 1024
# A page whose script moves its own address to a path of 64 Mi characters, as pushState allows.
LONG_ADDRESS_SCRIPT = "history.pushState(null, '', '/' + 'a'.repeat(64 * 1024 * 1024))"
# The peak RSS of the service process may grow by less than this while such a page is navigated.
NAVIGATED_PEAK_RSS_KIB = 32 * 1024


async def navigate_measured(lab: Lab, url: str) -> dict[str, Any]:
    """Navigate a new session to ``url`` once; report the result, its duration, the deadline and the change in the
    peak RSS of the service process. The session then navigates to a small page. The worker's controller host runs
    confined, as in production, so the service's memory holds only what crosses the protocol; whether the worker
    is still connected afterwards is whether the engine still holds it unlost."""
    provider, engine, controller = lab.provider([FIXED])
    try:
        started = await provider.initialize(lifecycle())
        assert started.outcome == "completed", started.issues
        session = await open_session(provider, FIXED)
        peak_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        begun = time.monotonic()
        result = await controller.navigate(Navigation(session.handle, url, "load"), execution())
        seconds = time.monotonic() - begun
        peak_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        after = await controller.navigate(Navigation(session.handle, lab.page("/small", HELLO), "load"), execution())
        return {
            "outcome": result.outcome,
            "issues": [(issue.code, issue.message) for issue in result.issues],
            "page": result.value,
            "seconds": seconds,
            "deadline": WorkerSettings(trust_anchors=()).navigation_timeout_s,
            "peak_rss_kib_before": peak_before,
            "peak_rss_kib_change": peak_after - peak_before,
            "after": (after.outcome, after.value.title if after.value is not None else None),
            "after_issues": [(issue.code, issue.message) for issue in after.issues],
            "connected_after": not engine._sessions[session.handle].lost,
        }
    finally:
        await provider.shutdown(lifecycle())


@pytest.mark.gate("R-G06")
@pytest.mark.parametrize(
    ("script", "expected"),
    [
        pytest.param(f"'t'.repeat({LONG_TITLE_UNITS})", "t" * TITLE_CHARS, id="ascii"),
        pytest.param(f"'\\u{{1F600}}'.repeat({LONG_TITLE_UNITS // 2})", "\U0001f600" * TITLE_CHARS, id="astral"),
    ],
)
def test_a_title_of_ten_mebi_characters_is_cut_in_the_page(script: str, expected: str) -> None:
    """A page that sets a title of 10 Mi UTF-16 units is navigated within a tenth of the deadline, and its title is
    cut in the page to ``TITLE_CHARS`` code points, one over the core's bound, with surrogate pairs kept whole; the
    peak RSS of the service process grows by less than ``NAVIGATED_PEAK_RSS_KIB``. The duration and the change in
    the peak RSS are printed for the record."""
    body = f"<!doctype html><title>short</title><script>document.title = {script};</script>".encode()

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await navigate_measured(lab, lab.page("/long-title", body))

    result = in_lab(scenario)
    print(
        f"title of {LONG_TITLE_UNITS} UTF-16 units ({expected[0]!a}): navigate {result['outcome']} in "
        f"{result['seconds']:.3f} s, title {len(result['page'].title)} code points, peak RSS "
        f"{result['peak_rss_kib_before']} KiB before, change {result['peak_rss_kib_change']} KiB"
    )
    assert (result["outcome"], result["issues"]) == ("completed", [])
    assert result["page"].title == expected
    assert result["seconds"] < result["deadline"] / 10, result["seconds"]
    assert result["peak_rss_kib_change"] < NAVIGATED_PEAK_RSS_KIB, result["peak_rss_kib_change"]
    assert result["after"] == ("completed", "hello")
    assert result["connected_after"] is True


@pytest.mark.gate("R-G06")
def test_a_page_that_moves_to_an_address_of_sixty_four_mebi_characters_fails_its_navigation() -> None:
    """A page whose script pushes an address of 64 Mi characters while it loads is a failed retrieval: the address
    is longer than ``MAX_URL_CHARS``, so it is never passed on, and the message does not carry it. Navigating away
    from that address either crashes the page's renderer, when the next navigation answers that the browser was
    lost, or hangs the renderer, when the next navigation times out at its deadline; Chromium versions differ.
    Either way the worker stays connected. The duration and the next navigation are printed for the record."""
    body = f"<!doctype html><title>moving</title><script>{LONG_ADDRESS_SCRIPT};</script>".encode()

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await navigate_measured(lab, lab.page("/moving", body))

    result = in_lab(scenario)
    print(
        f"64 Mi-character pushState address: navigate {result['outcome']} in {result['seconds']:.3f} s; next "
        f"navigation {result['after'][0]}, worker connected after it {result['connected_after']}"
    )
    assert (result["outcome"], result["page"]) == ("failed", None)
    assert result["issues"] == [("retrieval_failed", ADDRESS_TOO_LONG_MESSAGE)]
    assert result["seconds"] < result["deadline"] / 3, result["seconds"]
    assert result["connected_after"] is True
    if result["after"][0] == "interrupted":
        # The loss is the renderer's crash, not a lost worker.
        assert result["after"] == ("interrupted", None)
        assert result["after_issues"] == [("interrupted", "the browser session's browser was lost")]
    else:
        assert result["after"] == ("timed_out", None)
        assert [code for code, _ in result["after_issues"]] == ["timeout"], result["after_issues"]
