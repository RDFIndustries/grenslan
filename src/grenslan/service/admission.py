"""Admission control for work invocations (AD-410, EXECUTION-DESIGN.md E1).

At most ``max_concurrent`` work invocations run at once across all
applications, and at most ``max_per_application`` for any one application.
Work that cannot start at once waits in a single arrival-ordered queue. That
queue holds both synchronous callers, at most ``max_waiting`` of them, each
for a bounded time, and queued asynchronous operations, which the operation
store bounds. When a slot frees, it goes to the oldest entry whose
application is under its own limit, so an application at its limit never
holds up the others, and neither kind of entry can starve the other.

Each call is light or heavy (:func:`is_heavy`). Heavy calls, the ones that
fetch, render, traverse or process content, hold at most ``max_concurrent -
reserved_light`` slots, so ``reserved_light`` slots are always left to light
work such as searches: resource-intensive work cannot starve lightweight
research (AD-410, T-442). A heavy entry waiting for a heavy slot does not hold
up the light entries behind it.

A refused synchronous caller gets ``rate_limited`` with a bounded
``retry_after_ms``. After :meth:`Admission.close`, every new request is
refused with ``provider_unavailable``.
"""

from __future__ import annotations

import time
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import anyio

from grenslan.contracts.envelope import Issue, IssueCode

_MIN_RETRY_MS = 1000
_MAX_RETRY_MS = 60_000
_RECENT_HOLDS = 32

Release = Callable[[], None]

# The tools whose calls only search, read what the service already holds, or free capacity. Every other tool is
# heavy, so a tool that fetches, renders or processes content is heavy without being listed.
LIGHT_TOOLS = frozenset(
    {
        "web_search",
        "image_search",
        "browser_session_close",
        "artifact_get",
        "artifact_release",
        "operation_status",
        "operation_results",
        "operation_cancel",
        "capabilities_get",
    }
)


def is_heavy(tool: str, arguments: Mapping[str, Any]) -> bool:
    """Whether a call of ``tool`` with ``arguments`` is heavy work: any tool not listed light, or a search that
    retrieves pages."""
    return tool not in LIGHT_TOOLS or (tool == "web_search" and arguments.get("retrieve") is not None)


class AdmissionRefused(Exception):
    """The work was not admitted; ``issue`` and ``retry_after_ms`` say why and when to retry."""

    def __init__(self, issue: Issue, retry_after_ms: int | None) -> None:
        super().__init__(issue.message)
        self.issue = issue
        self.retry_after_ms = retry_after_ms


@dataclass(eq=False)
class Ticket:
    """A place in the queue. ``start`` is set for an operation, ``granted`` for a synchronous caller."""

    application_id: str
    start: Callable[[Release], None] | None = None
    granted: anyio.Event = field(default_factory=anyio.Event)
    heavy: bool = False


