"""Shared invocation budgets (PC-057, EXECUTION-DESIGN.md E2).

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


class BudgetExhausted(Exception):
    """A charge would exceed the invocation's remaining allowance; nothing was consumed."""


class InvocationBudget:
    """The deadline and byte allowances one invocation shares across all of its work."""

    def __init__(self, *, deadline: float, download_bytes: int, output_bytes: int) -> None:
        if download_bytes < 0 or output_bytes < 1:
            raise ValueError("budget allowances must be positive")
        self.deadline = deadline
        self.download_bytes = download_bytes
        self.output_bytes = output_bytes
        self._downloaded = 0
        self._lock = threading.Lock()

    def charge_download(self, n: int) -> None:
        with self._lock:
            if self._downloaded + n > self.download_bytes:
                raise BudgetExhausted("the invocation's download allowance is exhausted")
            self._downloaded += n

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

    def charge(self, handle: str, n: int) -> None:
        with self._lock:
            budget = self._budgets.get(handle)
        if budget is None:
            raise BudgetExhausted("the budget is closed")
        budget.charge_download(n)


LEDGER = BudgetLedger()
"""The process's ledger. Handles are scoped to one process and one invocation."""
