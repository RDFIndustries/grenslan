"""Answers made of derived artifacts, kept so their owner can have them again without deriving again (TC-035, AD-391).

A render, a media listing, an image transform and an image's recognized frames are made by a processor and
published as derived artifacts of the caller's original. An entry here records which artifacts one such answer
published, under everything that could change them: the owner, the original, the producer, the processor
instance that served it and the request's own inputs, in canonical form (``request_key``). With it, the
producer's other facts of the answer (its locators, coverage, issues) are kept as they were.

An entry answers only its owner, an exact match of every key field, and only while each of its artifacts is
the owner's live record: an entry is forgotten as soon as any of them leaves the store (release, expiry,
revocation, cleanup), and a lookup also checks each one. Nothing is shared with another owner, even one that
holds the same bytes. At most ``max_entries`` are kept; storing one more drops the least recently used. Everything
is held in memory and lost on restart.

``serialized`` lets concurrent identical requests run one at a time, so the first derives and the rest find its
answer. A request waits no longer than its own deadline.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.search.cursors import Owner, owner_of

if TYPE_CHECKING:
    from grenslan.service.artifacts import ArtifactStore
    from grenslan.service.context import InvocationContext

Producer = Literal["render", "media", "transform", "image_ocr"]

MAX_ENTRIES = 4096

STILL_DERIVING = Issue(
    IssueCode.TIMEOUT, "an identical request is still being answered; try again shortly", retryable=True
)
"""Why a request that waited for an identical one until its own deadline is answered with nothing."""


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(name): _plain(item) for name, item in value.items() if item is not None}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def request_key(inputs: Mapping[str, Any]) -> str:
    """The canonical form of a request's inputs: key order, tuples against lists and absent values do not matter."""
    return json.dumps(_plain(inputs), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True, slots=True)
class ReuseKey:
    """Everything that decides whether a kept answer is this request's."""

    owner: Owner
    parent_id: str
    producer: Producer
    provider_id: str
    request: str


@dataclass(frozen=True, slots=True)
class Found:
    """A kept answer: its artifacts' current descriptors, in the order kept, and the producer's other facts."""

    artifacts: tuple[dict[str, Any], ...]
    facts: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Entry:
    artifact_ids: tuple[str, ...]
    facts: Mapping[str, Any]


class DerivedReuse:
    def __init__(self, store: ArtifactStore, *, max_entries: int = MAX_ENTRIES) -> None:
        self._store = store
        self._max_entries = max_entries
        self._entries: OrderedDict[ReuseKey, _Entry] = OrderedDict()
        self._by_artifact: dict[str, set[ReuseKey]] = {}
        self._locks: dict[ReuseKey, tuple[asyncio.Lock, list[int]]] = {}
        store.add_end_listener(self._artifact_ended)

    def __len__(self) -> int:
        return len(self._entries)

    def find(self, context: InvocationContext, key: ReuseKey) -> Found | None:
        """The answer kept under ``key``, when ``context`` is its owner and every artifact is still its live record."""
        if key.owner != owner_of(context):
            return None
        entry = self._entries.get(key)
        if entry is None:
            return None
        descriptors: list[dict[str, Any]] = []
        for artifact_id in entry.artifact_ids:
            descriptor = self._store.describe(context, artifact_id).artifact
            if descriptor is None or self._store.blob_of(context, artifact_id) is None:
                self._forget(key)
                return None
            descriptors.append(descriptor)
        self._entries.move_to_end(key)
        return Found(tuple(descriptors), entry.facts)

    def keep(self, key: ReuseKey, artifact_ids: Sequence[str], facts: Mapping[str, Any]) -> None:
        """Keep the answer whose artifacts are ``artifact_ids`` under ``key``, replacing any kept before."""
        self._forget(key)
        self._entries[key] = _Entry(tuple(artifact_ids), facts)
        for artifact_id in artifact_ids:
            self._by_artifact.setdefault(artifact_id, set()).add(key)
        while len(self._entries) > self._max_entries:
            oldest = next(iter(self._entries))
            self._forget(oldest)

    @contextlib.asynccontextmanager
    async def serialized(self, key: ReuseKey, timeout: float) -> AsyncIterator[float | None]:
        """Hold ``key``'s lock while the block runs. Yields the seconds of ``timeout`` the wait left, for the work
        done under the lock, or None when ``timeout`` passed first."""
        lock, waiting = self._locks.setdefault(key, (asyncio.Lock(), [0]))
        waiting[0] += 1
        try:
            ends = time.monotonic() + max(timeout, 0)
            try:
                async with asyncio.timeout(max(timeout, 0)):
                    await lock.acquire()
            except TimeoutError:
                yield None
                return
            try:
                yield max(0.0, ends - time.monotonic())
            finally:
                lock.release()
        finally:
            waiting[0] -= 1
            if waiting[0] == 0:
                del self._locks[key]

    def _forget(self, key: ReuseKey) -> None:
        entry = self._entries.pop(key, None)
        if entry is None:
            return
        for artifact_id in entry.artifact_ids:
            keys = self._by_artifact.get(artifact_id)
            if keys is not None:
                keys.discard(key)
                if not keys:
                    del self._by_artifact[artifact_id]

    def _artifact_ended(self, artifact_id: str) -> None:
        for key in list(self._by_artifact.get(artifact_id, ())):
            self._forget(key)
