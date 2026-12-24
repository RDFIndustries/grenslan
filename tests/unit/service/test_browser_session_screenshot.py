"""``browser_screenshot`` in the core's session store: ownership, page states, elements and publication (R-G09).

Each screenshot is published as the original of its own browser capture,
through the same ``CaptureStaging`` as an observation's screenshot; the
session's page state and element IDs stay current.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest
from browser_session_support import LIFETIME_MS, PROFILE, PROVIDER, SCREENSHOT_PNG
from test_browser_capture import FETCHER, MOVED, NAVIGATED, NOT_FETCHING, STRANGER, Rig, call, rig

from grenslan.contracts.envelope import Issue
from grenslan.providers import contract as pc
from grenslan.service.browser_sessions import (
    PAGE_CHANGED_MESSAGE,
    ObserveRequest,
    ScreenshotAnswer,
    ScreenshotOrder,
)
from grenslan.service.context import InvocationContext

pytestmark = pytest.mark.gate("R-G09")


async def observed(r: Rig, context: InvocationContext = FETCHER) -> tuple[str, str, dict[str, str]]:
    """A navigated, observed session of ``context``: its ID, page state and element IDs by name."""
    session_id = await r.open(context)
    answer = await r.sessions.observe(call(context), session_id, ObserveRequest(("elements",), 16_000))
    assert answer.page is not None, answer.issues
    assert answer.content is not None
    assert answer.content.elements is not None
    names = {element.name or "": element.element_id for element in answer.content.elements}
    return session_id, answer.page.page_state_id, names


async def shoot(
    r: Rig, session_id: str, order: ScreenshotOrder, context: InvocationContext = FETCHER
) -> ScreenshotAnswer:
    return await r.sessions.screenshot(call(context, "browser_screenshot"), session_id, order)


def nothing_kept(r: Rig) -> None:
    """No artifact is live and no byte or file is held; a released artifact may still be remembered."""
    assert r.artifacts.store._live == {}
    assert r.artifacts.budget.used == 0
    assert r.files() == []


def codes(answer: ScreenshotAnswer) -> list[str]:
    return [issue.code.value for issue in answer.issues]


async def test_a_screenshot_is_published_as_the_original_of_its_own_capture(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"))
    assert answer.outcome == "completed", answer.issues
    assert answer.page is not None
    assert answer.artifact is not None
    assert answer.page.page_state_id == page_state
    assert answer.page.capture is not None
    assert answer.page.capture["capture_id"] == answer.artifact["capture_id"]
    assert answer.page.capture["final_url"] == NAVIGATED
    assert answer.artifact["media_type"] == "image/png"
    assert answer.artifact["sha256"] == hashlib.sha256(SCREENSHOT_PNG).hexdigest()
    assert answer.artifact["metadata"]["description"] == (
        f"a viewport screenshot of the rendered page in browser session {session_id}, requested for page state "
        f"{page_state}, 3x2 pixels"
    )


async def test_two_screenshots_get_distinct_captures(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        first = await shoot(r, session_id, ScreenshotOrder(page_state, "full_page"))
        second = await shoot(r, session_id, ScreenshotOrder(page_state, "full_page"))
    assert first.artifact is not None
    assert second.artifact is not None
    assert first.artifact["capture_id"] != second.artifact["capture_id"]
    assert first.artifact["sha256"] == second.artifact["sha256"]


async def test_an_old_page_state_is_stale_and_the_browser_is_not_called(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, _, _ = await observed(r)
        answer = await shoot(r, session_id, ScreenshotOrder("ps_old", "viewport"))
        assert r.fake.screenshots == []
    assert (answer.outcome, codes(answer)) == ("failed", ["stale_handle"])


@pytest.mark.gate("R-G07")
async def test_an_unknown_element_is_stale(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "element", element_id="el_forged"))
        assert r.fake.screenshots == []
    assert (answer.outcome, codes(answer)) == ("failed", ["stale_handle"])


@pytest.mark.gate("R-G07")
async def test_another_session_s_element_is_stale(tmp_path: Path) -> None:
    """An element ID observed in another session of the same caller is refused before the browser is called."""
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        _, _, foreign = await observed(r)
        (foreign_id, *_) = foreign.values()
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "element", element_id=foreign_id))
        assert r.fake.screenshots == []
    assert (answer.outcome, codes(answer)) == ("failed", ["stale_handle"])


async def test_a_region_and_an_element_reach_the_provider_as_given(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, names = await observed(r)
        region = {"coordinate_space": "pixels", "x": 1, "y": 2.5, "width": 30, "height": 40}
        await shoot(r, session_id, ScreenshotOrder(page_state, "region", region=region))
        await shoot(r, session_id, ScreenshotOrder(page_state, "element", element_id=names["Next"]))
        (by_region, _), (by_element, _) = r.fake.screenshots
    assert by_region.target == "region"
    assert by_region.region == pc.Region("pixels", 1, 2.5, 30, 40)
    assert by_region.page_state == by_element.page_state
    assert by_element.target == "element"
    assert by_element.element is not None
    assert by_element.element.endswith(":e1")


async def test_element_ids_stay_current_after_a_screenshot(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, names = await observed(r)
        before = r.sessions.element_handle(call(), session_id, page_state, names["Next"])
        await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"))
        after = r.sessions.element_handle(call(), session_id, page_state, names["Next"])
    assert isinstance(before, str)
    assert after == before


async def test_a_screenshot_while_another_action_runs_is_a_conflict(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        r.fake.screenshot_gate = gate = asyncio.Event()
        first = asyncio.ensure_future(shoot(r, session_id, ScreenshotOrder(page_state, "viewport")))
        while not r.fake.screenshots:
            await asyncio.sleep(0)
        second = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"))
        gate.set()
        done = await first
    assert (second.outcome, codes(second)) == ("failed", ["conflict"])
    assert done.outcome == "completed"


@pytest.mark.gate("R-G07")
async def test_another_contexts_session_is_not_found(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        theirs = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"), STRANGER)
        unknown = await shoot(r, "bs_unknown", ScreenshotOrder(page_state, "viewport"))
        assert r.fake.screenshots == []
    assert theirs.issues == unknown.issues
    assert (theirs.outcome, codes(theirs)) == ("failed", ["not_found"])


async def test_a_moved_page_keeps_no_screenshot(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        r.fake.screenshot_url = MOVED
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"))
        nothing_kept(r)
    assert (answer.outcome, codes(answer)) == ("failed", ["retrieval_failed"])
    assert answer.artifact is None


async def test_a_page_that_changed_during_the_capture_moves_the_session_to_a_new_page_state(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, names = await observed(r)
        r.fake.screenshot_page_state = "provider.page.changed"
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "full_page"))
        old_element = r.sessions.element_handle(call(), session_id, page_state, names["Next"])
        assert answer.page is not None
        r.fake.screenshot_page_state = None
        again = await shoot(r, session_id, ScreenshotOrder(answer.page.page_state_id, "viewport"))
        older = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"))
    assert answer.outcome == "partial"
    assert [(issue.code.value, issue.message) for issue in answer.issues] == [
        ("stale_handle", PAGE_CHANGED_MESSAGE.format(page_state=page_state))
    ]
    assert answer.artifact is not None
    assert answer.page.page_state_id != page_state
    assert answer.page.capture is not None
    assert isinstance(old_element, Issue)
    assert old_element.code.value == "stale_handle"
    assert again.outcome == "completed", again.issues
    assert (older.outcome, codes(older)) == ("failed", ["stale_handle"])


async def test_a_moved_page_in_a_new_page_state_keeps_no_screenshot(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        r.fake.screenshot_page_state = "provider.page.changed"
        r.fake.screenshot_url = MOVED
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "full_page"))
        nothing_kept(r)
    assert (answer.outcome, codes(answer)) == ("failed", ["retrieval_failed"])


async def test_a_deployment_without_artifacts_refuses_with_artifact_unavailable(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.sessions._artifacts = None
        session_id, page_state, _ = await observed(r)
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"))
        nothing_kept(r)
    assert answer.outcome == "failed"
    assert [(issue.code.value, issue.message) for issue in answer.issues] == [
        ("artifact_unavailable", "this deployment does not publish browser artifacts")
    ]


async def test_a_storage_refusal_is_reported_instead_of_the_providers_failure(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r, NOT_FETCHING)
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"), NOT_FETCHING)
        nothing_kept(r)
    assert answer.outcome == "failed"
    assert codes(answer) == ["artifact_unavailable"]
    assert "screenshot" in answer.issues[0].message


async def test_a_canceled_screenshot_leaves_no_artifact(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        r.fake.stage_gate = asyncio.Event()
        shooting = asyncio.ensure_future(shoot(r, session_id, ScreenshotOrder(page_state, "viewport")))
        await r.fake.stage_held.wait()
        shooting.cancel()
        r.fake.stage_gate.set()
        with pytest.raises(asyncio.CancelledError):
            await shooting
        nothing_kept(r)


async def test_a_session_without_a_page_is_invalid(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        created = await r.sessions.create(
            call(FETCHER, "browser_session_create"),
            PROVIDER,
            pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, False),
        )
        assert created.session is not None
        answer = await shoot(r, created.session.session_id, ScreenshotOrder("ps_any", "viewport"))
    assert (answer.outcome, codes(answer)) == ("failed", ["invalid_request"])


async def test_a_screenshots_capture_names_its_session_and_page_state(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"))
        assert answer.artifact is not None
        stored = r.artifacts.store.capture_of(FETCHER, answer.artifact["artifact_id"])
    assert answer.page is not None
    assert answer.page.capture is not None
    browser = {"browser_session_id": session_id, "page_state_id": page_state}
    assert answer.page.capture["browser"] == browser
    assert stored is not None
    assert stored["browser"] == browser


async def test_a_screenshot_of_a_page_that_changed_names_the_new_page_state(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        r.fake.screenshot_page_state = "provider.page.changed"
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "full_page"))
        assert answer.artifact is not None
        stored = r.artifacts.store.capture_of(FETCHER, answer.artifact["artifact_id"])
    assert answer.outcome == "partial"
    assert codes(answer) == ["stale_handle"]
    assert answer.page is not None
    assert answer.page.page_state_id != page_state
    assert answer.page.capture is not None
    browser = {"browser_session_id": session_id, "page_state_id": answer.page.page_state_id}
    assert answer.page.capture["browser"] == browser
    assert stored is not None
    assert stored["browser"] == browser


async def test_a_changed_page_screenshot_describes_the_page_state_it_was_requested_for(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        r.fake.screenshot_page_state = "provider.page.changed"
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"))
    assert answer.artifact is not None
    assert answer.page is not None
    assert answer.page.page_state_id != page_state
    assert f"requested for page state {page_state}," in answer.artifact["metadata"]["description"]


async def test_screenshot_capture_records_background_writes(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state, _ = await observed(r)
        r.fake.background_writes = 3
        answer = await shoot(r, session_id, ScreenshotOrder(page_state, "viewport"))
    assert answer.outcome == "completed", answer.issues
    assert answer.page is not None
    assert answer.page.capture is not None
    assert answer.page.capture["retrieval_conditions"] == ["background_writes_refused:3"]
