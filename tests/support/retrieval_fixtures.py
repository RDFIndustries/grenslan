"""Execution contexts for retrieval provider tests.

A context carries real request-local staging and a budget handle opened in
the process ledger, so a provider under test stages and charges exactly as it
does when the core runs it.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import anyio

from grenslan.providers.contract import Limits, ProviderExecutionContext
from grenslan.retrieval.staging import RequestStaging
from grenslan.service.execution import LEDGER, InvocationBudget

MIB = 1024 * 1024

DEFAULT_LIMITS: dict[str, int] = {
    "max_input_bytes": 64 * MIB,
    "max_download_bytes": 64 * MIB,
    "max_output_bytes": 1 * MIB,
    "max_temp_bytes": 128 * MIB,
    "max_memory_bytes": 256 * MIB,
    "max_cpu_ms": 10_000,
    "max_pixels": 100_000_000,
    "max_expansion_bytes": 64 * MIB,
    "max_recursion": 8,
    "max_items": 100,
    "max_redirects": 5,
    "max_retries": 0,
}


class Cancel:
    """A ``Cancellation`` the test sets."""

    def __init__(self) -> None:
        self._event = anyio.Event()

    def requested(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def cancel(self) -> None:
        self._event.set()


def limits(**overrides: int) -> Limits:
    return Limits(**{**DEFAULT_LIMITS, **overrides})


@contextmanager
def budget(download_bytes: int = 1024 * MIB, retries: int | None = None) -> Iterator[str]:
    handle = LEDGER.open(
        InvocationBudget(
            deadline=time.monotonic() + 600, download_bytes=download_bytes, output_bytes=1, retries=retries
        )
    )
    try:
        yield handle
    finally:
        LEDGER.close(handle)


def context(
    staging: RequestStaging,
    budget_handle: str,
    *,
    seconds: float = 10.0,
    cancellation: Any = None,
    origin_gate: Any = None,
    **limit_overrides: int,
) -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="direct",
        deadline_monotonic=time.monotonic() + seconds,
        limits=limits(**limit_overrides),
        budget_handle=budget_handle,
        resource_scope=(),
        resources=staging,
        cancellation=Cancel() if cancellation is None else cancellation,
        network_scope_id="retrieval_sources",
        disclosure_scope_id="retrieval_requests",
        origin_gate=origin_gate,
    )
