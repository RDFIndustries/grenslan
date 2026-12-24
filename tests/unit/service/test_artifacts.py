"""The owner-scoped artifact store: captures, publishing, scope, limits, expiry, delivery, revocation and lifecycle."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import stat
from collections.abc import AsyncIterator, Callable
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from artifact_support import (
    APP_A,
    APP_B,
    ARTIFACT_SCHEMA,
    CAPTURE_SCHEMA,
    LIFETIME_SECONDS,
    NO_FETCH,
    OTHER_USER,
    WALL,
    Harness,
    assert_valid,
    chunks,
    dead_pid,
    facts,
    invocation,
    make_harness,
    malformed_uris,
)

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.providers.contract import SearchResult
from grenslan.search.cache import SearchCache
from grenslan.search.cursors import owner_of
from grenslan.service import artifacts
from grenslan.service.artifacts import URI_PREFIX, ArtifactRefused, Delivery, Published, artifact_id_from_uri
from grenslan.service.budget import ByteBudget
from grenslan.service.context import InvocationContext

NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no artifact with this URI is available to this context", retryable=False)
MISSING = Issue(IssueCode.ARTIFACT_UNAVAILABLE, "the retained bytes are no longer available", retryable=False)


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


async def publish(
    h: Harness, data: bytes | list[bytes], context: InvocationContext = APP_A, *, media_type: str = "text/plain"
) -> Published:
    capture = h.store.open_capture(context, facts())
    pieces = data if isinstance(data, list) else [data]
    return await h.store.publish(invocation(context), capture, chunks(pieces), media_type=media_type)


def artifact_of(published: Published) -> dict[str, object]:
    assert published.issue is None, published.issue
    assert published.artifact is not None
    return published.artifact


def assert_resource_limit(published: Published) -> None:
    assert published.artifact is None
    assert published.issue is not None
    assert published.issue.code is IssueCode.RESOURCE_LIMIT
    assert published.issue.retryable is True


def utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")


@pytest.mark.gate("R-G18")
async def test_two_observations_of_identical_bytes_get_distinct_capture_ids_and_one_source_id(
    harness: Harness,
) -> None:
    first = harness.store.open_capture(APP_A, facts())
    second = harness.store.open_capture(APP_A, facts())
    elsewhere = harness.store.open_capture(APP_A, facts("https://example.test/other"))
    someone_else = harness.store.open_capture(APP_B, facts())

    assert first.capture_id != second.capture_id
    assert first.source_id == second.source_id
    assert elsewhere.source_id != first.source_id
    assert someone_else.source_id != first.source_id
    assert first.capture_id.startswith("cap_")
    assert first.source_id.startswith("src_")

    one = artifact_of(await harness.store.publish(invocation(), first, chunks([b"same"]), media_type="text/plain"))
    two = artifact_of(await harness.store.publish(invocation(), second, chunks([b"same"]), media_type="text/plain"))
    assert (one["capture_id"], two["capture_id"]) == (first.capture_id, second.capture_id)
    assert one["source_id"] == two["source_id"] == first.source_id
    assert one["sha256"] == two["sha256"]
    assert one["artifact_id"] != two["artifact_id"]

    wire = first.to_wire(cache_status="live", media_type="text/html")
    assert_valid(CAPTURE_SCHEMA, wire)
    assert wire == {
        "source_id": first.source_id,
        "capture_id": first.capture_id,
        "origin": "web",
        "requested_url": "https://example.test/",
        "final_url": "https://example.test/page",
        "captured_at": utc(WALL),
        "method": "http",
        "cache_status": "live",
        "media_type": "text/html",
    }
    assert "media_type" not in first.to_wire(cache_status="live")


async def test_capture_wire_carries_retrieval_conditions(harness: Harness) -> None:
    conditioned = replace(facts(), retrieval_conditions=("generated_by_page",))
    capture = harness.store.open_capture(APP_A, conditioned)

    wire = capture.to_wire(cache_status="live")
    assert wire["retrieval_conditions"] == ["generated_by_page"]
    assert_valid(CAPTURE_SCHEMA, wire)


async def test_capture_wire_omits_empty_conditions(harness: Harness) -> None:
    capture = harness.store.open_capture(APP_A, facts())

    assert "retrieval_conditions" not in capture.to_wire(cache_status="live")


@pytest.mark.gate("R-G19")
async def test_published_descriptor_is_a_valid_artifact_with_the_computed_digest(harness: Harness) -> None:
    capture = harness.store.open_capture(APP_A, facts())
    published = await harness.store.publish(
        invocation(), capture, chunks([b"hello ", b"", b"world"]), media_type="text/plain"
    )
    artifact = artifact_of(published)
    assert_valid(ARTIFACT_SCHEMA, artifact)

    artifact_id = artifact["artifact_id"]
    assert isinstance(artifact_id, str)
    assert artifact_id.startswith("art_")
    assert artifact == {
        "artifact_id": artifact_id,
        "uri": URI_PREFIX + artifact_id,
        "source_id": capture.source_id,
        "capture_id": capture.capture_id,
        "representation": "original",
        "media_type": "text/plain",
        "size_bytes": 11,
        "sha256": hashlib.sha256(b"hello world").hexdigest(),
        "created_at": utc(WALL),
        "expires_at": utc(WALL + LIFETIME_SECONDS),
        "availability": "available",
    }
    assert artifact_id_from_uri(artifact["uri"]) == artifact_id  # type: ignore[arg-type]
    assert harness.store.describe(APP_A, artifact_id) == published
    assert harness.budget.used == 11

    with_metadata = await harness.store.publish(
        invocation(), capture, chunks([b"<p>"]), media_type="text/html", metadata={"title": "A page"}
    )
    described = artifact_of(with_metadata)
    assert_valid(ARTIFACT_SCHEMA, described)
    assert described["metadata"] == {"title": "A page"}


async def test_publishing_into_another_owners_capture_is_a_programming_error(harness: Harness) -> None:
    capture = harness.store.open_capture(APP_A, facts())
    with pytest.raises(ValueError, match="its own owner"):
        await harness.store.publish(invocation(APP_B), capture, chunks([b"x"]), media_type="text/plain")


async def test_publish_without_fetch_permission_is_refused_before_reading_bytes(harness: Harness) -> None:
    pulled: list[bytes] = []

    async def watched() -> AsyncIterator[bytes]:
        pulled.append(b"x")
        yield b"x"

    capture = harness.store.open_capture(NO_FETCH, facts())
    published = await harness.store.publish(invocation(NO_FETCH), capture, watched(), media_type="text/plain")

    assert published == Published(
        artifact=None,
        issue=Issue(
            IssueCode.ARTIFACT_UNAVAILABLE,
            "the result could not be delivered as an artifact because this context may not fetch artifacts",
            retryable=False,
        ),
    )
    assert pulled == []
    assert harness.budget.used == 0
    assert list(harness.directory.iterdir()) == []


@pytest.mark.gate("R-G22")
async def test_publish_over_the_application_share_is_refused_and_keeps_existing(tmp_path: Path) -> None:
    h = make_harness(tmp_path, per_application=10)
    try:
        kept = artifact_of(await publish(h, b"123456"))
        pulled: list[int] = []

        async def counted() -> AsyncIterator[bytes]:
            for index in range(5):
                pulled.append(index)
                yield b"12"

        capture = h.store.open_capture(APP_A, facts())
        refused = await h.store.publish(invocation(), capture, counted(), media_type="text/plain")
        assert_resource_limit(refused)
        # 6 + 2 + 2 fits the share of 10; the third chunk would not, and nothing after it is read.
        assert pulled == [0, 1, 2]
        assert h.budget.used == 6
        assert h.store.describe(APP_A, kept["artifact_id"]) == Published(kept, None)  # type: ignore[arg-type]
        assert len(list(h.directory.iterdir())) == 1

        # The share is per application: another application still has its own.
        artifact_of(await publish(h, b"1234567890", APP_B))
    finally:
        await h.store.shutdown(drain_seconds=0)


@pytest.mark.gate("R-G22")
async def test_publish_over_the_total_budget_is_refused_never_evicting(tmp_path: Path) -> None:
    h = make_harness(tmp_path, total_bytes=10)
    try:
        theirs = artifact_of(await publish(h, [b"1234", b"5678"], APP_B))
        refused = await publish(h, [b"12", b"34"], APP_A)
        assert_resource_limit(refused)
        assert h.budget.used == 8
        assert h.store.describe(APP_B, theirs["artifact_id"]) == Published(theirs, None)  # type: ignore[arg-type]
        assert len(list(h.directory.iterdir())) == 1
    finally:
        await h.store.shutdown(drain_seconds=0)


CACHE_SECTION = {"max_bytes": 3 * 1024, "max_artifact_bytes": 4 * 1024, "artifact_lifetime_ms": 3_600_000}


def search_result(n: int) -> SearchResult:
    return SearchResult(items=(), constraints=(), observed_at=f"2026-12-02T00:00:{n:02d}Z")


def search_side(cache: dict[str, Any]) -> tuple[ByteBudget, SearchCache]:
    """The search cache's budget and one cache drawing on it, sized from ``cache.max_bytes`` as the service does."""
    budget = ByteBudget(int(cache["max_bytes"]))
    return budget, SearchCache(
        max_bytes=budget.max_bytes,
        retention_seconds=3600,
        reuse_seconds=0,
        shared_within_application=False,
        budget=budget,
    )


