"""Checking images a worker made before the service publishes them.

The service never parses content, so a rendered page or an extracted image is
checked by a new confined worker: each image of a batch must decode whole as
the media type its processor claimed, within the pixel bound, at the size it
reported. An image that fails is dropped with an ``extraction_failed`` issue;
when the check itself cannot run, no image of the batch is published.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.extraction.protocol import MAX_ATTACHMENTS
from grenslan.extraction.replies import Checked
from grenslan.extraction.worker import ExtractionFailed, ExtractionUnavailable, WorkerLimits, run_extraction
from grenslan.service.representations import DerivedImage

_LOGGER = logging.getLogger(__name__)
_CHECK_OUTPUT_BYTES = 64 << 10


def _claimed_size(image: DerivedImage) -> tuple[int, int] | None:
    values = {item["name"]: item["value"] for item in image.processing.get("material_configuration", ())}
    width, height = values.get("width"), values.get("height")
    if isinstance(width, int) and isinstance(height, int):
        return width, height
    return None


def _where(image: DerivedImage) -> str:
    return f"the image of page {image.locator.page}" if image.locator.page is not None else "an image"


def _dropped(image: DerivedImage, reason: str) -> Issue:
    return Issue(IssueCode.EXTRACTION_FAILED, f"{_where(image)} was dropped: {reason}", retryable=False)


async def recheck(
    images: Sequence[DerivedImage],
    *,
    memory_bytes: int,
    cpu_seconds: int,
    max_pixels: int,
    deadline_monotonic: float,
    cancellation: Any,
) -> list[DerivedImage | Issue]:
    """Each image when a confined worker confirms it is what its processor claimed, else the issue that drops it.

    Batches of at most ``MAX_ATTACHMENTS`` images share one worker run.
    """
    checked: list[DerivedImage | Issue] = []
    for start in range(0, len(images), MAX_ATTACHMENTS):
        batch = list(images[start : start + MAX_ATTACHMENTS])
        checked.extend(await _batch(batch, memory_bytes, cpu_seconds, max_pixels, deadline_monotonic, cancellation))
    return checked


async def _batch(
    batch: list[DerivedImage],
    memory_bytes: int,
    cpu_seconds: int,
    max_pixels: int,
    deadline_monotonic: float,
    cancellation: Any,
) -> list[DerivedImage | Issue]:
    body = b"".join(image.data for image in batch)
    limits = WorkerLimits(
        memory_bytes=memory_bytes,
        cpu_seconds=cpu_seconds,
        output_bytes=_CHECK_OUTPUT_BYTES,
        input_bytes=max(1, len(body)),
        recursion=64,
        items=MAX_ATTACHMENTS,
        pixels=max_pixels,
        expansion_bytes=1 << 20,
    )
    fields = {
        "max_pixels": max_pixels,
        "images": [{"size": len(image.data), "media_type": image.media_type} for image in batch],
    }
    unavailable = Issue(
        IssueCode.PROVIDER_UNAVAILABLE,
        "the images could not be checked, so none was published",
        retryable=True,
    )
    try:
        reply = await run_extraction(
            "application/octet-stream",
            None,
            body,
            limits=limits,
            deadline_monotonic=deadline_monotonic,
            cancellation=cancellation,
            operation="check",
            fields=fields,
        )
    except ExtractionUnavailable:
        return [unavailable for _ in batch]
    except ExtractionFailed as error:
        _LOGGER.warning("the image check failed (%s)", error.code)
        return [unavailable for _ in batch]
    if not isinstance(reply, Checked) or len(reply.images) != len(batch):
        return [unavailable for _ in batch]
    answers: list[DerivedImage | Issue] = []
    for image, found in zip(batch, reply.images, strict=True):
        if found.media_type != image.media_type:
            answers.append(_dropped(image, f"its bytes are not the {image.media_type} its processor reported"))
        elif (claimed := _claimed_size(image)) is not None and claimed != (found.width, found.height):
            answers.append(_dropped(image, "its size is not the size its processor reported"))
        else:
            answers.append(image)
    return answers
