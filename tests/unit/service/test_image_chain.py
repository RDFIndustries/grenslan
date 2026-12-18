"""An image captured from the web keeps its media type and origin through opening, inspection, a crop and OCR
(T-407, D-G04)."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, WALL, Harness, chunks, make_harness
from document_support import call
from image_support import image_tools
from inspect_support import invocation_for
from PIL import Image, ImageDraw, ImageFont

from grenslan.service.artifacts import CaptureFacts
from grenslan.service.continuations import ContinuationStore
from grenslan.service.image_tools import ImageInspectHandler, ImageOcrHandler, ImageOpenHandler, ImageTransformHandler

FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
URL = "https://images.example.test/charts/flow.png"


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


def chart() -> bytes:
    picture = Image.new("RGB", (800, 200), "white")
    ImageDraw.Draw(picture).text((40, 70), "Flow 2048", fill="black", font=ImageFont.truetype(str(FONT), 48))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


async def captured(h: Harness, data: bytes) -> str:
    """The URI of ``data`` as a web capture of ``URL``."""
    facts = CaptureFacts(method="http", requested_url=URL, final_url=URL, captured_at=WALL)
    capture = h.store.open_capture(APP_A, facts)
    published = await h.store.publish(invocation_for(APP_A), capture, chunks([data]), media_type="image/png")
    assert published.artifact is not None
    return str(published.artifact["uri"])


def same_origin(capture: dict[str, Any]) -> None:
    assert (capture["origin"], capture["final_url"], capture["method"]) == ("web", URL, "http")


@pytest.mark.gate("D-G04")
async def test_a_web_captured_image_keeps_its_media_type_and_origin_through_ocr(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("tesserocr")
    if not FONT.exists():
        pytest.skip("the DejaVu Sans font is not installed")
    core, derivations, uploads = await image_tools(harness, monkeypatch, tesseract=True)
    uri = await captured(harness, chart())

    opened = await call(ImageOpenHandler(core, derivations, uploads), "image_open", artifact_uri=uri)
    assert opened.status.value == "completed", opened.issues
    assert (opened.result["detected_format"], opened.result["original"]["media_type"]) == ("png", "image/png")
    same_origin(opened.result["capture"])

    inspected = await call(ImageInspectHandler(core, derivations, uploads), "image_inspect", artifact_uri=uri)
    assert inspected.status.value == "completed", inspected.issues
    same_origin(inspected.result["capture"])

    region = {"coordinate_space": "pixels", "x": 0, "y": 40, "width": 500, "height": 120}
    cropped = await call(
        ImageTransformHandler(core, derivations, uploads),
        "image_transform",
        artifact_uri=uri,
        operation="crop",
        region=region,
    )
    assert cropped.status.value == "completed", cropped.issues
    crop = cropped.result["artifact"]
    assert (crop["media_type"], crop["representation"]) == ("image/png", "image")
    assert crop["parent_artifact_ids"] == [uri.rsplit("/", 1)[1]]
    same_origin(cropped.result["capture"])

    reader = ImageOcrHandler(core, derivations, uploads, ContinuationStore(lifetime_seconds=900.0, clock=harness.clock))
    read = await call(reader, "image_ocr", artifact_uri=crop["uri"])
    assert read.status.value == "completed", read.issues
    assert "2048" in " ".join(block["text"] for block in read.result["blocks"])
    same_origin(read.result["capture"])
