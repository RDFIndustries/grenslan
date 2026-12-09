"""Origin holds: pauses an origin asked for with a 429 or 503 and a usable Retry-After (TC-062, PC-067).

A hold is keyed by origin (scheme, host, port) only, lives in process memory and is shared by every
retrieval of the service. It only delays requests to the origin that asked for the pause; it is never a
way to retry a challenge or to get around a refusal.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Awaitable, Callable

import anyio

from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.network.policy import DestinationDenied, parse_origin
from grenslan.providers import contract as pc

__all__ = ["ORIGIN_HOLD_MESSAGE", "ORIGIN_HOLD_WAITED", "OriginHolds", "origin_holds"]

ORIGIN_HOLD_MESSAGE = "the origin asked for a pause before further requests"
ORIGIN_HOLD_WAITED = "origin_hold_waited"

_logger = logging.getLogger(__name__)

Origin = tuple[str, str, int]


class OriginHolds(pc.OriginGate):
    """A bounded table of origin holds.

    All access happens on the service's event loop, so the table has no lock. Eviction scans the table
    (at most ``max_entries``, 4 096 by default) for the hold ending soonest; that is simpler than a heap
    with lazy deletion and the scan runs only when a new origin arrives at a full table.
    """

    def __init__(
        self,
        *,
        max_hold_ms: int,
        max_entries: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    ) -> None:
        self._max_hold_ms = max_hold_ms
        self._max_entries = max_entries
        self._clock = clock
        self._sleep = sleep
        self._ends: dict[Origin, float] = {}

    @staticmethod
    def _key(url: str) -> Origin | None:
        try:
            scheme, host, port = parse_origin(url)
        except DestinationDenied:
            return None
        return scheme, host.lower(), port

    def _drop_expired(self, now: float) -> None:
        for key in [key for key, end in self._ends.items() if end <= now]:
            del self._ends[key]

    def hold(self, url: str, retry_after_ms: int) -> None:
        if self._max_hold_ms <= 0 or self._max_entries <= 0 or retry_after_ms <= 0:
            return
        key = self._key(url)
        if key is None:
            return
        now = self._clock()
        self._drop_expired(now)
        end = now + min(retry_after_ms, self._max_hold_ms) / 1000
        current = self._ends.get(key)
        if current is not None and current >= end:
            return
        if current is None and len(self._ends) >= self._max_entries:
            del self._ends[min(self._ends, key=self._ends.__getitem__)]
        self._ends[key] = end
        scheme, host, port = key
        shown = f"[{host}]" if ":" in host else host
        _logger.info("origin hold on %s://%s:%d for %d ms", scheme, shown, port, round((end - now) * 1000))

    def remaining_s(self, url: str) -> float:
        key = self._key(url)
        if key is None:
            return 0.0
        now = self._clock()
        self._drop_expired(now)
        end = self._ends.get(key)
        return 0.0 if end is None else end - now

    async def admit(self, url: str, *, deadline_monotonic: float, reserve_s: float) -> pc.HoldAdmission:
        waited = False
        while True:
            wait = self.remaining_s(url)
            if wait <= 0:
                return pc.HoldAdmission(True, waited=waited)
            if deadline_monotonic - self._clock() - wait < reserve_s:
                return pc.HoldAdmission(False, retry_after_ms=max(1, math.ceil(wait * 1000)))
            await self._sleep(wait)
            waited = True


def origin_holds(settings: RetrievalSettings) -> OriginHolds:
    return OriginHolds(max_hold_ms=settings.max_origin_hold_ms, max_entries=settings.max_origin_holds)
