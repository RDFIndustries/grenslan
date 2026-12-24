"""Model-assisted OCR: an OCR instance that asks its intelligence instance to read each page or frame (PC-063).

The page or frame is first drawn as a PNG by the confined parser worker, within the pixel and input limits of
the intelligence instance; one ``model_ocr`` request is then made for each. The model's answer is split into
blocks at blank lines. Every block is located at the requested page or frame, and at the requested region when
there is one: the model gives no positions, and none is invented. Every block is uncertain and has no
confidence: a model's reading is never measured as Tesseract's is.

The instance is bound, when the provider set starts, to the set it belongs to; it takes its intelligence instance
from the set for each request, so it reads only while that instance serves. Whether the caller may send the image
at all (the ``intelligence`` permission and the intelligence instance's disclosure scope) is decided by the core
before this instance is chosen.
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import fields, replace
from pathlib import Path
from typing import Any, Protocol

import anyio

from grenslan import __version__
from grenslan.extraction.replies import HostFailure, Rendered, Transformed
from grenslan.extraction.running import (
    HOST_FAILURES,
    WORKER_FAILURES,
    failed,
    probe_limits,
    read_content,
    refuse_network_settings,
    take_slot,
    worker_limits,
)
from grenslan.extraction.worker import (
    ExtractionFailed,
    ExtractionUnavailable,
    WorkerLimits,
    confinement_problem,
    run_extraction,
)
from grenslan.intelligence.inputs import HeldInputs
from grenslan.providers import contract as pc
from grenslan.providers.registry import ConfigurationProblem, Implementation, InstanceSettings

IMPLEMENTATION_ID = "model-ocr"
FORMATS: tuple[pc.Format, ...] = ("pdf", "png", "jpeg", "webp", "tiff", "gif")
MAX_FRAMES = 8
RENDER_DPI = 200
SUPPORTED_PLATFORMS = ("linux-x86_64", "linux-aarch64")
SETTINGS_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False}
MANIFEST = Path(__file__).with_name("model-ocr.manifest.json")
LIMITATIONS = (
    "Text is a model's reading of the page or frame: it may be wrong, incomplete or invented, and every block is "
    "uncertain, without a confidence.",
    "Blocks are located at the requested page, frame or region only; the model gives no positions.",
    "Each page or frame is sent as a PNG no larger than the intelligence instance's max_pixels and max_input_bytes.",
    f"At most {MAX_FRAMES} frames of an image are read in one request; SVG is not read.",
)


class _Instances(Protocol):
    def provider(self, provider_id: str) -> Any: ...

    def limits(self, provider_id: str) -> dict[str, int]: ...

    def timeout_seconds(self, provider_id: str) -> float: ...

    def limiter(self, provider_id: str) -> anyio.CapacityLimiter: ...


def png_size(data: bytes) -> tuple[int, int]:
    """The width and height a PNG's header states."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


