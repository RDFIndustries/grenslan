"""Staged uploads and supplied captures: nothing is visible or kept until a staged upload is committed."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from artifact_support import (
    APP_A,
    CAPTURE_SCHEMA,
    NO_FETCH,
    TOTAL_BYTES,
    WALL,
    Harness,
    assert_valid,
    chunks,
    invocation,
    make_harness,
)

from grenslan.service.artifacts import Published, Staged

pytestmark = pytest.mark.gate("D-G06")


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


def files(h: Harness) -> list[Path]:
    return [path for path in h.directory.iterdir() if path.is_file()]


async def staged(h: Harness, data: bytes = b"a,b\n1,2\n", **options: int) -> Staged:
    result = await h.store.stage(invocation(), chunks([data]), max_bytes=options.get("max_bytes", 1000))
    assert isinstance(result, Staged)
    return result


async def test_staged_bytes_are_not_visible_until_committed(harness: Harness) -> None:
    upload = await staged(harness)
    assert upload.size == 8
    assert upload.path.read_bytes() == b"a,b\n1,2\n"
    assert harness.store.describe(APP_A, "art_none").issue is not None
    capture = harness.store.open_supplied_capture(APP_A, label="data.csv", captured_at=WALL)
    published = await upload.commit(capture, media_type="text/csv")
    assert published.artifact is not None
    artifact_id = published.artifact["artifact_id"]
    assert harness.store.describe(APP_A, artifact_id).artifact == published.artifact
    assert published.artifact["sha256"] == upload.sha256
    wire = harness.store.capture_of(APP_A, artifact_id)
    assert wire is not None
    assert wire["supplied_label"] == "data.csv"


async def test_discard_removes_the_file_and_releases_the_reservation(harness: Harness) -> None:
    upload = await staged(harness)
    assert harness.budget.used == 8
    upload.discard()
    upload.discard()
    assert files(harness) == []
    assert harness.budget.used == 0
    capture = harness.store.open_supplied_capture(APP_A, label=None, captured_at=WALL)
    with pytest.raises(ValueError, match="discarded"):
        await upload.commit(capture, media_type="text/csv")


async def test_stage_refuses_past_max_bytes_and_keeps_nothing(harness: Harness) -> None:
    result = await harness.store.stage(invocation(), chunks([b"x" * 600, b"x" * 600]), max_bytes=1000)
    assert isinstance(result, Published)
    assert result.issue is not None
    assert result.issue.code.value == "resource_limit"
    assert files(harness) == []
    assert harness.budget.used == 0


async def test_stage_refuses_past_the_store_budget_and_keeps_nothing(harness: Harness) -> None:
    result = await harness.store.stage(invocation(), chunks([b"x" * (TOTAL_BYTES + 1)]), max_bytes=TOTAL_BYTES * 2)
    assert isinstance(result, Published)
    assert result.issue is not None
    assert result.issue.code.value == "resource_limit"
    assert result.issue.retryable
    assert files(harness) == []


async def test_stage_refuses_a_context_that_cannot_fetch(harness: Harness) -> None:
    result = await harness.store.stage(invocation(NO_FETCH), chunks([b"x"]), max_bytes=1000)
    assert isinstance(result, Published)
    assert result.issue is not None
    assert files(harness) == []


async def test_an_interrupted_stage_keeps_nothing(harness: Harness) -> None:
    async def broken() -> AsyncIterator[bytes]:
        yield b"x" * 100
        raise ConnectionResetError

    with pytest.raises(ConnectionResetError):
        await harness.store.stage(invocation(), broken(), max_bytes=1000)
    assert files(harness) == []
    assert harness.budget.used == 0


async def test_supplied_capture_wire(harness: Harness) -> None:
    capture = harness.store.open_supplied_capture(
        APP_A, label="data.csv", captured_at=WALL, conditions=("format_from_label",)
    )
    wire = capture.to_wire(media_type="text/csv")
    assert_valid(CAPTURE_SCHEMA, wire)
    assert wire["origin"] == "supplied"
    assert wire["method"] == "upload"
    assert wire["cache_status"] == "supplied"
    assert wire["supplied_label"] == "data.csv"
    assert wire["retrieval_conditions"] == ["format_from_label"]
    assert "requested_url" not in wire
    assert "final_url" not in wire


async def test_a_supplied_capture_without_a_label_has_none(harness: Harness) -> None:
    wire = harness.store.open_supplied_capture(APP_A, label=None, captured_at=WALL).to_wire()
    assert_valid(CAPTURE_SCHEMA, wire)
    assert "supplied_label" not in wire


async def test_each_supplied_capture_has_its_own_source_id(harness: Harness) -> None:
    first = harness.store.open_supplied_capture(APP_A, label="a.csv", captured_at=WALL)
    second = harness.store.open_supplied_capture(APP_A, label="a.csv", captured_at=WALL)
    assert first.source_id != second.source_id


async def test_a_commit_after_shutdown_keeps_nothing(harness: Harness) -> None:
    upload = await staged(harness)
    capture = harness.store.open_supplied_capture(APP_A, label=None, captured_at=WALL)
    await harness.store.shutdown(drain_seconds=0)
    published = await upload.commit(capture, media_type="text/csv")
    assert published.issue is not None
    assert not upload.path.exists()
    assert harness.budget.used == 0
