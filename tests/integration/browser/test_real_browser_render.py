"""One-shot renders of ``web_open`` over the real confined Chromium (gates R-G03, R-G04, R-G14).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``). Each runs in the lab of
``test_browser_provider``: a private user and network namespace with an HTTPS
fixture at ``allowed.test`` and a sentinel at a private address that must stay
untouched.

A render goes through ``BrowserSessionStore.render``, as ``web_open`` does,
with the provider configured as ``test_real_browser_sessions`` configures it
for navigation: its scope admits only the lab's HTTPS origin. The published
DOM is read back through ``artifact_get``'s handler. The real browser cannot
determine whether a page has closed shadow roots, so a render records the
capture condition ``shadow_roots_undetermined``, which is not an issue.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from test_browser_provider import FORBIDDEN, ORIGIN, Lab, in_lab
from test_real_browser_sessions import APP_A, PRINCIPAL, Service, invocation, service

from grenslan.browser.controller import EMPTY_DOCUMENT
from grenslan.retrieval.challenges import detect_challenge
from grenslan.service.browser_sessions import RenderAnswer, RenderWants
from grenslan.service.execution import InvocationBudget

pytestmark = [pytest.mark.browser, pytest.mark.integration]

PROVIDER = "browser"
SHADOW = "shadow_roots_undetermined"
ALLOWANCE = 64 * 1024 * 1024
# The text and the element's ID are assembled by the script, so neither occurs in the served HTML.
SCRIPTED = b"""<!doctype html><title>scripted</title><body><script>
const made = document.createElement('p');
made.id = 'ma' + 'de';
made.textContent = 'Made ' + 'by script';
document.body.appendChild(made);
</script></body>"""
# A Cloudflare-style interstitial that removes its own marker after a short delay and then shows the page.
CHALLENGE = b"""<!doctype html><title>Just a moment...</title><body>
<div id="cf-challenge-running">Checking your browser</div>
<script>
setTimeout(() => {
  document.getElementById('cf-' + 'challenge-running').remove();
  const page = document.createElement('p');
  page.id = 'ma' + 'de';
  page.textContent = 'Welcome ' + 'through';
  document.body.appendChild(page);
}, 1500);
</script></body>"""


def allowance() -> InvocationBudget:
    return InvocationBudget(deadline=time.monotonic() + 60, download_bytes=ALLOWANCE, output_bytes=1)


async def render(
    running: Service, url: str, *, wants: RenderWants | None = None, challenge_wait_ms: int | None = None
) -> RenderAnswer:
    return await running.store.render(
        invocation(APP_A, "web_open", PRINCIPAL),
        PROVIDER,
        url,
        wants=wants or RenderWants(),
        challenge_wait_ms=challenge_wait_ms,
        budget=allowance(),
    )


async def plain(running: Service, answer: RenderAnswer) -> dict[str, Any]:
    """The answer as plain data, with each published artifact's bytes, and whether any session or artifact is left."""
    published = [await running.artifact_bytes(APP_A, artifact["uri"]) for artifact in answer.artifacts]
    return {
        "outcome": answer.outcome,
        "codes": [issue.code.value for issue in answer.issues],
        "messages": [issue.message for issue in answer.issues],
        "capture": answer.capture,
        "conditions": list(answer.conditions),
        "text": answer.text,
        "media_types": [artifact["media_type"] for artifact in answer.artifacts],
        "data": [item["data"] for item in published],
        "sessions_left": len(running.store._live) + len(running.store._ended),
        "artifacts_kept": len(running.artifacts._live),
    }


@pytest.mark.gate("R-G03")
def test_render_sees_script_generated_element() -> None:
    """The render publishes the DOM after the page's script ran, which the served HTML does not contain, with the
    rendered text and a PNG screenshot in one capture of the closed transient session."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/scripted", SCRIPTED)
        async with service(lab, navigable=True) as running:
            answer = await render(running, url, wants=RenderWants(text_chars=1000, screenshot=True))
            return await plain(running, answer)

    result = in_lab(scenario)
    assert b"Made by script" not in SCRIPTED
    assert result["outcome"] == "completed", result
    assert result["codes"] == [], result
    assert result["media_types"] == ["text/html", "image/png"]
    dom = result["data"][0]
    assert b'id="made"' in dom
    assert b"Made by script" in dom
    assert result["data"][1].startswith(b"\x89PNG\r\n\x1a\n")
    assert "Made by script" in result["text"]
    capture = result["capture"]
    assert capture["method"] == "browser"
    assert capture["cache_status"] == "live"
    assert capture["browser"]["browser_session_id"].startswith("bs_")
    assert capture["browser"]["page_state_id"].startswith("ps_")
    assert result["conditions"] == [SHADOW]
    assert capture["retrieval_conditions"] == [SHADOW]
    assert result["sessions_left"] == 0


@pytest.mark.gate("R-G03")
def test_render_of_an_error_response_without_a_body_publishes_an_empty_document() -> None:
    """An error response with no body, in place of which the browser shows an error page of its own, is rendered as
    an empty document with the response's status; nothing of the browser's error page is published."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.server.routes.responses["/empty-404"] = (404, [("Content-Type", "text/html; charset=utf-8")], b"")
        async with service(lab, navigable=True) as running:
            answer = await render(running, f"{ORIGIN}/empty-404", wants=RenderWants(text_chars=1000))
            return {**await plain(running, answer), "requests": lab.count("/empty-404")}

    result = in_lab(scenario)
    assert result["messages"] == ["the page answered HTTP 404"], result
    assert result["media_types"] == ["text/html"]
    assert result["data"] == [EMPTY_DOCUMENT]
    assert not result["text"]
    assert result["codes"] == ["retrieval_failed"]
    assert result["requests"] == 1
    assert result["sessions_left"] == 0


