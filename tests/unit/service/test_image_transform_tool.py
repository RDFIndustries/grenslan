"""``image_transform``: an image made from an original or a derived image, published as derived of the original
it came from, with its source named in its processing record (TC-032, PC-046)."""

from __future__ import annotations

import base64
import hashlib
import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import image_fixtures as fx
import pytest
from artifact_support import APP_A, Harness, make_harness
from document_support import call
from image_support import derived_image, image_original, image_tools
from PIL import Image

from grenslan.extraction.svg import STYLESHEETS_NOT_APPLIED
from grenslan.service.image_tools import ImageTransformHandler

STYLED_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"><style>rect{fill:red}</style>'
    b'<rect width="40" height="20"/></svg>'
)


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


async def transformer(h: Harness, monkeypatch: pytest.MonkeyPatch) -> ImageTransformHandler:
    core, derivations, uploads = await image_tools(h, monkeypatch)
    return ImageTransformHandler(core, derivations, uploads)


def configuration(artifact: dict[str, Any]) -> dict[str, Any]:
    return {item["name"]: item["value"] for item in artifact["processing"]["material_configuration"]}


async def bytes_of(h: Harness, artifact_id: str) -> bytes:
    async with h.store.deliver(APP_A, artifact_id) as delivery:
        return bytes(await delivery.read_all())


def id_of(uri: str) -> str:
    return uri.rsplit("/", 1)[1]


@pytest.mark.gate("D-G04")
async def test_crop_of_upload_is_derived_of_the_root(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await transformer(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    region = {"coordinate_space": "pixels", "x": 0, "y": 0, "width": 16, "height": 8}
    outcome = await call(handler, "image_transform", artifact_uri=uri, operation="crop", region=region)
    assert outcome.status.value == "completed", outcome.issues
    artifact = outcome.result["artifact"]
    assert artifact["parent_artifact_ids"] == [id_of(uri)]
    assert artifact["representation"] == "image"
    assert configuration(artifact)["source_artifact_id"] == id_of(uri)
    assert "source_method" not in configuration(artifact)
    assert Image.open(io.BytesIO(await bytes_of(harness, artifact["artifact_id"]))).size == (16, 8)


@pytest.mark.gate("D-G04")
async def test_crop_of_a_render_names_the_render(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await transformer(harness, monkeypatch)
    root = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    render = await derived_image(harness, root, fx.png("RGB", (30, 30)))
    region = {"coordinate_space": "normalized", "x": 0, "y": 0, "width": 0.5, "height": 0.5}
    outcome = await call(handler, "image_transform", artifact_uri=render["uri"], operation="crop", region=region)
    assert outcome.status.value == "completed", outcome.issues
    artifact = outcome.result["artifact"]
    assert artifact["parent_artifact_ids"] == [id_of(root)]
    named = configuration(artifact)
    assert (named["source_artifact_id"], named["source_method"], named["source_kind"]) == (
        render["artifact_id"],
        "render",
        "deterministic",
    )
    assert Image.open(io.BytesIO(await bytes_of(harness, artifact["artifact_id"]))).size == (15, 15)


async def test_released_source_is_not_found_and_nothing_published(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = await transformer(harness, monkeypatch)
    root = await image_original(harness, fx.png("RGB"), "image/png")
    render = await derived_image(harness, root, fx.png("RGB", (30, 30)))
    harness.store.release(APP_A, render["artifact_id"])
    live = len(harness.store._live)
    outcome = await call(handler, "image_transform", artifact_uri=render["uri"], operation="convert", format="png")
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code in ("not_found", "artifact_unavailable")
    assert len(harness.store._live) == live


@pytest.mark.gate("D-G07")
async def test_inline_delivery_fits_or_falls_back(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await transformer(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    arguments = {"artifact_uri": uri, "operation": "convert", "format": "webp", "delivery": "inline"}
    outcome = await call(handler, "image_transform", **arguments)
    assert outcome.status.value == "completed", outcome.issues
    inline = outcome.result["inline"]
    assert inline["media_type"] == "image/webp"
    assert base64.b64decode(inline["inline_base64"])[8:12] == b"WEBP"
    assert inline["locator"] == {"type": "whole"}
    noisy = Image.frombytes("RGB", (400, 400), hashlib.shake_256(b"noise").digest(400 * 400 * 3))
    big = await image_original(harness, fx.encode(noisy, "PNG"), "image/png")
    limited = {**arguments, "artifact_uri": big, "format": "png", "execution": {"max_output_bytes": 8192}}
    outcome = await call(handler, "image_transform", **limited)
    assert outcome.status.value == "partial"
    assert "inline" not in outcome.result
    assert outcome.issues[0].code == "resource_limit"
    assert outcome.result["artifact"]["representation"] == "image"


async def test_styled_svg_convert_is_partial(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await transformer(harness, monkeypatch)
    uri = await image_original(harness, STYLED_SVG, "image/svg+xml")
    outcome = await call(handler, "image_transform", artifact_uri=uri, operation="convert", format="png")
    assert outcome.status.value == "partial"
    assert [issue.message for issue in outcome.issues] == [STYLESHEETS_NOT_APPLIED]
    assert outcome.result["artifact"]["media_type"] == "image/png"


@pytest.mark.gate("D-G04")
async def test_original_is_unchanged(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await transformer(harness, monkeypatch)
    body = fx.jpeg_with_exif(orientation=6, gps=(45.5, -122.6))
    uri = await image_original(harness, body, "image/jpeg")
    before = hashlib.sha256(await bytes_of(harness, id_of(uri))).hexdigest()
    outcome = await call(handler, "image_transform", artifact_uri=uri, operation="rotate", degrees=90)
    assert outcome.status.value == "completed", outcome.issues
    assert hashlib.sha256(await bytes_of(harness, id_of(uri))).hexdigest() == before == hashlib.sha256(body).hexdigest()


async def test_a_non_image_is_refused(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await transformer(harness, monkeypatch)
    uri = await image_original(harness, b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n", "application/pdf")
    outcome = await call(handler, "image_transform", artifact_uri=uri, operation="convert", format="png")
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code == "unsupported_capability"


async def test_a_region_of_another_artifact_is_refused(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await transformer(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    live = len(harness.store._live)
    region = {"coordinate_space": "pixels", "x": 0, "y": 0, "width": 16, "height": 8, "reference_artifact_uri": uri}
    outcome = await call(handler, "image_transform", artifact_uri=uri, operation="crop", region=region)
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code.value == "unsupported_capability"
    assert len(harness.store._live) == live
