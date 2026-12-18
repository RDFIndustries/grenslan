"""``image_transform``: an image made from an original or a derived image, published as derived of the original
it came from, with its source named in its processing record (TC-032, PC-046)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import image_fixtures as fx
import pytest
from artifact_support import APP_A, OTHER_USER, Harness, make_harness
from document_support import call
from image_support import derived_image, image_original, image_tools
from in_process_worker import in_process
from PIL import Image

from grenslan.extraction import families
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


class Counted:
    """The in-process worker, counting the transforms it is asked for."""

    def __init__(self) -> None:
        self.transforms = 0

    async def __call__(self, media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Any:
        if kwargs.get("operation") == "transform":
            self.transforms += 1
        return await in_process(media_type, format, body, **kwargs)


async def counted(h: Harness, monkeypatch: pytest.MonkeyPatch) -> tuple[ImageTransformHandler, Counted]:
    handler = await transformer(h, monkeypatch)
    worker = Counted()
    monkeypatch.setattr(families, "run_extraction", worker)
    return handler, worker


async def thumbnail(handler: ImageTransformHandler, uri: str, context: Any = APP_A, **changes: Any) -> Any:
    arguments: dict[str, Any] = {"operation": "thumbnail", "max_width": 16, "max_height": 16, **changes}
    return await call(handler, "image_transform", context, artifact_uri=uri, **arguments)


def artifact_id(outcome: Any) -> str:
    assert outcome.status.value == "completed", outcome.issues
    return str(outcome.result["artifact"]["artifact_id"])


@pytest.mark.gate("A-G03")
async def test_the_same_transform_is_reused(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await counted(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    first = await thumbnail(handler, uri)
    second = await thumbnail(handler, uri)
    assert worker.transforms == 1
    assert artifact_id(second) == artifact_id(first)
    inline = await thumbnail(handler, uri, delivery="inline")
    assert worker.transforms == 1
    assert base64.b64decode(inline.result["inline"]["inline_base64"]) == await bytes_of(harness, artifact_id(first))


THUMBNAIL: dict[str, Any] = {"operation": "thumbnail", "max_width": 16, "max_height": 16}
RESIZE: dict[str, Any] = {"operation": "resize", "width": 10, "height": 10}


@pytest.mark.gate("A-G03")
@pytest.mark.parametrize(
    ("base", "varied"),
    [
        (THUMBNAIL, {**THUMBNAIL, "max_width": 8}),
        (THUMBNAIL, {**THUMBNAIL, "max_height": 8}),
        (THUMBNAIL, {**THUMBNAIL, "format": "jpeg"}),
        (THUMBNAIL, RESIZE),
        (RESIZE, {**RESIZE, "preserve_aspect_ratio": False}),
        (THUMBNAIL, {"operation": "rotate", "degrees": 90}),
    ],
)
async def test_each_transform_argument_changes_the_result(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, base: dict[str, Any], varied: dict[str, Any]
) -> None:
    handler, worker = await counted(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    first = await call(handler, "image_transform", artifact_uri=uri, **base)
    second = await call(handler, "image_transform", artifact_uri=uri, **varied)
    assert worker.transforms == 2
    assert artifact_id(second) != artifact_id(first)


@pytest.mark.gate("A-G03")
async def test_a_transform_of_another_derived_image_is_not_reused(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, worker = await counted(harness, monkeypatch)
    root = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    wide = await derived_image(harness, root, fx.png("RGB", (40, 20)))
    tall = await derived_image(harness, root, fx.png("RGB", (20, 40)))
    of_wide = await thumbnail(handler, wide["uri"])
    of_tall = await thumbnail(handler, tall["uri"])
    assert worker.transforms == 2
    assert artifact_id(of_wide) != artifact_id(of_tall)
    sizes = [
        Image.open(io.BytesIO(await bytes_of(harness, artifact_id(outcome)))).size for outcome in (of_wide, of_tall)
    ]
    assert sizes == [(16, 8), (8, 16)]


@pytest.mark.gate("A-G02")
@pytest.mark.gate("A-G03")
async def test_a_released_transform_is_made_again(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await counted(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    first = await thumbnail(handler, uri)
    harness.store.release(APP_A, artifact_id(first))
    second = await thumbnail(handler, uri)
    assert worker.transforms == 2
    assert artifact_id(second) != artifact_id(first)
    assert Image.open(io.BytesIO(await bytes_of(harness, artifact_id(second)))).size == (16, 8)


@pytest.mark.gate("A-G03")
async def test_concurrent_identical_transforms_run_once(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await counted(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    one, two = await asyncio.gather(thumbnail(handler, uri), thumbnail(handler, uri))
    assert worker.transforms == 1
    assert artifact_id(one) == artifact_id(two)


@pytest.mark.gate("A-G03")
async def test_another_owner_transforms_its_own(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await counted(harness, monkeypatch)
    data = fx.png("RGB", (64, 32))
    mine = await thumbnail(handler, await image_original(harness, data, "image/png"))
    theirs = await thumbnail(handler, await image_original(harness, data, "image/png", context=OTHER_USER), OTHER_USER)
    assert worker.transforms == 2
    assert artifact_id(theirs) != artifact_id(mine)


@pytest.mark.gate("A-G03")
async def test_a_kept_transform_whose_bytes_changed_is_an_integrity_error(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, _ = await counted(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB", (64, 32)), "image/png")
    first = await thumbnail(handler, uri)
    path = harness.store._live[artifact_id(first)].blob.path
    path.chmod(0o600)
    path.write_bytes(path.read_bytes() + b"tampered")
    outcome = await thumbnail(handler, uri, delivery="inline")
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code == "integrity_error"
