"""Continuation cursors for searches (TC-015, AD-391).

A cursor is a random, opaque handle to state held in memory by this process.
The state records:

- who may use it (the trusted application, user, agent and instance);
- the search parameters it continues;
- each provider's own continuation;
- the results already fetched but not yet returned;
- which URLs have been returned.

The cursor itself carries none of this. It expires after the configured
lifetime and does not survive a restart. Anyone other than its owner is told
the same thing as for an expired or unknown cursor, so holding a cursor
reveals nothing about another caller's searches.

A cursor may be presented more than once until it expires: its state never
changes, and each page issues a new cursor.
"""

from __future__ import annotations

import secrets
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from grenslan.search.ranking import Candidate
from grenslan.service.context import InvocationContext

MAX_CURSORS = 1024
"""Cursors held at once; the oldest is dropped when a new one would exceed this."""

MAX_RETURNED = 1000
"""Results one search may return across all its pages."""

Owner = tuple[str, str | None, str | None, str | None]


def owner_of(context: InvocationContext) -> Owner:
    return (context.application_id, context.user_id, context.agent_id, context.instance_id)


@dataclass(frozen=True, slots=True)
class CursorState:
    owner: Owner
    parameters: Mapping[str, Any]
    """The search's parameters, without cursor, execution, max_results or freshness."""
    providers: tuple[str, ...]
    continuations: Mapping[str, str | None]
    """Each provider's continuation for its next page; ``None`` once it has no more."""
    pending: Mapping[str, tuple[Candidate, ...]]
    seen: frozenset[str]
    returned: int


class CursorStore:
    def __init__(
        self, *, lifetime_seconds: float, max_cursors: int = MAX_CURSORS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        if lifetime_seconds <= 0 or max_cursors < 1:
            raise ValueError("cursor lifetime and capacity must be positive")
        self._lifetime = lifetime_seconds
        self._max = max_cursors
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, CursorState]] = OrderedDict()

    def __len__(self) -> int:
        self._expire()
        return len(self._entries)

    def _expire(self) -> None:
        now = self._clock()
        while self._entries:
            token, (expires, _) = next(iter(self._entries.items()))
            if expires > now:
                break
            del self._entries[token]

    def issue(self, state: CursorState) -> str:
        self._expire()
        while len(self._entries) >= self._max:
            self._entries.popitem(last=False)
        token = "cur_" + secrets.token_urlsafe(24)
        self._entries[token] = (self._clock() + self._lifetime, state)
        return token

    def resolve(self, token: str, owner: Owner) -> CursorState | None:
        """The cursor's state for its owner; ``None`` if it is unknown, expired or someone else's."""
        self._expire()
        entry = self._entries.get(token)
        if entry is None or entry[1].owner != owner:
            return None
        return entry[1]
