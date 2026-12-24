"""The image tools: ``image_open``, ``image_inspect``, ``image_transform`` and ``image_ocr`` (TC-023, TC-031 to
TC-034; PC-040, PC-046, PC-047).

An image tool answers for the artifact it names, an original or an image derived from one, such as a rendered
page: the named artifact's bytes are the ones inspected, and its capture is that of the original it came from. Its
format is detected from those bytes, never taken from a media type or file name.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.providers import contract as pc
from grenslan.search.cursors import owner_of
from grenslan.service.artifacts import ArtifactRefused, artifact_id_from_uri
from grenslan.service.continuations import ContinuationState, ContinuationStore, fingerprint
from grenslan.service.derived_reuse import STILL_DERIVING, ReuseKey, request_key
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.document_render import inline_images
from grenslan.service.document_tools import acquire_original, claimed_media_type, format_mismatch
from grenslan.service.documents import (
    NOT_FOUND,
    NOT_RECEIVED,
    NOTHING_FITS,
    TOKEN_REFUSED,
    TRUNCATED_ISSUE,
    Inspection,
    failed,
    fitted,
    locator_wire,
    output_size,
)
from grenslan.service.intelligence import Image as MaterialImage
from grenslan.service.intelligence import Interpreter, Material, not_used, route_ocr
from grenslan.service.interpreted_read import NOT_CONFIGURED, publish_reading
from grenslan.service.ocr_frames import OCR_FRAME_MEDIA_TYPE, frame_bytes, parse_frame
from grenslan.service.recheck import recheck
from grenslan.service.representations import Derivations, DerivedImage
from grenslan.service.uploads import Uploads
from grenslan.service.web_open import WebOpenHandler

IMAGE_FORMATS = ("png", "jpeg", "webp", "tiff", "gif", "svg")
OCR_FRAME_WINDOW = 8
"""The most frames one ``image_ocr`` call reads; the rest are answered by its continuation."""
IMAGE_TOOLS: Mapping[str, str] = {
    "image_inspect": "content.inspect",
    "image_transform": "content.transform",
    "image_ocr": "ocr.recognize",
}
"""Each image tool an opened image offers and the capability it needs."""
_ENDED = frozenset({IssueCode.ARTIFACT_EXPIRED, IssueCode.ARTIFACT_UNAVAILABLE, IssueCode.NOT_FOUND})


def not_an_image(format: str, tool: str) -> Issue:
    """Why content of a non-image ``format`` is not an image tool's to process, and which tool is."""
    return Issue(
        IssueCode.UNSUPPORTED_CAPABILITY,
        f"The content is {format}, not an image; {tool} processes it.",
        retryable=False,
    )


@dataclass(frozen=True, slots=True)
class ImageTarget:
    """The artifact an image tool names: its descriptor, the original it came from with that original's
    capture, and its detected format, or why there is none."""

    named_id: str
    root_id: str
    artifact: dict[str, Any]
    capture: dict[str, Any]
    format: str | None
    detection: Issue | None = None
    """Why no format was detected: content of no adopted format, or detection that did not finish."""


async def image_target(
    core: Inspection, uploads: Uploads, invocation: Invocation, uri: str
) -> ImageTarget | ToolOutcome:
    """The artifact ``uri`` names, if the caller may read it, with its detected format."""
    store = core.store
    context = invocation.context
    if not store.fetchable(context):
        return failed(NOT_RECEIVED)
    artifact_id = artifact_id_from_uri(uri)
    if artifact_id is None:
        return failed(NOT_FOUND)
    root_id = store.original_of(context, artifact_id)
    if root_id is None:
        return failed(store.describe(context, artifact_id).issue or NOT_FOUND)
    described = store.describe(context, artifact_id)
    capture = store.capture_of(context, root_id)
    if described.artifact is None or capture is None:
        return failed(described.issue or NOT_FOUND)
    detected = await uploads.detect_artifact(invocation, artifact_id, str(described.artifact["media_type"]))
    if isinstance(detected, Issue):
        if detected.code in _ENDED:
            return failed(detected)
        return ImageTarget(artifact_id, root_id, described.artifact, capture, None, detected)
    return ImageTarget(artifact_id, root_id, described.artifact, capture, detected)


