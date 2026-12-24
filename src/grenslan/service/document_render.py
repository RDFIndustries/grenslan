"""``document_render``: images of selected PDF pages, or of one region of each, at a bounded resolution (TC-030).

A render names its pages and may name a region: in points, in pixels of the
page at the requested dpi, or normalized to the page. The dpi defaults to 150
and is at most 300; the renderer lowers it until each image fits the
instance's ``max_pixels`` and the request's ``max_width`` and ``max_height``,
and each image's processing record says the dpi used. At most ``max_items``
pages, and never more than a worker returns in one reply, are rendered in one
call; the rest are reported as omitted. Each image is checked by a confined
worker and published as a derived ``image`` artifact of the original that
names its page, region, dpi and format. ``delivery: inline`` also returns the
bytes of each image that fits the output limit; ``download`` is answered with
references, whose download URLs ``artifact_get`` gives.
"""

from __future__ import annotations

import base64
import math
import time
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.extraction.protocol import MAX_ATTACHMENTS
from grenslan.providers import contract as pc
from grenslan.search.cursors import owner_of
from grenslan.service.artifacts import ArtifactRefused
from grenslan.service.derived_reuse import STILL_DERIVING, Found, ReuseKey, request_key
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.documents import NOTHING_FITS, Inspection, failed, locator_wire, output_size
from grenslan.service.recheck import recheck
from grenslan.service.representations import Derivations, DerivedImage
from grenslan.service.web_inspect import capped

DEFAULT_DPI = 150
MAX_DPI = 300


def inline_images(
    result: dict[str, Any], items: list[dict[str, Any]], images: list[DerivedImage], limit: int, issues: list[Issue]
) -> None:
    """Adds each image's bytes to its content item, one of ``result``'s, while ``result`` stays within ``limit``;
    an issue says how many did not fit and are answered by their references alone."""
    left_out = 0
    for item, image in zip(items, images, strict=True):
        item["inline_base64"] = base64.b64encode(image.data).decode("ascii")
        item["media_type"] = image.media_type
        if output_size(result) > limit:
            del item["inline_base64"], item["media_type"]
            left_out += 1
    if left_out:
        message = f"{left_out} images did not fit the output limit inline; their references are returned"
        issues.append(Issue(IssueCode.RESOURCE_LIMIT, message, retryable=False))


def _invalid(message: str) -> Issue:
    return Issue(IssueCode.INVALID_REQUEST, message, retryable=False)


def _page_boxes(inspection: pc.Inspection) -> dict[int, tuple[float, float]]:
    return {
        node.locator.page: (node.locator.region.width, node.locator.region.height)
        for node in inspection.structure
        if node.type == "page" and node.locator.page is not None and node.locator.region is not None
    }


def points_region(
    region: Mapping[str, Any], page: tuple[float, float], dpi: int
) -> tuple[float, float, float, float] | Issue:
    """A public ``Region`` on a page of ``page`` points, in points: pixels are of the page at ``dpi``."""
    space = region["coordinate_space"]
    values = [float(region[name]) for name in ("x", "y", "width", "height")]
    if space == "normalized":
        if any(value < 0 or value > 1 for value in values) or values[0] + values[2] > 1 or values[1] + values[3] > 1:
            return _invalid("a normalized region lies within 0 and 1")
        width, height = page
        values = [values[0] * width, values[1] * height, values[2] * width, values[3] * height]
    elif space == "pixels":
        values = [value * 72 / dpi for value in values]
    if values[2] <= 0 or values[3] <= 0:
        return _invalid("a region has a positive width and height")
    x, y, width, height = values
    return (round(x, 4), round(y, 4), round(width, 4), round(height, 4))


