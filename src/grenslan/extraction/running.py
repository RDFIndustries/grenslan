"""What every content provider that runs the confined parser worker shares (PC-039).

Reading the captured content within ``max_input_bytes``, the worker bounds a
request's effective limits give, waiting for one of the instance's worker
slots, and mapping the worker's and the parser's failures to adopted issue
codes. Each provider calls ``run_extraction`` itself, between ``take_slot``
and releasing the slot.
"""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

from grenslan.extraction.worker import ExtractionFailed, WorkerLimits
from grenslan.providers.contract import (
    ContentRequest,
    Issue,
    IssueCode,
    Limits,
    Outcome,
    ProviderExecutionContext,
    ProviderResult,
)
from grenslan.providers.registry import ConfigurationProblem, InstanceSettings

HOST_FAILURES: dict[str, IssueCode] = {
    "malformed": "extraction_failed",
    "unsupported": "unsupported_capability",
    "limit": "resource_limit",
    "invalid": "invalid_request",
}
WORKER_FAILURES: dict[str, tuple[Outcome, IssueCode]] = {
    "timeout": ("timed_out", "timeout"),
    "cancelled": ("cancelled", "cancelled"),
    "resource_limit": ("failed", "resource_limit"),
    "crashed": ("failed", "extraction_failed"),
    "protocol": ("failed", "extraction_failed"),
}
# The longest media type passed to the worker, as its type, subtype and charset.
MAX_MEDIA_TYPE_CHARS = 255
_NETWORK_SETTINGS = ("endpoint", "credential_ref", "network_scope", "disclosure_scope")


def failed(outcome: Outcome, code: IssueCode, message: str) -> ProviderResult[Any]:
    return ProviderResult(outcome=outcome, value=None, issues=(Issue(code=code, message=message[:1000]),))


def worker_limits(limits: Limits) -> WorkerLimits:
    """The bounds of one extraction from the request's effective limits."""
    return WorkerLimits(
        memory_bytes=limits.max_memory_bytes,
        cpu_seconds=max(1, math.ceil(limits.max_cpu_ms / 1000)),
        output_bytes=limits.max_output_bytes,
        input_bytes=limits.max_input_bytes,
        recursion=limits.max_recursion,
        items=limits.max_items,
        pixels=limits.max_pixels,
        expansion_bytes=limits.max_expansion_bytes,
    )


def probe_limits(instance: InstanceSettings) -> WorkerLimits:
    """The bounds of the confinement probe a provider runs as it initializes, from the instance's own limits."""
    limits = instance.limits
    return WorkerLimits(
        memory_bytes=int(limits["max_memory_bytes"]),
        cpu_seconds=max(1, math.ceil(int(limits["max_cpu_ms"]) / 1000)),
        output_bytes=int(limits["max_output_bytes"]),
        input_bytes=int(limits["max_input_bytes"]),
        recursion=int(limits["max_recursion"]),
        items=int(limits["max_items"]),
    )


def refuse_network_settings(instance: InstanceSettings, processor: str) -> None:
    """Raise ``ConfigurationProblem`` for an endpoint, credential or scope: the worker has no network."""
    for field in _NETWORK_SETTINGS:
        if field in instance.settings:
            raise ConfigurationProblem(f"/{field}", f"the {processor} makes no network connection")


def worker_media_type(media_type: str) -> str | None:
    """The media type's essence and charset, the only parts detection uses; None if longer than the bound."""
    essence, *parameters = media_type.split(";")
    kept = [essence.strip().lower()]
    for parameter in parameters:
        name, _, value = parameter.partition("=")
        if name.strip().lower() == "charset":
            kept.append(f"charset={value.strip()}")
            break
    reduced = "; ".join(kept)
    return reduced if len(reduced) <= MAX_MEDIA_TYPE_CHARS else None


async def read_content(
    request: ContentRequest, context: ProviderExecutionContext, max_bytes: int
) -> tuple[bytes, str] | ProviderResult[Any]:
    """The captured bytes and the media type to give the worker, or the failed result that explains why not."""
    if request.resource.size_bytes > max_bytes:
        return failed("failed", "resource_limit", f"the content is larger than {max_bytes} bytes")
    body = bytearray()
    try:
        async for chunk in context.resources.read(request.resource):
            body += chunk
            if len(body) > max_bytes:
                return failed("failed", "resource_limit", f"the content is larger than {max_bytes} bytes")
    except Exception as error:  # noqa: BLE001 - any failure of the request's own resource access is a result
        return failed("failed", "internal_error", f"the captured content could not be read ({type(error).__name__})")
    media_type = worker_media_type(request.resource.media_type)
    if media_type is None:
        return failed(
            "failed", "invalid_request", f"the declared media type is longer than {MAX_MEDIA_TYPE_CHARS} characters"
        )
    return bytes(body), media_type


async def take_slot(slots: asyncio.Semaphore, context: ProviderExecutionContext) -> None:
    """Wait for a worker slot, but no longer than the request's deadline or its cancellation."""
    acquiring = asyncio.ensure_future(slots.acquire())
    cancelled = asyncio.ensure_future(context.cancellation.wait())
    try:
        done, _ = await asyncio.wait(
            {acquiring, cancelled},
            timeout=max(0.0, context.deadline_monotonic - time.monotonic()),
            return_when="FIRST_COMPLETED",
        )
    finally:
        cancelled.cancel()
        acquiring.cancel()
        await asyncio.gather(acquiring, cancelled, return_exceptions=True)
    took = not acquiring.cancelled() and acquiring.exception() is None
    if took and cancelled not in done:
        return
    if took:
        slots.release()
    if cancelled in done:
        raise ExtractionFailed("cancelled", "the request was cancelled while waiting for a parser worker")
    raise ExtractionFailed("timeout", "no parser worker was free before the deadline")