def image_capabilities(
    derivations: Derivations, format: str | None, *, unavailable: bool = False
) -> list[dict[str, Any]]:
    """Each image tool's ``Capability`` for content of ``format``.

    Enabled when a processor that serves the tool's capability for the format is ready, unavailable when one is
    configured but not ready, unsupported when none is or the content is not an image. Without a format each is
    ``unavailable`` when detection itself was.
    """
    capabilities: list[dict[str, Any]] = []
    for tool, capability in IMAGE_TOOLS.items():
        entry: dict[str, Any] = {"name": tool}
        if format is None or format not in IMAGE_FORMATS:
            entry["status"] = "unavailable" if format is None and unavailable else "unsupported"
        else:
            if capability == "ocr.recognize":
                eligible, declaring = derivations.ocr_serving(format)
            else:
                eligible, declaring = derivations.serving(capability, format)
            entry["status"] = "enabled" if eligible else "unavailable" if declaring else "unsupported"
            entry["formats"] = [format]
            if eligible or declaring:
                entry["providers"] = list(eligible or declaring)
        capabilities.append(entry)
    return capabilities


def _description(image: pc.ImageInfo) -> str:
    frames = image.frame_count or 1
    size = f"{image.width}\N{MULTIPLICATION SIGN}{image.height} px"
    return f"{size}, {frames} frame{'' if frames == 1 else 's'}, {image.color_space}"


def image_wire(image: pc.ImageInfo | None) -> dict[str, Any]:
    """The public ``image`` facts of an inspection: only those the processor stated."""
    if image is None:
        return {}
    wire: dict[str, Any] = {"width": image.width, "height": image.height}
    if image.color_space:
        wire["color_space"] = image.color_space
    if image.transparency is not None:
        wire["transparency"] = image.transparency
    if image.orientation:
        wire["orientation"] = image.orientation
    if image.dpi_x is not None and image.dpi_x > 0:
        wire["dpi_x"] = image.dpi_x
    if image.dpi_y is not None and image.dpi_y > 0:
        wire["dpi_y"] = image.dpi_y
    if image.frame_count is not None and image.frame_count >= 1:
        wire["frame_count"] = image.frame_count
    wire["embedded_metadata"] = [{"name": name, "value": value} for name, value in image.embedded_metadata]
    return wire


class ImageOpenHandler:
    """``image_open``: an image's capture, artifact, detected format, brief metadata and the image tools that serve
    it (TC-023, TC-031, TC-034). A URL is acquired by ``web_open``'s default route, as ``document_open`` acquires
    one."""

    def __init__(
        self,
        core: Inspection,
        derivations: Derivations,
        uploads: Uploads,
        *,
        web_open: WebOpenHandler | None = None,
    ) -> None:
        self._core = core
        self._derivations = derivations
        self._uploads = uploads
        self._web_open = web_open

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        if not self._core.store.fetchable(invocation.context):
            return failed(NOT_RECEIVED)
        if "url" in arguments:
            acquired = await acquire_original(self._web_open, invocation, str(arguments["url"]))
            if isinstance(acquired, ToolOutcome):
                return acquired
            uri = "grenslan://artifacts/" + acquired
        else:
            uri = str(arguments["artifact_uri"])
        target = await image_target(self._core, self._uploads, invocation, uri)
        if isinstance(target, ToolOutcome):
            return target
        derived = target.named_id != target.root_id
        reported = str(target.artifact["media_type"] if derived else target.capture.get("media_type", ""))
        result: dict[str, Any] = {"capture": target.capture, "original": target.artifact}
        if reported:
            result["reported_media_type"] = reported
        format = target.format
        if format is None:
            detection = target.detection
            unknown = detection is not None and detection.code is IssueCode.UNSUPPORTED_CAPABILITY
            result["capabilities"] = image_capabilities(self._derivations, None, unavailable=not unknown)
            if unknown or detection is None:
                return ToolOutcome(Status.COMPLETED, result=result)
            return ToolOutcome(Status.PARTIAL, result=result, issues=[detection])
        result["detected_format"] = format
        result["format_mismatch"] = not derived and format_mismatch(format, claimed_media_type(target.capture))
        if format not in IMAGE_FORMATS:
            result["capabilities"] = image_capabilities(self._derivations, format)
            return ToolOutcome(Status.COMPLETED, result=result, issues=[not_an_image(format, "document_open")])
        issues: list[Issue] = []
        metadata: dict[str, Any] = {}
        if label := target.capture.get("supplied_label"):
            metadata["filename"] = label
        inspected = await self._derivations.inspected(
            invocation, target.named_id, format, timeout=self._core.timeout(invocation)
        )
        if isinstance(inspected, Issue):
            issues.append(inspected)
        elif inspected[0].image is not None:
            metadata["description"] = _description(inspected[0].image)
        if metadata:
            result["metadata"] = metadata
        result["capabilities"] = image_capabilities(self._derivations, format)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)


