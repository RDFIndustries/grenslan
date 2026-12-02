"""Bounded, private retention of provider search results (AD-379, AD-408, AD-409, TC-015).

Only completed provider results are retained, each for
``cache.artifact_lifetime_ms``, within ``cache.max_bytes`` overall; the
oldest entries are dropped first. The web and image search caches share one
byte budget of ``cache.max_bytes``, which nothing else uses. Each entry's bytes
are reserved from it, and a cache evicts only its own entries to make room; it
discards none of them for an entry that would not fit even with all of them
gone.
Everything is held in memory and lost on restart.

Entries are private to the caller that observed them: the key includes the
application, user, agent and instance. When the operator sets
``share_eligible_public_content``, entries are shared within one application
and never across applications. Search queries are never shared beyond that.

How freshness uses the cache:

- ``default`` reuses an entry no older than ``cache.default_freshness_ms``
  (0, the sample's value, means never), and otherwise searches live.
- ``cache_only`` uses any retained entry and never searches live.
- ``revalidate`` searches live and replaces the entry. Search providers have
  no conditional request, so a live search is the revalidation.
- ``fresh_independent`` searches live without reading the cache, so its
  result is an independent observation.
"""

from __future__ import annotations

import dataclasses
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass

from grenslan.providers import contract as pc
from grenslan.search.cursors import Owner
from grenslan.service.budget import ByteBudget


@dataclass(frozen=True, slots=True)
class Retained:
    result: pc.SearchResult
    stored: float
    size: int


class SearchCache:
    def __init__(
        self,
        *,
        max_bytes: int,
        retention_seconds: float,
        reuse_seconds: float,
        shared_within_application: bool,
        clock: Callable[[], float] = time.monotonic,
        budget: ByteBudget | None = None,
    ) -> None:
        if max_bytes < 1 or retention_seconds <= 0 or reuse_seconds < 0:
            raise ValueError("cache bounds must be positive")
        self._max_bytes = max_bytes
        self._retention = retention_seconds
        self.reuse_seconds = reuse_seconds
        self._shared = shared_within_application
        self._clock = clock
        self._budget = budget
        self._entries: OrderedDict[Hashable, Retained] = OrderedDict()
        self._bytes = 0

    @property
    def size_bytes(self) -> int:
        return self._bytes

    def key(self, owner: Owner, provider: str, request: pc.SearchRequest) -> Hashable:
        scope = (owner[0],) if self._shared else owner
        return (scope, provider, dataclasses.replace(request, freshness="default"))

    def age(self, entry: Retained) -> float:
        return self._clock() - entry.stored

    def _drop(self, key: Hashable) -> None:
        entry = self._entries.pop(key)
        self._bytes -= entry.size
        if self._budget is not None:
            self._budget.release(entry.size)

    def _expire(self) -> None:
        now = self._clock()
        while self._entries:
            key, entry = next(iter(self._entries.items()))
            if now - entry.stored < self._retention:
                break
            self._drop(key)

    def get(self, key: Hashable, max_age: float | None = None) -> Retained | None:
        """A retained result no older than ``max_age`` seconds (any retained age when ``None``)."""
        self._expire()
        entry = self._entries.get(key)
        if entry is None or (max_age is not None and self.age(entry) > max_age):
            return None
        return entry

    def put(self, key: Hashable, result: pc.SearchResult) -> None:
        size = len(repr(result).encode("utf-8"))
        if size > self._max_bytes:
            return
        self._expire()
        if self._budget is not None and self._budget.max_bytes - self._budget.used + self._bytes < size:
            # Not even discarding every entry of this cache would make room in the budget.
            return
        if key in self._entries:
            self._drop(key)
        while self._entries and self._bytes + size > self._max_bytes:
            self._drop(next(iter(self._entries)))
        if self._budget is not None:
            while not self._budget.try_reserve(size):
                if not self._entries:
                    return
                self._drop(next(iter(self._entries)))
        self._entries[key] = Retained(result, self._clock(), size)
        self._bytes += size
