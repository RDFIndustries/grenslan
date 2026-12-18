"""The artifact store under several producers at once: publishes of web captures and uploads, derived
publishes, staged uploads, releases, cancellations and expiry interleaved over shared budgets."""

from __future__ import annotations

import asyncio
import contextlib
import random
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, APP_B, LIFETIME_SECONDS, OTHER_USER, WALL, Harness, facts, invocation, make_harness

from grenslan.contracts.envelope import IssueCode
from grenslan.service.artifacts import ArtifactRefused, ArtifactStore, Published, Staged
from grenslan.service.context import InvocationContext

CONTEXTS = (APP_A, APP_B, OTHER_USER)
PROCESSING = {"method": "native", "kind": "deterministic"}


async def slow(data: bytes, pieces: int = 4) -> AsyncIterator[bytes]:
    """``data`` in ``pieces`` chunks, yielding to other tasks between them."""
    step = max(1, len(data) // pieces)
    for start in range(0, len(data), step):
        await asyncio.sleep(0)
        yield data[start : start + step]


def files_of(h: Harness) -> set[Path]:
    return {path for path in h.directory.iterdir() if path.is_file()}


def assert_consistent(h: Harness) -> None:
    """Every byte counted once in the budget, every file one the store holds, every share its records' sizes."""
    store = h.store
    blobs = store._blobs.values()
    assert h.budget.used == sum(blob.size for blob in blobs)
    assert files_of(h) == {blob.path for blob in blobs}
    holding = [*store._live.values(), *store._retiring]
    charged: Counter[str] = Counter()
    for record in holding:
        charged[record.owner[0]] += record.size
    # Compared whole, so a share released twice (left negative) or never released (left at zero) is caught.
    assert dict(store._application_bytes) == dict(+charged)
    for record in store._live.values():
        assert record.blob in blobs
        assert record.blob.path.stat().st_size == record.size


def assert_refusal(answer: Published) -> None:
    """A publish is either adopted or refused for the storage limit; nothing else is a valid outcome here."""
    if answer.issue is not None:
        assert answer.issue.code is IssueCode.RESOURCE_LIMIT, answer.issue


class Producers:
    """Random producers over one store, each owning what it publishes."""

    def __init__(self, h: Harness, seed: int) -> None:
        self.h = h
        self.random = random.Random(seed)  # noqa: S311 - a reproducible schedule, not a secret
        self.adopted = 0
        self.refused = 0
        self.reads_across_release = 0
        self.attached = 0
        self.readers: list[asyncio.Task[None]] = []
        self.checked = asyncio.Event()

    @property
    def store(self) -> ArtifactStore:
        return self.h.store

    def data(self) -> bytes:
        return self.random.randbytes(self.random.randint(500, 9000))

    def originals(self, context: InvocationContext) -> list[str]:
        return [
            record.artifact_id
            for record in self.store._live.values()
            if record.owner[:3] == (context.application_id, context.user_id, context.agent_id) and record.parent is None
        ]

    def count(self, answer: Published) -> None:
        assert_refusal(answer)
        if answer.artifact is None:
            self.refused += 1
        else:
            self.adopted += 1

    async def web_capture(self, context: InvocationContext) -> None:
        capture = self.store.open_capture(context, facts(f"https://example.test/{self.random.random()}"))
        data = self.data()
        self.count(await self.store.publish(invocation(context), capture, slow(data), media_type="text/html"))

    async def upload(self, context: InvocationContext) -> None:
        staged = await self.store.stage(invocation(context), slow(self.data()), max_bytes=10_000)
        if not isinstance(staged, Staged):
            self.count(staged)
            return
        await asyncio.sleep(0)
        if self.random.random() < 0.25:
            staged.discard()
            return
        capture = self.store.open_supplied_capture(context, label="supplied.bin", captured_at=WALL)
        self.count(await staged.commit(capture, media_type="application/octet-stream"))

    async def derived(self, context: InvocationContext, shared: bytes) -> None:
        originals = self.originals(context)
        if not originals:
            return
        parent = self.random.choice(originals)
        data = shared if self.random.random() < 0.5 else self.data()
        await asyncio.sleep(0)
        answer = await self.store.publish_derived(
            invocation(context),
            parent,
            data,
            representation="text",
            media_type="text/plain",
            processing={**PROCESSING, "method": self.random.choice(("native", "layout"))},
        )
        if answer.issue is not None and answer.issue.code is IssueCode.NOT_FOUND:
            return  # its parent ended meanwhile
        self.count(answer)

    async def release(self, context: InvocationContext) -> None:
        owned = [
            record.artifact_id
            for record in self.store._live.values()
            if record.owner[:3] == (context.application_id, context.user_id, context.agent_id)
        ]
        if owned:
            self.store.release(context, self.random.choice(owned))

    async def canceled(self, context: InvocationContext) -> None:
        capture = self.store.open_capture(context, facts(f"https://example.test/c{self.random.random()}"))
        task = asyncio.create_task(
            self.store.publish(invocation(context), capture, slow(self.data(), pieces=20), media_type="text/html")
        )
        for _ in range(self.random.randint(0, 6)):
            await asyncio.sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            self.count(await task)

    async def read(self, context: InvocationContext) -> None:
        """Open a delivery, release its artifact and keep reading until the step's check is done, so the store is
        checked while the released bytes are still retiring."""
        owned = [
            record.artifact_id
            for record in self.store._live.values()
            if record.owner[:3] == (context.application_id, context.user_id, context.agent_id)
        ]
        if not owned:
            return
        chosen = self.random.choice(owned)
        opened = asyncio.Event()

        async def reading() -> None:
            try:
                async with self.store.deliver(context, chosen) as delivery:
                    self.store.release(context, chosen)
                    opened.set()
                    await self.checked.wait()
                    await delivery.read_all()
            except ArtifactRefused:
                opened.set()  # it ended before the read began

        self.readers.append(asyncio.create_task(reading()))
        await opened.wait()

    async def settle(self) -> None:
        """Check the store with the open reads still holding their bytes, then let them finish and check again."""
        assert_consistent(self.h)
        if self.store._retiring:
            self.reads_across_release += 1
        self.checked.set()
        await asyncio.gather(*self.readers)
        self.readers.clear()
        self.checked = asyncio.Event()
        assert_consistent(self.h)

    async def attach(self, context: InvocationContext) -> None:
        """Attach the caller to another application's published bytes, as a shared retrieval would."""
        others = [
            record.blob.handle
            for record in self.store._live.values()
            if record.owner[0] != context.application_id and record.parent is None and record.blob.origin is not None
        ]
        if not others:
            return
        answer, _ = self.store.attach(invocation(context), self.random.choice(others))
        if answer.issue is not None and answer.issue.code is IssueCode.NOT_FOUND:
            return  # its bytes ended meanwhile
        if answer.artifact is not None:
            self.attached += 1
        self.count(answer)

    def step(self, shared: bytes) -> Awaitable[None]:
        context = self.random.choice(CONTEXTS)
        choices: list[Callable[[], Awaitable[None]]] = [
            lambda: self.web_capture(context),
            lambda: self.upload(context),
            lambda: self.derived(context, shared),
            lambda: self.derived(context, shared),
            lambda: self.release(context),
            lambda: self.canceled(context),
            lambda: self.read(context),
            lambda: self.attach(context),
        ]
        return self.random.choice(choices)()


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path, total_bytes=64_000, per_application=40_000)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.mark.gate("A-G02")
@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_interleaved_producers_keep_budget_share_and_files_consistent(harness: Harness, seed: int) -> None:
    producers = Producers(harness, seed)
    shared = producers.random.randbytes(3000)
    for _ in range(40):
        await asyncio.gather(*(producers.step(shared) for _ in range(producers.random.randint(1, 8))))
        await producers.settle()
        if producers.random.random() < 0.2:
            harness.clock.advance(producers.random.uniform(0, LIFETIME_SECONDS / 3))
            harness.store.expire()
            assert_consistent(harness)
    # Every kind of interleaving occurred: the budgets were reached, work was adopted, bytes were read while
    # retiring and shared across applications.
    assert producers.adopted > 0
    assert producers.refused > 0
    assert producers.reads_across_release > 0
    assert producers.attached > 0
    harness.clock.advance(LIFETIME_SECONDS)
    harness.store.expire()
    assert_consistent(harness)
    assert harness.budget.used == 0
    assert files_of(harness) == set()
    assert harness.store._application_bytes == {}