class ImageInspectHandler:
    """``image_inspect``: an image's dimensions, color, transparency, orientation, resolution, frames and embedded
    metadata, as the file states them, and an SVG's text (TC-031, TC-033).

    With ``interpretation``, a model's reading of the image follows the facts: one generated item for an image of
    one frame, or one per frame (at most ``OCR_FRAME_WINDOW``), each frame converted to PNG within the model's pixel
    and input limits. When interpretation cannot be served, the facts are answered with the reason and nothing is
    sent.
    """

    def __init__(
        self, core: Inspection, derivations: Derivations, uploads: Uploads, *, interpreter: Interpreter | None = None
    ) -> None:
        self._core = core
        self._derivations = derivations
        self._uploads = uploads
        self._interpreter = interpreter

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        target = await image_target(self._core, self._uploads, invocation, str(invocation.arguments["artifact_uri"]))
        if isinstance(target, ToolOutcome):
            return target
        format = target.format
        if format is None:
            return failed(target.detection or NOT_FOUND)
        if format not in IMAGE_FORMATS:
            return failed(not_an_image(format, "document_inspect"))
        timeout = self._core.timeout(invocation)
        inspected = await self._derivations.inspected(invocation, target.named_id, format, timeout=timeout)
        if isinstance(inspected, Issue):
            return failed(inspected)
        inspection, issues = inspected
        result: dict[str, Any] = {
            "capture": target.capture,
            "artifact": target.artifact,
            "image": image_wire(inspection.image),
        }
        found = list(issues)
        if format == "svg":
            text = await self._derivations.svg_text(invocation, target.named_id, timeout=timeout)
            if isinstance(text, Issue):
                found.append(text)
            else:
                outcome = self._with_text(invocation, result, text, found)
                if outcome is not None:
                    return outcome
        if "interpretation" in invocation.arguments:
            await self._interpret(invocation, target, format, inspection.image, result, found)
        return ToolOutcome(Status.PARTIAL if found else Status.COMPLETED, result=result, issues=found)

    async def _interpret(
        self,
        invocation: Invocation,
        target: ImageTarget,
        format: str,
        image: pc.ImageInfo | None,
        result: dict[str, Any],
        issues: list[Issue],
    ) -> None:
        """Add a model's reading of each frame to ``result``, while it fits the output limit."""
        interpretation = invocation.arguments["interpretation"]
        capability = str(interpretation["capability"])
        provider = interpretation.get("provider")
        if self._interpreter is None:
            issues.append(NOT_CONFIGURED)
            return
        refusal = self._interpreter.refusal(
            invocation, capability, sends_images=True, sends_prompt="prompt" in interpretation, provider=provider
        )
        if refusal is not None:
            issues.append(refusal)
            return
        count = image.frame_count if image is not None and image.frame_count else 1
        frames: list[int | None] = [None] if count == 1 else list(range(1, count + 1))
        if len(frames) > OCR_FRAME_WINDOW:
            message = f"only the first {OCR_FRAME_WINDOW} of {count} frames were read by a model"
            issues.append(Issue(IssueCode.RESOURCE_LIMIT, message, retryable=False))
            frames = frames[:OCR_FRAME_WINDOW]
        side = max(1, math.isqrt(self._interpreter.max_pixels(capability, provider)))
        max_bytes = self._interpreter.max_input_bytes(capability, provider)
        limit = self._core.output_limit(invocation)
        content: list[dict[str, Any]] = list(result.get("content", []))
        for frame in frames:
            locator: dict[str, Any] = {"type": "whole"} if frame is None else {"type": "frame", "frame": frame}

            def request(resource: pc.InputResource, frame: int | None = frame) -> pc.TransformRequest:
                return pc.TransformRequest(
                    resource, "thumbnail", max_width=side, max_height=side, format="png", frame=frame
                )

            made = await self._derivations.transformed(
                invocation, target.named_id, format, request, timeout=self._core.timeout(invocation)
            )
            if isinstance(made, Issue):
                issues.append(made)
                continue
            converted = made[0]
            if len(converted.data) > max_bytes:
                where = "the image" if frame is None else f"frame {frame}"
                message = f"{where} is larger than the model's input limit of {max_bytes} bytes and was not sent"
                issues.append(Issue(IssueCode.RESOURCE_LIMIT, message, retryable=False))
                continue
            found = await self._interpreter.interpret(
                invocation,
                capability,
                Material(images=(MaterialImage(converted.data, converted.media_type),)),
                prompt=interpretation.get("prompt"),
                target_language=None,
                provider=provider,
                deadline=time.monotonic() + self._core.timeout(invocation),
            )
            issues.extend(issue for issue in found.issues if issue not in issues)
            if found.passage is None:
                continue
            item = await publish_reading(self._core.store, invocation, target.root_id, locator, found)
            if isinstance(item, Issue):
                issues.append(item)
                continue
            if output_size({**result, "content": [*content, item]}) > limit:
                issues.append(Issue(IssueCode.RESOURCE_LIMIT, "the output limit holds no more readings"))
                break
            content.append(item)
        if content:
            result["content"] = content

    def _with_text(
        self,
        invocation: Invocation,
        result: dict[str, Any],
        text: tuple[Any, dict[str, Any], str],
        issues: list[Issue],
    ) -> ToolOutcome | None:
        """Add an SVG's text blocks to ``result``, as many as the output limit holds; the failed outcome when not
        even the facts fit."""
        document, processing, provider_id = text
        blocks = [block.text for block in document.blocks]
        limit, _, _ = self._core.bounds(invocation, provider_id)

        def build(count: int) -> dict[str, Any]:
            content = [
                {"text": item, "locator": {"type": "whole"}, "processing": processing} for item in blocks[:count]
            ]
            return {**result, "content": content} if content else dict(result)

        answer = fitted(build, max(1, len(blocks)), limit)
        if answer is None:
            return failed(NOTHING_FITS)
        built, count = answer
        result.clear()
        result.update(built)
        if document.truncated or count < len(blocks):
            issues.append(TRUNCATED_ISSUE)
        return None


