"""The image tools: ``image_open`` and ``image_inspect`` (TC-027, TC-028, PC-045).

An image tool answers for the artifact it names, an original or an image derived from one, such as a rendered
page: the named artifact's bytes are the ones inspected, and its capture is that of the original it came from. Its
format is detected from those bytes, never taken from a media type or file name.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.providers import contract as pc
from grenslan.service.artifacts import artifact_id_from_uri
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.document_render import inline_images
from grenslan.service.document_tools import acquire_original, claimed_media_type, format_mismatch
from grenslan.service.documents import (
    NOT_FOUND,
    NOT_RECEIVED,
    NOTHING_FITS,
    TRUNCATED_ISSUE,
    Inspection,
    failed,
    fitted,
    locator_wire,
    output_size,
)
from grenslan.service.recheck import recheck
from grenslan.service.representations import Derivations, DerivedImage
from grenslan.service.uploads import Uploads
from grenslan.service.web_open import WebOpenHandler

IMAGE_FORMATS = ("png", "jpeg", "webp", "tiff", "gif", "svg")
IMAGE_TOOLS: Mapping[str, str] = {
    "image_inspect": "content.inspect",
    "image_transform": "content.transform",
    "image_ocr": "ocr.recognize",
}
"""Each image tool an opened image offers and the capability it needs."""
_ENDED = frozenset({IssueCode.ARTIFACT_EXPIRED, IssueCode.ARTIFACT_UNAVAILABLE, IssueCode.NOT_FOUND})
_NO_INFERENCE = Issue(
    IssueCode.UNSUPPORTED_CAPABILITY,
    "optional interpretation needs an inference provider, and none is configured",
    retryable=False,
)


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
    it (TC-027). A URL is acquired by ``web_open``'s default route, as ``document_open`` acquires one."""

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
    metadata, as the file states them, and an SVG's text (TC-028)."""

    def __init__(self, core: Inspection, derivations: Derivations, uploads: Uploads) -> None:
        self._core = core
        self._derivations = derivations
        self._uploads = uploads

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        if "interpretation" in invocation.arguments:
            return failed(_NO_INFERENCE)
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
        return ToolOutcome(Status.PARTIAL if found else Status.COMPLETED, result=result, issues=found)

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


def _region(value: Mapping[str, Any] | None) -> pc.Region | None:
    if value is None:
        return None
    return pc.Region(
        value["coordinate_space"], float(value["x"]), float(value["y"]), float(value["width"]), float(value["height"])
    )


def _with_source(processing: Mapping[str, Any], target: ImageTarget) -> dict[str, Any]:
    """``processing`` naming the artifact the image was made from, and how that one was made when it was derived."""
    named: list[dict[str, Any]] = [{"name": "source_artifact_id", "value": target.named_id}]
    source = target.artifact.get("processing")
    if target.named_id != target.root_id and isinstance(source, Mapping):
        named.append({"name": "source_method", "value": source.get("method")})
        named.append({"name": "source_kind", "value": source.get("kind")})
    return {**processing, "material_configuration": [*processing.get("material_configuration", ()), *named]}


class ImageTransformHandler:
    """``image_transform``: one image made by a crop, resize, thumbnail, rotation or conversion of the named image,
    published as an image derived from the original it came from (TC-029).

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
        return await self._published(invocation, target, checked, list(issues), provider_id)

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