class ModelOcrProvider:
    def __init__(self, intelligence_id: str, max_concurrency: int, probe: WorkerLimits) -> None:
        self.intelligence_id = intelligence_id
        self._slots = asyncio.Semaphore(max_concurrency)
        self._probe_limits = probe
        self._instances: _Instances | None = None
        self._health = pc.Health(state="ready")

    def bind(self, instances: _Instances) -> None:
        """Take the intelligence instance from ``instances`` for each request."""
        self._instances = instances

    def describe(self) -> pc.ProviderDescription:
        declaration = pc.CapabilityDeclaration(
            capability="ocr.recognize", formats=FORMATS, model_assisted=True, limitations=LIMITATIONS
        )
        return pc.ProviderDescription(
            implementation_id=IMPLEMENTATION_ID,
            family="ocr",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=(declaration,),
            supported_platforms=SUPPORTED_PLATFORMS,
            dependency_manifest_id=IMPLEMENTATION_ID,
        )

    async def initialize(self, context: pc.LifecycleContext) -> pc.ProviderResult[pc.Health]:
        problem = await confinement_problem(self._probe_limits, context.deadline_monotonic)
        if problem is None:
            self._health = pc.Health(state="ready")
            return pc.ProviderResult(outcome="completed", value=self._health)
        issue = pc.Issue(code="provider_unavailable", message=problem)
        self._health = pc.Health(state="unavailable", unavailable_capabilities=("ocr.recognize",), issues=(issue,))
        return pc.ProviderResult(outcome="failed", value=self._health, issues=(issue,))

    async def health(self, context: pc.LifecycleContext) -> pc.Health:
        return self._health

    async def shutdown(self, context: pc.LifecycleContext) -> pc.ProviderResult[None]:
        return pc.ProviderResult(outcome="completed", value=None)

    async def recognize(
        self, request: pc.OCRRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.OCRResult]:
        if request.resource.format not in FORMATS:
            return failed("failed", "unsupported_capability", "model-assisted OCR reads PDF pages and raster images")
        selection = request.selection
        image = request.resource.format != "pdf"
        wanted = (selection.frames if image else selection.pages) if selection is not None else ()
        if not wanted:
            named = "an image names the frames" if image else "a PDF names the pages"
            return failed("failed", "invalid_request", f"OCR of {named} to recognize")
        if image and len(wanted) > MAX_FRAMES:
            return failed("failed", "invalid_request", f"model-assisted OCR reads at most {MAX_FRAMES} frames at once")
        region = selection.region if selection is not None else None
        if region is not None and not image and (len(wanted) != 1 or region.coordinate_space != "points"):
            return failed("failed", "invalid_request", "a region is recognized on one page, in PDF points")
        if self._instances is None:
            return failed("failed", "provider_unavailable", "the model-assisted OCR instance is not bound")
        try:
            model = self._instances.provider(self.intelligence_id)
        except LookupError:
            return failed("failed", "provider_unavailable", "the intelligence provider it reads through is not serving")
        limits = self._instances.limits(self.intelligence_id)
        side = max(1, math.isqrt(min(int(limits["max_pixels"]), context.limits.max_pixels)))
        content = await read_content(pc.ContentRequest(request.resource), context, context.limits.max_input_bytes)
        if isinstance(content, pc.ProviderResult):
            return content
        body, media_type = content
        blocks: list[pc.OCRBlock] = []
        processing: pc.Processing | None = None
        for number in wanted:
            drawn = await self._drawn(body, media_type, request.resource.format, number, region, side, image, context)
            if isinstance(drawn, pc.ProviderResult):
                return drawn
            data, box = drawn
            if len(data) > int(limits["max_input_bytes"]):
                where = f"frame {number}" if image else f"page {number}"
                return failed("failed", "resource_limit", f"{where} as an image is larger than the model accepts")
            answered = await self._read(model, data, request.languages, context)
            if isinstance(answered, pc.ProviderResult):
                return answered
            passage = answered
            processing = processing or passage.processing
            locator = (
                pc.Locator(type="frame", frame=number, region=pc.Region("pixels", *box) if box else None)
                if image
                else pc.Locator(type="page", page=number, region=region)
            )
            for text in _paragraphs(str(passage.text or "")):
                blocks.append(pc.OCRBlock(text=text, locator=locator, reading_order=len(blocks)))
        assert processing is not None  # noqa: S101 - at least one page or frame was read
        record = replace(processing, kind="ocr", method="ocr", model_assisted=True)
        return pc.ProviderResult(
            outcome="completed",
            value=pc.OCRResult(blocks=tuple(blocks), processing=record, coverage=pc.Coverage(complete=True)),
        )

    async def _drawn(
        self,
        body: bytes,
        media_type: str,
        format: str,
        number: int,
        region: pc.Region | None,
        side: int,
        image: bool,
        context: pc.ProviderExecutionContext,
    ) -> tuple[bytes, tuple[float, float, float, float] | None] | pc.ProviderResult[Any]:
        """The page or frame as a PNG within ``side`` pixels a side, and for a frame the region read, in pixels."""
        if image:
            spec: dict[str, Any] = {"format": "png", "frame": number}
            if region is not None:
                spec |= {"operation": "crop", "region": [region.coordinate_space, region.x, region.y, region.width,
                                                         region.height]}  # fmt: skip
            else:
                spec |= {"operation": "thumbnail", "max_width": side, "max_height": side}
            work: dict[str, Any] = {"operation": "transform", "fields": {"transform": spec}}
        else:
            fields_: dict[str, Any] = {"pages": [number], "image_format": "png", "dpi": RENDER_DPI,
                                       "max_pixels": side * side, "max_width": side, "max_height": side}  # fmt: skip
            if region is not None:
                fields_["region"] = [region.x, region.y, region.width, region.height]
            work = {"operation": "render", "fields": fields_}
        limits = replace(worker_limits(context.limits), output_bytes=context.limits.max_temp_bytes)
        try:
            await take_slot(self._slots, context)
            try:
                reply = await run_extraction(
                    media_type,
                    format,
                    body,
                    limits=limits,
                    deadline_monotonic=context.deadline_monotonic,
                    cancellation=context.cancellation,
                    **work,
                )
            finally:
                self._slots.release()
        except ExtractionUnavailable as error:
            return failed("failed", "provider_unavailable", str(error))
        except ExtractionFailed as error:
            outcome, code = WORKER_FAILURES[error.code]
            return failed(outcome, code, str(error))
        if isinstance(reply, HostFailure):
            return failed("failed", HOST_FAILURES[reply.code], reply.message)
        if isinstance(reply, Transformed) and len(reply.attachments) == 1:
            box = reply.facts.get("region")
            placed = tuple(float(value) for value in box) if isinstance(box, list) and len(box) == 4 else None
            data = reply.attachments[0].data
            if region is not None and max(png_size(data)) > side:
                # A crop is cut at full resolution: shrink it to the model's limit, keeping the region it read.
                smaller = await self._drawn(data, "image/png", "png", 1, None, side, True, context)
                if isinstance(smaller, pc.ProviderResult):
                    return smaller
                data = smaller[0]
            return data, placed  # type: ignore[return-value]
        if isinstance(reply, Rendered) and len(reply.attachments) == 1:
            return reply.attachments[0].data, None
        return failed("failed", "extraction_failed", "the worker did not draw the page or frame")

    async def _read(
        self, model: Any, data: bytes, languages: tuple[str, ...], context: pc.ProviderExecutionContext
    ) -> pc.Passage | pc.ProviderResult[Any]:
        """The model's reading of one PNG, within the request's deadline and the model's concurrency bound."""
        assert self._instances is not None  # noqa: S101 - bound before any request
        inputs = HeldInputs(((data, "image/png"),))
        limits = self._instances.limits(self.intelligence_id)
        remaining = context.deadline_monotonic - time.monotonic()
        seconds = min(remaining, self._instances.timeout_seconds(self.intelligence_id))
        if seconds <= 0:
            return failed("failed", "timeout", "the request's deadline passed before the model was asked")
        execution = pc.ProviderExecutionContext(
            request_id=context.request_id,
            operation_id=None,
            provider_id=self.intelligence_id,
            deadline_monotonic=time.monotonic() + seconds,
            limits=pc.Limits(**{item.name: int(limits[item.name]) for item in fields(pc.Limits)}),
            budget_handle=context.budget_handle,
            resource_scope=tuple(inputs.resources),
            resources=inputs,
            cancellation=context.cancellation,
            network_scope_id=self.intelligence_id,
            disclosure_scope_id=self.intelligence_id,
        )
        request = pc.IntelligenceRequest("model_ocr", tuple(inputs.resources), languages=languages)
        limiter = self._instances.limiter(self.intelligence_id)
        with anyio.move_on_after(seconds) as waiting:
            await limiter.acquire()
        if waiting.cancelled_caught:
            return failed("failed", "timeout", "the model was busy with other requests until the deadline")
        try:
            with anyio.move_on_after(seconds) as scope:
                result = await model.interpret(request, execution)
        except Exception:  # noqa: BLE001 - a model provider's failure is contained, never surfaced raw
            return failed("failed", "internal_error", "the intelligence provider failed")
        finally:
            limiter.release()
        if scope.cancelled_caught:
            return failed("failed", "timeout", "the model did not answer in time")
        if not isinstance(result, pc.ProviderResult):
            return failed("failed", "internal_error", "the intelligence provider returned an invalid result")
        value = result.value
        if result.outcome != "completed" or not isinstance(value, pc.IntelligenceResult) or not value.passages:
            if result.issues:
                return pc.ProviderResult(outcome="failed", value=None, issues=result.issues)
            return failed("failed", "extraction_failed", "the model gave no reading")
        return value.passages[0]


def _paragraphs(text: str) -> list[str]:
    """The answer's blocks: its runs of lines between blank lines, each trimmed; empty runs are dropped."""
    blocks: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if line.strip():
            current.append(line.strip())
        elif current:
            blocks.append("\n".join(current))
            current = []
    if current:
        blocks.append("\n".join(current))
    return blocks


def create(instance: InstanceSettings) -> ModelOcrProvider:
    refuse_network_settings(instance, "model-assisted OCR provider")
    settings = instance.settings.get("ocr") or {}
    if not settings.get("model_assisted"):
        raise ConfigurationProblem("/ocr/model_assisted", "the model-ocr provider is model-assisted")
    intelligence = settings.get("intelligence_provider")
    if not isinstance(intelligence, str):
        raise ConfigurationProblem("/ocr/intelligence_provider", "name the intelligence provider it reads through")
    return ModelOcrProvider(intelligence, int(instance.limits["max_concurrency"]), probe_limits(instance))


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="ocr",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
