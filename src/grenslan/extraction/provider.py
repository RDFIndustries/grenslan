"""The ``native-text`` content provider: native text formats parsed in the confined parser worker (PC-039, PC-040).

It implements ``InspectProcessor`` for HTML: the captured bytes are read
through the request's resource access, bounded by ``max_input_bytes`` before
any worker starts, and parsed by ``grenslan.extraction.worker``; nothing is
parsed in the service process. At most the instance's ``max_concurrency``
workers run at once; the rest wait, until a slot frees, the deadline
passes or the request is cancelled. The provider makes
no network connection and takes no endpoint, credential or network scope.

Every failure is a result, never an exception: the worker's own reports, a
timeout, cancellation, a resource limit, a crash, a refused reply and a host
that cannot confine the worker each map to one adopted issue code.
"""

from __future__ import annotations

import asyncio
import math
import time
from pathlib import Path
from typing import Any

from grenslan import __version__
from grenslan.extraction.replies import Document, HostFailure
from grenslan.extraction.worker import (
    ExtractionFailed,
    ExtractionUnavailable,
    WorkerLimits,
    confinement_problem,
    run_extraction,
)
from grenslan.providers.contract import (
    CapabilityDeclaration,
    ContentRequest,
    Coverage,
    Heading,
    Health,
    Inspection,
    Issue,
    IssueCode,
    LifecycleContext,
    Limits,
    Locator,
    Metadata,
    Outcome,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    StructureNode,
)
from grenslan.providers.registry import ConfigurationProblem, Implementation, InstanceSettings

IMPLEMENTATION_ID = "native-text"
MANIFEST = Path(__file__).with_name("native_text.manifest.json")
SUPPORTED_PLATFORMS = ("linux-x86_64", "linux-aarch64")
KNOWN_LIMITATIONS = (
    "HTML only: the other native text formats are not yet processed.",
    "Inspection reports the main content's headings and links as Trafilatura finds them; navigation, footers and "
    "other boilerplate are left out.",
    "Links are reported as written in the page; relative links are not resolved.",
)
SETTINGS_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False}

_HOST_FAILURES: dict[str, IssueCode] = {
    "malformed": "extraction_failed",
    "unsupported": "unsupported_capability",
    "limit": "resource_limit",
}
_WORKER_FAILURES: dict[str, tuple[Outcome, IssueCode]] = {
    "timeout": ("timed_out", "timeout"),
    "cancelled": ("cancelled", "cancelled"),
    "resource_limit": ("failed", "resource_limit"),
    "crashed": ("failed", "extraction_failed"),
    "protocol": ("failed", "extraction_failed"),
}


_TRUNCATED = (
    "The page has more headings or links than max_items, or a value longer than its bound; the rest is not listed."
)


def worker_limits(limits: Limits) -> WorkerLimits:
    """The bounds of one extraction from the request's effective limits."""
    return WorkerLimits(
        memory_bytes=limits.max_memory_bytes,
        cpu_seconds=max(1, math.ceil(limits.max_cpu_ms / 1000)),
        output_bytes=limits.max_output_bytes,
        input_bytes=limits.max_input_bytes,
        recursion=limits.max_recursion,
        items=limits.max_items,
    )


def _failed(outcome: Outcome, code: IssueCode, message: str) -> ProviderResult[Inspection]:
    return ProviderResult(outcome=outcome, value=None, issues=(Issue(code=code, message=message[:1000]),))


def _inspection(document: Document) -> Inspection:
    whole = Locator(type="whole")
    contents = tuple(
        Heading(title=block.text, locator=Locator(type="section", heading=block.text), level=block.level)
        for block in document.blocks
        if block.kind == "heading"
    )
    headings = tuple(
        StructureNode(type="heading", locator=heading.locator, label=heading.title) for heading in contents
    )
    links = tuple(StructureNode(type="link", locator=whole, label=link.url) for link in document.links)
    metadata = document.metadata
    return Inspection(
        detected_format="html",
        metadata=Metadata(
            title=metadata.get("title"),
            authors=(metadata["author"],) if "author" in metadata else (),
            published_at=metadata.get("date"),
            language=metadata.get("language"),
            description=metadata.get("description"),
            table_of_contents=contents,
        ),
        coverage=Coverage(
            complete=not document.truncated,
            inspected=(whole,),
            description=_TRUNCATED if document.truncated else None,
        ),
        structure=headings + links,
    )


