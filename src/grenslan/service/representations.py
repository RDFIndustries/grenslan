"""Derived representations of captured originals, made once and then reused (TC-035, TC-051, AD-391, AD-437).

A caller names an artifact it may access: an original, or a representation
derived from one, which stands for its original. The first time a
representation of that original is needed, the configured content provider is
asked for the structured representation: the whole parsed document, staged as
canonical JSON. The service checks it with the same closed validator as a
parser worker's reply, then publishes it as the original's ``structured``
artifact and its text, built from the validated document, as the ``text``
artifact. Both name the original as their parent and carry the provider's
processing record.

Later calls find those artifacts by original, representation and processing
record, read the structured one back through the store, which checks its
digest, validate it again and rebuild the representation from it. They never
parse again, so offsets a caller holds keep resolving to the same text. Bytes
that no longer match their digest or no longer validate are an integrity
error, never a reason to re-parse. A text artifact released on its own is
published again from the stored document.

The provider runs under the operator's limits for its instance, never the
caller's, so every caller gets the same representation; each answer built on
it is bounded separately. The caller's deadline and cancellation bound the
provider's work. The provider can read only the one original being derived,
and stages into request-local storage removed when the derivation ends.
Concurrent first uses of one original by one owner derive once. A stored
representation is never given to a provider as input: nothing in a provider's
input would tell it apart from a captured page that imitates one.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from typing import Any, cast

import anyio

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.extraction.protocol import ProtocolViolation
from grenslan.extraction.replies import Document, parse_reply
from grenslan.extraction.representation import Representation
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.staging import RequestStaging, StagingIntegrityError
from grenslan.search.cursors import Owner, owner_of
from grenslan.service.artifacts import ArtifactRefused, ArtifactStore, Published, refusal_issue
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

__all__ = ["Derivations", "Derived"]

_LOGGER = logging.getLogger(__name__)

STRUCTURED_MEDIA_TYPE = "application/json"
TEXT_MEDIA_TYPE = "text/plain"
_CAPABILITY = "content.read"
_PARSED_KEPT = 8
_PARSED_MEMORY = 128 << 20
_RESIDENT_PER_BYTE = 6
"""How many validated documents are kept for reuse, and the memory they may take in all, estimated at
``_RESIDENT_PER_BYTE`` bytes of objects per stored byte (measured at about 5.2 for a large CSV)."""


@dataclass(frozen=True, slots=True)
class Derived:
    """An original's stored representations, the document they hold and the capture that observed the original."""

    structured: dict[str, Any]
    """The ``structured`` artifact's descriptor."""
    text: dict[str, Any]
    """The ``text`` artifact's descriptor."""
    document: Document
    representation: Representation
    capture: dict[str, Any]
    """The original's public ``Capture``."""


