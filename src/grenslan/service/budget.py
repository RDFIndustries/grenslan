"""A byte budget bounding the bytes its holders retain (AD-391, AD-430).

Holders reserve bytes before keeping them and release them when they let go.
The budget never evicts anything itself: a holder that cannot reserve must make
room from its own entries or refuse. The search caches and the artifact store
each have a budget of their own, so neither can take the other's space. It is a
plain synchronous object for use from a single event loop.
"""

from __future__ import annotations


class ByteBudget:
    def __init__(self, max_bytes: int) -> None:
        if max_bytes < 1:
            raise ValueError("a byte budget needs at least one byte")
        self._max_bytes = max_bytes
        self._used = 0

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

    def release(self, size: int) -> None:
        if size < 0 or size > self._used:
            raise ValueError("cannot release more bytes than are reserved")
        self._used -= size
