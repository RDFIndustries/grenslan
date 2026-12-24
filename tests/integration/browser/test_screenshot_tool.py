"""``browser_screenshot`` over the real confined Chromium, through its handler and the core's session store (R-G09).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``), in the lab of ``test_browser_provider``.
Each screenshot is published into the store's artifact store and fetched back
through ``artifact_get``, as a consumer fetches it.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

import pytest
from test_browser_provider import Lab, in_lab
from test_interact_tool import elements, interact
from test_real_browser_sessions import APP_A, APP_B, OBSERVED_PAGE, PRINCIPAL, Service, invocation, service

from grenslan.service.browser_tools import BrowserScreenshotHandler

from browser_fixtures import png_size

pytestmark = [pytest.mark.browser, pytest.mark.gate("R-G09")]


async def shoot(running: Service, session_id: str, page_state_id: str, **arguments: Any) -> dict[str, Any]:
    """``browser_screenshot`` through its handler, as plain data."""
    arguments = {"browser_session_id": session_id, "page_state_id": page_state_id, **arguments}
    handler = BrowserScreenshotHandler(running.store, running.artifacts, running.config.data["limits"])
    assert handler.semantic_issues(arguments) == ()
    outcome = await handler(invocation(APP_A, "browser_screenshot", PRINCIPAL, arguments))
    return {
        "status": outcome.status.value,
        "result": None if outcome.result is None else json.loads(json.dumps(outcome.result)),
        "issues": [issue.to_wire() for issue in outcome.issues],
    }


async def opened(lab: Lab, running: Service) -> tuple[str, str, dict[str, str]]:
    """A session on the observed page: its ID, observed page state and element IDs by name."""
    url = lab.page("/shot", OBSERVED_PAGE)
    session_id = await running.open(APP_A)
    navigated = await running.navigate(APP_A, session_id, url, selector=None)
    assert navigated["status"] == "completed", navigated
    page_state, ids = await elements(running, session_id)
    return session_id, page_state, ids


@pytest.mark.gate("R-G19")
def test_artifact_get_returns_the_screenshots_exact_bytes_and_digest() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(lab, running)
            targets: dict[str, dict[str, Any]] = {
                "viewport": {},
                "full_page": {"target": "full_page"},
                "region": {
                    "target": "region",
                    "region": {"coordinate_space": "points", "x": 0, "y": 0, "width": 64, "height": 32},
                },
                "element": {"target": "element", "element_id": ids["Go"]},
            }
            shots = {
                target: await shoot(running, session_id, page_state, **arguments)
                for target, arguments in targets.items()
            }
            fetched = {
                target: await running.artifact_bytes(APP_A, shot["result"]["artifact"]["uri"])
                for target, shot in shots.items()
            }
            await running.close(APP_A, session_id)
            return {"shots": shots, "fetched": fetched, "page_state": page_state}

    result = in_lab(scenario)
    for target, shot in result["shots"].items():
        assert shot["status"] == "completed", (target, shot)
        artifact = shot["result"]["artifact"]
        fetched = result["fetched"][target]
        assert fetched["status"] == "completed", (target, fetched)
        assert hashlib.sha256(fetched["data"]).hexdigest() == artifact["sha256"]
        assert len(fetched["data"]) == artifact["size_bytes"]
        assert artifact["media_type"] == "image/png"
        assert shot["result"]["page"]["page_state_id"] == result["page_state"]
        assert shot["result"]["page"]["capture"]["capture_id"] == artifact["capture_id"]
        width, height = png_size(fetched["data"])
        assert artifact["metadata"]["description"].endswith(f", {width}x{height} pixels")
    assert png_size(result["fetched"]["region"]["data"]) == (64, 32)


@pytest.mark.gate("R-G19")
def test_a_text_only_client_gets_a_reference_and_no_image_bytes() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            session_id, page_state, _ = await opened(lab, running)
            shot = await shoot(running, session_id, page_state)
            await running.close(APP_A, session_id)
            return shot

    shot = in_lab(scenario)
    assert shot["status"] == "completed", shot
    assert set(shot["result"]) == {"page", "artifact"}
    assert len(json.dumps(shot)) < 4096


@pytest.mark.gate("R-G06", "R-G11")
def test_another_application_cannot_read_a_screenshot() -> None:
    """A screenshot one application captured is ``not_found`` to another application's ``artifact_get``,
    with the same answer as an unknown artifact, and stays readable to its own."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            session_id, page_state, _ = await opened(lab, running)
            shot = await shoot(running, session_id, page_state)
            uri = shot["result"]["artifact"]["uri"]
            other = await running.artifact_bytes(APP_B, uri)
            unknown = await running.artifact_bytes(APP_B, uri[:-4] + "0000")
            own = await running.artifact_bytes(APP_A, uri)
            await running.close(APP_A, session_id)
            return {"other": other, "unknown": unknown, "own": own, "digest": shot["result"]["artifact"]["sha256"]}

    result = in_lab(scenario)
    assert result["other"]["status"] == "failed"
    assert result["other"]["data"] is None
    assert [issue["code"] for issue in result["other"]["issues"]] == ["not_found"]
    assert result["other"]["issues"] == result["unknown"]["issues"]
    assert result["own"]["status"] == "completed"
    assert hashlib.sha256(result["own"]["data"]).hexdigest() == result["digest"]


