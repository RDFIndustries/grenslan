"""Identical ``web_open`` requests in flight share one acquisition (TC-062 Freshness, T-446)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from test_web_open_cache import artifact_ids, capture, only, other
from test_web_open_handler import RENDERER, STATIC_URL, Page, Rig, codes, items, rig, until

from grenslan.providers import contract as pc
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.execution import CancelReason

pytestmark = [pytest.mark.gate("R-G18"), pytest.mark.gate("A-G03")]


def call(request_id: str, context: InvocationContext = RENDERER, **arguments: Any) -> Invocation:
    return Invocation(
        request_id=request_id, tool="web_open", arguments=arguments, context=context, principal="principal-a"
    )


def held(r: Rig, page: Page | None = None) -> asyncio.Event:
    """Hold the site's answer for STATIC_URL until the returned event is set."""
    gate = asyncio.Event()
    r.site.pages[STATIC_URL] = page or Page()
    r.site.pages[STATIC_URL].gate = gate
    return gate


def started(r: Rig, n: int = 1) -> Any:
    return until(lambda: len(r.site.requested) >= n)


def conditions_of(item: dict[str, Any]) -> list[str]:
    return list(capture(item).get("retrieval_conditions", []))


async def test_duplicate_urls_in_one_batch_make_one_request(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        first, second = items(await r.open(urls=[STATIC_URL, STATIC_URL]))
        assert len(r.site.requested) == 1
        assert capture(first)["cache_status"] == "live"
        assert capture(second)["cache_status"] == "hit"
        assert "coalesced" in conditions_of(second)
        assert capture(second)["capture_id"] == capture(first)["capture_id"]
        assert artifact_ids(second) == artifact_ids(first)


async def test_concurrent_calls_share_one_request(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        gate = held(r)
        leading = asyncio.ensure_future(r.open(invocation=call("req_lead", url=STATIC_URL)))
        await started(r)
        following = asyncio.ensure_future(r.open(invocation=call("req_follow", url=STATIC_URL)))
        await asyncio.sleep(0.05)
        assert not following.done()
        gate.set()
        led, followed = only(await leading), only(await following)
        assert len(r.site.requested) == 1
        assert capture(followed)["cache_status"] == "hit"
        assert "coalesced" in conditions_of(followed)
        assert capture(followed)["capture_id"] == capture(led)["capture_id"]


async def test_leader_canceled_follower_fetches_itself(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        gate = held(r)
        lead = call("req_lead", url=STATIC_URL)
        leading = asyncio.ensure_future(r.open(invocation=lead))
        await started(r)
        following = asyncio.ensure_future(r.open(invocation=call("req_follow", url=STATIC_URL)))
        await asyncio.sleep(0.05)
        lead.cancellation.cancel(CancelReason.CANCELED)
        assert (await leading).result is not None
        await started(r, 2)
        gate.set()
        followed = only(await following)
        assert followed["status"] == "completed"
        assert capture(followed)["cache_status"] == "live"
        assert len(r.site.requested) == 2


async def test_leader_failure_is_not_copied_to_follower(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        issue = pc.Issue("network_error", "the connection failed", retryable=True)
        gate = held(r, Page(body=None, outcome="failed", issues=(issue,)))
        leading = asyncio.ensure_future(r.open(invocation=call("req_lead", url=STATIC_URL)))
        await started(r)
        following = asyncio.ensure_future(r.open(invocation=call("req_follow", url=STATIC_URL)))
        await asyncio.sleep(0.05)
        r.site.pages[STATIC_URL] = Page()
        gate.set()
        assert codes(only(await leading)) == ["network_error"]
        followed = only(await following)
        assert followed["status"] == "completed"
        assert capture(followed)["cache_status"] == "live"
        assert len(r.site.requested) == 2


async def test_follower_canceled_leader_unaffected(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        gate = held(r)
        leading = asyncio.ensure_future(r.open(invocation=call("req_lead", url=STATIC_URL)))
        await started(r)
        follow = call("req_follow", url=STATIC_URL)
        following = asyncio.ensure_future(r.open(invocation=follow))
        await asyncio.sleep(0.05)
        follow.cancellation.cancel(CancelReason.CANCELED)
        assert only(await following)["status"] == "cancelled"
        gate.set()
        led = only(await leading)
        assert led["status"] == "completed"
        assert capture(led)["cache_status"] == "live"


async def test_follower_deadline_ends_only_its_wait(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        gate = held(r)
        leading = asyncio.ensure_future(r.open(invocation=call("req_lead", url=STATIC_URL)))
        await started(r)
        short = call("req_follow", url=STATIC_URL, execution={"timeout_ms": 100})
        assert only(await r.open(invocation=short))["status"] == "timed_out"
        gate.set()
        assert only(await leading)["status"] == "completed"
        assert len(r.site.requested) == 1


async def test_no_store_leader_is_not_shared(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page(metadata=(("cache_control", "no-store"),))
        first, second = items(await r.open(urls=[STATIC_URL, STATIC_URL]))
        assert len(r.site.requested) == 2
        assert capture(second)["capture_id"] != capture(first)["capture_id"]


@pytest.mark.parametrize("freshness", ["fresh_independent", "revalidate"])
async def test_fresh_independent_and_revalidate_never_coalesce(tmp_path: Path, freshness: str) -> None:
    async with rig(tmp_path, cached=True) as r:
        _, second = items(await r.open(urls=[STATIC_URL, STATIC_URL], freshness=freshness))
        assert len(r.site.requested) == 2
        assert "coalesced" not in conditions_of(second)


async def test_other_owner_does_not_coalesce(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        gate = held(r)
        leading = asyncio.ensure_future(r.open(invocation=call("req_lead", url=STATIC_URL)))
        await started(r)
        stranger = other(RENDERER, user_id="user-2")
        following = asyncio.ensure_future(r.open(invocation=call("req_other", stranger, url=STATIC_URL)))
        await started(r, 2)
        gate.set()
        await leading
        assert capture(only(await following))["cache_status"] == "live"


async def test_unfit_call_stores_nothing_and_wakes_other_calls_to_fetch(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        gate = held(r)
        tiny = call("req_lead", urls=[STATIC_URL, STATIC_URL], execution={"max_output_bytes": 200})
        leading = asyncio.ensure_future(r.open(invocation=tiny))
        await started(r)
        following = asyncio.ensure_future(r.open(invocation=call("req_follow", url=STATIC_URL)))
        await asyncio.sleep(0.05)
        gate.set()
        unfit: ToolOutcome = await leading
        assert unfit.result is None
        assert r.published() <= 1
        followed = only(await following)
        assert followed["status"] == "completed"
        assert capture(followed)["cache_status"] == "live"
        assert len(r.site.requested) == 2
        assert capture(only(await r.open(url=STATIC_URL)))["capture_id"] == capture(followed)["capture_id"]


async def test_reuse_ms_zero_disables_coalescing(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval={"reuse_ms": 0}) as r:
        await r.open(urls=[STATIC_URL, STATIC_URL])
        assert len(r.site.requested) == 2


async def test_crossed_calls_do_not_wait_on_each_other(tmp_path: Path) -> None:
    x, y = "https://example.org/x", "https://example.org/y"
    async with rig(tmp_path, cached=True, retrieval={"batch_concurrency": 1}) as r:
        x_gate, y_gate = asyncio.Event(), asyncio.Event()
        r.site.pages[x] = Page(gate=x_gate)
        r.site.pages[y] = Page(gate=y_gate)
        started_at = time.monotonic()
        first = asyncio.ensure_future(r.open(invocation=call("req_a", urls=[x, y], execution={"timeout_ms": 3000})))
        await started(r)
        second = asyncio.ensure_future(r.open(invocation=call("req_b", urls=[y, x], execution={"timeout_ms": 3000})))
        await started(r, 2)
        x_gate.set()
        y_gate.set()
        answers = [*items(await first), *items(await second)]
        assert [item["status"] for item in answers] == ["completed"] * 4
        assert time.monotonic() - started_at < 2.0


# Across contexts (retrieval.cache_sharing)

SHARED = {"cache_sharing": "application"}
USER_2 = other(RENDERER, user_id="user-2")
APP_2 = other(RENDERER, application_id="app-b")


async def test_concurrent_calls_of_two_users_share_one_request(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        gate = held(r)
        leading = asyncio.ensure_future(r.open(invocation=call("req_lead", url=STATIC_URL)))
        await started(r)
        following = asyncio.ensure_future(r.open(invocation=call("req_follow", USER_2, url=STATIC_URL)))
        await asyncio.sleep(0.05)
        assert not following.done()
        gate.set()
        led, followed = only(await leading), only(await following)
        assert len(r.site.requested) == 1
        assert capture(followed)["cache_status"] == "hit"
        assert "coalesced" in conditions_of(followed)
        assert capture(followed)["capture_id"] == capture(led)["capture_id"]
        assert artifact_ids(followed) != artifact_ids(led)


async def test_application_scope_does_not_coalesce_across_applications(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        gate = held(r)
        leading = asyncio.ensure_future(r.open(invocation=call("req_lead", url=STATIC_URL)))
        await started(r)
        following = asyncio.ensure_future(r.open(invocation=call("req_follow", APP_2, url=STATIC_URL)))
        await started(r, 2)
        gate.set()
        await leading
        assert capture(only(await following))["cache_status"] == "live"


async def test_a_private_leader_is_shared_only_with_its_own_owner(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True, retrieval=SHARED) as r:
        gate = held(r, Page(metadata=(("private_response", True),)))
        leading = asyncio.ensure_future(r.open(invocation=call("req_lead", url=STATIC_URL)))
        await started(r)
        own = asyncio.ensure_future(r.open(invocation=call("req_own", url=STATIC_URL)))
        stranger = asyncio.ensure_future(r.open(invocation=call("req_stranger", USER_2, url=STATIC_URL)))
        await asyncio.sleep(0.05)
        gate.set()
        await leading
        assert capture(only(await own))["cache_status"] == "hit"
        assert capture(only(await stranger))["cache_status"] == "live"
        assert len(r.site.requested) == 2


async def test_crossed_calls_of_two_users_do_not_wait_on_each_other(tmp_path: Path) -> None:
    x, y = "https://example.org/x", "https://example.org/y"
    async with rig(tmp_path, cached=True, retrieval={**SHARED, "batch_concurrency": 1}) as r:
        x_gate, y_gate = asyncio.Event(), asyncio.Event()
        r.site.pages[x] = Page(gate=x_gate)
        r.site.pages[y] = Page(gate=y_gate)
        started_at = time.monotonic()
        first = asyncio.ensure_future(r.open(invocation=call("req_a", urls=[x, y], execution={"timeout_ms": 3000})))
        await started(r)
        second = asyncio.ensure_future(
            r.open(invocation=call("req_b", USER_2, urls=[y, x], execution={"timeout_ms": 3000}))
        )
        await started(r, 2)
        x_gate.set()
        y_gate.set()
        answers = [*items(await first), *items(await second)]
        assert [item["status"] for item in answers] == ["completed"] * 4
        assert time.monotonic() - started_at < 2.0
