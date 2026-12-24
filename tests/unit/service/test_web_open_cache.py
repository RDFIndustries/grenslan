"""``web_open`` freshness over the retrieval cache, per owner and shared.

TC-062 Freshness, AD-379, AD-408, T-399, T-412, T-437.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

import pytest
from artifact_support import LIFETIME_SECONDS
from test_web_open_handler import (
    CHALLENGE,
    CHALLENGER,
    PLAIN,
    RENDERER,
    SHELL,
    SHELL_URL,
    STATIC,
    STATIC_URL,
    Page,
    Rig,
    codes,
    items,
    rig,
    until,
)

from grenslan.providers import contract as pc
from grenslan.service.artifacts import ArtifactRefused
from grenslan.service.browser_sessions import RENDERED_TEXT_CUT
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

pytestmark = [pytest.mark.gate("R-G18"), pytest.mark.gate("A-G03")]

NO_COPY = "no retained copy of this page is available"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def traffic(r: Rig) -> int:
    """Every request the fixture site received and every navigation the fixture browser made."""
    return len(r.site.requested) + len(r.browser.navigations)


def only(outcome: Any) -> dict[str, Any]:
    (item,) = items(outcome)
    return item


def capture(item: dict[str, Any]) -> dict[str, Any]:
    captured: dict[str, Any] = item["retrieval"]["capture"]
    return captured


def artifact_ids(item: dict[str, Any]) -> list[str]:
    return [artifact["artifact_id"] for artifact in item["retrieval"]["artifacts"]]


def other(context: InvocationContext, **changes: str) -> InvocationContext:
    fields = {
        "application_id": context.application_id,
        "user_id": context.user_id,
        "agent_id": context.agent_id,
        "instance_id": context.instance_id,
    }
    fields.update(changes)
    return InvocationContext(**fields, permissions=context.permissions)  # type: ignore[arg-type]


async def test_second_default_open_is_a_hit_with_no_traffic(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        first = only(await r.open(url=STATIC_URL))
        second = only(await r.open(url=STATIC_URL))
        assert traffic(r) == 1
        assert capture(first)["cache_status"] == "live"
        assert capture(second)["cache_status"] == "hit"
        assert capture(second)["capture_id"] == capture(first)["capture_id"]
        assert capture(second)["captured_at"] == capture(first)["captured_at"]
        assert artifact_ids(second) == artifact_ids(first)
        assert second["status"] == "completed"


async def test_default_after_reuse_window_is_live_with_new_capture(tmp_path: Path) -> None:
    clock = Clock()
    async with rig(tmp_path, cached=True, cache_clock=clock, retrieval={"reuse_ms": 600_000}) as r:
        first = only(await r.open(url=STATIC_URL))
        clock.now += 599
        assert capture(only(await r.open(url=STATIC_URL)))["cache_status"] == "hit"
        clock.now += 2
        late = only(await r.open(url=STATIC_URL))
        assert traffic(r) == 2
        assert capture(late)["cache_status"] == "live"
        assert capture(late)["capture_id"] != capture(first)["capture_id"]


async def test_reuse_ms_zero_never_reuses(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval={"reuse_ms": 0}) as r:
        await r.open(url=STATIC_URL)
        await r.open(url=STATIC_URL)
        assert traffic(r) == 2
        assert capture(only(await r.open(url=STATIC_URL, freshness="cache_only")))["cache_status"] == "hit"


async def test_browser_render_is_reused(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.browser.text = "Made by script"
        r.browser.frames = [("https://example.org/frame", b"<p>frame</p>", "Frame text")]
        first = only(await r.open(url=STATIC_URL, route="browser", representation="text"))
        second = only(await r.open(url=STATIC_URL, route="browser", representation="text"))
        assert len(r.browser.navigations) == 1
        assert capture(second)["cache_status"] == "hit"
        assert second["retrieval"]["content"] == first["retrieval"]["content"]
        assert second["retrieval"]["frames"] == first["retrieval"]["frames"]


async def test_rendered_text_cut_at_the_requested_length_is_kept(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.browser.text = "x" * 20_000
        arguments: dict[str, Any] = {"route": "browser", "representation": "text"}
        first = only(await r.open(url=STATIC_URL, execution={"max_output_bytes": 60_000}, **arguments))
        assert first["retrieval"]["omitted"] is True
        second = only(await r.open(url=STATIC_URL, execution={"max_output_bytes": 60_000}, **arguments))
        assert len(r.browser.navigations) == 1
        assert capture(second)["cache_status"] == "hit"


async def test_trimmed_item_is_not_stored(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.browser.text = "x" * 5_000
        arguments: dict[str, Any] = {"route": "browser", "representation": "text"}
        first = only(await r.open(url=STATIC_URL, execution={"max_output_bytes": 3_000}, **arguments))
        assert "resource_limit" in codes(first)
        await r.open(url=STATIC_URL, execution={"max_output_bytes": 3_000}, **arguments)
        assert len(r.browser.navigations) == 2


async def test_fresh_independent_never_reads_and_replaces(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        first = only(await r.open(url=STATIC_URL))
        fresh = only(await r.open(url=STATIC_URL, freshness="fresh_independent"))
        third = only(await r.open(url=STATIC_URL))
        assert traffic(r) == 2
        assert capture(fresh)["cache_status"] == "live"
        assert capture(fresh)["capture_id"] != capture(first)["capture_id"]
        assert capture(third)["capture_id"] == capture(fresh)["capture_id"]
        assert capture(third)["cache_status"] == "hit"


async def test_cache_only_hit_and_miss_make_no_requests(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        missed = only(await r.open(url=STATIC_URL, freshness="cache_only"))
        assert missed["status"] == "failed"
        assert [(issue["code"], issue["message"]) for issue in missed["issues"]] == [("not_found", NO_COPY)]
        missed_render = only(await r.open(url=STATIC_URL, route="browser", freshness="cache_only"))
        assert codes(missed_render) == ["not_found"]
        assert traffic(r) == 0
        await r.open(url=STATIC_URL)
        hit = only(await r.open(url=STATIC_URL, freshness="cache_only"))
        assert traffic(r) == 1
        assert capture(hit)["cache_status"] == "hit"


async def test_cache_only_hit_needs_no_deadline_or_download_allowance(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        await r.open(url=STATIC_URL)
        expired = Invocation(
            request_id="req_late",
            tool="web_open",
            arguments={"url": STATIC_URL, "freshness": "cache_only"},
            context=RENDERER,
            principal="principal-a",
            deadline=time.monotonic() - 1,
        )
        hit = only(await r.open(invocation=expired))
        assert capture(hit)["cache_status"] == "hit"
        late = Invocation(
            request_id="req_late_live",
            tool="web_open",
            arguments={"url": STATIC_URL, "freshness": "fresh_independent"},
            context=RENDERER,
            principal="principal-a",
            deadline=time.monotonic() - 1,
        )
        assert only(await r.open(invocation=late))["status"] == "timed_out"


async def test_no_store_page_is_not_reused_by_default_but_served_by_cache_only(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page(metadata=(("cache_control", "private, no-store"),))
        await r.open(url=STATIC_URL)
        second = only(await r.open(url=STATIC_URL))
        assert traffic(r) == 2
        assert capture(second)["cache_status"] == "live"
        cached = only(await r.open(url=STATIC_URL, freshness="cache_only"))
        assert capture(cached)["cache_status"] == "hit"
        assert capture(cached)["capture_id"] == capture(second)["capture_id"]


async def test_no_store_render_is_not_reused_by_default(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.browser.no_store = True
        await r.open(url=STATIC_URL, route="browser")
        await r.open(url=STATIC_URL, route="browser")
        assert len(r.browser.navigations) == 2


@pytest.mark.parametrize("share", [False, True])
async def test_other_owner_misses_even_with_sharing_on(tmp_path: Path, share: bool) -> None:
    async with rig(tmp_path, cached=True, cache_settings={"share_eligible_public_content": share}) as r:
        await r.open(url=STATIC_URL)
        for change in ({"user_id": "user-2"}, {"agent_id": "agent-2"}, {"instance_id": "i-2"}):
            stranger = only(await r.open(other(RENDERER, **change), url=STATIC_URL, freshness="cache_only"))
            assert codes(stranger) == ["not_found"], change
            assert capture(only(await r.open(other(RENDERER, **change), url=STATIC_URL)))["cache_status"] == "live"
        assert len(r.site.requested) == 4


@pytest.mark.parametrize(
    ("context", "arguments"),
    [
        (RENDERER, {"route": "http"}),
        (RENDERER, {"render": True}),
        (RENDERER, {"representation": "metadata"}),
        (RENDERER, {"challenges": "pass"}),
        (RENDERER, {"execution": {"max_output_bytes": 9_000}}),
        (PLAIN, {}),
    ],
)
async def test_key_fields_each_cause_a_miss(
    tmp_path: Path, context: InvocationContext, arguments: dict[str, Any]
) -> None:
    async with rig(tmp_path, cached=True) as r:
        await r.open(url=STATIC_URL)
        before = traffic(r)
        changed = only(await r.open(context, url=STATIC_URL, **arguments))
        assert traffic(r) == before + 1
        assert capture(changed)["cache_status"] == "live"


async def test_challenge_pass_entry_is_not_served_to_refuse_or_unpermitted(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval={"challenges": "allow_passive"}) as r:
        passed = only(await r.open(CHALLENGER, url=STATIC_URL, route="browser", challenges="pass"))
        assert capture(passed)["cache_status"] == "live"
        for context, challenges in ((CHALLENGER, "refuse"), (RENDERER, "pass"), (RENDERER, "refuse")):
            answer = only(await r.open(context, url=STATIC_URL, route="browser", challenges=challenges))
            assert capture(answer)["capture_id"] != capture(passed)["capture_id"], (context, challenges)
        again = only(await r.open(CHALLENGER, url=STATIC_URL, route="browser", challenges="pass"))
        assert capture(again)["capture_id"] == capture(passed)["capture_id"]


async def test_failures_and_challenge_records_are_not_stored(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        flaky = "https://example.org/flaky"
        challenged = "https://example.org/challenged"
        issue = pc.Issue("network_error", "the connection failed", retryable=True)
        r.site.pages[flaky] = Page(body=None, outcome="failed", issues=(issue,))
        r.site.pages[challenged] = Page(body=CHALLENGE)
        for url in (flaky, challenged):
            await r.open(url=url, route="http")
            await r.open(url=url, route="http")
            assert r.site.requested.count(url) == 2, url
            assert codes(only(await r.open(url=url, route="http", freshness="cache_only"))) == ["not_found"]


async def test_a_retryable_status_page_is_not_stored(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page(status=503)
        first = only(await r.open(url=STATIC_URL, route="http"))
        assert first["status"] == "partial"
        await r.open(url=STATIC_URL, route="http")
        assert len(r.site.requested) == 2


async def test_a_missing_page_is_stored(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page(status=404)
        await r.open(url=STATIC_URL, route="http")
        second = only(await r.open(url=STATIC_URL, route="http"))
        assert len(r.site.requested) == 1
        assert second["status"] == "partial"
        assert capture(second)["cache_status"] == "hit"


async def test_released_artifact_makes_the_next_open_live(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        first = only(await r.open(url=STATIC_URL))
        (artifact_id,) = artifact_ids(first)
        assert r.artifacts.store.release(RENDERER, artifact_id).artifact is not None
        second = only(await r.open(url=STATIC_URL))
        assert traffic(r) == 2
        assert capture(second)["cache_status"] == "live"


async def test_expired_artifact_makes_the_next_open_live(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        await r.open(url=STATIC_URL)
        r.artifacts.clock.advance(LIFETIME_SECONDS)
        r.artifacts.store.expire()
        assert codes(only(await r.open(url=STATIC_URL, freshness="cache_only"))) == ["not_found"]


async def test_a_hit_reports_the_artifact_current_state(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        first = only(await r.open(url=STATIC_URL))
        (artifact_id,) = artifact_ids(first)
        r.artifacts.clock.advance(10)
        current = r.artifacts.store.describe(RENDERER, artifact_id).artifact
        second = only(await r.open(url=STATIC_URL))
        assert second["retrieval"]["artifacts"] == [current]


async def test_cache_max_entries_zero_keeps_unsupported_capability(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval={"cache_max_entries": 0}) as r:
        for freshness in ("cache_only", "revalidate"):
            assert codes(only(await r.open(url=STATIC_URL, freshness=freshness))) == ["unsupported_capability"]
        await r.open(url=STATIC_URL)
        await r.open(url=STATIC_URL)
        assert traffic(r) == 2


# Revalidation

ETAGGED = (("etag", '"v1"'),)


async def test_revalidate_304_answers_revalidated_without_staging(tmp_path: Path) -> None:
    clock = Clock()
    async with rig(tmp_path, cached=True, cache_clock=clock) as r:
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED)
        first = only(await r.open(url=STATIC_URL))
        published = r.published()
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED, not_modified=True)
        clock.now += 500
        checked = only(await r.open(url=STATIC_URL, freshness="revalidate"))
        assert r.site.conditionals[-1] == ('"v1"', None)
        assert capture(checked)["cache_status"] == "revalidated"
        assert capture(checked)["capture_id"] == capture(first)["capture_id"]
        assert capture(checked)["captured_at"] == capture(first)["captured_at"]
        assert capture(checked)["revalidated_at"] == "2026-12-07T12:30:00.000Z"
        assert artifact_ids(checked) == artifact_ids(first)
        assert r.published() == published
        clock.now += 500
        reused = only(await r.open(url=STATIC_URL))
        assert capture(reused)["cache_status"] == "hit"
        assert "revalidated_at" not in capture(reused)
        assert len(r.site.requested) == 2


async def test_revalidate_sends_last_modified_when_there_is_no_etag(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        modified = (("last_modified", "Mon, 07 Dec 2026 10:00:00 GMT"),)
        r.site.pages[STATIC_URL] = Page(metadata=modified, not_modified=True)
        await r.open(url=STATIC_URL)
        checked = only(await r.open(url=STATIC_URL, freshness="revalidate"))
        assert r.site.conditionals[-1] == (None, "Mon, 07 Dec 2026 10:00:00 GMT")
        assert capture(checked)["cache_status"] == "revalidated"


async def test_revalidate_200_replaces_with_live(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED)
        first = only(await r.open(url=STATIC_URL))
        changed = only(await r.open(url=STATIC_URL, freshness="revalidate"))
        assert capture(changed)["cache_status"] == "live"
        assert capture(changed)["capture_id"] != capture(first)["capture_id"]
        assert "revalidation_unconditional" not in capture(changed).get("retrieval_conditions", [])
        reused = only(await r.open(url=STATIC_URL))
        assert capture(reused)["capture_id"] == capture(changed)["capture_id"]


@pytest.mark.parametrize("status", [404, 410])
async def test_revalidate_gone_page_replaces_entry_as_default_would_keep_it(tmp_path: Path, status: int) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED)
        first = only(await r.open(url=STATIC_URL))
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED, status=status)
        gone = only(await r.open(url=STATIC_URL, freshness="revalidate"))
        assert gone["status"] == "partial"
        assert capture(gone)["cache_status"] == "live"
        retained = only(await r.open(url=STATIC_URL, freshness="cache_only"))
        assert capture(retained)["capture_id"] == capture(gone)["capture_id"] != capture(first)["capture_id"]


async def test_revalidate_without_validator_is_live_unconditional(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        first = only(await r.open(url=STATIC_URL))
        again = only(await r.open(url=STATIC_URL, freshness="revalidate"))
        assert r.site.conditionals[-1] == (None, None)
        assert capture(again)["cache_status"] == "live"
        assert capture(again)["capture_id"] != capture(first)["capture_id"]
        assert "revalidation_unconditional" in capture(again)["retrieval_conditions"]


async def test_revalidate_browser_entry_renders_live_unconditional(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        await r.open(url=STATIC_URL, route="browser")
        again = only(await r.open(url=STATIC_URL, route="browser", freshness="revalidate"))
        assert len(r.browser.navigations) == 2
        assert capture(again)["cache_status"] == "live"
        assert "revalidation_unconditional" in capture(again)["retrieval_conditions"]


async def test_revalidate_without_entry_is_plain_live(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        fresh = only(await r.open(url=STATIC_URL, freshness="revalidate"))
        assert capture(fresh)["cache_status"] == "live"
        assert "revalidation_unconditional" not in capture(fresh).get("retrieval_conditions", [])
        assert capture(only(await r.open(url=STATIC_URL)))["cache_status"] == "hit"


async def test_a_failed_call_never_releases_a_retained_answer_it_reused(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        limit = {"max_output_bytes": 1500}
        first = only(await r.open(url=STATIC_URL, execution=limit))
        unfit = await r.open(urls=[STATIC_URL, "https://example.org/other"], execution=limit)
        assert unfit.result is None
        assert all(r.artifacts.store.describe(RENDERER, i).artifact is not None for i in artifact_ids(first))
        assert capture(only(await r.open(url=STATIC_URL, execution=limit)))["cache_status"] == "hit"


async def test_revalidated_answer_whose_artifact_was_released_meanwhile_is_acquired_live(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED, not_modified=True)
        first = only(await r.open(url=STATIC_URL))
        gate = asyncio.Event()
        r.site.pages[STATIC_URL].gate = gate
        checking = asyncio.ensure_future(r.open(url=STATIC_URL, freshness="revalidate"))
        await until(lambda: len(r.site.requested) >= 2)
        for artifact_id in artifact_ids(first):
            r.artifacts.store.release(RENDERER, artifact_id)
        gate.set()
        checked = only(await checking)
        assert capture(checked)["cache_status"] == "live"
        assert capture(checked)["capture_id"] != capture(first)["capture_id"]
        assert all(a["availability"] == "available" for a in checked["retrieval"]["artifacts"])


async def test_revalidate_auto_escalated_entry_renders_live_unconditional(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[SHELL_URL] = Page(SHELL)
        first = only(await r.open(url=SHELL_URL))
        assert capture(first)["method"] == "browser"
        again = only(await r.open(url=SHELL_URL, freshness="revalidate"))
        assert capture(again)["cache_status"] == "live"
        assert "revalidation_unconditional" in capture(again)["retrieval_conditions"]
        assert len(r.site.requested) == 1
        assert len(r.browser.navigations) == 2


async def test_revalidate_without_validator_keeps_its_condition_when_auto_escalates(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        await r.open(url=STATIC_URL)
        r.site.pages[STATIC_URL] = Page(SHELL)
        again = only(await r.open(url=STATIC_URL, freshness="revalidate"))
        assert capture(again)["method"] == "browser"
        assert capture(again)["retrieval_conditions"][:2] == [
            "auto_escalated:script_shell",
            "revalidation_unconditional",
        ]


async def test_revalidate_200_keeps_the_route_choice_issue(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED)
        first = only(await r.open(url=STATIC_URL, render=False, representation="image"))
        again = only(await r.open(url=STATIC_URL, render=False, representation="image", freshness="revalidate"))
        assert capture(again)["cache_status"] == "live"
        assert again["issues"] == first["issues"]
        assert codes(again) == ["unsupported_capability"]


async def test_a_direct_answer_whose_limit_issue_reads_like_a_text_cut_is_not_kept(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        cut = pc.Issue("resource_limit", f"{RENDERED_TEXT_CUT} 10 characters")
        r.site.pages[STATIC_URL] = Page(issues=(cut,))
        first = only(await r.open(url=STATIC_URL, route="http"))
        assert codes(first) == ["resource_limit"]
        again = only(await r.open(url=STATIC_URL, route="http"))
        assert capture(again)["cache_status"] == "live"


# Sharing between contexts (retrieval.cache_sharing)

SHARED = {"cache_sharing": "application"}
USER_2 = other(RENDERER, user_id="user-2")
USER_3 = other(RENDERER, user_id="user-3")
APP_2 = other(RENDERER, application_id="app-b")


def the_artifact(item: dict[str, Any]) -> dict[str, Any]:
    (artifact,) = item["retrieval"]["artifacts"]
    found: dict[str, Any] = artifact
    return found


async def test_application_scope_shares_between_users(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        first = only(await r.open(url=STATIC_URL))
        second = only(await r.open(USER_2, url=STATIC_URL))
        assert len(r.site.requested) == 1
        assert second["status"] == "completed"
        assert capture(second)["cache_status"] == "hit"
        assert capture(second)["capture_id"] == capture(first)["capture_id"]
        assert capture(second)["captured_at"] == capture(first)["captured_at"]
        assert capture(second)["source_id"] != capture(first)["source_id"]
        mine, theirs = the_artifact(second), the_artifact(first)
        assert mine["artifact_id"] != theirs["artifact_id"]
        assert (mine["sha256"], mine["size_bytes"]) == (theirs["sha256"], theirs["size_bytes"])
        assert mine["source_id"] == capture(second)["source_id"]
        assert r.artifacts.store.describe(USER_2, mine["artifact_id"]).artifact is not None
        assert r.artifacts.store.describe(USER_2, theirs["artifact_id"]).artifact is None
        assert second["retrieval"].get("content") == first["retrieval"].get("content")


async def test_application_scope_never_crosses_applications(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        await r.open(url=STATIC_URL)
        assert codes(only(await r.open(APP_2, url=STATIC_URL, freshness="cache_only"))) == ["not_found"]
        assert capture(only(await r.open(APP_2, url=STATIC_URL)))["cache_status"] == "live"
        assert len(r.site.requested) == 2


async def test_all_applications_shares_across_applications(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval={"cache_sharing": "all_applications"}) as r:
        first = only(await r.open(url=STATIC_URL))
        second = only(await r.open(APP_2, url=STATIC_URL))
        assert len(r.site.requested) == 1
        assert capture(second)["capture_id"] == capture(first)["capture_id"]


async def test_owner_mode_keeps_each_context_apart(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        await r.open(url=STATIC_URL)
        assert capture(only(await r.open(USER_2, url=STATIC_URL)))["cache_status"] == "live"
        assert len(r.site.requested) == 2


async def test_a_shared_render_keeps_its_browser_block(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        first = only(await r.open(url=STATIC_URL, route="browser"))
        second = only(await r.open(USER_2, url=STATIC_URL, route="browser"))
        assert len(r.browser.navigations) == 1
        assert capture(second)["browser"] == capture(first)["browser"]
        assert capture(second)["source_id"] != capture(first)["source_id"]


@pytest.mark.parametrize(
    ("metadata", "maker_hits"),
    [((("private_response", True),), True), ((("cache_control", "no-store"),), False)],
    ids=["private", "no-store"],
)
async def test_a_page_private_to_its_visitor_is_not_shared(
    tmp_path: Path, metadata: tuple[tuple[str, Any], ...], maker_hits: bool
) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        r.site.pages[STATIC_URL] = Page(metadata=metadata)
        await r.open(url=STATIC_URL, route="http")
        assert codes(only(await r.open(USER_2, url=STATIC_URL, route="http", freshness="cache_only"))) == ["not_found"]
        assert capture(only(await r.open(USER_2, url=STATIC_URL, route="http")))["cache_status"] == "live"
        again = only(await r.open(url=STATIC_URL, route="http"))
        assert (capture(again)["cache_status"] == "hit") is maker_hits


async def test_an_answer_whose_provider_reports_no_privacy_fact_is_not_shared(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        r.site.pages[STATIC_URL] = Page(reports_private=False)
        await r.open(url=STATIC_URL, route="http")
        assert capture(only(await r.open(USER_2, url=STATIC_URL, route="http")))["cache_status"] == "live"
        assert capture(only(await r.open(url=STATIC_URL, route="http")))["cache_status"] == "hit"


async def test_a_render_private_to_its_visitor_is_not_shared(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        r.browser.private_response = True
        await r.open(url=STATIC_URL, route="browser")
        await r.open(USER_2, url=STATIC_URL, route="browser")
        assert len(r.browser.navigations) == 2
        assert capture(only(await r.open(url=STATIC_URL, route="browser")))["cache_status"] == "hit"


async def test_cache_only_answers_another_contexts_shared_entry(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        first = only(await r.open(url=STATIC_URL))
        shared = only(await r.open(USER_2, url=STATIC_URL, freshness="cache_only"))
        assert capture(shared)["capture_id"] == capture(first)["capture_id"]
        assert len(r.site.requested) == 1


async def test_different_permissions_never_share(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        await r.open(url=STATIC_URL)
        plain = only(await r.open(other(PLAIN, user_id="user-2"), url=STATIC_URL))
        assert capture(plain)["cache_status"] == "live"


async def test_the_maker_releasing_keeps_the_other_copy_and_reattaches(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        first = only(await r.open(url=STATIC_URL))
        second = only(await r.open(USER_2, url=STATIC_URL))
        theirs, mine = the_artifact(first)["artifact_id"], the_artifact(second)["artifact_id"]
        assert r.artifacts.store.release(RENDERER, theirs).artifact is not None
        async with r.artifacts.store.deliver(USER_2, mine) as delivery:
            assert await delivery.read_all() == STATIC
        again = only(await r.open(url=STATIC_URL))
        assert len(r.site.requested) == 1
        assert capture(again)["cache_status"] == "hit"
        assert capture(again)["capture_id"] == capture(first)["capture_id"]
        assert capture(again)["source_id"] == capture(first)["source_id"]
        assert the_artifact(again)["artifact_id"] not in (theirs, mine)


async def test_the_sole_holder_releasing_makes_the_next_open_live(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        first = only(await r.open(url=STATIC_URL))
        assert r.artifacts.store.release(RENDERER, the_artifact(first)["artifact_id"]).artifact is not None
        assert capture(only(await r.open(USER_2, url=STATIC_URL)))["cache_status"] == "live"
        assert len(r.site.requested) == 2


async def test_a_repeated_hit_answers_the_same_record(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        await r.open(url=STATIC_URL)
        once = the_artifact(only(await r.open(USER_2, url=STATIC_URL)))["artifact_id"]
        twice = the_artifact(only(await r.open(USER_2, url=STATIC_URL)))["artifact_id"]
        assert once == twice
        assert r.published() == 2


async def test_a_hit_over_the_application_share_fails_without_traffic(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED, artifact_share=len(STATIC)) as r:
        first = only(await r.open(url=STATIC_URL))
        refused = only(await r.open(USER_2, url=STATIC_URL))
        assert refused["status"] == "failed"
        assert codes(refused) == ["resource_limit"]
        assert refused["issues"][0]["retryable"] is True
        assert refused["issues"][0]["message"] == "the artifact storage limit is reached; retry later"
        assert len(r.site.requested) == 1
        assert r.artifacts.store.describe(RENDERER, the_artifact(first)["artifact_id"]).artifact is not None


async def test_corrupt_shared_bytes_make_the_next_open_live(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        await r.open(url=STATIC_URL)
        mine = the_artifact(only(await r.open(USER_2, url=STATIC_URL)))["artifact_id"]
        (stored,) = r.artifacts.directory.iterdir()
        stored.chmod(0o600)
        stored.write_bytes(b"TAMPERED")
        with pytest.raises(ArtifactRefused):
            async with r.artifacts.store.deliver(USER_2, mine):
                pytest.fail("damaged bytes were served")
        assert capture(only(await r.open(USER_3, url=STATIC_URL)))["cache_status"] == "live"
        assert len(r.site.requested) == 2


async def test_a_call_that_does_not_fit_releases_the_records_it_received(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        first = only(await r.open(url=STATIC_URL))
        unfit = await r.open(USER_2, urls=[STATIC_URL, STATIC_URL], execution={"max_output_bytes": 200})
        assert unfit.result is None
        assert r.published() == 1
        assert r.artifacts.store.describe(RENDERER, the_artifact(first)["artifact_id"]).artifact is not None


async def test_fresh_independent_replaces_the_shared_entry(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        await r.open(url=STATIC_URL)
        fresh = only(await r.open(USER_2, url=STATIC_URL, freshness="fresh_independent"))
        assert capture(fresh)["cache_status"] == "live"
        third = only(await r.open(USER_3, url=STATIC_URL))
        assert capture(third)["capture_id"] == capture(fresh)["capture_id"]
        assert len(r.site.requested) == 2


async def test_no_log_line_of_a_shared_hit_names_the_maker(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        first = only(await r.open(other(RENDERER, user_id="maker-user"), url=STATIC_URL))
        caplog.clear()
        caplog.set_level(logging.DEBUG)
        await r.open(USER_2, url=STATIC_URL)
        logged = caplog.text
        assert "maker-user" not in logged
        assert the_artifact(first)["artifact_id"] not in logged
        assert capture(first)["source_id"] not in logged


async def test_revalidating_another_contexts_entry_answers_revalidated(tmp_path: Path) -> None:
    clock = Clock()
    async with rig(tmp_path, cached=True, cache_clock=clock, retrieval=SHARED) as r:
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED)
        first = only(await r.open(url=STATIC_URL))
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED, not_modified=True)
        clock.now += 500
        checked = only(await r.open(USER_2, url=STATIC_URL, freshness="revalidate"))
        assert r.site.conditionals[-1] == ('"v1"', None)
        assert capture(checked)["cache_status"] == "revalidated"
        assert capture(checked)["capture_id"] == capture(first)["capture_id"]
        assert artifact_ids(checked) != artifact_ids(first)
        clock.now += 500
        assert capture(only(await r.open(url=STATIC_URL)))["cache_status"] == "hit"
        assert len(r.site.requested) == 2


async def test_a_gone_page_on_revalidation_ends_the_shared_entry_for_everyone(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED)
        first = only(await r.open(url=STATIC_URL))
        r.site.pages[STATIC_URL] = Page(status=410)
        gone = only(await r.open(USER_2, url=STATIC_URL, freshness="revalidate"))
        assert capture(gone)["cache_status"] == "live"
        maker = only(await r.open(url=STATIC_URL, freshness="cache_only"))
        assert capture(maker)["capture_id"] == capture(gone)["capture_id"]
        assert capture(maker)["capture_id"] != capture(first)["capture_id"]
        assert maker["status"] == "partial"
        assert len(r.site.requested) == 2


async def test_a_revalidation_never_renews_an_entry_kept_while_it_was_checked(tmp_path: Path) -> None:
    clock = Clock()
    async with rig(tmp_path, cached=True, cache_clock=clock, retrieval={"reuse_ms": 600_000}) as r:
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED)
        await r.open(url=STATIC_URL)
        gate = asyncio.Event()
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED, not_modified=True, gate=gate)
        clock.now += 100
        checking = asyncio.ensure_future(r.open(url=STATIC_URL, freshness="revalidate"))
        await until(lambda: len(r.site.requested) >= 2)
        # A newer answer, with another validator, is kept while the older one is being checked.
        r.site.pages[STATIC_URL] = Page(metadata=(("etag", '"v2"'),))
        newer = only(await r.open(url=STATIC_URL, freshness="fresh_independent"))
        clock.now += 400
        gate.set()
        assert capture(only(await checking))["cache_status"] == "revalidated"
        # The 304 confirmed the older answer, not the newer one: the newer one keeps the time it was kept.
        clock.now += 201
        late = only(await r.open(url=STATIC_URL))
        assert capture(late)["cache_status"] == "live"
        assert capture(late)["capture_id"] != capture(newer)["capture_id"]


@pytest.mark.parametrize(
    ("metadata", "maker_hits"),
    [((("private_response", True),), True), ((("cache_control", "no-store"),), False)],
    ids=["private", "no-store"],
)
async def test_a_304_private_to_its_visitor_stops_sharing_the_entry(
    tmp_path: Path, metadata: tuple[tuple[str, Any], ...], maker_hits: bool
) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED)
        first = only(await r.open(url=STATIC_URL))
        r.site.pages[STATIC_URL] = Page(metadata=(*ETAGGED, *metadata), not_modified=True)
        checked = only(await r.open(USER_2, url=STATIC_URL, freshness="revalidate"))
        assert capture(checked)["cache_status"] == "revalidated"
        assert capture(checked)["capture_id"] == capture(first)["capture_id"]
        # The checked response said the page is private to its visitor: the entry answers its maker only.
        assert codes(only(await r.open(USER_3, url=STATIC_URL, freshness="cache_only"))) == ["not_found"]
        kept = only(await r.open(url=STATIC_URL, freshness="cache_only"))
        assert capture(kept)["capture_id"] == capture(first)["capture_id"]
        r.site.pages[STATIC_URL] = Page(metadata=ETAGGED)
        reused = only(await r.open(url=STATIC_URL))
        assert (capture(reused)["cache_status"] == "hit") is maker_hits


@pytest.mark.gate("A-G03")
@pytest.mark.parametrize("sharing", [{}, SHARED])
async def test_an_absent_entry_and_another_contexts_entry_answer_alike(tmp_path: Path, sharing: dict[str, str]) -> None:
    """Whether another context holds a private copy of a page is never told by how a miss is answered."""
    async with rig(tmp_path, cached=True, retrieval=sharing) as r:
        await r.open(url=STATIC_URL, route="http", representation="metadata")
        stranger = other(RENDERER, application_id="app-other")
        held_elsewhere = only(await r.open(stranger, url=STATIC_URL, freshness="cache_only"))
        never_held = only(await r.open(stranger, url=SHELL_URL, freshness="cache_only"))
    for item in (held_elsewhere, never_held):
        item.pop("requested_url")
    assert held_elsewhere == never_held
