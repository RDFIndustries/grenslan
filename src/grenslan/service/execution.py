"""Invocation budgets and cancellation (PC-057; EXECUTION-DESIGN.md E2 and E5).

One :class:`InvocationBudget` exists per work invocation. Every provider call
the invocation makes, concurrent or nested, draws from the same allowance, so
running providers in parallel cannot multiply it. Providers never hold the
budget itself: their execution context carries an opaque ``budget_handle``,
which the core's outbound client resolves through :data:`LEDGER` and charges
as bytes arrive. A closed or unknown handle has no capacity.
"""

from __future__ import annotations

import secrets
import threading
from enum import StrEnum

import anyio

from grenslan.contracts.envelope import Issue, IssueCode, Status


class BudgetExhausted(Exception):
    """A charge would exceed the invocation's remaining allowance; nothing was consumed."""


class InvocationBudget:
    """The deadline and byte allowances one invocation shares across all of its work."""

    def __init__(self, *, deadline: float, download_bytes: int, output_bytes: int, retries: int | None = None) -> None:
        """``retries`` are the retries every request of the invocation shares (AD-412); None leaves each provider
        call to its own ``max_retries``."""
        if download_bytes < 0 or output_bytes < 1 or (retries is not None and retries < 0):
            raise ValueError("budget allowances must be positive")
        self.deadline = deadline
        self._retries = retries
        self.download_bytes = download_bytes
        self.output_bytes = output_bytes
        self._downloaded = 0
        # Whether a charge was refused: the allowance could not take a download, however much of it is left.
        self.download_refused = False
        self._lock = threading.Lock()

    def charge_download(self, n: int) -> None:
        with self._lock:
            if self._downloaded + n > self.download_bytes:
                self.download_refused = True
                raise BudgetExhausted("the invocation's download allowance is exhausted")
            self._downloaded += n

    def take_retry(self) -> bool:
        """Take one of the shared retries; False when none is left."""
        with self._lock:
            if self._retries is None:
                return True
            if self._retries < 1:
                return False
            self._retries -= 1
            return True

    def return_retry(self) -> None:
        """Give back a retry taken but not used."""
        with self._lock:
            if self._retries is not None:
                self._retries += 1

    @property
    def remaining_download(self) -> int:
        with self._lock:
            return self.download_bytes - self._downloaded


class BudgetLedger:
    """Open budgets by opaque handle."""

    def __init__(self) -> None:
        self._budgets: dict[str, InvocationBudget] = {}
        self._lock = threading.Lock()

    def open(self, budget: InvocationBudget) -> str:
        handle = "bud_" + secrets.token_urlsafe(16)
        with self._lock:
            self._budgets[handle] = budget
        return handle

    def close(self, handle: str) -> None:
        with self._lock:
            self._budgets.pop(handle, None)

    def take_retry(self, handle: str | None) -> bool:
        """Take a retry from the budget ``handle`` names; True when there is no such budget."""
        with self._lock:
            budget = self._budgets.get(handle) if handle is not None else None
        return True if budget is None else budget.take_retry()

    def return_retry(self, handle: str | None) -> None:
        with self._lock:
            budget = self._budgets.get(handle) if handle is not None else None
        if budget is not None:
            budget.return_retry()

    def charge(self, handle: str, n: int) -> None:
        with self._lock:
            budget = self._budgets.get(handle)
        if budget is None:
            raise BudgetExhausted("the budget is closed")
        budget.charge_download(n)


LEDGER = BudgetLedger()
"""The process's ledger. Handles are scoped to one process and one invocation."""


class CancelReason(StrEnum):
    """Why an invocation is being stopped before it finished on its own."""

    CANCELED = "cancelled"
    DISCONNECTED = "disconnected"
    SHUTDOWN = "shutdown"
    TIMEOUT = "timeout"


class InvocationCancellation:
    """One invocation's cooperative cancellation signal. The first reason given is kept."""

    def __init__(self) -> None:
        self._event = anyio.Event()
        self.reason: CancelReason | None = None

    def cancel(self, reason: CancelReason) -> None:
        if self.reason is None:
            self.reason = reason
            self._event.set()

    def requested(self) -> bool:
        return self.reason is not None

    async def wait(self) -> None:
        await self._event.wait()


_OUTCOMES: dict[CancelReason, tuple[Status, Issue]] = {
    CancelReason.CANCELED: (
        Status.CANCELED,
        Issue(IssueCode.CANCELED, "the work was canceled before it finished", retryable=True),
    ),
    CancelReason.DISCONNECTED: (
        Status.CANCELED,
        Issue(IssueCode.CANCELED, "the work was canceled because the client disconnected", retryable=True),
    ),
    CancelReason.SHUTDOWN: (
        Status.INTERRUPTED,
        Issue(IssueCode.INTERRUPTED, "the service stopped before the work finished", retryable=True),
    ),
    CancelReason.TIMEOUT: (
        Status.TIMED_OUT,
        Issue(IssueCode.TIMEOUT, "the work did not finish before its deadline", retryable=True),
    ),
}


def cancellation_outcome(reason: CancelReason) -> tuple[Status, Issue]:
    """The envelope status and issue reported for work stopped for ``reason``."""
    return _OUTCOMES[reason]