class Admission:
    def __init__(
        self,
        *,
        max_concurrent: int,
        max_per_application: int,
        max_waiting: int,
        reserved_light: int = 0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if min(max_concurrent, max_per_application, max_waiting) < 1:
            raise ValueError("admission limits must be positive")
        if not 0 <= reserved_light < max_concurrent:
            raise ValueError("reserved_light must leave at least one slot for heavy work")
        self._max_heavy = max_concurrent - reserved_light
        self._heavy = 0
        self._max = max_concurrent
        self._per_application = max_per_application
        self._max_waiting = max_waiting
        self._clock = clock
        self._running: Counter[str] = Counter()
        self._total = 0
        self._queue: deque[Ticket] = deque()
        self._holds: deque[float] = deque(maxlen=_RECENT_HOLDS)
        self._closed = False

    # Inspection

    def running(self, application_id: str | None = None) -> int:
        return self._total if application_id is None else self._running[application_id]

    def running_heavy(self) -> int:
        """Heavy work running now, across all applications."""
        return self._heavy

    def waiting(self) -> int:
        """Synchronous callers currently waiting."""
        return sum(1 for ticket in self._queue if ticket.start is None)

    # Admission

    def close(self) -> None:
        """Refuse all new work from now on; work already admitted or queued is unaffected."""
        self._closed = True

    @asynccontextmanager
    async def slot(self, application_id: str, *, wait_seconds: float, heavy: bool = False) -> AsyncIterator[None]:
        """Hold a slot for the duration of the block, waiting at most ``wait_seconds`` for one."""
        self.refuse_if_closed()
        ticket = Ticket(application_id, heavy=heavy)
        self._queue.append(ticket)
        self._grant()
        if not ticket.granted.is_set():
            if self.waiting() > self._max_waiting:
                self._queue.remove(ticket)
                raise self._saturated()
            try:
                with anyio.move_on_after(wait_seconds):
                    await ticket.granted.wait()
            except BaseException:
                # Canceled while waiting: leave the queue, or give back a slot granted at the same moment.
                if ticket.granted.is_set():
                    self._release(ticket)
                else:
                    self._queue.remove(ticket)
                raise
            if not ticket.granted.is_set():
                self._queue.remove(ticket)
                raise self._saturated()
        started = self._clock()
        try:
            yield
        finally:
            self._holds.append(self._clock() - started)
            self._release(ticket)

    def enqueue(self, application_id: str, start: Callable[[Release], None], *, heavy: bool = False) -> Ticket:
        """Queue an operation; ``start`` is called with its release function once it has a slot."""
        self.refuse_if_closed()
        ticket = Ticket(application_id, start=start, heavy=heavy)
        self._queue.append(ticket)
        self._grant()
        return ticket

    def withdraw(self, ticket: Ticket) -> bool:
        """Remove a queued ticket before it starts; False if it already started or was withdrawn."""
        try:
            self._queue.remove(ticket)
        except ValueError:
            return False
        return True

    # Internals

    def refuse_if_closed(self) -> None:
        """Raise ``provider_unavailable`` once admission is closed for shutdown."""
        if self._closed:
            issue = Issue(IssueCode.PROVIDER_UNAVAILABLE, "the service is shutting down", retryable=True)
            raise AdmissionRefused(issue, None)

    def _has_room(self, ticket: Ticket) -> bool:
        return (
            self._total < self._max
            and self._running[ticket.application_id] < self._per_application
            and (not ticket.heavy or self._heavy < self._max_heavy)
        )

    def _take(self, ticket: Ticket) -> None:
        self._total += 1
        self._running[ticket.application_id] += 1
        self._heavy += ticket.heavy

    def _release(self, ticket: Ticket) -> None:
        self._total -= 1
        self._heavy -= ticket.heavy
        self._running[ticket.application_id] -= 1
        if not self._running[ticket.application_id]:
            del self._running[ticket.application_id]
        self._grant()

    def _grant(self) -> None:
        """Give free slots to the oldest eligible tickets.

        The queue is scanned afresh for each grant, because a start callback
        may release its slot at once, which grants again from inside this loop.
        """
        while self._total < self._max:
            ticket = next((queued for queued in self._queue if self._has_room(queued)), None)
            if ticket is None:
                return
            self._queue.remove(ticket)
            self._take(ticket)
            if ticket.start is None:
                ticket.granted.set()
            else:
                ticket.start(self._releaser(ticket))

    def _releaser(self, ticket: Ticket) -> Release:
        started = self._clock()
        released = False

        def release() -> None:
            nonlocal released
            if not released:
                released = True
                self._holds.append(self._clock() - started)
                self._release(ticket)

        return release

    def _saturated(self) -> AdmissionRefused:
        wait = self._retry_after_ms()
        issue = Issue(
            IssueCode.RATE_LIMITED,
            "the service is at its concurrency limit; retry later",
            retryable=True,
            retry_after_ms=wait,
        )
        return AdmissionRefused(issue, wait)

    def _retry_after_ms(self) -> int:
        average = sum(self._holds) / len(self._holds) if self._holds else 1.0
        estimate = average * 1000 * (len(self._queue) + 1) / self._max
        return int(min(_MAX_RETRY_MS, max(_MIN_RETRY_MS, estimate)))
