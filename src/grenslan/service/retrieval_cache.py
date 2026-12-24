"""The retrieval cache of ``web_open``: an index of kept answers (TC-062 Freshness, AD-379, AD-408, AD-409).

An entry records the final wire item a call answered for one request, the
context that made it, and the handles of the bytes behind the artifacts that
item references. It holds no copy of those bytes: they stay in the artifact
store, under its rules for scope, expiry, release and revocation, and an
entry ends as soon as any of them is no longer held by a live record. The
store reports such bytes to ``blob_ended``, and a lookup also checks, through
``usable``, that every handle is still held.

The key's ``scope`` says which contexts an entry can answer. With
``retrieval.cache_sharing`` at ``owner`` it is the owner (application, user,
agent and instance); with ``application``, the application; with
``all_applications``, one scope for all (``sharing_scope``). Only an entry
that may be shared is kept under a scope wider than its maker's; the caller
decides which scope an entry is kept under.

An entry lasts at most ``lifetime_seconds`` from when it was stored, which
is never longer than its artifacts live. At most ``max_entries`` are kept;
storing one more drops the oldest entry of the context that made the most. Everything is held in memory and lost on
restart.

Shared acquisition. While one request acquires a page live, an identical
request (the same key) waits for it instead of starting its own: ``follow``
finds the acquisition in flight, ``lead`` opens one. A waiting request in the
leader's own call is answered as soon as the leader's item is (``share_in_call``);
one in another call only once the leader's call has kept the item (``finish``).
A wait that ends with None means the leader produced nothing it may share with
the waiter, and the waiter acquires on its own. A waiter of another owner than
the entry's maker gets it only when the entry may be shared.
"""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import anyio

from grenslan.config.retrieval_settings import CacheSharing, retrieval_settings
from grenslan.search.cursors import Owner

if TYPE_CHECKING:
    from grenslan.config.provider_config import ProviderConfig
    from grenslan.service.artifacts import ArtifactStore


def sharing_scope(mode: CacheSharing, owner: Owner) -> tuple[str | None, ...]:
    """The scope a shareable entry made by ``owner`` is kept under, for the operator's ``cache_sharing``."""
    if mode == "application":
        return ("application", owner[0])
    if mode == "all_applications":
        return ("all",)
    return owner


@dataclass(frozen=True, slots=True)
class CacheKey:
    """Everything about a request and its caller's authorization that can change what is acquired."""

    scope: tuple[str | None, ...]
    url: str
    route: str
    render: bool | None
    representation: str
    challenges: str
    text_chars: int
    may_render: bool
    challenge_honored: bool
    # The configured instances of each route, in fallback order (TC-062 Provider fallback).
    http_providers: tuple[str, ...]
    browser_providers: tuple[str, ...]
    # Whether the caller reads a direct page's text itself, so its answers carry no issue for text not produced.
    text_by_caller: bool = False


@dataclass(frozen=True, slots=True)
class CacheEntry:
    """A kept answer: the item as answered, the bytes of the artifacts it references and what revalidation needs.

    ``blobs`` are the artifact store's handles of the bytes of the item's artifacts, in the item's order.
    ``stored_at`` is the cache clock's time when the entry was stored or last revalidated; ``store`` sets it.
    ``etag`` and ``last_modified`` are the validators of the direct HTTP response the item was made from.
    ``maker`` is the owner whose call acquired it; ``shareable`` is whether it may answer another owner.
    """

    item: Mapping[str, Any]
    blobs: tuple[str, ...]
    stored_at: float
    etag: str | None
    last_modified: str | None
    no_store: bool
    route_used: Literal["http", "browser"]
    maker: Owner
    shareable: bool

    def answers(self, owner: Owner) -> bool:
        """Whether this entry may answer ``owner``: its maker, or anyone when it may be shared."""
        return self.shareable or owner == self.maker


