"""The ``image`` provider: transforms, an SVG's text, and the stylesheet notice, through the worker's own code."""

from __future__ import annotations

import hashlib
import io
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import image_fixtures as fx
import pytest
from in_process_worker import in_process
from PIL import Image
from retrieval_fixtures import Cancel, limits
from test_family_providers import configured

from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import families
from grenslan.extraction.svg import EXTERNAL_NOT_LOADED, STYLESHEETS_NOT_APPLIED
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import (
    ContentRequest,
    InputResource,
    ProviderExecutionContext,
    ReadRequest,
    Region,
    StagedResource,
    TransformRequest,
)

STYLED_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"><style>rect{fill:red}</style>'
    b'<rect class="a" width="40" height="20"/><text x="2" y="15">Load \xe2\x88\x924 kN</text></svg>'
)


class Staging:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.staged: dict[str, bytes] = {}

    async def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        yield self.data

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        data = b"".join([chunk async for chunk in chunks])
        handle = f"staged_{len(self.staged)}"
        self.staged[handle] = data
        return StagedResource(handle, media_type, len(data), hashlib.sha256(data).hexdigest())


def provider() -> Any:
    registry = builtin_registry()
    config = validate_provider_config(configured("image"), registry.specs())
    made, _ = registry.create("binary", config, resolver=system_resolver)
    return made


def resource(data: bytes, media_type: str, format: str) -> InputResource:
    return InputResource("res_1", media_type, len(data), hashlib.sha256(data).hexdigest(), format)  # type: ignore[arg-type]


def execution(staging: Staging) -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="binary",
        deadline_monotonic=time.monotonic() + 30,
        limits=limits(),
        budget_handle="budget",
        resource_scope=(),
        resources=staging,
        cancellation=Cancel(),
        network_scope_id="none",
        disclosure_scope_id="none",
    )


@pytest.fixture(autouse=True)
def worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(families, "run_extraction", in_process)


def _config(processing: Any) -> dict[str, object]:
    return dict(processing.material_configuration)


async def test_transform_stages_one_image_with_lineage() -> None:
    body = fx.marked_jpeg(6)
    staging = Staging(body)
    source = resource(body, "image/jpeg", "jpeg")
    result = await provider().transform(
        TransformRequest(source, "crop", region=Region("pixels", 0, 0, 10, 10), format="png"), execution(staging)
    )
    assert result.outcome == "completed"
    derived = result.value
    assert derived.parents == (source,)
    assert derived.staged.media_type == "image/png"
    assert derived.locator.type == "whole"
    assert derived.locator.region == Region("pixels", 0, 0, 10, 10)
    config = _config(derived.processing)
    assert derived.processing.method == "pillow-transform"
    assert (config["operation"], config["orientation_applied"], config["frame"]) == ("crop", "rotate-90", 1)
    assert Image.open(io.BytesIO(staging.staged[derived.staged.handle])).size == (10, 10)


async def test_a_frame_of_an_animated_image_is_located_by_frame() -> None:
    body = fx.animated("GIF")
    result = await provider().transform(
        TransformRequest(resource(body, "image/gif", "gif"), "convert", format="png", frame=2),
        execution(Staging(body)),
    )
    assert result.value.locator.type == "frame"
    assert result.value.locator.frame == 2


async def test_styled_svg_transform_carries_the_stylesheet_issue() -> None:
    result = await provider().transform(
        TransformRequest(resource(STYLED_SVG, "image/svg+xml", "svg"), "convert", format="png"),
        execution(Staging(STYLED_SVG)),
    )
    assert result.outcome == "completed"
    assert [issue.message for issue in result.issues] == [STYLESHEETS_NOT_APPLIED]
    assert result.issues[0].code == "unsupported_capability"
    assert result.value.processing.method == "mupdf-svg+pillow-transform"


async def test_invalid_frame_is_invalid_request() -> None:
    body = fx.png("RGB")
    result = await provider().transform(
        TransformRequest(resource(body, "image/png", "png"), "convert", format="gif", frame=5),
        execution(Staging(body)),
    )
    assert result.outcome == "failed"
    assert result.issues[0].code == "invalid_request"


async def test_svg_text_is_read() -> None:
    staging = Staging(STYLED_SVG)
    request = ReadRequest(ContentRequest(resource(STYLED_SVG, "image/svg+xml", "svg")), representation="structured")
    result = await provider().read(request, execution(staging))
    assert result.outcome == "completed"
    staged = staging.staged[result.value.passages[0].staged.handle]
    assert json.loads(staged)["blocks"][0]["text"] == "Load \u22124 kN"


async def test_raster_images_are_not_read() -> None:
    body = fx.png("RGB")
    request = ReadRequest(ContentRequest(resource(body, "image/png", "png")), representation="structured")
    result = await provider().read(request, execution(Staging(body)))
    assert result.outcome == "failed"
    assert result.issues[0].code == "unsupported_capability"


async def test_svg_inspection_carries_the_stylesheet_issue() -> None:
    result = await provider().inspect(
        ContentRequest(resource(STYLED_SVG, "image/svg+xml", "svg")), execution(Staging(STYLED_SVG))
    )
    assert result.value.detected_format == "svg"
    assert STYLESHEETS_NOT_APPLIED in [issue.message for issue in result.issues]


def test_image_family_declares_read_for_svg_only() -> None:
    declared = {item.capability: item.formats for item in provider().describe().capabilities}
    assert declared["content.read"] == ("svg",)
    assert declared["content.transform"] == ("png", "jpeg", "webp", "tiff", "gif", "svg")
    assert declared["content.inspect"] == ("png", "jpeg", "webp", "tiff", "gif", "svg")


async def test_external_references_are_named_and_not_loaded() -> None:
    body = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        b'<image href="http://127.0.0.1:9/x.png" width="5" height="5"/></svg>'
    )
    result = await provider().transform(
        TransformRequest(resource(body, "image/svg+xml", "svg"), "convert", format="png"), execution(Staging(body))
    )
    assert result.outcome == "completed"
    assert [issue.message for issue in result.issues] == [EXTERNAL_NOT_LOADED]