@pytest.mark.gate("A-G02")
async def test_refusals_for_storage_never_end_a_live_artifact(harness: Harness) -> None:
    capture = harness.store.open_capture(APP_A, facts())
    kept = await harness.store.publish(invocation(APP_A), capture, slow(b"k" * 30_000), media_type="text/plain")
    assert kept.artifact is not None
    other = harness.store.open_capture(APP_B, facts())
    over = await harness.store.publish(invocation(APP_B), other, slow(b"o" * 40_000), media_type="text/plain")
    assert over.issue is not None
    assert over.issue.code is IssueCode.RESOURCE_LIMIT
    assert harness.store._live[kept.artifact["artifact_id"]].availability == "available"
    assert_consistent(harness)


async def publish_web(h: Harness, data: AsyncIterator[bytes]) -> Any:
    capture = h.store.open_capture(APP_A, facts())
    return await h.store.publish(invocation(APP_A), capture, data, media_type="text/html")


async def publish_upload(h: Harness, data: AsyncIterator[bytes]) -> Any:
    return await h.store.stage(invocation(APP_A), data, max_bytes=100_000)


@pytest.mark.gate("A-G02")
@pytest.mark.parametrize("producer", [publish_web, publish_upload], ids=["web_capture", "upload"])
async def test_a_publish_canceled_mid_stream_leaves_no_record_file_or_bytes(
    harness: Harness, producer: Callable[[Harness, AsyncIterator[bytes]], Coroutine[Any, Any, Any]]
) -> None:
    started = asyncio.Event()

    async def endless() -> AsyncIterator[bytes]:
        while True:
            started.set()
            yield b"x" * 1000
            await asyncio.sleep(0.01)

    task: asyncio.Task[Any] = asyncio.create_task(producer(harness, endless()))
    await started.wait()
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert harness.store._live == {}
    assert harness.store._publishing == 0
    assert_consistent(harness)
    assert harness.budget.used == 0
    assert files_of(harness) == set()
