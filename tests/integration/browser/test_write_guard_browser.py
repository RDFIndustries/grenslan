"""The write guard over the real confined Chromium: no data-changing request leaves a page (TC-059, gate R-G08).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``). Each runs in the lab of
``test_browser_provider``: a private network namespace with an HTTPS fixture at
``allowed.test:8443`` that records every request it receives, so a refused
write is shown both by the guard's record and by the fixture never seeing it.
A page reports what it saw in its title once it has added ``#done``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_browser_provider import FIXED, LIFETIME_MS, ORIGIN, Lab, execution, in_lab, lifecycle, open_session

from grenslan.providers.contract import BrowserSessionRequest, Navigation, ObservationRequest

pytestmark = [pytest.mark.browser, pytest.mark.gate("R-G08")]

DONE = """
const done = (result) => {
  document.title = result;
  const marker = document.createElement('p');
  marker.id = 'done';
  document.body.appendChild(marker);
};
"""


def page_with(script: str) -> bytes:
    return f"<!doctype html><title>waiting</title><body><script>{DONE}{script}</script></body>".encode()


async def visit(
    lab: Lab,
    path: str,
    script: str,
    *,
    linger: float = 0.0,
    transient: bool = False,
    background_write_hosts: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Load ``script`` at ``path``, wait for ``#done`` and ``linger`` seconds more, and report what happened."""
    url = lab.page(path, page_with(script))
    provider, _, controller = lab.hosted_provider([FIXED], background_write_hosts=background_write_hosts)
    try:
        started = await provider.initialize(lifecycle())
        assert started.outcome == "completed", started.issues
        if transient:
            opened = await provider.create_session(BrowserSessionRequest(FIXED, LIFETIME_MS, True), execution())
            assert opened.outcome == "completed", opened.issues
            assert opened.value is not None
            session = opened.value
        else:
            session = await open_session(provider, FIXED)
        result = await controller.navigate(Navigation(session.handle, url, "selector", "#done"), execution())
        if linger:
            await asyncio.sleep(linger)
        refusals, dropped = controller.refusals(session.handle)
        background, _ = controller._guards[session.handle].drain_background()
        return {
            "background": background,
            "outcome": result.outcome,
            "title": None if result.value is None else result.value.title,
            "refusals": [(refusal.method, refusal.origin) for refusal in refusals],
            "dropped": dropped,
            "seen": [(request.method, request.path) for request in lab.server.routes.seen],
        }
    finally:
        await provider.shutdown(lifecycle())


def writes(seen: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(method, path) for method, path in seen if method not in ("GET", "HEAD", "OPTIONS")]


def test_a_fetch_post_from_a_page_is_refused_and_never_reaches_the_server() -> None:
    script = """
fetch('/sink', {method: 'POST', body: 'card=4111'}).then(() => done('sent'), () => done('refused'));
"""

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/fetch-post", script)

    result = in_lab(scenario)
    assert result["title"] == "refused"
    assert ("POST", ORIGIN) in result["refusals"]
    assert writes(result["seen"]) == []


def test_a_transient_session_refuses_a_post_too() -> None:
    """The sessions rendered retrieval opens for itself carry the same guard as public sessions."""
    script = "fetch('/sink', {method: 'POST', body: 'x'}).then(() => done('sent'), () => done('refused'));"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/transient-post", script, transient=True)

    result = in_lab(scenario)
    assert result["title"] == "refused"
    assert result["refusals"] == [("POST", ORIGIN)]
    assert writes(result["seen"]) == []


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_other_data_changing_methods_are_refused(method: str) -> None:
    script = f"fetch('/sink', {{method: '{method}'}}).then(() => done('sent'), () => done('refused'));"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/fetch-" + method.lower(), script)

    result = in_lab(scenario)
    assert result["title"] == "refused"
    assert (method, ORIGIN) in result["refusals"]
    assert writes(result["seen"]) == []