_OTHER_ARTIFACT_REGION = Issue(
    IssueCode.UNSUPPORTED_CAPABILITY, "a region of another artifact is not supported: name the image it is in"
)
OMITTED_LISTED = 64
"""The most omitted frames an OCR answer lists one by one; the rest are counted in its coverage description."""


def _region(value: Mapping[str, Any] | None) -> pc.Region | None:
    if value is None:
        return None
    return pc.Region(
        value["coordinate_space"], float(value["x"]), float(value["y"]), float(value["width"]), float(value["height"])
    )


def _frame_key(
    invocation: Invocation,
    target: ImageTarget,
    provider_id: str,
    region: pc.Region | None,
    languages: tuple[str, ...],
    frames: object,
) -> ReuseKey:
    """The reuse key of the text recognized in ``frames`` of ``target`` for the caller, by one instance."""
    inputs = {"named": target.named_id, "region": _region_inputs(region), "languages": languages, "frames": frames}
    return ReuseKey(owner_of(invocation.context), target.root_id, "image_ocr", provider_id, request_key(inputs))


def _with_source(processing: Mapping[str, Any], target: ImageTarget) -> dict[str, Any]:
    """``processing`` naming the artifact the image was made from, and how that one was made when it was derived."""
    named: list[dict[str, Any]] = [{"name": "source_artifact_id", "value": target.named_id}]
    source = target.artifact.get("processing")
    if target.named_id != target.root_id and isinstance(source, Mapping):
        named.append({"name": "source_method", "value": source.get("method")})
        named.append({"name": "source_kind", "value": source.get("kind")})
    return {**processing, "material_configuration": [*processing.get("material_configuration", ()), *named]}


_TRANSFORM_INPUTS = (
    "operation",
    "region",
    "width",
    "height",
    "max_width",
    "max_height",
    "degrees",
    "format",
    "frame",
)
"""The arguments of ``image_transform`` that can change the image it makes."""


