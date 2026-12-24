"""Fallback between configured instances of one route (TC-062 Provider fallback, PC-007, PC-038).

An item moves to the next serving instance of its route only when an instance fails it with a failure of its
own. An answer from the source never moves it, an instance under another network scope is never tried, and the
capture names the instance that produced it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from browser_session_support import PROVIDER
from test_web_open_handler import (
    DIRECT,
    STATIC_URL,
    Page,
    codes,
    conditions,
    items,
    rig,
)

from grenslan.contracts.envelope import Status
from grenslan.providers import contract as pc

pytestmark = [pytest.mark.anyio, pytest.mark.gate("I-G02")]

SECOND = "direct_b"
SECOND_BROWSER = "browser_b"
UNAVAILABLE: pc.ProviderResult[pc.RetrievalResult] = pc.ProviderResult(
    "failed", None, (pc.Issue("provider_unavailable", "the provider is not ready"),)
)


def _providers(item: dict[str, object]) -> list[object]:
    return [issue.get("provider") for issue in item["issues"]]  # type: ignore[attr-defined]


async def test_a_capture_names_the_instance_that_produced_it(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        (item,) = items(await r.open(url=STATIC_URL, route="http"))
    assert item["status"] == "completed"
    assert item["retrieval"]["capture"]["provider"] == DIRECT
    assert not any(condition.startswith("provider_fallback") for condition in conditions(item))


@pytest.mark.parametrize(
    "failure", [RuntimeError("crashed"), UNAVAILABLE], ids=["internal_error", "provider_unavailable"]
)
async def test_an_instance_that_fails_itself_hands_the_item_to_the_next(
    tmp_path: Path, failure: pc.ProviderResult[pc.RetrievalResult] | Exception
) -> None:
    async with rig(tmp_path, more_direct={SECOND: "public_web"}) as r:
        r.site.broken[DIRECT] = failure
        outcome = await r.open(url=STATIC_URL, route="http")
    (item,) = items(outcome)
    assert outcome.status is Status.COMPLETED
    assert item["status"] == "completed"
    assert r.site.instances == [DIRECT, SECOND]
    assert item["retrieval"]["capture"]["provider"] == SECOND
    assert "provider_fallback:1" in conditions(item)
    # The failed instance is named once, by an issue that does not reduce the item.
    assert codes(item) == ["informational"]
    assert _providers(item) == [DIRECT]


@pytest.mark.parametrize(
    "page",
    [
        Page(status=404),
        Page(status=403, body=b"<p>refused</p>"),
        Page(body=b""),
        Page(body=None, outcome="failed", issues=(pc.Issue("network_error", "the connection was reset", True),)),
    ],
    ids=["http-404", "http-403", "empty-page", "network-error"],
)
async def test_an_answer_from_the_source_never_moves_the_item(tmp_path: Path, page: Page) -> None:
    async with rig(tmp_path, more_direct={SECOND: "public_web"}) as r:
        r.site.pages[STATIC_URL] = page
        (item,) = items(await r.open(url=STATIC_URL, route="http"))
    assert r.site.instances == [DIRECT]
    assert "informational" not in codes(item)


async def test_an_instance_under_another_network_scope_is_never_tried(tmp_path: Path) -> None:
    async with rig(tmp_path, more_direct={SECOND: "academic_api"}) as r:
        r.site.broken[DIRECT] = RuntimeError("crashed")
        (item,) = items(await r.open(url=STATIC_URL, route="http"))
    assert r.site.instances == [DIRECT]
    assert item["status"] == "failed"
    assert codes(item) == ["internal_error"]


async def test_when_every_instance_fails_the_item_reports_each_failure(tmp_path: Path) -> None:
    async with rig(tmp_path, more_direct={SECOND: "public_web"}) as r:
        r.site.broken[DIRECT] = RuntimeError("crashed")
        r.site.broken[SECOND] = UNAVAILABLE
        (item,) = items(await r.open(url=STATIC_URL, route="http"))
    assert r.site.instances == [DIRECT, SECOND]
    assert item["status"] == "failed"
    assert "retrieval" not in item
    assert codes(item) == ["internal_error", "provider_unavailable"]
    assert _providers(item) == [DIRECT, SECOND]


async def test_a_render_falls_back_when_its_session_cannot_be_opened(tmp_path: Path) -> None:
    async with rig(tmp_path, more_browsers={SECOND_BROWSER: "public_web"}) as r:
        r.browser.fail_create_for.add(PROVIDER)
        (item,) = items(await r.open(url=STATIC_URL, route="browser"))
        r.nothing_open()
    assert [context.provider_id for _, context in r.browser.created] == [PROVIDER, SECOND_BROWSER]
    assert item["status"] == "completed"
    assert item["retrieval"]["capture"]["provider"] == SECOND_BROWSER
    assert "provider_fallback:1" in conditions(item)
    assert codes(item) == ["informational"]
    assert _providers(item) == [PROVIDER]


async def test_a_render_that_failed_after_its_session_opened_is_not_retried_elsewhere(tmp_path: Path) -> None:
    async with rig(tmp_path, more_browsers={SECOND_BROWSER: "public_web"}) as r:
        r.browser.navigate_result = pc.ProviderResult("failed", None, (pc.Issue("internal_error", "the page crashed"),))
        (item,) = items(await r.open(url=STATIC_URL, route="browser"))
        r.nothing_open()
    assert [context.provider_id for _, context in r.browser.created] == [PROVIDER]
    assert item["status"] == "failed"
    assert "informational" not in codes(item)


async def test_a_render_never_falls_back_to_another_network_scope(tmp_path: Path) -> None:
    async with rig(tmp_path, more_browsers={SECOND_BROWSER: "academic_api"}) as r:
        r.browser.fail_create_for.add(PROVIDER)
        (item,) = items(await r.open(url=STATIC_URL, route="browser"))
    assert [context.provider_id for _, context in r.browser.created] == [PROVIDER]
    assert item["status"] == "failed"
    assert codes(item) == ["internal_error"]


SECRET = "bearer-0123456789abcdef"  # noqa: S105 - a marker to look for, not a credential


@pytest.mark.parametrize("answered", [True, False], ids=["another_answered", "all_failed"])
async def test_a_failed_instances_own_text_never_reaches_the_caller(tmp_path: Path, answered: bool) -> None:
    """What a failing instance raised, which may hold a credential it used, is not disclosed by fallback: the
    caller sees the service's own description of the failure (T-423)."""
    async with rig(tmp_path, more_direct={SECOND: "public_web"}) as r:
        r.site.broken[DIRECT] = RuntimeError(f"upstream refused Authorization: {SECRET}")
        if not answered:
            r.site.broken[SECOND] = RuntimeError(f"token {SECRET} rejected")
        outcome = await r.open(url=STATIC_URL, route="http")
    (item,) = items(outcome)
    assert item["status"] == ("completed" if answered else "failed")
    assert SECRET not in repr(outcome.result) + repr(outcome.issues)
