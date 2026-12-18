"""The index of derived answers an owner may reuse: found only by that owner, ended with any of its artifacts."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import (
    APP_A,
    APP_B,
    LIFETIME_SECONDS,
    OTHER_USER,
    Harness,
    chunks,
    facts,
    invocation,
    make_harness,
)

from grenslan.search.cursors import owner_of
from grenslan.service.context import InvocationContext
from grenslan.service.derived_reuse import DerivedReuse, ReuseKey, request_key

PROCESSING: dict[str, Any] = {
    "method": "render",
    "kind": "deterministic",
    "provider": "pdf",
    "performed_at": "2027-01-15T08:00:00Z",
    "material_configuration": [{"name": "page", "value": 1}],
}


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


async def original(h: Harness, context: InvocationContext = APP_A) -> str:
    capture = h.store.open_capture(context, facts())
    published = await h.store.publish(invocation(context), capture, chunks([b"%PDF-1.7"]), media_type="application/pdf")
    assert published.artifact is not None
    return str(published.artifact["artifact_id"])


async def derived(h: Harness, parent_id: str, data: bytes, context: InvocationContext = APP_A) -> str:
    published = await h.store.publish_derived(
        invocation(context), parent_id, data, representation="image", media_type="image/png", processing=PROCESSING
    )
    assert published.artifact is not None, published.issue
    return str(published.artifact["artifact_id"])


def key(parent: str, context: InvocationContext = APP_A, **changes: Any) -> ReuseKey:
    fields: dict[str, Any] = {
        "owner": owner_of(context),
        "parent_id": parent,
        "producer": "render",
        "provider_id": "pdf",
        "request": request_key({"page": 1}),
    }
    fields.update(changes)
    return ReuseKey(**fields)


async def kept(h: Harness, reuse: DerivedReuse) -> tuple[str, list[str]]:
    parent = await original(h)
    ids = [await derived(h, parent, b"one"), await derived(h, parent, b"two")]
    reuse.keep(key(parent), ids, {"x": 1})
    return parent, ids


@pytest.mark.gate("A-G03")
async def test_a_kept_answer_is_found_by_its_owner(harness: Harness) -> None:
    reuse = DerivedReuse(harness.store)
    parent, ids = await kept(harness, reuse)
    found = reuse.find(APP_A, key(parent))
    assert found is not None
    assert [artifact["artifact_id"] for artifact in found.artifacts] == ids
    assert dict(found.facts) == {"x": 1}


@pytest.mark.gate("A-G03")
async def test_another_owner_never_finds_it(harness: Harness) -> None:
    reuse = DerivedReuse(harness.store)
    parent, _ = await kept(harness, reuse)
    assert reuse.find(APP_B, key(parent, APP_B)) is None
    assert reuse.find(OTHER_USER, key(parent, OTHER_USER)) is None
    assert reuse.find(APP_B, key(parent)) is None
    assert reuse.find(APP_A, key(parent)) is not None


@pytest.mark.gate("A-G02")
@pytest.mark.gate("A-G03")
async def test_a_released_artifact_ends_the_entry(harness: Harness) -> None:
    reuse = DerivedReuse(harness.store)
    parent, ids = await kept(harness, reuse)
    harness.store.release(APP_A, ids[1])
    assert reuse.find(APP_A, key(parent)) is None
    assert len(reuse) == 0


@pytest.mark.gate("A-G02")
@pytest.mark.gate("A-G03")
async def test_an_expired_artifact_ends_the_entry(harness: Harness) -> None:
    reuse = DerivedReuse(harness.store)
    parent, _ = await kept(harness, reuse)
    harness.clock.advance(LIFETIME_SECONDS + 1)
    assert reuse.find(APP_A, key(parent)) is None
    assert len(reuse) == 0


@pytest.mark.gate("A-G03")
@pytest.mark.parametrize(
    "change",
    [
        {"producer": "media"},
        {"provider_id": "pdf-2"},
        {"parent_id": "other"},
        {"request": request_key({"page": 2})},
    ],
)
async def test_keys_differing_in_any_field_do_not_match(harness: Harness, change: dict[str, Any]) -> None:
    reuse = DerivedReuse(harness.store)
    parent, _ = await kept(harness, reuse)
    assert reuse.find(APP_A, key(parent, **change)) is None
    assert reuse.find(APP_A, key(parent)) is not None


def test_request_key_ignores_order_and_none() -> None:
    assert request_key({"a": 1, "b": None, "c": (1, 2)}) == request_key({"c": [1, 2], "a": 1})
    assert request_key({"a": 1}) != request_key({"a": 2})


@pytest.mark.gate("A-G03")
async def test_the_oldest_entry_is_dropped_past_the_bound(harness: Harness) -> None:
    reuse = DerivedReuse(harness.store, max_entries=2)
    parent = await original(harness)
    artifact = await derived(harness, parent, b"one")
    for page in (1, 2, 3):
        reuse.keep(key(parent, request=request_key({"page": page})), [artifact], {})
    assert reuse.find(APP_A, key(parent, request=request_key({"page": 1}))) is None
    assert reuse.find(APP_A, key(parent, request=request_key({"page": 3}))) is not None


@pytest.mark.gate("A-G03")
async def test_concurrent_holders_of_one_key_run_one_at_a_time(harness: Harness) -> None:
    reuse = DerivedReuse(harness.store)
    inside: list[int] = []
    most = 0

    async def hold() -> None:
        nonlocal most
        async with reuse.serialized(key("p"), 5) as left:
            assert left is not None
            inside.append(1)
            most = max(most, len(inside))
            await asyncio.sleep(0.02)
            inside.pop()

    await asyncio.gather(hold(), hold(), hold())
    assert most == 1
    assert reuse._locks == {}


@pytest.mark.gate("A-G03")
async def test_different_keys_do_not_wait_on_each_other(harness: Harness) -> None:
    reuse = DerivedReuse(harness.store)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def first() -> None:
        async with reuse.serialized(key("p"), 5):
            entered.set()
            await release.wait()

    task = asyncio.create_task(first())
    await entered.wait()
    async with asyncio.timeout(1):
        async with reuse.serialized(key("p", request=request_key({"page": 2})), 5) as left:
            assert left is not None
    release.set()
    await task


@pytest.mark.gate("A-G03")
async def test_a_lock_wait_ends_at_the_timeout(harness: Harness) -> None:
    reuse = DerivedReuse(harness.store)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def first() -> None:
        async with reuse.serialized(key("p"), 5):
            entered.set()
            await release.wait()

    task = asyncio.create_task(first())
    await entered.wait()
    started = time.monotonic()
    async with reuse.serialized(key("p"), 0.05) as left:
        assert left is None
    assert time.monotonic() - started < 0.5
    release.set()
    await task
    assert reuse._locks == {}


@pytest.mark.gate("A-G03")
async def test_a_waiter_is_left_only_the_time_it_did_not_spend_waiting(harness: Harness) -> None:
    reuse = DerivedReuse(harness.store)
    entered = asyncio.Event()

    async def first() -> None:
        async with reuse.serialized(key("p"), 5):
            entered.set()
            await asyncio.sleep(0.3)

    task = asyncio.create_task(first())
    await entered.wait()
    async with reuse.serialized(key("p"), 2) as left:
        assert left is not None
        assert left == pytest.approx(1.7, abs=0.15)
    await task
