"""Derived representations in the artifact store: lineage, shared capture, lifetime with the parent, shared bytes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import (
    APP_A,
    APP_B,
    ARTIFACT_SCHEMA,
    LIFETIME_SECONDS,
    NO_FETCH,
    OTHER_USER,
    Harness,
    assert_valid,
    chunks,
    facts,
    invocation,
    make_harness,
)

from grenslan.contracts.envelope import IssueCode
from grenslan.service.artifacts import ArtifactRefused, Published
from grenslan.service.context import InvocationContext

PROCESSING: dict[str, Any] = {
    "method": "native",
    "kind": "deterministic",
    "provider": "native-text",
    "performed_at": "2027-01-15T08:00:00Z",
    "material_configuration": [{"name": "implementation_version", "value": "1"}],
}
KEY = {name: value for name, value in PROCESSING.items() if name != "performed_at"}


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


def artifact_of(published: Published) -> dict[str, Any]:
    assert published.issue is None, published.issue
    assert published.artifact is not None
    return published.artifact


async def original(
    h: Harness, data: bytes = b"<p>page</p>", context: InvocationContext = APP_A, url: str = "https://example.test/page"
) -> dict[str, Any]:
    capture = h.store.open_capture(context, facts(url))
    return artifact_of(await h.store.publish(invocation(context), capture, chunks([data]), media_type="text/html"))


async def derive(
    h: Harness,
    parent_id: str,
    data: bytes = b"page",
    context: InvocationContext = APP_A,
    *,
    representation: str = "text",
    processing: dict[str, Any] | None = None,
) -> Published:
    return await h.store.publish_derived(
        invocation(context),
        parent_id,
        data,
        representation=representation,  # type: ignore[arg-type]
        media_type="text/plain" if representation == "text" else "application/json",
        processing=PROCESSING if processing is None else processing,
    )


def availability(h: Harness, artifact_id: str, context: InvocationContext = APP_A) -> str | None:
    found = h.store.describe(context, artifact_id).artifact
    return None if found is None else found["availability"]


async def test_a_derived_artifact_shares_its_parents_capture_and_names_it(harness: Harness) -> None:
    parent = await original(harness)
    child = artifact_of(await derive(harness, parent["artifact_id"], representation="structured"))
    assert_valid(ARTIFACT_SCHEMA, child)
    assert child["representation"] == "structured"
    assert child["parent_artifact_ids"] == [parent["artifact_id"]]
    assert child["processing"] == PROCESSING
    assert (child["source_id"], child["capture_id"]) == (parent["source_id"], parent["capture_id"])
    assert child["artifact_id"] != parent["artifact_id"]
    assert child["media_type"] == "application/json"


async def test_a_derived_artifact_expires_with_its_parent(harness: Harness) -> None:
    parent = await original(harness)
    harness.clock.advance(100)
    harness.wall.advance(100)
    child = artifact_of(await derive(harness, parent["artifact_id"]))
    assert child["expires_at"] == parent["expires_at"]
    harness.clock.advance(LIFETIME_SECONDS - 100)
    assert availability(harness, child["artifact_id"]) == "expired"


async def test_only_the_owners_live_original_can_be_a_parent(harness: Harness) -> None:
    parent = await original(harness)
    foreign = await original(harness, context=OTHER_USER)
    child = artifact_of(await derive(harness, parent["artifact_id"]))
    released = await original(harness, b"gone")
    harness.store.release(APP_A, released["artifact_id"])
    for parent_id in (foreign["artifact_id"], "art_unknown", released["artifact_id"], child["artifact_id"]):
        refused = await derive(harness, parent_id)
        assert refused.issue is not None
        assert refused.issue.code is IssueCode.NOT_FOUND


async def test_releasing_the_parent_releases_its_children(harness: Harness) -> None:
    parent = await original(harness)
    child = artifact_of(await derive(harness, parent["artifact_id"]))
    harness.store.release(APP_A, parent["artifact_id"])
    # A released record reads as not found except to a repeated release.
    assert harness.store.release(APP_A, child["artifact_id"]).artifact["availability"] == "released"  # type: ignore[index]


async def test_an_expired_parent_takes_its_children_with_it(harness: Harness) -> None:
    parent = await original(harness)
    child = artifact_of(await derive(harness, parent["artifact_id"]))
    harness.clock.advance(LIFETIME_SECONDS)
    harness.store.expire()
    assert availability(harness, child["artifact_id"]) == "expired"


async def test_a_corrupt_parent_leaves_its_children_unavailable(harness: Harness) -> None:
    parent = await original(harness)
    child = artifact_of(await derive(harness, parent["artifact_id"]))
    path = harness.store._live[parent["artifact_id"]].blob.path
    path.chmod(0o600)
    path.write_bytes(b"TAMPERED")
    with pytest.raises(ArtifactRefused):
        async with harness.store.deliver(APP_A, parent["artifact_id"]):
            pytest.fail("corrupt bytes were served")
    assert availability(harness, parent["artifact_id"]) == "corrupt"
    assert availability(harness, child["artifact_id"]) == "unavailable"


async def test_revoking_the_parent_removes_its_children(harness: Harness) -> None:
    harness.reach.reaching.add(("principal-a", ("app-a", "user-1", "agent-1", "i-1")))
    parent = await original(harness)
    child = artifact_of(
        await harness.store.publish_derived(
            invocation(APP_A, principal="principal-b"),
            parent["artifact_id"],
            b"page",
            representation="text",
            media_type="text/plain",
            processing=PROCESSING,
        )
    )
    harness.reach.reaching.add(("principal-b", ("app-a", "user-1", "agent-1", "i-1")))
    harness.reach.reaching.discard(("principal-a", ("app-a", "user-1", "agent-1", "i-1")))
    harness.reach.replace()
    assert availability(harness, parent["artifact_id"]) is None
    assert availability(harness, child["artifact_id"]) is None


async def test_delivery_that_shortens_the_parent_shortens_its_children(tmp_path: Path) -> None:
    h = make_harness(tmp_path, retain_after_delivery=10.0)
    try:
        parent = await original(h)
        child = artifact_of(await derive(h, parent["artifact_id"]))
        async with h.store.deliver(APP_A, parent["artifact_id"]) as delivery:
            await delivery.read_all()
            delivery.complete()
        h.clock.advance(10)
        h.store.expire()
        assert availability(h, child["artifact_id"]) == "expired"
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_releasing_a_child_leaves_the_parent_and_lets_it_derive_again(harness: Harness) -> None:
    parent = await original(harness)
    child = artifact_of(await derive(harness, parent["artifact_id"]))
    harness.store.release(APP_A, child["artifact_id"])
    assert availability(harness, parent["artifact_id"]) == "available"
    assert harness.store.derived_of(APP_A, parent["artifact_id"], "text", KEY) is None
    again = artifact_of(await derive(harness, parent["artifact_id"]))
    assert again["artifact_id"] != child["artifact_id"]
    assert harness.store.derived_of(APP_A, parent["artifact_id"], "text", KEY) == again


async def test_derived_of_finds_only_the_same_processing(harness: Harness) -> None:
    parent = await original(harness)
    child = artifact_of(await derive(harness, parent["artifact_id"]))
    assert harness.store.derived_of(APP_A, parent["artifact_id"], "text", KEY) == child
    assert harness.store.derived_of(APP_A, parent["artifact_id"], "structured", KEY) is None
    newer = {**KEY, "material_configuration": [{"name": "implementation_version", "value": "2"}]}
    assert harness.store.derived_of(APP_A, parent["artifact_id"], "text", newer) is None
    assert harness.store.derived_of(OTHER_USER, parent["artifact_id"], "text", KEY) is None


async def test_identical_derived_bytes_share_storage_within_an_application(harness: Harness) -> None:
    one = await original(harness, b"<p>a</p>")
    two = await original(harness, b"<div>a</div>", context=OTHER_USER, url="https://example.test/copy")
    used = harness.budget.used
    first = artifact_of(await derive(harness, one["artifact_id"], b"same text"))
    second = artifact_of(await derive(harness, two["artifact_id"], b"same text", OTHER_USER))
    assert harness.budget.used == used + len(b"same text")
    assert first["sha256"] == second["sha256"]
    assert first["artifact_id"] != second["artifact_id"]
    assert harness.store._application_bytes["app-a"] == len(b"<p>a</p>") + len(b"<div>a</div>") + 2 * len(b"same text")


async def test_derived_bytes_never_share_an_originals_blob_or_another_applications(harness: Harness) -> None:
    one = await original(harness, b"plain words")
    other = await original(harness, b"<p>x</p>", context=APP_B)
    used = harness.budget.used
    artifact_of(await derive(harness, one["artifact_id"], b"plain words"))
    assert harness.budget.used == used + len(b"plain words")
    artifact_of(await derive(harness, other["artifact_id"], b"plain words", APP_B))
    assert harness.budget.used == used + 2 * len(b"plain words")


async def test_a_shared_blob_outlives_neither_record(harness: Harness) -> None:
    one = await original(harness, b"<p>a</p>")
    two = await original(harness, b"<div>a</div>", url="https://example.test/copy")
    first = artifact_of(await derive(harness, one["artifact_id"], b"same text"))
    second = artifact_of(await derive(harness, two["artifact_id"], b"same text"))
    harness.store.release(APP_A, first["artifact_id"])
    async with harness.store.deliver(APP_A, second["artifact_id"]) as delivery:
        assert await delivery.read_all() == b"same text"
    before = harness.budget.used
    harness.store.release(APP_A, second["artifact_id"])
    assert harness.budget.used == before - len(b"same text")


async def test_a_shared_blob_is_not_reused_past_its_own_life(harness: Harness) -> None:
    one = await original(harness, b"<p>a</p>")
    artifact_of(await derive(harness, one["artifact_id"], b"same text"))
    harness.clock.advance(100)
    harness.wall.advance(100)
    two = await original(harness, b"<div>a</div>", url="https://example.test/copy")
    used = harness.budget.used
    later = artifact_of(await derive(harness, two["artifact_id"], b"same text"))
    assert harness.budget.used == used + len(b"same text")
    assert later["expires_at"] == two["expires_at"]


async def test_derived_publish_is_refused_like_publish(tmp_path: Path) -> None:
    h = make_harness(tmp_path, total_bytes=20)
    parent = await original(h, b"<p>0123456789</p>"[:15])
    full = await derive(h, parent["artifact_id"], b"0123456789")
    assert full.issue is not None
    assert full.issue.code is IssueCode.RESOURCE_LIMIT
    assert full.issue.retryable
    not_fetchable = await derive(h, parent["artifact_id"], b"x", NO_FETCH)
    assert not_fetchable.issue is not None
    assert not_fetchable.issue.code is IssueCode.ARTIFACT_UNAVAILABLE
    await h.store.shutdown(drain_seconds=0)
    stopping = await derive(h, parent["artifact_id"], b"x")
    assert stopping.issue is not None
    assert stopping.issue.code is IssueCode.PROVIDER_UNAVAILABLE


async def test_capture_of_a_derived_artifact_is_its_originals(harness: Harness) -> None:
    parent = await original(harness)
    child = artifact_of(await derive(harness, parent["artifact_id"], representation="structured"))
    assert harness.store.capture_of(APP_A, child["artifact_id"]) == harness.store.capture_of(
        APP_A, parent["artifact_id"]
    )
    assert harness.store.capture_of(APP_A, child["artifact_id"])["media_type"] == "text/html"  # type: ignore[index]


async def test_original_of_resolves_a_derived_record_to_its_parent(harness: Harness) -> None:
    parent = await original(harness)
    child = artifact_of(await derive(harness, parent["artifact_id"]))
    assert harness.store.original_of(APP_A, parent["artifact_id"]) == parent["artifact_id"]
    assert harness.store.original_of(APP_A, child["artifact_id"]) == parent["artifact_id"]
    assert harness.store.original_of(OTHER_USER, child["artifact_id"]) is None
    assert harness.store.original_of(APP_A, "art_unknown") is None


async def test_attach_refuses_the_bytes_of_a_derived_record(harness: Harness) -> None:
    page = await original(harness)
    text = artifact_of(await derive(harness, page["artifact_id"]))
    handle = harness.store._live[text["artifact_id"]].blob.handle
    published, created = harness.store.attach(invocation(OTHER_USER, "principal-b"), handle)
    assert published.artifact is None
    assert published.issue is not None
    assert published.issue.code is IssueCode.NOT_FOUND
    assert not created