def test_inline_delivery_is_the_same_png() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            session_id, page_state, _ = await opened(lab, running)
            shot = await shoot(running, session_id, page_state, delivery="inline")
            fetched = await running.artifact_bytes(APP_A, shot["result"]["artifact"]["uri"])
            await running.close(APP_A, session_id)
            return {"shot": shot, "fetched": fetched}

    result = in_lab(scenario)
    shot = result["shot"]
    assert shot["status"] == "completed", shot
    data = base64.b64decode(shot["result"]["inline"]["inline_base64"])
    assert data == result["fetched"]["data"]
    assert hashlib.sha256(data).hexdigest() == shot["result"]["artifact"]["sha256"]


def test_a_screenshot_keeps_the_page_state_for_a_following_action() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(lab, running)
            shot = await shoot(running, session_id, page_state, target="element", element_id=ids["Query"])
            filled = await interact(
                running, session_id, page_state, {"type": "fill", "element_id": ids["Query"], "value": "kept"}
            )
            await running.close(APP_A, session_id)
            return {"shot": shot, "filled": filled}

    result = in_lab(scenario)
    assert result["shot"]["status"] == "completed", result["shot"]
    assert result["filled"]["status"] == "completed", result["filled"]


def test_a_page_that_moved_since_it_was_observed_keeps_no_screenshot() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True, hosted=True) as running:
            session_id, page_state, _ = await opened(lab, running)
            page = running.hosted._pages[running.launched[0]]
            await page.evaluate("history.pushState(null, '', '/moved')")
            shot = await shoot(running, session_id, page_state, target="full_page")
            held = running.artifacts._budget.used
            await running.close(APP_A, session_id)
            return {"shot": shot, "held": held}

    result = in_lab(scenario)
    shot = result["shot"]
    assert shot["status"] == "failed", shot
    assert [issue["code"] for issue in shot["issues"]] == ["retrieval_failed"]
    assert result["held"] == 0


def test_a_screenshots_capture_names_the_page_it_shows() -> None:
    """The screenshot's capture records the session and the page state the answer reports, and ``artifact_get``
    returns that capture with the artifact (TC-022, TC-061)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with service(lab, navigable=True) as running:
            session_id, page_state, _ = await opened(lab, running)
            shot = await shoot(running, session_id, page_state)
            fetched = await running.artifact_bytes(APP_A, shot["result"]["artifact"]["uri"])
            await running.close(APP_A, session_id)
            return {"session_id": session_id, "shot": shot, "fetched": fetched}

    result = in_lab(scenario)
    shot = result["shot"]
    assert shot["status"] == "completed", shot
    page = shot["result"]["page"]
    browser = {"browser_session_id": result["session_id"], "page_state_id": page["page_state_id"]}
    assert page["capture"]["browser"] == browser
    fetched = result["fetched"]
    assert fetched["status"] == "completed", fetched
    assert fetched["capture"]["capture_id"] == shot["result"]["artifact"]["capture_id"]
    assert fetched["capture"]["browser"] == browser