def artifact_side(tmp_path: Path, cache: dict[str, Any]) -> Harness:
    """A store whose budget is sized from ``cache.max_artifact_bytes`` as the service does."""
    return make_harness(tmp_path, total_bytes=artifacts.ArtifactSettings.from_cache(cache).max_bytes)


def fill_search_cache(budget: ByteBudget, cache: SearchCache) -> list[tuple[str, int]]:
    keys = []
    n = 0
    while budget.max_bytes - budget.used >= len(repr(search_result(n)).encode()):
        keys.append(("web", n))
        cache.put(keys[-1], search_result(n))
        n += 1
    assert keys
    return keys


@pytest.mark.gate("R-G22")
async def test_search_cache_and_artifacts_have_independent_budgets(tmp_path: Path) -> None:
    search_budget, cache = search_side(CACHE_SECTION)
    keys = fill_search_cache(search_budget, cache)
    held = search_budget.used
    h = artifact_side(tmp_path, CACHE_SECTION)
    try:
        artifact_of(await publish(h, b"x" * CACHE_SECTION["max_artifact_bytes"]))
        assert h.budget.used == CACHE_SECTION["max_artifact_bytes"]
        assert all(cache.get(key) is not None for key in keys)
        assert search_budget.used == held

        # With the artifact budget full, the search cache still retains new results.
        cache.put(("web", 99), search_result(59))
        assert cache.get(("web", 99)) is not None
        assert h.budget.used == CACHE_SECTION["max_artifact_bytes"]
    finally:
        await h.store.shutdown(drain_seconds=0)