class ImageTransformHandler:
    """``image_transform``: one image made by a crop, resize, thumbnail, rotation or conversion of the named image,
    published as an image derived from the original it came from (TC-032, PC-046).

    The named artifact may itself be derived, such as a rendered page; its bytes are the ones transformed, and the
    new image's processing record names it. The source is never changed.
    """

    def __init__(self, core: Inspection, derivations: Derivations, uploads: Uploads) -> None:
        self._core = core
        self._derivations = derivations
        self._uploads = uploads

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        if "reference_artifact_uri" in (arguments.get("region") or {}):
            return failed(_OTHER_ARTIFACT_REGION)
        target = await image_target(self._core, self._uploads, invocation, str(arguments["artifact_uri"]))
        if isinstance(target, ToolOutcome):
            return target
        format = target.format
        if format is None:
            return failed(target.detection or NOT_FOUND)
        if format not in IMAGE_FORMATS:
            return failed(not_an_image(format, "document_render"))

        def request(resource: pc.InputResource) -> pc.TransformRequest:
            return pc.TransformRequest(
                resource,
                arguments["operation"],
                region=_region(arguments.get("region")),
                width=arguments.get("width"),
                height=arguments.get("height"),
                max_width=arguments.get("max_width"),
                max_height=arguments.get("max_height"),
                preserve_aspect_ratio=bool(arguments.get("preserve_aspect_ratio", True)),
                degrees=arguments.get("degrees"),
                format=arguments.get("format"),
                frame=arguments.get("frame"),
            )

        timeout = self._core.timeout(invocation)
        eligible, _ = self._derivations.serving("content.transform", format)
        if not eligible:
            # Answered as the processor's absence: nothing to reuse or keep.
            return await self._transformed(invocation, target, format, request, timeout, None)
        inputs = {name: arguments.get(name) for name in _TRANSFORM_INPUTS}
        inputs["preserve_aspect_ratio"] = bool(arguments.get("preserve_aspect_ratio", True))
        inputs["named"] = target.named_id
        key = ReuseKey(owner_of(invocation.context), target.root_id, "transform", eligible[0], request_key(inputs))
        reuse = self._derivations.reuse
        async with reuse.serialized(key, timeout) as left:
            if left is None:
                return failed(STILL_DERIVING)
            timeout = left
            found = reuse.find(invocation.context, key)
            if found is not None:
                return await self._reused(invocation, target, found.artifacts[0], found.facts, eligible[0])
            return await self._transformed(invocation, target, format, request, timeout, key)

    async def _transformed(
        self,
        invocation: Invocation,
        target: ImageTarget,
        format: str,
        request: Callable[[pc.InputResource], pc.TransformRequest],
        timeout: float,
        key: ReuseKey | None,
    ) -> ToolOutcome:
        made = await self._derivations.transformed(invocation, target.named_id, format, request, timeout=timeout)
        if isinstance(made, Issue):
            return failed(made)
        image, issues, provider_id = made
        instance = self._core.instance_limits(provider_id)
        [checked] = await recheck(
            [image],
            memory_bytes=int(instance["max_memory_bytes"]),
            cpu_seconds=max(1, math.ceil(int(instance["max_cpu_ms"]) / 1000)),
            max_pixels=int(instance["max_pixels"]),
            deadline_monotonic=time.monotonic() + self._core.timeout(invocation),
            cancellation=invocation.cancellation,
        )
        if isinstance(checked, Issue):
            return failed(checked)
        outcome = await self._published(invocation, target, checked, list(issues), provider_id)
        if key is not None and outcome.result is not None and key.provider_id == provider_id:
            artifact = outcome.result["artifact"]
            facts = {"issues": tuple(issues), "locator": checked.locator}
            self._derivations.reuse.keep(key, [str(artifact["artifact_id"])], facts)
        return outcome

    async def _reused(
        self,
        invocation: Invocation,
        target: ImageTarget,
        artifact: dict[str, Any],
        facts: Mapping[str, Any],
        provider_id: str,
    ) -> ToolOutcome:
        """The image kept for this transform, delivered as this call asks."""
        issues = list(facts["issues"])
        limit, _, _ = self._core.bounds(invocation, provider_id)
        result: dict[str, Any] = {"capture": target.capture, "artifact": artifact}
        if output_size(result) > limit:
            return failed(NOTHING_FITS)
        if invocation.arguments.get("delivery") == "inline":
            try:
                async with self._core.store.deliver(invocation.context, str(artifact["artifact_id"])) as delivery:
                    data = await delivery.read_all()
            except ArtifactRefused as refused:
                return failed(refused.issue)
            locator: pc.Locator = facts["locator"]
            image = DerivedImage(data, str(artifact["media_type"]), locator, dict(artifact["processing"]), None)
            item: dict[str, Any] = {"locator": locator_wire(locator), "processing": artifact["processing"]}
            result["inline"] = item
            inline_images(result, [item], [image], limit, issues)
            if "inline_base64" not in item:
                del result["inline"]
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)

    async def _published(
        self, invocation: Invocation, target: ImageTarget, image: DerivedImage, issues: list[Issue], provider_id: str
    ) -> ToolOutcome:
        store = self._core.store
        published = await store.publish_derived(
            invocation,
            target.root_id,
            image.data,
            representation="image",
            media_type=image.media_type,
            processing=_with_source(image.processing, target),
        )
        if published.artifact is None:
            return failed(published.issue or NOT_FOUND)
        artifact = published.artifact
        limit, _, _ = self._core.bounds(invocation, provider_id)
        result: dict[str, Any] = {"capture": target.capture, "artifact": artifact}
        if output_size(result) > limit:
            store.release(invocation.context, str(artifact["artifact_id"]))
            return failed(NOTHING_FITS)
        if invocation.arguments.get("delivery") == "inline":
            item: dict[str, Any] = {"locator": locator_wire(image.locator), "processing": artifact["processing"]}
            result["inline"] = item
            inline_images(result, [item], [image], limit, issues)
            if "inline_base64" not in item:
                del result["inline"]
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)