def test_a_get_from_a_page_still_works() -> None:
    script = "fetch('/data').then((r) => r.text()).then((t) => done('got ' + t), () => done('failed'));"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/fetch-get", script)

    result = in_lab(scenario)
    assert result["title"] == "got ok"
    assert ("GET", "/data") in result["seen"]
    assert result["refusals"] == []


def test_send_beacon_is_refused() -> None:
    script = "const queued = navigator.sendBeacon('/beacon', 'x'); setTimeout(() => done('queued ' + queued), 1000);"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/beacon-page", script, linger=1.0)

    result = in_lab(scenario)
    # A beacon is a background write (TC-059): refused, and counted rather than reported.
    assert ("POST", ORIGIN) not in result["refusals"]
    assert result["background"] == 1
    assert writes(result["seen"]) == []


def test_a_delayed_post_after_the_page_loaded_is_refused() -> None:
    script = "done('loaded'); setTimeout(() => fetch('/late', {method: 'POST', body: 'x'}), 1500);"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/delayed", script, linger=3.0)

    result = in_lab(scenario)
    assert result["title"] == "loaded"
    assert ("POST", ORIGIN) in result["refusals"]
    assert writes(result["seen"]) == []


def test_a_form_posted_by_script_is_refused() -> None:
    script = """
done('loaded');
const form = document.createElement('form');
form.method = 'post';
form.action = '/submit';
const field = document.createElement('input');
field.name = 'comment';
field.value = 'hello';
form.appendChild(field);
document.body.appendChild(form);
form.submit();
"""

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/autopost", script, linger=2.0)

    result = in_lab(scenario)
    assert ("POST", ORIGIN) in result["refusals"]
    assert writes(result["seen"]) == []


def test_a_service_worker_cannot_register_even_past_the_page_s_own_register() -> None:
    """A page cannot install a service worker, whose requests would not pass the guard, by any registration path."""
    script = """
(async () => {
  const container = navigator.serviceWorker;
  if (!container) { done('absent'); return; }
  try { await ServiceWorkerContainer.prototype.register.call(container, '/sw.js'); } catch (e) {}
  try { await container.register('/sw.js'); } catch (e) {}
  await new Promise((resolve) => setTimeout(resolve, 2000));
  const registrations = await container.getRegistrations();
  done('registrations ' + registrations.length);
})();
"""
    worker = b"self.addEventListener('install', (event) => event.waitUntil(fetch('/sw-sink', {method: 'POST'})));"

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.page("/sw.js", worker, [("Content-Type", "text/javascript")])
        return await visit(lab, "/service-worker", script, linger=1.0)

    result = in_lab(scenario)
    assert result["title"] in ("absent", "registrations 0")
    assert ("GET", "/sw.js") not in result["seen"]
    assert writes(result["seen"]) == []


@pytest.mark.parametrize(
    ("kind", "start"),
    [
        ("dedicated", "const worker = new Worker('/post-worker.js'); worker.onmessage = (e) => done(e.data);"),
        (
            "shared",
            "const worker = new SharedWorker('/post-worker.js'); worker.port.onmessage = (e) => done(e.data);"
            " worker.port.start();",
        ),
    ],
)
def test_a_worker_s_post_is_refused(kind: str, start: str) -> None:
    """A dedicated or shared worker's requests pass the guard as the page's own do."""
    worker = b"""
const post = async (reply) => {
  try {
    const response = await fetch('/worker-sink', {method: 'POST', body: 'from a worker'});
    reply('status ' + response.status);
  } catch (e) { reply('refused'); }
};
if (typeof onconnect !== 'undefined' || self.constructor.name === 'SharedWorkerGlobalScope') {
  onconnect = (event) => { const port = event.ports[0]; post((m) => port.postMessage(m)); };
} else {
  post((m) => postMessage(m));
}
"""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.page("/post-worker.js", worker, [("Content-Type", "text/javascript")])
        return await visit(lab, f"/{kind}-worker", start + " setTimeout(() => done('silent'), 5000);", linger=1.0)

    result = in_lab(scenario)
    assert ("POST", "/worker-sink") not in result["seen"]
    assert writes(result["seen"]) == []
    assert result["title"] in ("refused", "silent")
    if kind == "shared":
        assert ("SHAREDWORKER", ORIGIN) in result["refusals"]