class DocumentRenderer:
    """Renders, checks and publishes images of a PDF's pages."""

    def __init__(self, core: Inspection, derivations: Derivations) -> None:
        self._core = core
        self._derivations = derivations

    async def __call__(self, invocation: Invocation, original_id: str, capture: dict[str, Any]) -> ToolOutcome:
        arguments = invocation.arguments
        selection = arguments["selection"]
        others = sorted(name for name in selection if name not in ("pages", "region"))
        if others:
            return failed(_invalid(f"a render selects pages and a region, not {', '.join(others)}"))
        if not selection.get("pages"):
            return failed(_invalid("a render names the pages to render"))
        timeout = self._core.timeout(invocation)
        inspected = await self._derivations.inspect(invocation, original_id, "pdf", timeout=timeout)
        if isinstance(inspected, Issue):
            return failed(inspected)
        count = inspected.metadata.page_count or 0
        wanted = sorted({int(page) for page in selection["pages"]})
        outside = [page for page in wanted if not 1 <= page <= count]
        if outside:
            return failed(_invalid(f"the document has {count} pages; page {outside[0]} is not one of them"))
        eligible, declaring = self._derivations.serving("content.render", "pdf")
        provider = next(iter(eligible or declaring), None)
        if provider is None:
            message = "no configured content processor renders PDF"
            return failed(Issue(IssueCode.UNSUPPORTED_CAPABILITY, message, retryable=False))
        instance = self._core.instance_limits(provider)
        limit, _, max_items = self._core.bounds(invocation, provider)
        issues: list[Issue] = []
        dpi = int(arguments.get("dpi", DEFAULT_DPI))
        if dpi > MAX_DPI:
            dpi = MAX_DPI
            issues.append(capped("dpi", MAX_DPI, "the most this service renders"))
        per_call = min(max_items, MAX_ATTACHMENTS)
        pages, omitted = wanted[:per_call], wanted[per_call:]
        if omitted:
            message = f"only the first {per_call} selected pages were rendered; render the rest in another call"
            issues.append(Issue(IssueCode.RESOURCE_LIMIT, message, retryable=False))
        boxes = _page_boxes(inspected)
        if selection.get("region") is not None and (unlisted := [page for page in pages if page not in boxes]):
            # Inspection lists the first pages only; the size of a later page is asked for by number.
            more = await self._derivations.inspect(invocation, original_id, "pdf", timeout=timeout, pages=unlisted)
            if isinstance(more, Issue):
                return failed(more)
            boxes.update(_page_boxes(more))
        groups = self._groups(selection.get("region"), pages, boxes, dpi)
        if isinstance(groups, Issue):
            return failed(groups)
        format = str(arguments.get("format", "png"))
        inputs = {
            "groups": [[region, group] for region, group in groups.items()],
            "dpi": dpi,
            "format": format,
            "max_width": arguments.get("max_width"),
            "max_height": arguments.get("max_height"),
        }
        key = ReuseKey(owner_of(invocation.context), original_id, "render", provider, request_key(inputs))
        reuse = self._derivations.reuse
        async with reuse.serialized(key, timeout) as left:
            if left is None:
                return failed(STILL_DERIVING)
            timeout = left
            found = reuse.find(invocation.context, key)
            if found is not None:
                return await self._reused(invocation, capture, found, omitted, issues, limit)
            images: list[DerivedImage] = []
            keep_under: ReuseKey | None = key
            for region, group in groups.items():
                selected = pc.Selection(pages=tuple(group), region=pc.Region("points", *region) if region else None)

                def request(content: pc.ContentRequest, selected: pc.Selection = selected) -> pc.RenderRequest:
                    return pc.RenderRequest(
                        content=replace(content, selection=selected),
                        format=format,  # type: ignore[arg-type]
                        dpi=dpi,
                        max_width=arguments.get("max_width"),
                        max_height=arguments.get("max_height"),
                    )

                made = await self._derivations.images(
                    invocation, original_id, "content.render", request, timeout=timeout
                )
                if isinstance(made, Issue):
                    return failed(made)
                if made.provider_id != provider:
                    # Another instance answered (the serving one changed while this request waited): its images
                    # are not kept under this instance's key.
                    keep_under = None
                images.extend(made.images)
            checked = await recheck(
                images,
                memory_bytes=int(instance["max_memory_bytes"]),
                cpu_seconds=max(1, math.ceil(int(instance["max_cpu_ms"]) / 1000)),
                max_pixels=int(instance["max_pixels"]),
                deadline_monotonic=time.monotonic() + self._core.timeout(invocation),
                cancellation=invocation.cancellation,
            )
            return await self._answer(invocation, original_id, capture, checked, omitted, issues, limit, keep_under)

    async def _reused(
        self,
        invocation: Invocation,
        capture: dict[str, Any],
        found: Found,
        omitted: list[int],
        issues: list[Issue],
        limit: int,
    ) -> ToolOutcome:
        """The answer kept for this render, with this call's omissions, issues and delivery."""
        artifacts = list(found.artifacts)
        items: list[tuple[dict[str, Any], dict[str, Any]]] = list(found.facts["items"])
        content = [
            {"locator": locator, "processing": processing, "artifact": artifact}
            for (locator, processing), artifact in zip(items, artifacts, strict=True)
        ]
        coverage: dict[str, Any] = {
            "complete": not omitted,
            "inspected": [locator for locator, _ in items],
            "omitted": [{"type": "page", "page": page} for page in omitted],
        }
        result: dict[str, Any] = {"capture": capture, "artifacts": artifacts, "content": content, "coverage": coverage}
        if output_size(result) > limit:
            return failed(NOTHING_FITS)
        if invocation.arguments.get("delivery") == "inline":
            images: list[DerivedImage] = []
            for artifact in artifacts:
                image = await self._stored_image(invocation, artifact)
                if isinstance(image, Issue):
                    return failed(image)
                images.append(image)
            inline_images(result, result["content"], images, limit, issues)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)

    async def _stored_image(self, invocation: Invocation, artifact: dict[str, Any]) -> DerivedImage | Issue:
        """A kept image read back through the store, which checks its digest; the store's refusal when it cannot
        be read (changed, missing, ended or busy)."""
        try:
            async with self._core.store.deliver(invocation.context, str(artifact["artifact_id"])) as delivery:
                data = await delivery.read_all()
        except ArtifactRefused as refused:
            return refused.issue
        locator = pc.Locator(type="page")
        return DerivedImage(data, str(artifact["media_type"]), locator, dict(artifact["processing"]), None)

    @staticmethod
    def _groups(
        region: Mapping[str, Any] | None,
        pages: list[int],
        boxes: Mapping[int, tuple[float, float]],
        dpi: int,
    ) -> dict[tuple[float, float, float, float] | None, list[int]] | Issue:
        """The pages to render together: those whose region, in points, is the same."""
        groups: dict[tuple[float, float, float, float] | None, list[int]] = {}
        for page in pages:
            key: tuple[float, float, float, float] | None = None
            if region is not None:
                box = boxes.get(page, (0.0, 0.0))
                converted = points_region(region, box, dpi)
                if isinstance(converted, Issue):
                    return converted
                x, y, _, _ = converted
                if page in boxes and (x >= box[0] or y >= box[1]):
                    return _invalid(f"the region lies outside page {page}, which is {box[0]} by {box[1]} points")
                key = converted
            groups.setdefault(key, []).append(page)
        return groups

    async def _answer(
        self,
        invocation: Invocation,
        original_id: str,
        capture: dict[str, Any],
        checked: list[DerivedImage | Issue],
        omitted: list[int],
        issues: list[Issue],
        limit: int,
        key: ReuseKey | None,
    ) -> ToolOutcome:
        store = self._core.store
        artifacts: list[dict[str, Any]] = []
        content: list[dict[str, Any]] = []
        inspected: list[dict[str, Any]] = []
        kept: list[DerivedImage] = []
        for item in checked:
            if isinstance(item, Issue):
                issues.append(item)
                continue
            published = await store.publish_derived(
                invocation,
                original_id,
                item.data,
                representation="image",
                media_type=item.media_type,
                processing=item.processing,
            )
            if published.artifact is None:
                if published.issue is not None:
                    issues.append(published.issue)
                continue
            artifacts.append(published.artifact)
            kept.append(item)
            locator = locator_wire(item.locator)
            content.append({"locator": locator, "processing": item.processing, "artifact": published.artifact})
            inspected.append(locator)
        coverage: dict[str, Any] = {
            "complete": not omitted and len(inspected) == len(checked),
            "inspected": inspected,
            "omitted": [{"type": "page", "page": page} for page in omitted],
        }
        result: dict[str, Any] = {"capture": capture, "artifacts": artifacts, "content": content, "coverage": coverage}
        if output_size(result) > limit:
            for artifact in artifacts:
                store.release(invocation.context, str(artifact["artifact_id"]))
            return failed(NOTHING_FITS)
        if invocation.arguments.get("delivery") == "inline":
            inline_images(result, result["content"], kept, limit, issues)
        if not artifacts:
            return ToolOutcome(Status.FAILED, issues=issues or [NOTHING_FITS])
        if key is not None and len(kept) == len(checked):
            # Only an answer every image of which was published is kept: a missing one is rendered again later.
            items = [(entry["locator"], entry["processing"]) for entry in content]
            ids = [str(artifact["artifact_id"]) for artifact in artifacts]
            self._derivations.reuse.keep(key, ids, {"items": items})
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)