_OCR_SELECTION = frozenset({"frames", "region"})


def _in_reading_order(blocks: Iterable[pc.OCRBlock]) -> tuple[pc.OCRBlock, ...]:
    """``blocks`` numbered in the order given, as one recognition of the whole window numbers them: frames
    recognized by different calls each start their own count."""
    return tuple(replace(block, reading_order=order) for order, block in enumerate(blocks))


def _region_inputs(region: pc.Region | None) -> list[object] | None:
    """A region as a request's input: its space and box."""
    if region is None:
        return None
    return [region.coordinate_space, region.x, region.y, region.width, region.height]


def _invalid(message: str) -> Issue:
    return Issue(IssueCode.INVALID_REQUEST, message, retryable=False)


def _block_locator(locator: pc.Locator, single: bool) -> dict[str, Any]:
    """A recognized block's public locator: its frame and region, or for an image of one frame its region alone."""
    wire = locator_wire(locator)
    if single:
        wire.pop("frame", None)
        wire["type"] = "region" if "region" in wire else "whole"
    return wire


def _block(block: pc.OCRBlock, single: bool) -> dict[str, Any]:
    wire: dict[str, Any] = {"text": block.text, "locator": _block_locator(block.locator, single)}
    if block.reading_order is not None:
        wire["reading_order"] = block.reading_order
    if block.language:
        wire["language"] = block.language
    if block.confidence is not None and block.confidence_method:
        wire["confidence"] = block.confidence
        wire["confidence_method"] = block.confidence_method
    return wire