class Flight:
    """One live acquisition in flight, which identical requests wait for instead of acquiring again."""

    def __init__(self, call_id: str) -> None:
        self.call_id = call_id
        self._in_call = anyio.Event()
        self._in_call_entry: CacheEntry | None = None
        self._done = anyio.Event()
        self._entry: CacheEntry | None = None

    async def wait(self, call_id: str, owner: Owner) -> CacheEntry | None:
        """The leader's answer for a request of call ``call_id`` by ``owner``; None when there is nothing it may
        share with that owner."""
        if call_id == self.call_id:
            await self._in_call.wait()
            return self._in_call_entry
        await self._done.wait()
        entry = self._entry
        return entry if entry is not None and entry.answers(owner) else None

    def share_in_call(self, entry: CacheEntry | None) -> None:
        """Answer the waiting requests of the leader's own call, once."""
        if not self._in_call.is_set():
            self._in_call_entry = entry
            self._in_call.set()

    def _end(self, entry: CacheEntry | None) -> None:
        self.share_in_call(None)
        self._entry = entry
        self._done.set()


class RetrievalCache:
    def __init__(
        self,
        *,
        max_entries: int,
        reuse_seconds: float,
        lifetime_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1; without a cache, hold none")
        if reuse_seconds < 0 or lifetime_seconds <= 0:
            raise ValueError("reuse_seconds must be nonnegative and lifetime_seconds positive")
        self._max_entries = max_entries
        self.reuse_seconds = reuse_seconds
        self._lifetime = lifetime_seconds
        self._clock = clock
        self._entries: OrderedDict[CacheKey, CacheEntry] = OrderedDict()
        self._by_blob: dict[str, set[CacheKey]] = {}
        self._flights: dict[CacheKey, Flight] = {}
        # Per call ID, the leading calls its items wait for, counted.
        self._waits: dict[str, collections.Counter[str]] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def lookup(
        self,
        key: CacheKey,
        *,
        max_age: float | None,
        allow_no_store: bool,
        usable: Callable[[str], bool],
    ) -> CacheEntry | None:
        """The entry for ``key`` when it is younger than ``max_age`` (any age when None) and every artifact is usable.

        ``usable`` is asked about each of the entry's blob handles. An entry past its lifetime, or with bytes that
        are not usable, is dropped. A ``no_store`` entry is answered only with ``allow_no_store``.
        """
        entry = self._entries.get(key)
        if entry is None:
            return None
        age = self._clock() - entry.stored_at
        if age >= self._lifetime or not all(usable(handle) for handle in entry.blobs):
            self.drop(key)
            return None
        if max_age is not None and age > max_age:
            return None
        if entry.no_store and not allow_no_store:
            return None
        return entry

    def store(self, key: CacheKey, entry: CacheEntry) -> None:
        """Keep ``entry`` for ``key``, stamped now, replacing any entry for it.

        When the table is full, the oldest entry of the context that made the most entries is dropped, so one
        context filling the table pushes out its own entries rather than every other context's.
        """
        self.drop(key)
        while len(self._entries) >= self._max_entries:
            self.drop(self._evictable())
        stamped = dataclasses.replace(entry, stored_at=self._clock())
        self._entries[key] = stamped
        for handle in stamped.blobs:
            self._by_blob.setdefault(handle, set()).add(key)

    def _evictable(self) -> CacheKey:
        """The oldest entry of the context that made the most entries; between contexts that made as many, the
        oldest."""
        made = collections.Counter(entry.maker for entry in self._entries.values())
        most = max(made.values())
        return next(entry_key for entry_key, entry in self._entries.items() if made[entry.maker] == most)

    def revalidated(self, key: CacheKey, entry: CacheEntry, *, no_store: bool, private: bool) -> None:
        """Count ``entry`` as stored now, after a revalidation found it unchanged, while it is still kept for ``key``.

        The 304 confirms only the entry that was checked: one kept for ``key`` meanwhile keeps its own time. A 304
        that carried ``no-store``, or was private to its visitor, makes the entry so from now on, as the headers of
        a 304 update the stored response's (RFC 9111, section 4.3.4); it never makes an entry shareable.
        """
        if self._entries.get(key) is not entry:
            return
        # Counted as kept now, so it is also dropped after the entries kept before it.
        del self._entries[key]
        self._entries[key] = dataclasses.replace(
            entry,
            stored_at=self._clock(),
            no_store=entry.no_store or no_store,
            shareable=entry.shareable and not no_store and not private,
        )

    def drop(self, key: CacheKey, entry: CacheEntry | None = None) -> None:
        """Drop the entry kept for ``key``; with ``entry``, only while that entry is still the one kept."""
        if entry is not None and self._entries.get(key) is not entry:
            return
        found = self._entries.pop(key, None)
        if found is None:
            return
        for handle in found.blobs:
            keys = self._by_blob.get(handle)
            if keys is not None:
                keys.discard(key)
                if not keys:
                    del self._by_blob[handle]

    def follow(self, key: CacheKey) -> Flight | None:
        """The acquisition in flight for ``key``, if any."""
        return self._flights.get(key)

    def lead(self, key: CacheKey, call_id: str) -> Flight | None:
        """Open the acquisition for ``key`` led by call ``call_id``; None when one is already in flight."""
        if key in self._flights:
            return None
        flight = Flight(call_id)
        self._flights[key] = flight
        return flight

    def finish(self, key: CacheKey, flight: Flight, entry: CacheEntry | None) -> None:
        """End ``flight``: every request still waiting for it gets ``entry``, which None leaves to acquire alone."""
        if self._flights.get(key) is flight:
            del self._flights[key]
        flight._end(entry)

    def closes_cycle(self, waiter: str, leader: str) -> bool:
        """Whether call ``waiter`` waiting for call ``leader`` would wait for itself, directly or through others."""
        if waiter == leader:
            return False
        seen: set[str] = set()
        pending = [leader]
        while pending:
            current = pending.pop()
            if current == waiter:
                return True
            if current not in seen:
                seen.add(current)
                pending.extend(self._waits.get(current, ()))
        return False

    @contextlib.contextmanager
    def waiting(self, waiter: str, leader: str) -> Iterator[None]:
        """Record that call ``waiter`` waits for call ``leader`` while the block runs; a call's own items are not."""
        if waiter == leader:
            yield
            return
        self._waits.setdefault(waiter, collections.Counter())[leader] += 1
        try:
            yield
        finally:
            waits = self._waits[waiter]
            waits[leader] -= 1
            if waits[leader] <= 0:
                del waits[leader]
            if not waits:
                del self._waits[waiter]

    def blob_ended(self, handle: str) -> None:
        """Drop every entry that references the bytes ``handle``, which no live artifact record holds any more."""
        for key in list(self._by_blob.get(handle, ())):
            self.drop(key)


def build_retrieval_cache(
    config: ProviderConfig, artifacts: ArtifactStore, *, clock: Callable[[], float] = time.monotonic
) -> RetrievalCache | None:
    """The service's retrieval cache, told of all bytes whose last artifact ends; None when
    ``retrieval.cache_max_entries`` is 0.

    ``retrieval.reuse_ms`` bounds reuse by freshness ``default``; an entry never lasts longer than
    ``cache.artifact_lifetime_ms``, the life of the artifacts it references.
    """
    settings = retrieval_settings(config)
    if settings.cache_max_entries == 0:
        return None
    cache = RetrievalCache(
        max_entries=settings.cache_max_entries,
        reuse_seconds=settings.reuse_ms / 1000,
        lifetime_seconds=int(config.data["cache"]["artifact_lifetime_ms"]) / 1000,
        clock=clock,
    )
    artifacts.add_blob_end_listener(cache.blob_ended)
    return cache