@pytest.mark.gate("R-G22")
async def test_artifact_publish_never_evicts_search_entries(tmp_path: Path) -> None:
    search_budget, cache = search_side(CACHE_SECTION)
    keys = fill_search_cache(search_budget, cache)
    held = search_budget.used
    h = artifact_side(tmp_path, CACHE_SECTION)
    try:
        artifact_of(await publish(h, b"x" * (CACHE_SECTION["max_artifact_bytes"] - 1)))
        assert_resource_limit(await publish(h, [b"y", b"z"], APP_B))
        assert h.budget.used == CACHE_SECTION["max_artifact_bytes"] - 1
        assert all(cache.get(key) is not None for key in keys)
        assert search_budget.used == held == cache.size_bytes
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_record_bound_refuses_with_resource_limit(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(artifacts, "MAX_ARTIFACTS", 2)
    artifact_of(await publish(harness, b"a"))
    artifact_of(await publish(harness, b"b", APP_B))
    assert_resource_limit(await publish(harness, b"c"))
    assert harness.budget.used == 2


class _Broken(Exception):
    pass


@pytest.mark.parametrize("ending", ["raises", "cancelled"])
@pytest.mark.gate("R-G22")
async def test_a_failed_publish_leaves_no_record_file_or_budget(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    started = asyncio.Event()
    held = asyncio.Event()
    seen_mode: list[int] = []

    async def stream() -> AsyncIterator[bytes]:
        yield b"partial bytes"
        (partial,) = harness.directory.iterdir()
        seen_mode.append(stat.S_IMODE(partial.stat().st_mode))
        started.set()
        if ending == "raises":
            raise _Broken
        await held.wait()
        yield b"never"

    capture = harness.store.open_capture(APP_A, facts())
    task = asyncio.create_task(harness.store.publish(invocation(), capture, stream(), media_type="text/plain"))
    await started.wait()
    if ending == "raises":
        with pytest.raises(_Broken):
            await task
    else:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert seen_mode == [0o600]
    assert list(harness.directory.iterdir()) == []
    assert harness.budget.used == 0
    # No record was kept: the only slot is still free.
    monkeypatch.setattr(artifacts, "MAX_ARTIFACTS", 1)
    artifact_of(await publish(harness, b"fits"))


@pytest.mark.gate("R-G19")
async def test_describe_by_another_owner_or_unknown_or_forged_id_is_the_same_not_found(harness: Harness) -> None:
    artifact_id = artifact_of(await publish(harness, b"private"))["artifact_id"]
    assert isinstance(artifact_id, str)
    unknown = "art_" + "A" * 43

    answers = [
        harness.store.describe(APP_B, artifact_id),
        harness.store.describe(OTHER_USER, artifact_id),
        harness.store.describe(NO_FETCH, artifact_id),
        harness.store.describe(APP_A, unknown),
        harness.store.describe(APP_A, "art_../../etc/passwd"),
        harness.store.describe(APP_A, artifact_id.upper()),
        harness.store.describe(APP_A, ""),
    ]
    for answer in answers:
        assert answer.artifact is None
        assert answer.issue is not None
        assert answer.issue.to_wire() == NOT_FOUND.to_wire()


async def test_expiry_removes_bytes_then_reports_expired_then_not_found(harness: Harness) -> None:
    published = artifact_of(await publish(harness, b"short-lived"))
    artifact_id = published["artifact_id"]
    assert isinstance(artifact_id, str)

    harness.clock.advance(LIFETIME_SECONDS - 1)
    assert harness.store.describe(APP_A, artifact_id).artifact == published

    harness.clock.advance(1)
    expired = harness.store.describe(APP_A, artifact_id)
    assert expired.issue is None
    assert expired.artifact is not None
    assert expired.artifact["availability"] == "expired"
    assert_valid(ARTIFACT_SCHEMA, expired.artifact)
    assert {key: value for key, value in expired.artifact.items() if key != "availability"} == {
        key: value for key, value in published.items() if key != "availability"
    }
    assert list(harness.directory.iterdir()) == []
    assert harness.budget.used == 0
    assert harness.store.describe(APP_B, artifact_id).issue == NOT_FOUND

    harness.clock.advance(LIFETIME_SECONDS)
    harness.store.expire()
    assert harness.store.describe(APP_A, artifact_id) == Published(None, NOT_FOUND)


async def test_expired_records_are_bounded(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(artifacts, "EXPIRED_KEPT", 2)
    ids = [artifact_of(await publish(harness, bytes([n])))["artifact_id"] for n in range(3)]
    harness.clock.advance(LIFETIME_SECONDS)
    harness.store.expire()
    answers = [harness.store.describe(APP_A, artifact_id) for artifact_id in ids]  # type: ignore[arg-type]
    assert answers[0] == Published(None, NOT_FOUND)
    assert [answer.artifact["availability"] for answer in answers[1:]] == ["expired", "expired"]  # type: ignore[index]


async def test_files_are_owner_only_and_read_only_once_published(harness: Harness) -> None:
    artifact_of(await publish(harness, b"bytes"))
    directory = harness.directory
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    (stored,) = directory.iterdir()
    assert stat.S_IMODE(stored.stat().st_mode) == 0o400
    assert stored.read_bytes() == b"bytes"
    assert "art_" not in stored.name
    assert "cap_" not in stored.name


@pytest.mark.gate("R-G22")
async def test_startup_removes_directories_of_dead_processes_only(tmp_path: Path) -> None:
    dead = tmp_path / f"grenslan-artifacts-{dead_pid()}-0123456789abcdef"
    live = tmp_path / f"grenslan-artifacts-{os.getppid()}-fedcba9876543210"
    unrelated = tmp_path / "grenslan-artifacts-not-a-process"
    for directory in (dead, live, unrelated):
        directory.mkdir(mode=0o700)
        (directory / "leftover").write_bytes(b"old")

    h = make_harness(tmp_path)
    try:
        assert not dead.exists()
        assert (live / "leftover").read_bytes() == b"old"
        assert (unrelated / "leftover").read_bytes() == b"old"
        mine = list(tmp_path.glob(f"grenslan-artifacts-{os.getpid()}-*"))
        assert len(mine) == 1
        assert stat.S_IMODE(mine[0].stat().st_mode) == 0o700

        # A second store in this live process leaves the first one's directory alone.
        second = make_harness(tmp_path)
        assert mine[0].exists()
        await second.store.shutdown(drain_seconds=0)
    finally:
        await h.store.shutdown(drain_seconds=0)


@pytest.mark.gate("R-G22")
async def test_shutdown_refuses_publish_and_removes_the_directory(harness: Harness) -> None:
    artifact_id = artifact_of(await publish(harness, b"kept until shutdown"))["artifact_id"]
    directory = harness.directory

    await harness.store.shutdown(drain_seconds=1)

    assert not directory.exists()
    assert harness.budget.used == 0
    refused = await publish(harness, b"late")
    assert refused.artifact is None
    assert refused.issue is not None
    assert refused.issue.code is IssueCode.PROVIDER_UNAVAILABLE
    assert refused.issue.retryable is True
    assert harness.store.describe(APP_A, artifact_id) == Published(None, NOT_FOUND)  # type: ignore[arg-type]
    await harness.store.shutdown(drain_seconds=0)


def test_malformed_uris_do_not_parse() -> None:
    artifact_id = "art_" + "aZ09-_" * 7 + "x"
    valid = URI_PREFIX + artifact_id
    assert artifact_id_from_uri(valid) == artifact_id
    for uri in malformed_uris(valid):
        assert artifact_id_from_uri(uri) is None, uri


def test_settings_read_the_cache_section() -> None:
    cache = {"max_bytes": 100, "max_artifact_bytes": 200, "artifact_lifetime_ms": 1500}
    assert artifacts.ArtifactSettings.from_cache(cache) == artifacts.ArtifactSettings(1.5, None, 200, None)
    cache |= {"artifact_retain_after_delivery_ms": 0, "max_artifact_bytes_per_application": 50}
    assert artifacts.ArtifactSettings.from_cache(cache) == artifacts.ArtifactSettings(1.5, 0.0, 200, 50)


# Delivery


def _refusal(error: pytest.ExceptionInfo[ArtifactRefused]) -> Issue:
    return error.value.issue


@pytest.mark.gate("R-G19")
async def test_deliver_yields_exact_bytes_and_digest(harness: Harness) -> None:
    pieces = [b"first ", b"second ", bytes(range(256)) * 300]
    published = artifact_of(await publish(harness, pieces))
    artifact_id = published["artifact_id"]
    assert isinstance(artifact_id, str)
    whole = b"".join(pieces)

    async with harness.store.deliver(APP_A, artifact_id) as delivery:
        assert delivery.descriptor == published
        assert delivery.media_type == "text/plain"
        assert delivery.size == len(whole)
        assert delivery.sha256 == hashlib.sha256(whole).hexdigest()
        assert await delivery.read_all() == whole
        streamed = [chunk async for chunk in delivery.chunks(1000)]
        assert b"".join(streamed) == whole
        assert max(len(chunk) for chunk in streamed) <= 1000
    assert harness.budget.used == len(whole)

    for context in (APP_B, OTHER_USER, NO_FETCH):
        with pytest.raises(ArtifactRefused) as refused:
            async with harness.store.deliver(context, artifact_id):
                pytest.fail("another context was served")
        assert _refusal(refused) == NOT_FOUND
    with pytest.raises(ArtifactRefused) as refused:
        async with harness.store.deliver(APP_A, "art_" + "A" * 43):
            pytest.fail("an unknown ID was served")
    assert _refusal(refused) == NOT_FOUND


@pytest.mark.gate("R-G19")
async def test_an_expired_artifact_is_refused_as_expired(harness: Harness) -> None:
    artifact_id = artifact_of(await publish(harness, b"old"))["artifact_id"]
    harness.clock.advance(LIFETIME_SECONDS)
    with pytest.raises(ArtifactRefused) as refused:
        async with harness.store.deliver(APP_A, artifact_id):  # type: ignore[arg-type]
            pytest.fail("expired bytes were served")
    assert _refusal(refused) == Issue(IssueCode.ARTIFACT_EXPIRED, "the artifact has expired", retryable=False)


def _tamper(path: Path) -> None:
    path.chmod(0o600)
    path.write_bytes(b"TAMPERED BYTES")
    path.chmod(0o400)


@pytest.mark.parametrize(
    ("damage", "code", "message", "availability"),
    [
        (
            _tamper,
            IssueCode.INTEGRITY_ERROR,
            "the retained bytes no longer match their recorded digest",
            "corrupt",
        ),
        (Path.unlink, IssueCode.ARTIFACT_UNAVAILABLE, "the retained bytes are no longer available", "unavailable"),
    ],
    ids=["overwritten", "unlinked"],
)
@pytest.mark.gate("R-G19")
@pytest.mark.gate("R-G22")
async def test_tampered_or_missing_bytes_are_never_served(
    harness: Harness, damage: Callable[[Path], None], code: IssueCode, message: str, availability: str
) -> None:
    kept = artifact_of(await publish(harness, b"other bytes"))
    artifact_id = artifact_of(await publish(harness, b"original bytes"))["artifact_id"]
    assert isinstance(artifact_id, str)
    (stored,) = [path for path in harness.directory.iterdir() if path.read_bytes() == b"original bytes"]
    damage(stored)

    expected = Issue(code, message, retryable=False)
    for _ in range(2):
        with pytest.raises(ArtifactRefused) as refused:
            async with harness.store.deliver(APP_A, artifact_id):
                pytest.fail("damaged bytes were served")
        assert _refusal(refused) == expected
        assert "/" not in str(refused.value)

    described = harness.store.describe(APP_A, artifact_id).artifact
    assert described is not None
    assert described["availability"] == availability
    assert_valid(ARTIFACT_SCHEMA, described)
    assert not stored.exists()
    assert harness.budget.used == len(b"other bytes")
    assert harness.store.describe(APP_A, kept["artifact_id"]).artifact == kept  # type: ignore[arg-type]


@pytest.mark.parametrize("ending", ["expiry", "release"])
@pytest.mark.gate("R-G19")
async def test_an_active_read_outlives_expiry_and_release(tmp_path: Path, ending: str) -> None:
    h = make_harness(tmp_path, retain_after_delivery=0)
    try:
        data = b"read while it ends"
        artifact_id = artifact_of(await publish(h, data))["artifact_id"]
        assert isinstance(artifact_id, str)
        (stored,) = h.directory.iterdir()

        async with h.store.deliver(APP_A, artifact_id) as delivery:
            if ending == "expiry":
                h.clock.advance(LIFETIME_SECONDS)
            else:
                delivery.complete()
                await asyncio.sleep(0)
            h.store.expire()
            assert h.store.describe(APP_A, artifact_id).artifact["availability"] == "expired"  # type: ignore[index]
            assert stored.exists()
            assert h.budget.used == len(data)
            assert await delivery.read_all() == data

        assert not stored.exists()
        assert h.budget.used == 0
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_complete_shortens_life_to_the_delivery_grace_but_never_lengthens_it(tmp_path: Path) -> None:
    h = make_harness(tmp_path, retain_after_delivery=30)
    try:
        artifact_id = artifact_of(await publish(h, b"delivered"))["artifact_id"]
        assert isinstance(artifact_id, str)

        h.clock.advance(100)
        h.wall.advance(100)
        async with h.store.deliver(APP_A, artifact_id) as delivery:
            await delivery.read_all()
            delivery.complete()
        described = h.store.describe(APP_A, artifact_id).artifact
        assert described is not None
        assert described["expires_at"] == utc(WALL + 130)

        # Near the end of the grace, another delivery cannot extend it.
        h.clock.advance(25)
        h.wall.advance(25)
        async with h.store.deliver(APP_A, artifact_id) as delivery:
            delivery.complete()
        assert h.store.describe(APP_A, artifact_id).artifact["expires_at"] == utc(WALL + 130)  # type: ignore[index]

        h.clock.advance(5)
        assert h.store.describe(APP_A, artifact_id).artifact["availability"] == "expired"  # type: ignore[index]
        assert h.budget.used == 0

        # A delivery late in a long life does not lengthen it either.
        late = artifact_of(await publish(h, b"late"))
        other = late["artifact_id"]
        h.clock.advance(LIFETIME_SECONDS - 10)
        async with h.store.deliver(APP_A, other) as delivery:  # type: ignore[arg-type]
            delivery.complete()
        assert h.store.describe(APP_A, other).artifact == late  # type: ignore[arg-type]
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_the_expiry_timer_follows_the_shortened_life(tmp_path: Path) -> None:
    h = make_harness(tmp_path, retain_after_delivery=0)
    try:
        artifact_id = artifact_of(await publish(h, b"delivered"))["artifact_id"]
        async with h.store.deliver(APP_A, artifact_id) as delivery:  # type: ignore[arg-type]
            await delivery.read_all()
            delivery.complete()
        # No lookup runs here: only the rescheduled timer can remove the bytes.
        await asyncio.sleep(0.05)
        assert h.budget.used == 0
        assert list(h.directory.iterdir()) == []
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_without_a_delivery_grace_complete_changes_nothing(harness: Harness) -> None:
    published = artifact_of(await publish(harness, b"kept"))
    artifact_id = published["artifact_id"]
    async with harness.store.deliver(APP_A, artifact_id) as delivery:  # type: ignore[arg-type]
        await delivery.read_all()
        delivery.complete()
    harness.clock.advance(LIFETIME_SECONDS - 1)
    assert harness.store.describe(APP_A, artifact_id).artifact == published  # type: ignore[arg-type]


@pytest.mark.gate("R-G19")
async def test_recheck_deletes_artifacts_whose_publisher_no_longer_reaches_the_owner(harness: Harness) -> None:
    owner = owner_of(APP_A)
    harness.reach.reaching = {("kept", owner), ("revoked", owner)}

    async def publish_as(principal: str, data: bytes) -> str:
        capture = harness.store.open_capture(APP_A, facts())
        published = await harness.store.publish(
            invocation(APP_A, principal), capture, chunks([data]), media_type="text/plain"
        )
        artifact_id = artifact_of(published)["artifact_id"]
        assert isinstance(artifact_id, str)
        return artifact_id

    expired = await publish_as("revoked", b"expired")
    harness.clock.advance(LIFETIME_SECONDS)
    harness.store.expire()
    kept = await publish_as("kept", b"kept")
    reading = await publish_as("revoked", b"being read")
    revoked = await publish_as("revoked", b"revoked")
    assert harness.budget.used == len(b"kept" + b"being read" + b"revoked")

    async with harness.store.deliver(APP_A, reading) as delivery:
        harness.reach.reaching = {("kept", owner)}
        harness.reach.replace()
        for artifact_id in (expired, reading, revoked):
            assert harness.store.describe(APP_A, artifact_id) == Published(None, NOT_FOUND)
        assert harness.store.describe(APP_A, kept).artifact is not None
        # The read in progress keeps its open descriptor.
        assert await delivery.read_all() == b"being read"
        assert harness.budget.used == len(b"kept" + b"being read")

    assert harness.budget.used == len(b"kept")
    assert len(list(harness.directory.iterdir())) == 1


async def test_shutdown_waits_for_active_reads_up_to_the_drain_bound(harness: Harness) -> None:
    data = b"read during shutdown"
    artifact_id = artifact_of(await publish(harness, data))["artifact_id"]
    directory = harness.directory

    async with harness.store.deliver(APP_A, artifact_id) as delivery:  # type: ignore[arg-type]
        stopping = asyncio.create_task(harness.store.shutdown(drain_seconds=5))
        await asyncio.sleep(0.05)
        assert not stopping.done()
        assert directory.exists()
        assert await delivery.read_all() == data
    await asyncio.wait_for(stopping, 1)
    assert not directory.exists()
    assert harness.budget.used == 0


async def test_shutdown_stops_waiting_at_the_drain_bound(tmp_path: Path) -> None:
    h = make_harness(tmp_path)
    data = b"read past the bound"
    artifact_id = artifact_of(await publish(h, data))["artifact_id"]
    directory = h.directory

    async with h.store.deliver(APP_A, artifact_id) as delivery:  # type: ignore[arg-type]
        await asyncio.wait_for(h.store.shutdown(drain_seconds=0.05), 1)
        assert not directory.exists()
        assert h.budget.used == 0
        # The open descriptor still reads the verified bytes.
        assert await delivery.read_all() == data
    assert h.budget.used == 0


# Startup and publishing robustness


async def test_startup_treats_an_impossible_pid_as_a_dead_process(tmp_path: Path) -> None:
    impossible = tmp_path / "grenslan-artifacts-9999999999-0123456789abcdef"
    impossible.mkdir(mode=0o700)
    h = make_harness(tmp_path)
    try:
        assert not impossible.exists()
    finally:
        await h.store.shutdown(drain_seconds=0)


@pytest.mark.gate("R-G22")
async def test_startup_removes_an_earlier_process_leftover_that_reused_this_pid(tmp_path: Path) -> None:
    leftover = tmp_path / f"grenslan-artifacts-{os.getpid()}-0123456789abcdef"
    leftover.mkdir(mode=0o700)
    (leftover / "old").write_bytes(b"old")

    first = make_harness(tmp_path)
    try:
        assert not leftover.exists()
        mine = first.directory
        second = make_harness(tmp_path)
        try:
            assert mine.exists()
        finally:
            await second.store.shutdown(drain_seconds=0)
        assert mine.exists()
    finally:
        await first.store.shutdown(drain_seconds=0)


@pytest.mark.gate("R-G22")
async def test_a_publish_in_flight_during_shutdown_stops_and_releases_its_bytes(harness: Harness) -> None:
    sent = asyncio.Event()
    resume = asyncio.Event()
    pulled: list[int] = []

    async def stream() -> AsyncIterator[bytes]:
        for index in range(100):
            pulled.append(index)
            yield b"0123456789"
            if index == 0:
                sent.set()
                await resume.wait()

    capture = harness.store.open_capture(APP_A, facts())
    task = asyncio.create_task(harness.store.publish(invocation(), capture, stream(), media_type="text/plain"))
    await sent.wait()
    await harness.store.shutdown(drain_seconds=0)
    resume.set()
    published = await asyncio.wait_for(task, 1)

    assert published.artifact is None
    assert published.issue is not None
    assert published.issue.code is IssueCode.PROVIDER_UNAVAILABLE
    assert len(pulled) <= 2
    assert harness.budget.used == 0


class _ClosableChunks:
    """An async iterator that records whether its producer closed it."""

    def __init__(self, pieces: list[bytes]) -> None:
        self._pieces = iter(pieces)
        self.closed = False

    def __aiter__(self) -> _ClosableChunks:
        return self

    async def __anext__(self) -> bytes:
        try:
            return next(self._pieces)
        except StopIteration:
            raise StopAsyncIteration from None

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("outcome", ["published", "not_fetchable", "over_share", "stopping"])
async def test_publish_closes_the_producers_chunks_whatever_the_outcome(tmp_path: Path, outcome: str) -> None:
    h = make_harness(tmp_path, per_application=4)
    try:
        context = NO_FETCH if outcome == "not_fetchable" else APP_A
        pieces = [b"12", b"34", b"56"] if outcome == "over_share" else [b"12"]
        if outcome == "stopping":
            await h.store.shutdown(drain_seconds=0)
        producer = _ClosableChunks(pieces)
        capture = h.store.open_capture(context, facts())
        published = await h.store.publish(invocation(context), capture, producer, media_type="text/plain")
        assert (published.artifact is not None) == (outcome == "published")
        assert producer.closed
        assert h.budget.used == (2 if outcome == "published" else 0)
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_publish_without_a_principal_is_a_programming_error(harness: Harness) -> None:
    # Without its publisher, the next credential reload could never find the artifact reachable.
    capture = harness.store.open_capture(APP_A, facts())
    with pytest.raises(ValueError, match="principal"):
        await harness.store.publish(invocation(principal=None), capture, chunks([b"x"]), media_type="text/plain")
    assert harness.budget.used == 0
    assert list(harness.directory.iterdir()) == []


class _NoSpaceWriter:
    """A file stream whose every write fails as a full disk does."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def __enter__(self) -> _NoSpaceWriter:
        return self

    def __exit__(self, *exc: object) -> None:
        self._stream.close()

    def write(self, data: bytes) -> int:
        raise OSError(errno.ENOSPC, "No space left on device", "/hidden/path")

    def close(self) -> None:
        self._stream.close()

    def fileno(self) -> int:
        return int(self._stream.fileno())


@pytest.mark.gate("R-G22")
async def test_a_write_failure_is_a_retryable_storage_refusal_without_paths(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    fdopen = os.fdopen
    monkeypatch.setattr(os, "fdopen", lambda descriptor, mode: _NoSpaceWriter(fdopen(descriptor, mode)))
    refused = await publish(harness, [b"first", b"second"])
    monkeypatch.undo()
    assert_resource_limit(refused)
    assert refused.issue is not None
    assert "storage space" in refused.issue.message
    assert "/" not in refused.issue.message
    assert harness.budget.used == 0
    assert list(harness.directory.iterdir()) == []
    artifact_of(await publish(harness, b"fits"))


@pytest.mark.gate("R-G19")
async def test_a_read_error_while_verifying_marks_the_artifact_unavailable(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact_id = artifact_of(await publish(harness, b"unreadable"))["artifact_id"]

    def failing(descriptor: int) -> tuple[int, str]:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(artifacts, "_measure", failing)
    with pytest.raises(ArtifactRefused) as refused:
        async with harness.store.deliver(APP_A, artifact_id):  # type: ignore[arg-type]
            pytest.fail("unverified bytes were served")
    assert _refusal(refused) == MISSING
    described = harness.store.describe(APP_A, artifact_id).artifact  # type: ignore[arg-type]
    assert described is not None
    assert described["availability"] == "unavailable"
    assert harness.budget.used == 0


@pytest.mark.gate("R-G19")
async def test_a_read_error_mid_stream_refuses_the_rest(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    artifact_id = artifact_of(await publish(harness, b"0123456789"))["artifact_id"]
    pread = os.pread

    def failing(descriptor: int, size: int, offset: int) -> bytes:
        if offset > 0:
            raise OSError(errno.EIO, "Input/output error")
        return pread(descriptor, size, offset)

    received: list[bytes] = []

    async def read(delivery: Delivery) -> None:
        async for chunk in delivery.chunks(4):
            received.append(chunk)

    async with harness.store.deliver(APP_A, artifact_id) as delivery:  # type: ignore[arg-type]
        monkeypatch.setattr(os, "pread", failing)
        with pytest.raises(ArtifactRefused) as refused:
            await read(delivery)
        monkeypatch.undo()
    assert received == [b"0123"]
    assert _refusal(refused) == MISSING


@pytest.mark.gate("R-G22")
async def test_a_producer_network_error_propagates_and_leaves_nothing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stream() -> AsyncIterator[bytes]:
        yield b"partial bytes"
        raise ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")

    capture = harness.store.open_capture(APP_A, facts())
    with pytest.raises(ConnectionResetError):
        await harness.store.publish(invocation(), capture, stream(), media_type="text/plain")
    assert list(harness.directory.iterdir()) == []
    assert harness.budget.used == 0
    # No record was kept: the only slot is still free.
    monkeypatch.setattr(artifacts, "MAX_ARTIFACTS", 1)
    artifact_of(await publish(harness, b"fits"))


def _open_descriptors() -> int:
    return len(os.listdir("/proc/self/fd"))


@pytest.mark.gate("R-G22")
@pytest.mark.parametrize("failing", ["open", "fdopen", "fchmod"])
async def test_a_storage_call_failure_is_a_storage_refusal(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    def no_space(*args: object, **kwargs: object) -> object:
        raise OSError(errno.ENOSPC, "No space left on device", "/hidden/path")

    descriptors = _open_descriptors()
    monkeypatch.setattr(os, failing, no_space)
    refused = await publish(harness, b"bytes")
    monkeypatch.undo()
    assert_resource_limit(refused)
    assert refused.issue is not None
    assert "/" not in refused.issue.message
    assert harness.budget.used == 0
    assert list(harness.directory.iterdir()) == []
    # The file's descriptor is closed whichever call failed.
    assert _open_descriptors() == descriptors


class _FailingClose:
    """A file whose close fails after closing its descriptor, as a final flush to a full disk does."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def write(self, data: bytes) -> int:
        return int(self._stream.write(data))

    def fileno(self) -> int:
        return int(self._stream.fileno())

    def close(self) -> None:
        self._stream.close()
        raise OSError(errno.ENOSPC, "No space left on device", "/hidden/path")


@pytest.mark.gate("R-G22")
async def test_a_close_failure_after_a_complete_write_is_a_storage_refusal(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    descriptors = _open_descriptors()
    fdopen = os.fdopen
    monkeypatch.setattr(os, "fdopen", lambda descriptor, mode: _FailingClose(fdopen(descriptor, mode)))
    refused = await publish(harness, [b"every ", b"byte ", b"written"])
    monkeypatch.undo()
    assert_resource_limit(refused)
    assert refused.issue is not None
    assert "storage space" in refused.issue.message
    assert "/" not in refused.issue.message
    assert harness.budget.used == 0
    assert list(harness.directory.iterdir()) == []
    assert _open_descriptors() == descriptors
    artifact_of(await publish(harness, b"fits"))


@pytest.mark.gate("R-G19")
async def test_metadata_cannot_be_changed_through_inputs_or_answers(harness: Harness) -> None:
    metadata: dict[str, Any] = {"title": "report", "pages": [1, 2], "page": {"width": 612}}
    capture = harness.store.open_capture(APP_A, facts())
    published = artifact_of(
        await harness.store.publish(invocation(), capture, chunks([b"x"]), media_type="text/plain", metadata=metadata)
    )
    artifact_id = published["artifact_id"]
    assert isinstance(artifact_id, str)
    expected = {"title": "report", "pages": [1, 2], "page": {"width": 612}}
    assert published["metadata"] == expected

    metadata["title"] = "changed"
    metadata["pages"].append(3)
    metadata["page"]["width"] = 0
    answered = published["metadata"]
    assert isinstance(answered, dict)
    answered["pages"].append(4)
    answered["page"]["height"] = 792

    described = harness.store.describe(APP_A, artifact_id).artifact
    assert described is not None
    assert described["metadata"] == expected
    async with harness.store.deliver(APP_A, artifact_id) as delivery:
        delivery.descriptor["metadata"]["pages"].append(5)
    described = harness.store.describe(APP_A, artifact_id).artifact
    assert described is not None
    assert described["metadata"] == expected


def test_unknown_availability_is_an_error() -> None:
    assert artifacts.refusal_issue("available") is None
    for availability in ("expired", "corrupt", "unavailable"):
        assert artifacts.refusal_issue(availability) is not None
    with pytest.raises(ValueError, match="availability"):
        artifacts.refusal_issue("withdrawn")


async def test_a_delivery_reports_its_shortened_life_and_ignores_completion_once_closed(tmp_path: Path) -> None:
    h = make_harness(tmp_path, retain_after_delivery=30)
    try:
        artifact_id = artifact_of(await publish(h, b"delivered"))["artifact_id"]
        assert isinstance(artifact_id, str)
        async with h.store.deliver(APP_A, artifact_id) as delivery:
            assert delivery.descriptor["expires_at"] == utc(WALL + LIFETIME_SECONDS)
            await delivery.read_all()
            delivery.complete()
            assert delivery.descriptor["expires_at"] == utc(WALL + 30)
            assert delivery.descriptor["availability"] == "available"

        late = artifact_of(await publish(h, b"late"))
        async with h.store.deliver(APP_A, late["artifact_id"]) as closed:  # type: ignore[arg-type]
            pass
        closed.complete()
        assert closed.descriptor == late
        assert h.store.describe(APP_A, late["artifact_id"]).artifact == late  # type: ignore[arg-type]
    finally:
        await h.store.shutdown(drain_seconds=0)


# Release

OTHER_AGENT = InvocationContext("app-a", "user-1", "agent-2", "i-1", permissions=frozenset({artifacts.ARTIFACT_TOOL}))
OTHER_INSTANCE = InvocationContext(
    "app-a", "user-1", "agent-1", "i-2", permissions=frozenset({artifacts.ARTIFACT_TOOL})
)
RELEASER = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"artifact_release"}))
"""The same owner as ``APP_A``, permitted to release artifacts but not to fetch them."""


def released(answer: Published) -> None:
    assert answer.issue is None, answer.issue
    assert answer.artifact is not None
    assert answer.artifact["availability"] == "released"


async def assert_not_delivered(h: Harness, artifact_id: str) -> None:
    with pytest.raises(ArtifactRefused) as refused:
        async with h.store.deliver(APP_A, artifact_id):
            pytest.fail("a released artifact was served")
    assert _refusal(refused) == NOT_FOUND


@pytest.mark.gate("R-G11")
@pytest.mark.gate("R-G19")
async def test_only_the_owner_releases_and_others_see_not_found(harness: Harness) -> None:
    data = b"private bytes"
    published = artifact_of(await publish(harness, data))
    artifact_id = published["artifact_id"]
    assert isinstance(artifact_id, str)

    answers = [
        harness.store.release(context, artifact_id) for context in (APP_B, OTHER_USER, OTHER_AGENT, OTHER_INSTANCE)
    ]
    answers += [
        harness.store.release(APP_A, candidate)
        for candidate in ("art_" + "A" * 43, "art_../../etc/passwd", artifact_id.upper(), "")
    ]
    for answer in answers:
        assert answer == Published(None, NOT_FOUND)
    # Nothing the other contexts asked for touched the owner's artifact.
    assert harness.store.describe(APP_A, artifact_id).artifact == published
    assert harness.budget.used == len(data)

    released(harness.store.release(APP_A, artifact_id))
    # Once released, the others' answers are still the same not-found, and so is a forgotten record's.
    for context in (APP_B, OTHER_USER, OTHER_AGENT, OTHER_INSTANCE):
        assert harness.store.release(context, artifact_id) == Published(None, NOT_FOUND)
    harness.clock.advance(LIFETIME_SECONDS)
    harness.store.expire()
    assert harness.store.release(APP_A, artifact_id) == Published(None, NOT_FOUND)


@pytest.mark.gate("R-G19")
async def test_released_artifact_is_not_found_on_every_path(harness: Harness) -> None:
    artifact_id = artifact_of(await publish(harness, b"released"))["artifact_id"]
    assert isinstance(artifact_id, str)
    released(harness.store.release(APP_A, artifact_id))

    assert harness.store.describe(APP_A, artifact_id) == Published(None, NOT_FOUND)
    await assert_not_delivered(harness, artifact_id)
    assert artifacts.refusal_issue("released") == NOT_FOUND


@pytest.mark.gate("R-G19")
async def test_release_during_a_download_lets_it_finish(harness: Harness) -> None:
    data = bytes(range(256)) * 400
    artifact_id = artifact_of(await publish(harness, data))["artifact_id"]
    assert isinstance(artifact_id, str)
    (stored,) = harness.directory.iterdir()

    async with harness.store.deliver(APP_A, artifact_id) as delivery:
        first = await anext(delivery.chunks(1000))
        released(harness.store.release(APP_A, artifact_id))
        assert harness.store.describe(APP_A, artifact_id) == Published(None, NOT_FOUND)
        await assert_not_delivered(harness, artifact_id)
        # The transfer in progress keeps its verified file and its accounted bytes.
        assert stored.exists()
        assert harness.budget.used == len(data)
        assert data.startswith(first)
        assert await delivery.read_all() == data
        delivery.complete()

    assert not stored.exists()
    assert harness.budget.used == 0
    released(harness.store.release(APP_A, artifact_id))


@pytest.mark.gate("R-G19")
async def test_repeated_release_is_idempotent_until_forgotten(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact_id = artifact_of(await publish(harness, b"twice"))["artifact_id"]
    assert isinstance(artifact_id, str)
    first = harness.store.release(APP_A, artifact_id)
    released(first)
    harness.clock.advance(LIFETIME_SECONDS - 1)
    assert harness.store.release(APP_A, artifact_id) == first
    harness.clock.advance(1)
    assert harness.store.release(APP_A, artifact_id) == Published(None, NOT_FOUND)

    # Released records share the bounded memory of ended records, the oldest forgotten first.
    monkeypatch.setattr(artifacts, "EXPIRED_KEPT", 2)
    ids = [artifact_of(await publish(harness, bytes([n])))["artifact_id"] for n in range(3)]
    for kept in ids:
        released(harness.store.release(APP_A, kept))  # type: ignore[arg-type]
    assert harness.store.release(APP_A, ids[0]) == Published(None, NOT_FOUND)  # type: ignore[arg-type]
    for kept in ids[1:]:
        released(harness.store.release(APP_A, kept))  # type: ignore[arg-type]


@pytest.mark.gate("R-G22")
async def test_released_bytes_return_to_the_artifact_budget(tmp_path: Path) -> None:
    h = make_harness(tmp_path, total_bytes=10, per_application=10)
    try:
        artifact_id = artifact_of(await publish(h, b"0123456789"))["artifact_id"]
        assert isinstance(artifact_id, str)
        assert_resource_limit(await publish(h, b"x"))

        released(h.store.release(APP_A, artifact_id))
        assert h.budget.used == 0
        assert list(h.directory.iterdir()) == []
        # The whole budget and the application's share are free again.
        artifact_of(await publish(h, b"abcdefghij"))
    finally:
        await h.store.shutdown(drain_seconds=0)


@pytest.mark.parametrize("ending", ["expired", "corrupt", "unavailable"])
@pytest.mark.gate("R-G19")
async def test_release_of_an_expired_or_corrupt_record_answers_released(harness: Harness, ending: str) -> None:
    artifact_id = artifact_of(await publish(harness, b"ended bytes"))["artifact_id"]
    assert isinstance(artifact_id, str)
    (stored,) = harness.directory.iterdir()
    if ending == "expired":
        harness.clock.advance(LIFETIME_SECONDS)
    else:
        if ending == "corrupt":
            _tamper(stored)
        else:
            stored.unlink()
        with pytest.raises(ArtifactRefused):
            async with harness.store.deliver(APP_A, artifact_id):
                pytest.fail("damaged bytes were served")
    assert harness.store.describe(APP_A, artifact_id).artifact["availability"] == ending  # type: ignore[index]

    assert harness.store.release(APP_B, artifact_id) == Published(None, NOT_FOUND)
    released(harness.store.release(APP_A, artifact_id))
    assert harness.store.describe(APP_A, artifact_id) == Published(None, NOT_FOUND)
    await assert_not_delivered(harness, artifact_id)
    released(harness.store.release(APP_A, artifact_id))
    assert harness.budget.used == 0
    assert list(harness.directory.iterdir()) == []


@pytest.mark.gate("R-G11")
async def test_release_without_artifact_get_permission_still_releases_own_artifact(harness: Harness) -> None:
    artifact_id = artifact_of(await publish(harness, b"own bytes"))["artifact_id"]
    assert isinstance(artifact_id, str)
    assert harness.store.describe(RELEASER, artifact_id) == Published(None, NOT_FOUND)

    released(harness.store.release(RELEASER, artifact_id))
    assert harness.budget.used == 0
    assert harness.store.describe(APP_A, artifact_id) == Published(None, NOT_FOUND)


@pytest.mark.gate("R-G19")
async def test_revocation_removes_released_records(harness: Harness) -> None:
    owner = owner_of(APP_A)
    harness.reach.reaching = {("principal-a", owner)}
    artifact_id = artifact_of(await publish(harness, b"released then revoked"))["artifact_id"]
    assert isinstance(artifact_id, str)
    released(harness.store.release(APP_A, artifact_id))
    harness.reach.replace()
    released(harness.store.release(APP_A, artifact_id))

    harness.reach.reaching = set()
    harness.reach.replace()
    assert harness.store.release(APP_A, artifact_id) == Published(None, NOT_FOUND)


@pytest.mark.gate("R-G19")
async def test_an_open_delivery_survives_release_but_not_other_endings(harness: Harness) -> None:
    owner = owner_of(APP_A)
    harness.reach.reaching = {("principal-a", owner)}
    released_id = artifact_of(await publish(harness, b"released while open"))["artifact_id"]
    revoked_id = artifact_of(await publish(harness, b"revoked while open"))["artifact_id"]

    async with harness.store.deliver(APP_A, released_id) as delivery:  # type: ignore[arg-type]
        released(harness.store.release(APP_A, released_id))  # type: ignore[arg-type]
        assert harness.store.delivery_refusal(APP_A, delivery) is None
        # Only the delivery's own context, while it may fetch, goes on.
        assert harness.store.delivery_refusal(NO_FETCH, delivery) == NOT_FOUND
        assert harness.store.delivery_refusal(APP_B, delivery) == NOT_FOUND
        assert await delivery.read_all() == b"released while open"

    async with harness.store.deliver(APP_A, revoked_id) as delivery:  # type: ignore[arg-type]
        harness.reach.reaching = {("elsewhere", owner)}
        harness.reach.replace()
        assert harness.store.delivery_refusal(APP_A, delivery) == NOT_FOUND

    expired_id = artifact_of(await publish(harness, b"expires while open"))["artifact_id"]
    async with harness.store.deliver(APP_A, expired_id) as delivery:  # type: ignore[arg-type]
        harness.clock.advance(LIFETIME_SECONDS)
        assert harness.store.delivery_refusal(APP_A, delivery) == Issue(
            IssueCode.ARTIFACT_EXPIRED, "the artifact has expired", retryable=False
        )


@pytest.mark.parametrize(
    ("ending", "expected"),
    [
        ("expired", Issue(IssueCode.ARTIFACT_EXPIRED, "the artifact has expired", retryable=False)),
        (
            "corrupt",
            Issue(
                IssueCode.INTEGRITY_ERROR, "the retained bytes no longer match their recorded digest", retryable=False
            ),
        ),
        ("unavailable", MISSING),
    ],
)
@pytest.mark.gate("R-G19")
async def test_a_release_after_another_ending_does_not_let_an_open_delivery_go_on(
    harness: Harness, ending: str, expected: Issue
) -> None:
    artifact_id = artifact_of(await publish(harness, b"ends while open"))["artifact_id"]
    assert isinstance(artifact_id, str)
    (stored,) = harness.directory.iterdir()

    async with harness.store.deliver(APP_A, artifact_id) as delivery:
        # The delivery has verified its bytes; before it sends any, the record ends another way.
        if ending == "expired":
            harness.clock.advance(LIFETIME_SECONDS)
        else:
            if ending == "corrupt":
                _tamper(stored)
            else:
                stored.unlink()
            with pytest.raises(ArtifactRefused):
                async with harness.store.deliver(APP_A, artifact_id):
                    pytest.fail("damaged bytes were served")
        assert harness.store.delivery_refusal(APP_A, delivery) == expected

        # The owner's release afterwards changes the lookup answer, but not the delivery's.
        released(harness.store.release(APP_A, artifact_id))
        assert harness.store.describe(APP_A, artifact_id) == Published(None, NOT_FOUND)
        assert harness.store.delivery_refusal(APP_A, delivery) == expected
        released(harness.store.release(APP_A, artifact_id))
        assert harness.store.delivery_refusal(APP_A, delivery) == expected


def browser_facts(page_state_id: str | None = "ps_1") -> artifacts.CaptureFacts:
    return replace(facts(method="browser"), browser_session_id="bs_1", page_state_id=page_state_id)


def test_a_browser_capture_reports_its_session_and_page_state() -> None:
    record = artifacts.CaptureRecord("cap_1", "src_1", owner_of(APP_A), browser_facts())
    wire = record.to_wire()
    assert wire["browser"] == {"browser_session_id": "bs_1", "page_state_id": "ps_1"}
    assert wire["cache_status"] == "live"
    assert_valid(CAPTURE_SCHEMA, wire)


def test_a_capture_records_its_page_state_once() -> None:
    record = artifacts.CaptureRecord("cap_1", "src_1", owner_of(APP_A), browser_facts(None))
    assert record.to_wire()["browser"] == {"browser_session_id": "bs_1"}
    record.record_page_state("ps_2")
    record.record_page_state("ps_2")
    assert record.to_wire()["browser"] == {"browser_session_id": "bs_1", "page_state_id": "ps_2"}
    with pytest.raises(ValueError, match="another page state"):
        record.record_page_state("ps_3")
    assert record.to_wire()["browser"]["page_state_id"] == "ps_2"


def test_a_capture_without_a_session_takes_no_page_state() -> None:
    record = artifacts.CaptureRecord("cap_1", "src_1", owner_of(APP_A), facts())
    assert "browser" not in record.to_wire()
    with pytest.raises(ValueError, match="only a browser capture"):
        record.record_page_state("ps_1")


async def test_capture_of_returns_the_owners_capture_only(harness: Harness) -> None:
    capture = harness.store.open_capture(APP_A, browser_facts())
    published = await harness.store.publish(invocation(), capture, chunks([b"png"]), media_type="image/png")
    artifact_id = str(artifact_of(published)["artifact_id"])
    wire = harness.store.capture_of(APP_A, artifact_id)
    assert wire is not None
    assert wire["capture_id"] == capture.capture_id
    assert wire["media_type"] == "image/png"
    assert wire["cache_status"] == "live"
    assert wire["browser"] == {"browser_session_id": "bs_1", "page_state_id": "ps_1"}
    assert_valid(CAPTURE_SCHEMA, wire)
    assert harness.store.capture_of(APP_B, artifact_id) is None
    assert harness.store.capture_of(OTHER_USER, artifact_id) is None
    assert harness.store.capture_of(APP_A, "art_forged") is None
    harness.store.release(APP_A, artifact_id)
    released = harness.store.capture_of(APP_A, artifact_id)
    assert released is not None
    assert released["capture_id"] == capture.capture_id


@pytest.mark.parametrize(
    ("field", "value"), [("owner", owner_of(APP_B)), ("capture_id", "cap_2"), ("source_id", "src_2")]
)
def test_a_captures_owner_and_ids_cannot_be_reassigned(field: str, value: Any) -> None:
    record = artifacts.CaptureRecord("cap_1", "src_1", owner_of(APP_A), browser_facts(None))
    with pytest.raises(FrozenInstanceError):
        setattr(record, field, value)
    record.record_page_state("ps_1")
    assert record.facts.page_state_id == "ps_1"


async def test_record_metadata_replaces_the_owner_s_live_artifact_s_metadata(harness: Harness) -> None:
    artifact = artifact_of(await publish(harness, b"<p>frame</p>", media_type="text/html"))
    artifact_id = str(artifact["artifact_id"])
    given = {"description": "a frame", "frame_url": "https://a.test/f", "frame_inline": False}
    recorded = harness.store.record_metadata(APP_A, artifact_id, given)
    assert recorded is not None
    assert recorded["metadata"] == given
    given["frame_url"] = "https://changed.test/"
    assert artifact_of(harness.store.describe(APP_A, artifact_id))["metadata"] == {
        "description": "a frame",
        "frame_url": "https://a.test/f",
        "frame_inline": False,
    }


async def test_record_metadata_refuses_another_owner_s_and_a_released_artifact(harness: Harness) -> None:
    artifact_id = str(artifact_of(await publish(harness, b"<p>frame</p>", media_type="text/html"))["artifact_id"])
    assert harness.store.record_metadata(APP_B, artifact_id, {"description": "x"}) is None
    assert harness.store.record_metadata(OTHER_USER, artifact_id, {"description": "x"}) is None
    harness.store.release(APP_A, artifact_id)
    assert harness.store.record_metadata(APP_A, artifact_id, {"description": "x"}) is None
    assert harness.store.record_metadata(APP_A, "art_unknown", {"description": "x"}) is None


async def _listened(harness: Harness) -> tuple[str, list[str]]:
    ended: list[str] = []
    harness.store.add_end_listener(ended.append)
    artifact_id = artifact_of(await publish(harness, b"listened"))["artifact_id"]
    assert isinstance(artifact_id, str)
    return artifact_id, ended


async def test_released_artifact_notifies_listener(harness: Harness) -> None:
    artifact_id, ended = await _listened(harness)
    released(harness.store.release(APP_A, artifact_id))
    assert ended == [artifact_id]
    harness.store.release(APP_A, artifact_id)
    assert ended == [artifact_id]


async def test_expired_artifact_notifies_listener(harness: Harness) -> None:
    artifact_id, ended = await _listened(harness)
    harness.clock.advance(LIFETIME_SECONDS)
    harness.store.expire()
    assert ended == [artifact_id]


async def test_recheck_discard_notifies_listener(harness: Harness) -> None:
    harness.reach.reaching = {("principal-a", owner_of(APP_A))}
    artifact_id, ended = await _listened(harness)
    harness.reach.replace()
    assert ended == []
    harness.reach.reaching = set()
    harness.reach.replace()
    assert ended == [artifact_id]


# Shared blobs: bytes kept once, a record per owner


async def published_blob(h: Harness, data: bytes = b"shared bytes") -> tuple[str, str]:
    """An artifact published by ``APP_A`` and the handle of its bytes."""
    artifact_id = artifact_of(await publish(h, data))["artifact_id"]
    assert isinstance(artifact_id, str)
    handle = h.store.blob_of(APP_A, artifact_id)
    assert handle is not None
    return artifact_id, handle


def attach(h: Harness, handle: str, context: InvocationContext, principal: object = "principal-b") -> dict[str, Any]:
    published, _ = h.store.attach(invocation(context, principal), handle)
    return artifact_of(published)


@pytest.mark.gate("R-G18")
async def test_attach_creates_an_own_record_of_the_same_observation(harness: Harness) -> None:
    original_id, handle = await published_blob(harness)
    harness.clock.advance(5)
    harness.wall.advance(5)
    published, created = harness.store.attach(invocation(OTHER_USER, "principal-b"), handle)
    mine = artifact_of(published)
    theirs = harness.store.describe(APP_A, original_id).artifact
    assert theirs is not None

    assert created is True
    assert mine["artifact_id"] != original_id
    assert mine["uri"] == URI_PREFIX + str(mine["artifact_id"])
    for same in ("capture_id", "sha256", "size_bytes", "media_type", "expires_at", "availability"):
        assert mine[same] == theirs[same]
    assert mine["created_at"] == utc(WALL + 5)
    assert mine["source_id"] == harness.store.open_capture(OTHER_USER, facts()).source_id
    assert mine["source_id"] != theirs["source_id"]
    assert_valid(ARTIFACT_SCHEMA, mine)
    capture = harness.store.capture_of(OTHER_USER, str(mine["artifact_id"]))
    assert capture is not None
    assert capture["capture_id"] == theirs["capture_id"]

    async with harness.store.deliver(OTHER_USER, str(mine["artifact_id"])) as delivery:
        assert await delivery.read_all() == b"shared bytes"
    # Neither owner reaches the other's record.
    assert harness.store.describe(APP_A, str(mine["artifact_id"])) == Published(None, NOT_FOUND)
    assert harness.store.describe(OTHER_USER, original_id) == Published(None, NOT_FOUND)
    assert harness.store.blob_of(OTHER_USER, original_id) is None


async def test_attach_answers_an_owners_existing_live_record(harness: Harness) -> None:
    original_id, handle = await published_blob(harness)
    first = attach(harness, handle, OTHER_USER)
    again, created = harness.store.attach(invocation(OTHER_USER, "principal-b"), handle)
    assert created is False
    assert artifact_of(again)["artifact_id"] == first["artifact_id"]
    own, created = harness.store.attach(invocation(APP_A), handle)
    assert created is False
    assert artifact_of(own)["artifact_id"] == original_id


async def test_attach_charges_each_application_its_share_and_the_total_once(tmp_path: Path) -> None:
    h = make_harness(tmp_path, per_application=30)
    try:
        _, handle = await published_blob(h, b"0123456789")
        attach(h, handle, OTHER_USER)
        attach(h, handle, APP_B)
        assert h.budget.used == 10
        # app-a holds two records of the bytes, so 20 of its 30 are used: another 11 does not fit.
        assert_resource_limit(await publish(h, b"x" * 11))
        artifact_of(await publish(h, b"x" * 10))
        artifact_of(await publish(h, b"y" * 20, APP_B))
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_attach_over_the_share_is_refused_and_creates_nothing(tmp_path: Path) -> None:
    h = make_harness(tmp_path, per_application=15)
    try:
        _, handle = await published_blob(h, b"0123456789")
        published, created = h.store.attach(invocation(OTHER_USER, "principal-b"), handle)
        assert_resource_limit(published)
        assert published.issue == Issue(
            IssueCode.RESOURCE_LIMIT, "the artifact storage limit is reached; retry later", retryable=True
        )
        assert created is False
        attach(h, handle, APP_B)
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_attach_is_refused_when_stopping_or_when_the_context_cannot_fetch(tmp_path: Path) -> None:
    h = make_harness(tmp_path)
    _, handle = await published_blob(h)
    refused, created = h.store.attach(invocation(NO_FETCH), handle)
    assert refused.issue is not None
    assert refused.issue.code is IssueCode.ARTIFACT_UNAVAILABLE
    assert created is False
    await h.store.shutdown(drain_seconds=0)
    stopping, _ = h.store.attach(invocation(OTHER_USER, "principal-b"), handle)
    assert stopping.issue is not None
    assert stopping.issue.code is IssueCode.PROVIDER_UNAVAILABLE


async def test_attach_to_unknown_bytes_is_not_found(harness: Harness) -> None:
    published, created = harness.store.attach(invocation(OTHER_USER, "principal-b"), "no-such-handle")
    assert (published, created) == (Published(None, NOT_FOUND), False)


async def test_release_of_one_record_leaves_the_others(harness: Harness) -> None:
    original_id, handle = await published_blob(harness)
    mine = attach(harness, handle, OTHER_USER)
    harness.store.release(APP_A, original_id)
    assert harness.store.blob_available(handle) is True
    async with harness.store.deliver(OTHER_USER, str(mine["artifact_id"])) as delivery:
        assert await delivery.read_all() == b"shared bytes"
    assert harness.budget.used == len(b"shared bytes")


async def test_the_last_record_ended_frees_the_file_and_the_total(harness: Harness) -> None:
    ended: list[str] = []
    harness.store.add_blob_end_listener(ended.append)
    original_id, handle = await published_blob(harness)
    mine = attach(harness, handle, OTHER_USER)
    harness.store.release(APP_A, original_id)
    assert ended == []
    harness.store.release(OTHER_USER, str(mine["artifact_id"]))
    assert ended == [handle]
    assert harness.store.blob_available(handle) is False
    assert list(harness.directory.iterdir()) == []
    assert harness.budget.used == 0
    refused, _ = harness.store.attach(invocation(OTHER_USER, "principal-b"), handle)
    assert refused == Published(None, NOT_FOUND)


async def test_a_reader_keeps_the_bytes_after_the_last_record_ends(harness: Harness) -> None:
    original_id, handle = await published_blob(harness)
    mine = str(attach(harness, handle, OTHER_USER)["artifact_id"])
    harness.store.release(APP_A, original_id)
    async with harness.store.deliver(OTHER_USER, mine) as delivery:
        harness.store.release(OTHER_USER, mine)
        assert harness.store.blob_available(handle) is False
        assert harness.budget.used == len(b"shared bytes")
        assert await delivery.read_all() == b"shared bytes"
    assert list(harness.directory.iterdir()) == []
    assert harness.budget.used == 0


async def test_corrupt_bytes_mark_every_record(harness: Harness) -> None:
    blob_ended: list[str] = []
    record_ended: list[str] = []
    harness.store.add_blob_end_listener(blob_ended.append)
    harness.store.add_end_listener(record_ended.append)
    original_id, handle = await published_blob(harness)
    mine = str(attach(harness, handle, OTHER_USER)["artifact_id"])
    (stored,) = harness.directory.iterdir()
    _tamper(stored)
    with pytest.raises(ArtifactRefused) as refused:
        async with harness.store.deliver(OTHER_USER, mine):
            pytest.fail("damaged bytes were served")
    assert _refusal(refused).code is IssueCode.INTEGRITY_ERROR
    theirs = harness.store.describe(APP_A, original_id).artifact
    assert theirs is not None
    assert theirs["availability"] == "corrupt"
    assert blob_ended == [handle]
    assert sorted(record_ended) == sorted([original_id, mine])
    assert harness.store.blob_available(handle) is False
    assert harness.budget.used == 0


@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE, errno.ENOMEM], ids=["EMFILE", "ENFILE", "ENOMEM"])
async def test_a_transient_open_failure_refuses_the_reader_and_ends_no_record(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    ended: list[str] = []
    harness.store.add_end_listener(ended.append)
    original_id, handle = await published_blob(harness)
    mine = str(attach(harness, handle, OTHER_USER)["artifact_id"])
    opened = os.open

    def exhausted(*args: Any, **kwargs: Any) -> int:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, "open", exhausted)
    with pytest.raises(ArtifactRefused) as refused:
        async with harness.store.deliver(OTHER_USER, mine):
            pytest.fail("bytes were served without being opened")
    issue = _refusal(refused)
    assert issue.code is IssueCode.ARTIFACT_UNAVAILABLE
    assert issue.retryable is True
    monkeypatch.setattr(os, "open", opened)
    assert ended == []
    assert harness.store.blob_available(handle) is True
    for context, artifact_id in ((APP_A, original_id), (OTHER_USER, mine)):
        async with harness.store.deliver(context, artifact_id) as delivery:
            assert await delivery.read_all() == b"shared bytes"