@pytest.mark.gate("R-G14")
def test_render_redirect_to_denied_host_is_access_restricted() -> None:
    """A redirect, and a script navigation, from the allowed origin to the sentinel's private address: the browser's
    own network enforcement refuses the denied page, nothing of it is published and the sentinel is never
    contacted (the lab checks it after the scenario)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        port = lab.watch.endpoint(FORBIDDEN)[1]
        denied = f"https://{FORBIDDEN}:{port}/"
        lab.server.routes.responses["/hop"] = (302, [("Location", denied)], b"")
        script = f"<!doctype html><title>leaving</title><script>location.href = '{denied}';</script>"
        leaving = lab.page("/leaving", script.encode())
        async with service(lab, navigable=True) as running:
            redirected = await plain(running, await render(running, f"{ORIGIN}/hop"))
            scripted = await plain(running, await render(running, leaving))
            return {"redirected": redirected, "scripted": scripted}

    result = in_lab(scenario)
    redirected = result["redirected"]
    assert redirected["outcome"] == "failed", redirected
    assert redirected["codes"] == ["access_restricted"], redirected
    assert redirected["capture"] is None
    assert redirected["media_types"] == []
    assert redirected["artifacts_kept"] == 0
    assert redirected["sessions_left"] == 0
    scripted = result["scripted"]
    # The script navigates while the page loads, so the navigation itself meets the refusal: no page is captured.
    assert scripted["outcome"] == "failed", scripted
    assert scripted["codes"] == ["access_restricted"], scripted
    assert scripted["capture"] is None
    assert scripted["media_types"] == []
    assert scripted["artifacts_kept"] == 0
    assert scripted["sessions_left"] == 0


@pytest.mark.gate("R-G04")
def test_self_clearing_challenge_fixture() -> None:
    """A page that presents a challenge marker and removes it after a short delay: refused at once when no wait is
    allowed, with nothing published; delivered as the page shown after clearing when the render may wait."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/challenge", CHALLENGE)
        async with service(lab, navigable=True) as running:
            refused = await plain(running, await render(running, url, wants=RenderWants(text_chars=1000)))
            kept_after_refusal = len(running.artifacts._live)
            cleared = await plain(
                running, await render(running, url, wants=RenderWants(text_chars=1000), challenge_wait_ms=10_000)
            )
            return {"refused": refused, "kept_after_refusal": kept_after_refusal, "cleared": cleared}

    result = in_lab(scenario)
    assert detect_challenge({}, CHALLENGE, limit=len(CHALLENGE)) == ("cloudflare.interstitial",)
    refused = result["refused"]
    assert refused["outcome"] == "failed", refused
    assert refused["codes"] == ["access_restricted"], refused
    assert refused["conditions"] == ["challenge_encountered", "challenge_not_cleared"]
    assert refused["media_types"] == []
    assert refused["text"] is None
    assert refused["capture"]["retrieval_conditions"] == ["challenge_encountered", "challenge_not_cleared"]
    assert refused["capture"]["browser"]["browser_session_id"].startswith("bs_")
    assert result["kept_after_refusal"] == 0
    assert refused["sessions_left"] == 0

    cleared = result["cleared"]
    assert cleared["outcome"] == "completed", cleared
    assert cleared["codes"] == [], cleared
    assert cleared["conditions"] == [SHADOW, "challenge_encountered", "challenge_cleared"]
    assert cleared["capture"]["retrieval_conditions"] == [SHADOW, "challenge_encountered", "challenge_cleared"]
    assert "Welcome through" in cleared["text"]
    (dom,) = cleared["data"]
    assert b'id="made"' in dom
    assert detect_challenge({}, dom, limit=len(dom)) == ()
    assert cleared["sessions_left"] == 0