class NativeTextProvider:
    def __init__(self, max_concurrency: int, probe_limits: WorkerLimits) -> None:
        self._slots = asyncio.Semaphore(max_concurrency)
        self._probe_limits = probe_limits
        self._health = Health(state="ready")

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=IMPLEMENTATION_ID,
            family="content",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=(
                CapabilityDeclaration(capability="content.inspect", formats=("html",), limitations=KNOWN_LIMITATIONS),
            ),
            supported_platforms=SUPPORTED_PLATFORMS,
            dependency_manifest_id=IMPLEMENTATION_ID,
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        problem = await confinement_problem(self._probe_limits, context.deadline_monotonic)
        if problem is None:
            self._health = Health(state="ready")
            return ProviderResult(outcome="completed", value=self._health)
        issue = Issue(code="provider_unavailable", message=problem)
        self._health = Health(state="unavailable", unavailable_capabilities=("content.inspect",), issues=(issue,))
        return ProviderResult(outcome="failed", value=self._health, issues=(issue,))

    async def health(self, context: LifecycleContext) -> Health:
        return self._health

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        return ProviderResult(outcome="completed", value=None)

    async def inspect(self, request: ContentRequest, context: ProviderExecutionContext) -> ProviderResult[Inspection]:
        limits = worker_limits(context.limits)
        if request.resource.size_bytes > limits.input_bytes:
            return _failed("failed", "resource_limit", f"the content is larger than {limits.input_bytes} bytes")
        body = bytearray()
        try:
            async for chunk in context.resources.read(request.resource):
                body += chunk
                if len(body) > limits.input_bytes:
                    return _failed("failed", "resource_limit", f"the content is larger than {limits.input_bytes} bytes")
        except Exception as error:  # noqa: BLE001 - any failure of the request's own resource access is a result
            return _failed(
                "failed", "internal_error", f"the captured content could not be read ({type(error).__name__})"
            )
        try:
            await self._take_slot(context)
            try:
                reply = await run_extraction(
                    "html",
                    bytes(body),
                    limits=limits,
                    deadline_monotonic=context.deadline_monotonic,
                    cancellation=context.cancellation,
                )
            finally:
                self._slots.release()
        except ExtractionUnavailable as error:
            return _failed("failed", "provider_unavailable", str(error))
        except ExtractionFailed as error:
            outcome, code = _WORKER_FAILURES[error.code]
            return _failed(outcome, code, str(error))
        if isinstance(reply, HostFailure):
            return _failed("failed", _HOST_FAILURES[reply.code], reply.message)
        if reply.truncated:
            return ProviderResult(
                outcome="partial", value=_inspection(reply), issues=(Issue(code="resource_limit", message=_TRUNCATED),)
            )
        return ProviderResult(outcome="completed", value=_inspection(reply))

    async def _take_slot(self, context: ProviderExecutionContext) -> None:
        """Wait for a worker slot, but no longer than the request's deadline or its cancellation."""
        acquiring = asyncio.ensure_future(self._slots.acquire())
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
            self._slots.release()
        if cancelled in done:
            raise ExtractionFailed("cancelled", "the request was cancelled while waiting for a parser worker")
        raise ExtractionFailed("timeout", "no parser worker was free before the deadline")


def create(instance: InstanceSettings) -> NativeTextProvider:
    for field in ("endpoint", "credential_ref", "network_scope", "disclosure_scope"):
        if field in instance.settings:
            raise ConfigurationProblem(f"/{field}", "the native text processor makes no network connection")
    limits = instance.limits
    probe_limits = WorkerLimits(
        memory_bytes=int(limits["max_memory_bytes"]),
        cpu_seconds=max(1, math.ceil(int(limits["max_cpu_ms"]) / 1000)),
        output_bytes=int(limits["max_output_bytes"]),
        input_bytes=int(limits["max_input_bytes"]),
        recursion=int(limits["max_recursion"]),
        items=int(limits["max_items"]),
    )
    return NativeTextProvider(int(limits["max_concurrency"]), probe_limits)


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="content",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