class _Cancellation:
    def __init__(self) -> None:
        self._event = asyncio.Event()

    def requested(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def cancel(self) -> None:
        self._event.set()


class _Resources:
    """What a provider may touch while it derives: the one original, read through the store, and staging."""

    def __init__(
        self,
        store: ArtifactStore,
        context: InvocationContext,
        artifact_id: str,
        resource: pc.InputResource,
        staging: RequestStaging,
    ) -> None:
        self._store = store
        self._context = context
        self._artifact_id = artifact_id
        self._resource = resource
        self._staging = staging

    async def read(self, resource: pc.InputResource) -> AsyncIterator[bytes]:
        if resource != self._resource:
            raise PermissionError("only the original being derived can be read")
        async with self._store.deliver(self._context, self._artifact_id) as delivery:
            if delivery.sha256 != resource.sha256:
                raise PermissionError("the original changed while it was derived")
            async for chunk in delivery.chunks():
                yield chunk

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> pc.StagedResource:
        return await self._staging.stage(chunks, media_type)


def _artifact(published: Published) -> dict[str, Any] | Issue:
    """A publish's descriptor, or its refusal: it carries exactly one."""
    return published.artifact if published.artifact is not None else cast(Issue, published.issue)


def _issue(code: str, message: str, provider: str | None = None, *, retryable: bool = False) -> Issue:
    return Issue(IssueCode(code), message, retryable=retryable, provider=provider)


def _timestamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _processing(record: pc.Processing, provider_id: str, performed_at: float) -> dict[str, Any]:
    """The public ``Processing`` for a provider's record, attributed to the instance that made it."""
    return {
        "method": record.method,
        "kind": record.kind,
        "provider": provider_id,
        "performed_at": _timestamp(performed_at),
        "material_configuration": [{"name": name, "value": value} for name, value in record.material_configuration],
    }


class Derivations:
    """Derives and reuses the representations of captured originals in one artifact store."""

    def __init__(
        self,
        store: ArtifactStore,
        providers: ProviderSet,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._providers = providers
        self._clock = clock
        self._wall = wall
        self._locks: dict[tuple[Owner, str], tuple[asyncio.Lock, list[int]]] = {}
        self._records: dict[str, dict[str, Any]] = {}
        self._parsed: OrderedDict[tuple[str, str], tuple[Document, Representation, int]] = OrderedDict()
        """Recently used validated documents by instance and digest: a reuse reads and verifies the stored bytes,
        but does not validate and index them again."""
        """The processing record each provider instance last reported, by instance: what a reuse looks up.

        Artifacts do not outlive the process, and neither do the parser versions a process loaded, so a record
        stays current for every artifact it could find."""

    async def representation(self, invocation: Invocation, artifact_id: str, *, timeout: float) -> Derived | Issue:
        """The stored representations of the original ``artifact_id`` stands for, deriving them on first use."""
        context = invocation.context
        original_id = self._store.original_of(context, artifact_id)
        if original_id is None:
            issue = self._store.describe(context, artifact_id).issue
            return issue if issue is not None else _issue("not_found", "no artifact with this URI is available")
        key = (owner_of(context), original_id)
        lock, waiting = self._locks.setdefault(key, (asyncio.Lock(), [0]))
        waiting[0] += 1
        try:
            async with lock:
                return await self._representation(invocation, original_id, timeout)
        finally:
            waiting[0] -= 1
            if waiting[0] == 0:
                del self._locks[key]

    async def _representation(self, invocation: Invocation, original_id: str, timeout: float) -> Derived | Issue:
        candidates = self._providers.eligible("content", _CAPABILITY)
        # Reuse never calls the provider, so a stored representation is answered while its instance is
        # unavailable; with none eligible, any enabled instance that declares the capability may have made one.
        reusable = candidates[:1] or self._providers.declaring("content", _CAPABILITY)
        context = invocation.context
        for provider_id in reusable:
            record = self._records.get(provider_id)
            if record is None:
                continue
            structured = self._store.derived_of(context, original_id, "structured", record)
            if structured is not None:
                return await self._reuse(invocation, original_id, structured, provider_id)
        if not candidates:
            return _issue("provider_unavailable", "no content processor is available", retryable=True)
        return await self._derive(invocation, original_id, candidates[0], timeout)

    async def _reuse(
        self, invocation: Invocation, original_id: str, structured: dict[str, Any], provider_id: str
    ) -> Derived | Issue:
        """The representation rebuilt from the stored structured artifact, its text artifact published again if
        it was released."""
        context = invocation.context
        try:
            async with self._store.deliver(context, structured["artifact_id"]) as delivery:
                raw = await delivery.read_all()
        except ArtifactRefused as refused:
            return refused.issue
        # Delivery verified the bytes against the recorded digest, so a document parsed from that digest before
        # is this one.
        parsed = self._parsed_of(raw, provider_id, str(structured["sha256"]))
        if parsed is None:
            return _issue("integrity_error", "the stored structured representation no longer validates")
        document, representation = parsed
        text = self._store.derived_of(context, original_id, "text", structured["processing"])
        if text is None:
            published = await self._store.publish_derived(
                invocation,
                original_id,
                representation.text.encode("utf-8"),
                representation="text",
                media_type=TEXT_MEDIA_TYPE,
                processing=structured["processing"],
            )
            republished = _artifact(published)
            if isinstance(republished, Issue):
                return republished
            return self._derived(context, original_id, structured, republished, document, representation)
        return self._derived(context, original_id, structured, text, document, representation)

    async def _derive(
        self, invocation: Invocation, original_id: str, provider_id: str, timeout: float
    ) -> Derived | Issue:
        context = invocation.context
        described = self._store.describe(context, original_id)
        found = described.artifact
        if found is None:
            return described.issue or _issue("not_found", "no artifact with this URI is available to this context")
        if found["availability"] != "available":
            # An original that expired or was found damaged is answered as it ended.
            return refusal_issue(found["availability"]) or _issue(
                "artifact_unavailable", "the original is no longer available"
            )
        limits = self._providers.limits(provider_id)
        resource = pc.InputResource(
            handle="original_" + secrets.token_urlsafe(8),
            media_type=found["media_type"],
            size_bytes=found["size_bytes"],
            sha256=found["sha256"],
        )
        async with RequestStaging(max_temp_bytes=int(limits["max_temp_bytes"])) as staging:
            answer = await self._ask(invocation, original_id, provider_id, resource, staging, timeout)
            if isinstance(answer, Issue):
                return answer
            raw, record = answer
        document = self._validated(raw, provider_id)
        if document is None:
            _LOGGER.warning("provider %s: the structured representation does not validate", provider_id)
            return _issue("internal_error", "the content processor returned an invalid result", provider_id)
        processing = _processing(record, provider_id, self._wall())
        self._records[provider_id] = {name: value for name, value in processing.items() if name != "performed_at"}
        published = await self._store.publish_derived(
            invocation,
            original_id,
            raw,
            representation="structured",
            media_type=STRUCTURED_MEDIA_TYPE,
            processing=processing,
        )
        structured = _artifact(published)
        if isinstance(structured, Issue):
            return structured
        representation = Representation.of(document)
        self._keep((provider_id, str(structured["sha256"])), (document, representation), len(raw))
        text: dict[str, Any] | Issue | None = self._store.derived_of(context, original_id, "text", processing)
        if text is None:
            published = await self._store.publish_derived(
                invocation,
                original_id,
                representation.text.encode("utf-8"),
                representation="text",
                media_type=TEXT_MEDIA_TYPE,
                processing=processing,
            )
            text = _artifact(published)
            if isinstance(text, Issue):
                # A structured representation without its text is not kept: the next use derives both.
                self._store.release(context, structured["artifact_id"])
                return text
        if isinstance(text, Issue):
            return text
        return self._derived(context, original_id, structured, text, document, representation)

    async def _ask(
        self,
        invocation: Invocation,
        original_id: str,
        provider_id: str,
        resource: pc.InputResource,
        staging: RequestStaging,
        timeout: float,
    ) -> tuple[bytes, pc.Processing] | Issue:
        """The provider's structured representation of ``resource``, as staged bytes and its processing record."""
        try:
            provider = self._providers.provider(provider_id)
        except LookupError:
            return _issue("provider_unavailable", "the content processor is not available", provider_id, retryable=True)
        limits = self._providers.limits(provider_id)
        seconds = min(timeout, self._providers.timeout_seconds(provider_id))
        cancellation = _Cancellation()
        execution = self._execution(invocation, original_id, provider_id, resource, staging, seconds, cancellation)
        request = pc.ReadRequest(content=pc.ContentRequest(resource=resource), representation="structured")
        result: object = None
        with anyio.move_on_after(seconds) as scope:
            try:
                result = await provider.read(request, execution)
            except anyio.get_cancelled_exc_class():
                cancellation.cancel()
                raise
            except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
                _LOGGER.warning("provider %s: a structured read failed (%s)", provider_id, type(error).__name__)
                return _issue("internal_error", "the content processor failed", provider_id)
        if scope.cancelled_caught:
            cancellation.cancel()
            return _issue("timeout", "the content processor did not answer in time", provider_id, retryable=True)
        return self._accepted(result, provider_id, staging, int(limits["max_output_bytes"]))

    def _execution(
        self,
        invocation: Invocation,
        original_id: str,
        provider_id: str,
        resource: pc.InputResource,
        staging: RequestStaging,
        seconds: float,
        cancellation: _Cancellation,
    ) -> pc.ProviderExecutionContext:
        limits = self._providers.limits(provider_id)
        return pc.ProviderExecutionContext(
            request_id=invocation.request_id,
            operation_id=None,
            provider_id=provider_id,
            deadline_monotonic=self._clock() + seconds,
            limits=pc.Limits(**{item.name: int(limits[item.name]) for item in fields(pc.Limits)}),
            budget_handle=invocation.request_id,
            resource_scope=(resource,),
            resources=_Resources(self._store, invocation.context, original_id, resource, staging),
            cancellation=cancellation,
            network_scope_id=provider_id,
            disclosure_scope_id=provider_id,
        )

    def serving(self, capability: str, format: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The content processors that declare ``capability`` for ``format``: those eligible now, then all."""
        declaring = tuple(
            provider_id
            for provider_id in self._providers.declaring("content", capability)
            if self._declares_format(provider_id, capability, format)
        )
        eligible = tuple(
            provider_id for provider_id in self._providers.eligible("content", capability) if provider_id in declaring
        )
        return eligible, declaring

    def _declares_format(self, provider_id: str, capability: str, format: str) -> bool:
        description = self._providers.description(provider_id)
        return description is not None and any(
            item.capability == capability and format in item.formats for item in description.capabilities
        )

    async def inspect(
        self, invocation: Invocation, original_id: str, format: str, *, timeout: float
    ) -> pc.Inspection | Issue:
        """What the first eligible processor that inspects ``format`` finds in the original, without extracting it.

        Nothing is stored: an inspection is answered as it is made.
        """
        eligible, declaring = self.serving("content.inspect", format)
        if not eligible:
            if declaring:
                return _issue(
                    "provider_unavailable", "no content processor for this format is available", retryable=True
                )
            return _issue("unsupported_capability", f"no configured content processor inspects {format} content")
        provider_id = eligible[0]
        described = self._store.describe(invocation.context, original_id)
        found = described.artifact
        if found is None:
            return described.issue or _issue("not_found", "no artifact with this URI is available to this context")
        resource = pc.InputResource(
            handle="original_" + secrets.token_urlsafe(8),
            media_type=found["media_type"],
            size_bytes=found["size_bytes"],
            sha256=found["sha256"],
            format=format,  # type: ignore[arg-type]
        )
        try:
            provider = self._providers.provider(provider_id)
        except LookupError:
            return _issue("provider_unavailable", "the content processor is not available", provider_id, retryable=True)
        seconds = min(timeout, self._providers.timeout_seconds(provider_id))
        cancellation = _Cancellation()
        limits = self._providers.limits(provider_id)
        async with RequestStaging(max_temp_bytes=int(limits["max_temp_bytes"])) as staging:
            execution = self._execution(invocation, original_id, provider_id, resource, staging, seconds, cancellation)
            result: object = None
            with anyio.move_on_after(seconds) as scope:
                try:
                    result = await provider.inspect(pc.ContentRequest(resource=resource), execution)
                except anyio.get_cancelled_exc_class():
                    cancellation.cancel()
                    raise
                except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
                    _LOGGER.warning("provider %s: an inspection failed (%s)", provider_id, type(error).__name__)
                    return _issue("internal_error", "the content processor failed", provider_id)
            if scope.cancelled_caught:
                cancellation.cancel()
                return _issue("timeout", "the content processor did not answer in time", provider_id, retryable=True)
        if not isinstance(result, pc.ProviderResult) or not isinstance(result.value, pc.Inspection):
            if isinstance(result, pc.ProviderResult) and result.issues:
                first = result.issues[0]
                return _issue(first.code, first.message, provider_id, retryable=bool(first.retryable))
            return _issue("internal_error", "the content processor returned an invalid result", provider_id)
        return result.value

    def _accepted(
        self, result: object, provider_id: str, staging: RequestStaging, max_output_bytes: int
    ) -> tuple[bytes, pc.Processing] | Issue:
        invalid = _issue("internal_error", "the content processor returned an invalid result", provider_id)
        if not isinstance(result, pc.ProviderResult):
            return invalid
        if result.outcome not in ("completed", "partial"):
            if not result.issues:
                return invalid
            first = result.issues[0]
            return Issue(IssueCode(first.code), first.message, retryable=first.retryable, provider=provider_id)
        value = result.value
        if not isinstance(value, pc.ReadResult) or len(value.passages) != 1:
            return invalid
        (passage,) = value.passages
        staged = passage.staged
        if (
            staged is None
            or passage.locator.type != "whole"
            or staged.media_type != STRUCTURED_MEDIA_TYPE
            or staged.size_bytes > max_output_bytes
            or passage.processing.kind != "deterministic"
        ):
            return invalid
        try:
            staging.verify(staged)
        except StagingIntegrityError:
            _LOGGER.warning("provider %s: the staged structured representation does not match", provider_id)
            return _issue("integrity_error", "the structured representation failed verification", provider_id)
        with staging.open(staged.handle) as stream:
            raw = stream.read(max_output_bytes + 1)
        return raw, passage.processing

    def _parsed_of(self, raw: bytes, provider_id: str, sha256: str) -> tuple[Document, Representation] | None:
        """The validated document ``raw`` holds and its representation, from the recently used ones when present."""
        key = (provider_id, sha256)
        kept = self._parsed.get(key)
        if kept is not None:
            self._parsed.move_to_end(key)
            return kept[0], kept[1]
        document = self._validated(raw, provider_id)
        if document is None:
            return None
        parsed = (document, Representation.of(document))
        self._keep(key, parsed, len(raw))
        return parsed

    def _keep(self, key: tuple[str, str], parsed: tuple[Document, Representation], size: int) -> None:
        budget = _PARSED_MEMORY // _RESIDENT_PER_BYTE
        if size > budget:
            return
        self._parsed[key] = (*parsed, size)
        while len(self._parsed) > _PARSED_KEPT or sum(item[2] for item in self._parsed.values()) > budget:
            self._parsed.popitem(last=False)

    def _validated(self, raw: bytes, provider_id: str) -> Document | None:
        """The document ``raw`` holds when it passes the closed reply validator, under the instance's item limit."""
        try:
            parsed = parse_reply(raw, max_items=int(self._providers.limits(provider_id)["max_items"]))
        except ProtocolViolation:
            return None
        return parsed if isinstance(parsed, Document) else None

    def _derived(
        self,
        context: InvocationContext,
        original_id: str,
        structured: dict[str, Any],
        text: dict[str, Any],
        document: Document,
        representation: Representation,
    ) -> Derived | Issue:
        capture = self._store.capture_of(context, original_id)
        if capture is None:
            return _issue("not_found", "no artifact with this URI is available to this context")
        return Derived(structured, text, document, representation, capture)