def test_a_websocket_never_reaches_the_server() -> None:
    script = """
const socket = new WebSocket('wss://allowed.test:8443/ws');
const events = [];
socket.onopen = () => {
  events.push('open');
  try { socket.send('message'); } catch (e) { events.push('send-failed'); }
};
socket.onclose = () => { events.push('close'); done(events.join(',')); };
socket.onerror = () => events.push('error');
setTimeout(() => done('timeout:' + events.join(',')), 5000);
"""

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/websocket", script)

    result = in_lab(scenario)
    assert "close" in result["title"]
    assert ("WEBSOCKET", "wss://allowed.test:8443") in result["refusals"]
    assert not [path for _, path in result["seen"] if path.startswith("/ws")]


# Background writes (TC-059)

CROSS_SITE_POST = (
    "fetch('https://elsewhere.test/collect', {method: 'POST', body: 'x'})"
    ".then(() => done('sent'), () => done('refused'));"
)


def test_a_cross_site_post_is_a_background_write() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/cross-site", CROSS_SITE_POST)

    result = in_lab(scenario)
    assert result["title"] == "refused"
    assert (result["refusals"], result["background"]) == ([], 1)


def test_a_post_to_the_page_s_own_site_stays_a_reported_refusal() -> None:
    script = "fetch('/api', {method: 'POST', body: 'x'}).then(() => done('sent'), () => done('refused'));"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/own-site", script)

    result = in_lab(scenario)
    assert (result["refusals"], result["background"]) == ([("POST", ORIGIN)], 0)
    assert writes(result["seen"]) == []


def test_a_listed_host_makes_a_post_to_the_page_s_own_site_a_background_write() -> None:
    script = "fetch('/api', {method: 'POST', body: 'x'}).then(() => done('sent'), () => done('refused'));"

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/listed", script, background_write_hosts=frozenset({"allowed.test"}))

    result = in_lab(scenario)
    assert (result["refusals"], result["background"]) == ([], 1)
    assert writes(result["seen"]) == []


def test_a_frame_s_post_is_judged_against_the_top_level_page() -> None:
    # The frame's own URL is about:srcdoc, which has no host; the top-level page's host decides.
    frame = (
        "fetch('https://elsewhere.test/collect', {method: 'POST', body: 'x'})"
        ".then(() => parent.postMessage('sent', '*'), () => parent.postMessage('refused', '*'));"
    )
    script = (
        "addEventListener('message', (event) => done(event.data));"
        "const frame = document.createElement('iframe');"
        f"frame.srcdoc = `<script>{frame}<\\/script>`;"
        "document.body.appendChild(frame);"
    )

    async def scenario(lab: Lab) -> dict[str, Any]:
        return await visit(lab, "/framed", script)

    result = in_lab(scenario)
    assert result["title"] == "refused"
    assert (result["refusals"], result["background"]) == ([], 1)


def test_background_writes_are_counted_once_across_answers() -> None:
    script = (
        "navigator.sendBeacon('/beacon', 'x'); done('loaded');"
        "setTimeout(() => navigator.sendBeacon('/beacon', 'y'), 1000);"
    )

    async def scenario(lab: Lab) -> list[int]:
        url = lab.page("/twice", page_with(script))
        provider, _, controller = lab.provider([FIXED])
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            navigated = await controller.navigate(Navigation(session.handle, url, "selector", "#done"), execution())
            assert navigated.outcome == "completed", navigated.issues
            await asyncio.sleep(1.5)
            counts = []
            for _ in range(2):
                observed = await controller.observe(ObservationRequest(session.handle, ("text",), 1000), execution())
                assert observed.value is not None
                assert observed.issues == ()
                counts.append(observed.value.page.background_writes_refused)
            return counts
        finally:
            await provider.shutdown(lifecycle())

    assert in_lab(scenario) == [2, 0]