async def test_bytes_that_cannot_be_opened_for_good_mark_every_record(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_id, handle = await published_blob(harness)
    mine = str(attach(harness, handle, OTHER_USER)["artifact_id"])

    def denied(*args: Any, **kwargs: Any) -> int:
        raise OSError(errno.EACCES, os.strerror(errno.EACCES))

    monkeypatch.setattr(os, "open", denied)
    with pytest.raises(ArtifactRefused) as refused:
        async with harness.store.deliver(OTHER_USER, mine):
            pytest.fail("bytes were served without being opened")
    monkeypatch.undo()
    assert _refusal(refused) == MISSING
    for context, artifact_id in ((APP_A, original_id), (OTHER_USER, mine)):
        described = harness.store.describe(context, artifact_id).artifact
        assert described is not None
        assert described["availability"] == "unavailable"
    assert harness.store.blob_available(handle) is False


async def test_shutdown_ends_every_record_of_shared_bytes_once(harness: Harness) -> None:
    record_ended: list[str] = []
    blob_ended: list[str] = []
    harness.store.add_end_listener(record_ended.append)
    harness.store.add_blob_end_listener(blob_ended.append)
    original_id, handle = await published_blob(harness)
    users = str(attach(harness, handle, OTHER_USER)["artifact_id"])
    apps = str(attach(harness, handle, APP_B)["artifact_id"])
    directory = harness.directory

    await harness.store.shutdown(drain_seconds=0)

    assert sorted(record_ended) == sorted([original_id, users, apps])
    assert blob_ended == [handle]
    assert harness.budget.used == 0
    assert not directory.exists()
    assert harness.store.blob_available(handle) is False
    for context, artifact_id in ((APP_A, original_id), (OTHER_USER, users), (APP_B, apps)):
        assert harness.store.describe(context, artifact_id) == Published(None, NOT_FOUND)


async def test_an_attached_record_expires_with_the_original(harness: Harness) -> None:
    original_id, handle = await published_blob(harness)
    harness.clock.advance(LIFETIME_SECONDS - 10)
    mine = str(attach(harness, handle, OTHER_USER)["artifact_id"])
    harness.clock.advance(10)
    harness.store.expire()
    for context, artifact_id in ((APP_A, original_id), (OTHER_USER, mine)):
        described = harness.store.describe(context, artifact_id).artifact
        assert described is not None
        assert described["availability"] == "expired"
    assert harness.store.blob_available(handle) is False


async def test_recheck_revokes_only_the_records_whose_principal_lost_access(harness: Harness) -> None:
    harness.reach.reaching = {("principal-a", owner_of(APP_A)), ("principal-b", owner_of(OTHER_USER))}
    original_id, handle = await published_blob(harness)
    mine = str(attach(harness, handle, OTHER_USER)["artifact_id"])
    harness.reach.reaching = {("principal-b", owner_of(OTHER_USER))}
    harness.reach.replace()
    assert harness.store.describe(APP_A, original_id) == Published(None, NOT_FOUND)
    described = harness.store.describe(OTHER_USER, mine).artifact
    assert described is not None
    assert described["availability"] == "available"
    assert harness.store.blob_available(handle) is True


async def test_attach_after_an_owners_record_ended_creates_a_new_one(harness: Harness) -> None:
    _, handle = await published_blob(harness)
    first = str(attach(harness, handle, OTHER_USER)["artifact_id"])
    harness.store.release(OTHER_USER, first)
    published, created = harness.store.attach(invocation(OTHER_USER, "principal-b"), handle)
    assert created is True
    assert artifact_of(published)["artifact_id"] != first
