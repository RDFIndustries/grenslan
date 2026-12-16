"""Continuation tokens for ``web_read``, ``web_find`` and ``web_links`` (TC-051, TC-049).

A token is a random, opaque handle to state held in memory by this process,
as search cursors are. The state records who may use it (the trusted
application, user, agent and instance), the tool, a fingerprint of the
request it continues, the original and the structured representation the
answer was built from, and where the next page starts. The token carries none
of this. It expires after the configured lifetime and does not survive a
restart; neither do the artifacts it refers to.

A token presented by anyone else, to another tool or with other arguments is
answered as unknown, so holding one reveals nothing about another caller's
requests. State never changes once issued: a token may be presented again
until it expires, and each page issues a new one.
"""

from __future__ import annotations

import json
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from grenslan.search.cursors import Owner

__all__ = ["MAX_TOKENS", "ContinuationState", "ContinuationStore", "fingerprint"]

MAX_TOKENS = 1024
"""Tokens held at once; the oldest is dropped when a new one would exceed this."""

_UNSCOPED = frozenset({"continuation", "execution"})


def fingerprint(arguments: Mapping[str, Any]) -> str:
    """The request a token continues: its arguments as canonical JSON, without ``continuation`` and ``execution``."""
    kept = {name: value for name, value in arguments.items() if name not in _UNSCOPED}
    return json.dumps(kept, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class ContinuationState:
    owner: Owner
    tool: str
    fingerprint: str
    original_id: str
    structured_id: str
    """The structured representation the pages are built from: a token never resumes against another."""
    position: int
    """Where the next page starts: a character offset for read and find, a link index for links."""
    chain_start: int
    """Where the first page of the chain started, so the last page can report what the whole chain inspected."""


class ContinuationStore:
    def __init__(
        self, *, lifetime_seconds: float, max_tokens: int = MAX_TOKENS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        if lifetime_seconds <= 0 or max_tokens < 1:
            raise ValueError("continuation lifetime and capacity must be positive")
        self._lifetime = lifetime_seconds
        self._max = max_tokens
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, ContinuationState]] = OrderedDict()

    def _expire(self) -> None:
        now = self._clock()
        while self._entries:
            _, (expires, _) = next(iter(self._entries.items()))
            if expires > now:
                break
            self._entries.popitem(last=False)

    def issue(self, state: ContinuationState) -> str:
        self._expire()
        while len(self._entries) >= self._max:
            self._entries.popitem(last=False)
        token = "cnt_" + secrets.token_urlsafe(24)
        self._entries[token] = (self._clock() + self._lifetime, state)
        return token

    def resolve(self, token: str, owner: Owner, tool: str, request: str) -> ContinuationState | None:
        """The token's state for this owner, tool and request fingerprint; None for anything else."""
        self._expire()
        entry = self._entries.get(token)
        if entry is None:
            return None
        found = entry[1]
        if found.owner != owner or found.tool != tool or found.fingerprint != request:
            return None
        return found
