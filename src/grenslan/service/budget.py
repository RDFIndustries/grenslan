"""A byte budget shared by every holder of retained bytes (AD-391, AD-430).

Holders reserve bytes before keeping them and release them when they let go.
The budget never evicts anything itself. A holder whose entries may be given
up for another holder registers a reclaimer: ``try_reserve_reclaiming`` asks
each reclaimer in turn, in registration order, to release the bytes still
missing (or all it can give) before it refuses. A plain ``try_reserve`` never reclaims; a holder that
cannot reserve that way must make room from its own entries or refuse. It is a
plain synchronous object for use from a single event loop, and reclaimers run
synchronously inside the call, so nothing else interleaves with a reservation.
"""

from __future__ import annotations

from collections.abc import Callable


class ByteBudget:
    def __init__(self, max_bytes: int) -> None:
        if max_bytes < 1:
            raise ValueError("a byte budget needs at least one byte")
        self._max_bytes = max_bytes
        self._used = 0
        self._reclaimers: list[Callable[[int], None]] = []

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def used(self) -> int:
        return self._used

    def try_reserve(self, size: int) -> bool:
        """Reserve ``size`` bytes if they fit, and report whether they were reserved."""
        if size < 0 or self._used + size > self._max_bytes:
            return False
        self._used += size
        return True

    def add_reclaimer(self, reclaim: Callable[[int], None]) -> None:
        """Register ``reclaim(needed)``, which releases ``needed`` of its holder's bytes, or all it can give."""
        self._reclaimers.append(reclaim)

    def try_reserve_reclaiming(self, size: int) -> bool:
        """Reserve ``size`` bytes, first asking the reclaimers to release what is missing; report the outcome."""
        if size < 0 or size > self._max_bytes:
            return False
        for reclaim in self._reclaimers:
            if self.try_reserve(size):
                return True
            reclaim(self._used + size - self._max_bytes)
        return self.try_reserve(size)

    def release(self, size: int) -> None:
        if size < 0 or size > self._used:
            raise ValueError("cannot release more bytes than are reserved")
        self._used -= size
