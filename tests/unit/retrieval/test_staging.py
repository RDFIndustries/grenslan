"""Request-local staging of retrieved originals.

Staged files live in one owner-only directory per request, are hashed while
written, are bounded in total by ``max_temp_bytes``, and are removed when the
request's staging closes. A failed or canceled stage leaves nothing behind.
"""

from __future__ import annotations

import hashlib
import stat
from collections.abc import AsyncIterator
from pathlib import Path

import anyio
import pytest

from grenslan.providers.contract import StagedResource
from grenslan.retrieval.staging import RequestStaging, StagingIntegrityError, StagingLimit

EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def staged_directories(root: Path) -> list[Path]:
    """The staging directories under ``root``, without the owner records beside them."""
    return [path for path in root.iterdir() if path.suffix != ".owner"]


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def failing(after: bytes) -> AsyncIterator[bytes]:
    yield after
    raise ConnectionResetError("the source went away")


def entries(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*") if path.suffix != ".owner")


async def test_stage_hashes_and_sizes(tmp_path: Path) -> None:
    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        staged = await staging.stage(chunks(b"hello ", b"world"), "text/plain")
        with staging.open(staged.handle) as stream:
            content = stream.read()
    assert staged.media_type == "text/plain"
    assert staged.size_bytes == 11
    assert staged.sha256 == hashlib.sha256(b"hello world").hexdigest()
    assert content == b"hello world"


@pytest.mark.gate("R-G06", "R-G11")
async def test_directory_is_owner_only(tmp_path: Path) -> None:
    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        staged = await staging.stage(chunks(b"x"), "text/plain")
        (directory,) = list(staged_directories(tmp_path))
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        (file,) = list(directory.iterdir())
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
        assert staged.handle not in file.name


async def test_failed_stage_leaves_no_file(tmp_path: Path) -> None:
    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        with pytest.raises(ConnectionResetError):
            await staging.stage(failing(b"partial"), "text/plain")
        (directory,) = list(staged_directories(tmp_path))
        assert list(directory.iterdir()) == []
        kept = await staging.stage(chunks(b"0123456789" * 99), "text/plain")
    assert kept.size_bytes == 990


async def test_canceled_stage_leaves_no_file(tmp_path: Path) -> None:
    async def slow() -> AsyncIterator[bytes]:
        yield b"first"
        await anyio.sleep(10)
        yield b"never"

    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        with anyio.move_on_after(0.2) as scope:
            await staging.stage(slow(), "text/plain")
        assert scope.cancelled_caught
        (directory,) = list(staged_directories(tmp_path))
        assert list(directory.iterdir()) == []


@pytest.mark.gate("R-G22")
async def test_temp_limit_spans_stages(tmp_path: Path) -> None:
    async with RequestStaging(max_temp_bytes=100, root=tmp_path) as staging:
        await staging.stage(chunks(bytes(60)), "application/octet-stream")
        with pytest.raises(StagingLimit):
            await staging.stage(chunks(bytes(30), bytes(30)), "application/octet-stream")
        (directory,) = list(staged_directories(tmp_path))
        assert len(list(directory.iterdir())) == 1
        await staging.stage(chunks(bytes(40)), "application/octet-stream")


@pytest.mark.gate("R-G06", "R-G11")
async def test_exit_removes_everything(tmp_path: Path) -> None:
    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        await staging.stage(chunks(b"a"), "text/plain")
        await staging.stage(chunks(b"b"), "text/plain")
        assert entries(tmp_path)
    assert entries(tmp_path) == []


@pytest.mark.gate("R-G06", "R-G11")
async def test_exit_after_an_error_removes_everything(tmp_path: Path) -> None:
    async def failed_request() -> None:
        async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
            await staging.stage(chunks(b"a"), "text/plain")
            raise RuntimeError("the request failed")

    with pytest.raises(RuntimeError):
        await failed_request()
    assert entries(tmp_path) == []


async def test_verify_detects_tampering(tmp_path: Path) -> None:
    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        staged = await staging.stage(chunks(b"original"), "text/plain")
        staging.verify(staged)
        (file,) = [path for path in entries(tmp_path) if path.is_file()]
        file.write_bytes(b"origina!")
        with pytest.raises(StagingIntegrityError):
            staging.verify(staged)
        file.write_bytes(b"original")
        with pytest.raises(StagingIntegrityError):
            staging.verify(StagedResource(staged.handle, staged.media_type, staged.size_bytes + 1, staged.sha256))
        with pytest.raises(StagingIntegrityError):
            staging.verify(StagedResource(staged.handle, staged.media_type, staged.size_bytes, None))


@pytest.mark.gate("R-G06", "R-G11")
async def test_unknown_handle_is_refused(tmp_path: Path) -> None:
    async with (
        RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging,
        RequestStaging(max_temp_bytes=1000, root=tmp_path) as other,
    ):
        staged = await other.stage(chunks(b"elsewhere"), "text/plain")
        with pytest.raises(StagingIntegrityError):
            staging.verify(staged)
        with pytest.raises(StagingIntegrityError):
            staging.open(staged.handle)


async def test_empty_stage(tmp_path: Path) -> None:
    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        staged = await staging.stage(chunks(), "text/plain")
        staging.verify(staged)
    assert staged.size_bytes == 0
    assert staged.sha256 == EMPTY_SHA256


async def test_retrieval_has_no_input_resources(tmp_path: Path) -> None:
    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        with pytest.raises(PermissionError):
            staging.read(object())  # type: ignore[arg-type]


async def test_stage_outside_the_open_scope_is_refused(tmp_path: Path) -> None:
    staging = RequestStaging(max_temp_bytes=1000, root=tmp_path)
    with pytest.raises(RuntimeError):
        await staging.stage(chunks(b"x"), "text/plain")
    async with staging:
        pass
    with pytest.raises(RuntimeError):
        await staging.stage(chunks(b"x"), "text/plain")


async def test_discard_removes_the_file_and_frees_its_allowance(tmp_path: Path) -> None:
    async with RequestStaging(max_temp_bytes=10, root=tmp_path) as staging:
        first = await staging.stage(chunks(b"0123456789"), "text/plain")
        staging.discard(first)
        staging.discard(first)  # already gone: nothing to do
        assert [path for path in tmp_path.rglob("*") if path.is_file() and path.suffix != ".owner"] == []
        with pytest.raises(StagingIntegrityError):
            staging.open(first.handle)
        second = await staging.stage(chunks(b"abcdefghij"), "text/plain")
        staging.verify(second)


async def test_staging_does_not_block_the_event_loop(tmp_path: Path) -> None:
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await anyio.sleep(0)

    async def eager() -> AsyncIterator[bytes]:
        for _ in range(64):  # never awaits: only staging's own writes can yield
            yield bytes(64 * 1024)

    async with (
        RequestStaging(max_temp_bytes=8 * 1024 * 1024, root=tmp_path) as staging,
        anyio.create_task_group() as group,
    ):
        group.start_soon(ticker)
        await anyio.sleep(0)
        before = ticks
        await staging.stage(eager(), "application/octet-stream")
        during = ticks - before
        group.cancel_scope.cancel()
    assert during >= 32
