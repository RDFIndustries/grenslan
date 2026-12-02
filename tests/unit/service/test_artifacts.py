"""The owner-scoped artifact store: captures, publishing, scope, limits, expiry, startup and shutdown."""

from __future__ import annotations

import asyncio
import hashlib
import os
import stat
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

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
    facts,
    invocation,
    make_harness,
)

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.service import artifacts
from grenslan.service.artifacts import URI_PREFIX, Published, artifact_id_from_uri
from grenslan.service.context import InvocationContext

NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no artifact with this URI is available to this context", retryable=False)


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


async def test_record_bound_refuses_with_resource_limit(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(artifacts, "MAX_ARTIFACTS", 2)
    artifact_of(await publish(harness, b"a"))
    artifact_of(await publish(harness, b"b", APP_B))
    assert_resource_limit(await publish(harness, b"c"))
    assert harness.budget.used == 2


class _Broken(Exception):
    pass


@pytest.mark.parametrize("ending", ["raises", "cancelled"])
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


def _dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


async def test_startup_removes_directories_of_dead_processes_only(tmp_path: Path) -> None:
    dead = tmp_path / f"grenslan-artifacts-{_dead_pid()}-0123456789abcdef"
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


def _malformed(valid: str) -> Iterator[str]:
    token = valid.removeprefix(URI_PREFIX + "art_")
    yield valid.upper()
    yield URI_PREFIX.upper() + "art_" + token
    yield URI_PREFIX + "ART_" + token
    yield URI_PREFIX + "art_" + token[:-1] + "%41"
    yield URI_PREFIX + "art%5F" + token
    yield valid + "/"
    yield valid + "?x=1"
    yield valid + "#top"
    yield "grenslan://artifact/art_" + token
    yield "https://artifacts/art_" + token
    yield "art_" + token
    yield URI_PREFIX + "art_" + token[:-1]
    yield URI_PREFIX + "art_" + token + "A"
    yield URI_PREFIX + "art_" + token[:-1] + "="
    yield URI_PREFIX + "art_" + token[:-1] + "+"
    yield " " + valid
    yield valid + "\n"
    yield URI_PREFIX


def test_malformed_uris_do_not_parse() -> None:
    artifact_id = "art_" + "aZ09-_" * 7 + "x"
    valid = URI_PREFIX + artifact_id
    assert artifact_id_from_uri(valid) == artifact_id
    for uri in _malformed(valid):
        assert artifact_id_from_uri(uri) is None, uri


def test_settings_read_the_cache_section() -> None:
    cache = {"max_bytes": 100, "artifact_lifetime_ms": 1500}
    assert artifacts.ArtifactSettings.from_cache(cache) == artifacts.ArtifactSettings(1.5, None, None)
    cache |= {"artifact_retain_after_delivery_ms": 0, "max_artifact_bytes_per_application": 50}
    assert artifacts.ArtifactSettings.from_cache(cache) == artifacts.ArtifactSettings(1.5, 0.0, 50)