class ImageOcrHandler:
    """``image_ocr``: the text an OCR processor recognizes in an image's frames, or in one region of each (TC-033,
    TC-034, PC-047).

    Without named frames every frame is read. One call reads at most ``OCR_FRAME_WINDOW`` frames; the frames after
    them are answered by a continuation bound to the caller, the request and the named artifact. Recognized text is
    never the image's own: every block is the processor's reading of its pixels.

    With ``allow_model_assisted`` a model-assisted OCR instance may read the frames instead (``route_ocr``); when it
    cannot, or fails, conventional OCR answers with the reason.
    """

    def __init__(
        self,
        core: Inspection,
        derivations: Derivations,
        uploads: Uploads,
        continuations: ContinuationStore,
        *,
        interpreter: Interpreter | None = None,
    ) -> None:
        self._core = core
        self._derivations = derivations
        self._uploads = uploads
        self._continuations = continuations
        self._interpreter = interpreter

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        selection = arguments.get("selection") or {}
        if extra := sorted(set(selection) - _OCR_SELECTION):
            return failed(_invalid(f"an image's OCR selects frames and a region, not {', '.join(extra)}"))
        if "reference_artifact_uri" in (selection.get("region") or {}):
            return failed(_OTHER_ARTIFACT_REGION)
        target = await image_target(self._core, self._uploads, invocation, str(arguments["artifact_uri"]))
        if isinstance(target, ToolOutcome):
            return target
        format = target.format
        if format is None:
            return failed(target.detection or NOT_FOUND)
        if format not in IMAGE_FORMATS:
            return failed(not_an_image(format, "document_read with method ocr"))
        state: ContinuationState | None = None
        if (token := arguments.get("continuation")) is not None:
            state = self._continuations.resolve(
                token, owner_of(invocation.context), invocation.tool, fingerprint(arguments)
            )
            if state is None or state.original_id != target.named_id:
                return failed(TOKEN_REFUSED)
        timeout = self._core.timeout(invocation)
        inspected = await self._derivations.inspected(invocation, target.named_id, format, timeout=timeout)
        if isinstance(inspected, Issue):
            return failed(inspected)
        image = inspected[0].image
        count = image.frame_count if image is not None and image.frame_count else 1
        frames = [int(frame) for frame in selection.get("frames", range(1, count + 1))]
        if beyond := [frame for frame in frames if frame > count]:
            frames_word = "1 frame" if count == 1 else f"{count} frames"
            return failed(_invalid(f"the image has {frames_word}; frame {beyond[0]} is not one of them"))
        position = state.position if state is not None else 0
        window = frames[position : position + OCR_FRAME_WINDOW]
        if not window:
            return failed(TOKEN_REFUSED)
        route = route_ocr(
            self._interpreter,
            self._derivations,
            invocation,
            format,
            opted=bool(arguments.get("allow_model_assisted")),
            named=state.structured_id if state is not None else arguments.get("provider"),
        )
        if isinstance(route, Issue):
            return failed(route)
        notes = [route.issue] if route.issue is not None else []
        region = _region(selection.get("region"))
        languages = tuple(arguments.get("languages", ()))
        recognized = await self._frames(
            invocation, target, format, window, region=region, languages=languages, provider=route.provider,
            timeout=timeout,
        )  # fmt: skip
        if isinstance(recognized, Issue) and route.model:
            # A failed model path never hides conventional output.
            notes.append(not_used(recognized))
            recognized = await self._frames(
                invocation, target, format, window, region=region, languages=languages, provider=None,
                timeout=self._core.timeout(invocation),
            )  # fmt: skip
        if isinstance(recognized, Issue):
            return failed(recognized)
        result_value, issues, provider_id, performed_at = recognized
        issues = (*notes, *issues)
        following = position + len(window)
        answer = self._answer(
            invocation, target, count, frames, window, following, result_value, provider_id, performed_at
        )
        if isinstance(answer, ToolOutcome):
            return answer
        result, omitted = answer
        found = list(issues)
        if omitted:
            found.append(TRUNCATED_ISSUE)
        if following < len(frames):
            chain_start = state.chain_start if state is not None else 0
            result["continuation"] = self._continuations.issue(
                ContinuationState(
                    owner_of(invocation.context),
                    invocation.tool,
                    fingerprint(arguments),
                    target.named_id,
                    provider_id,
                    following,
                    chain_start,
                )
            )
        return ToolOutcome(Status.PARTIAL if found else Status.COMPLETED, result=result, issues=found)

    async def recognized(
        self, invocation: Invocation, target: ImageTarget, format: str, window: list[int], *, timeout: float
    ) -> tuple[pc.OCRResult, tuple[Issue, ...], str, dict[int, str]] | Issue:
        """The text recognized in the frames ``window`` of the whole image, in the default languages by the first
        serving instance, as ``image_ocr`` recognizes it: stored frames reused and the rest recognized and kept.
        Also, by frame, the ID of the stored frame this text is kept as, for the frames that are kept."""
        answered = await self._frames(
            invocation, target, format, window, region=None, languages=(), provider=None, timeout=timeout
        )
        if isinstance(answered, Issue):
            return answered
        value, issues, provider_id, _ = answered
        kept: dict[int, str] = {}
        for frame in window:
            found = self._derivations.reuse.find(
                invocation.context, _frame_key(invocation, target, provider_id, None, (), [frame])
            )
            if found is not None:
                kept[frame] = str(found.artifacts[0]["artifact_id"])
        return value, issues, provider_id, kept

    async def _frames(
        self,
        invocation: Invocation,
        target: ImageTarget,
        format: str,
        window: list[int],
        *,
        region: pc.Region | None,
        languages: tuple[str, ...],
        provider: str | None,
        timeout: float,
    ) -> tuple[pc.OCRResult, tuple[Issue, ...], str, str | None] | Issue:
        """The text recognized in ``window``: each frame this owner had recognized completely before, under the
        same image, region, languages and instance, read back from its stored form; the rest recognized now in one
        call, and kept when the processor read them completely. Also when the text was recognized, if every frame
        was recognized by earlier calls; None when some are recognized now."""
        eligible, _ = self._derivations.ocr_serving(format, provider)
        if not eligible:
            answered = await self._derivations.recognized_frames(
                invocation,
                target.named_id,
                format,
                window,
                region=region,
                languages=languages,
                provider=provider,
                timeout=timeout,
            )
            return answered if isinstance(answered, Issue) else (*answered, None)
        provider_id = eligible[0]

        def key(frames: object) -> ReuseKey:
            return _frame_key(invocation, target, provider_id, region, languages, frames)

        reuse = self._derivations.reuse
        async with reuse.serialized(key(window), timeout) as left:
            if left is None:
                return STILL_DERIVING
            timeout = left
            stored: dict[int, tuple[tuple[pc.OCRBlock, ...], Mapping[str, Any]]] = {}
            for frame in window:
                found = reuse.find(invocation.context, key([frame]))
                if found is None:
                    continue
                blocks = await self._stored_frame(invocation, found.artifacts[0], frame)
                if isinstance(blocks, Issue):
                    return blocks
                stored[frame] = (blocks, found.facts)
            missing = [frame for frame in window if frame not in stored]
            if not missing:
                facts = [stored[frame][1] for frame in window]
                blocks = _in_reading_order(block for frame in window for block in stored[frame][0])
                notes = list(dict.fromkeys(str(fact["description"]) for fact in facts if fact["description"]))
                coverage = pc.Coverage(complete=True, description=" ".join(notes) or None)
                # Recognized by earlier calls: the answer is as old as its earliest frame.
                performed_at = min(str(fact["performed_at"]) for fact in facts)
                return pc.OCRResult(blocks, facts[0]["processing"], coverage), (), provider_id, performed_at
            made = await self._derivations.recognized_frames(
                invocation,
                target.named_id,
                format,
                missing,
                region=region,
                languages=languages,
                provider=provider_id,
                timeout=timeout,
            )
            if isinstance(made, Issue):
                return made
            value, issues, made_by = made
            by_frame: dict[int, list[pc.OCRBlock]] = {frame: [] for frame in missing}
            for block in value.blocks:
                by_frame[int(block.locator.frame or 0)].append(block)
            if value.coverage.complete and not issues and made_by == provider_id:
                processing = self._derivations.processing_record(value.processing, made_by)
                for frame in missing:
                    await self._keep_frame(invocation, target, key([frame]), frame, by_frame[frame], processing, value)
            merged = _in_reading_order(
                block for frame in window for block in (stored[frame][0] if frame in stored else tuple(by_frame[frame]))
            )
            return replace(value, blocks=merged), issues, made_by, None

    async def _stored_frame(
        self, invocation: Invocation, artifact: Mapping[str, Any], frame: int
    ) -> tuple[pc.OCRBlock, ...] | Issue:
        """A kept frame's blocks, read back through the store, which checks the digest, and checked again."""
        try:
            async with self._core.store.deliver(invocation.context, str(artifact["artifact_id"])) as delivery:
                raw = await delivery.read_all()
        except ArtifactRefused as refused:
            return refused.issue
        blocks = parse_frame(raw, frame)
        if blocks is None:
            return Issue(IssueCode.INTEGRITY_ERROR, "a stored recognized frame no longer validates", retryable=False)
        return blocks

    async def _keep_frame(
        self,
        invocation: Invocation,
        target: ImageTarget,
        key: ReuseKey,
        frame: int,
        blocks: Sequence[pc.OCRBlock],
        processing: Mapping[str, Any],
        value: pc.OCRResult,
    ) -> None:
        """Store one completely recognized frame for its owner; a refused store keeps nothing, and the frame is
        recognized again next time."""
        published = await self._core.store.publish_derived(
            invocation,
            target.root_id,
            frame_bytes(frame, blocks),
            representation="structured",
            media_type=OCR_FRAME_MEDIA_TYPE,
            processing=_with_source(processing, target),
        )
        if published.artifact is not None:
            facts = {
                "processing": value.processing,
                "performed_at": processing["performed_at"],
                "description": value.coverage.description,
            }
            self._derivations.reuse.keep(key, [str(published.artifact["artifact_id"])], facts)

    def _answer(
        self,
        invocation: Invocation,
        target: ImageTarget,
        count: int,
        frames: list[int],
        window: list[int],
        following: int,
        recognized: pc.OCRResult,
        provider_id: str,
        performed_at: str | None = None,
    ) -> tuple[dict[str, Any], bool] | ToolOutcome:
        """The result for one window of frames, as many blocks as the item and output limits hold, and whether
        any were left out."""
        single = count == 1
        blocks = [_block(block, single) for block in recognized.blocks]
        limit, _, max_items = self._core.bounds(invocation, provider_id)
        processing = self._derivations.processing_record(recognized.processing, provider_id)
        if performed_at is not None:
            processing["performed_at"] = performed_at
        inspected = [{"type": "whole"}] if single else [{"type": "frame", "frame": frame} for frame in window]
        remaining = frames[following:]
        rest = [{"type": "frame", "frame": frame} for frame in remaining[:OMITTED_LISTED]]
        unlisted = len(remaining) - len(rest)

        def build(kept: int) -> dict[str, Any]:
            cut = kept < len(blocks)
            coverage: dict[str, Any] = {
                "complete": not cut and not rest and recognized.coverage.complete,
                "inspected": inspected,
                "omitted": rest,
            }
            described = [recognized.coverage.description] if recognized.coverage.description else []
            if unlisted:
                described.append(f"{unlisted} more frames are not read yet and not listed.")
            if described:
                coverage["description"] = " ".join(described)
            result: dict[str, Any] = {
                "capture": target.capture,
                "blocks": blocks[:kept],
                "processing": processing,
                "coverage": coverage,
            }
            if cut:
                result["omitted"] = True
            if rest:
                result["continuation"] = "cnt_" + "x" * 32
            return result

        wanted = min(len(blocks), max_items)
        answer = fitted(build, max(1, wanted), limit) if blocks else (build(0), 0)
        if answer is None:
            return failed(NOTHING_FITS)
        result, kept = answer
        result.pop("continuation", None)
        return result, kept < len(blocks)
