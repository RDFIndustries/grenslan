"""Image transforms, hostile SVGs and image OCR through the real confined worker (TC-032, TC-033, PC-046, PC-047).

Each request runs in a new confined worker with no network, as the image and OCR processors run it; a request
that exceeds the worker's bounds ends as a failure within its deadline, never a hang.
"""

from __future__ import annotations

import asyncio
import io
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import image_fixtures as fx
import pytest
from PIL import Image, ImageDraw, ImageFont

from grenslan.extraction.replies import Document, HostFailure, Inspected, Transformed
from grenslan.extraction.worker import ExtractionFailed, WorkerLimits, run_extraction
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

pytestmark = [pytest.mark.slow, pytest.mark.gate("D-G04")]

LIMITS = WorkerLimits(
    memory_bytes=1 << 30,
    cpu_seconds=20,
    output_bytes=64 << 20,
    input_bytes=1 << 26,
    recursion=64,
    items=1000,
    pixels=50_000_000,
)
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
MEDIA = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp", "tiff": "image/tiff", "gif": "image/gif"}
NS = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'


class Never:
    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await asyncio.Event().wait()


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


async def worker(
    body: bytes,
    media_type: str,
    operation: str,
    fields: dict[str, Any],
    *,
    format: str | None = None,
    limits: WorkerLimits = LIMITS,
    seconds: float = 30,
) -> object:
    return await run_extraction(
        media_type,
        format,
        body,
        limits=limits,
        deadline_monotonic=time.monotonic() + seconds,
        cancellation=Never(),
        operation=operation,  # type: ignore[arg-type]
        fields=fields,
    )


async def transformed(body: bytes, media_type: str, **spec: Any) -> Transformed:
    found = await worker(body, media_type, "transform", {"transform": spec})
    assert isinstance(found, Transformed), found
    return found


def opened(found: Transformed) -> Image.Image:
    image = Image.open(io.BytesIO(found.attachments[0].data))
    image.load()
    return image


@pytest.mark.parametrize("source", ["png", "jpeg", "webp", "tiff", "gif"])
@pytest.mark.parametrize("output", ["png", "jpeg", "webp", "tiff", "gif"])
async def test_each_raster_format_crops_into_each_output(source: str, output: str) -> None:
    body = fx.encode(Image.new("RGB", (40, 20), "white"), source.upper())
    region = ["pixels", 0, 0, 10, 10]
    found = await transformed(body, MEDIA[source], operation="crop", region=region, format=output)
    assert found.facts["format"] == output
    assert found.attachments[0].media_type == MEDIA[output]
    assert opened(found).size == (10, 10)


async def test_the_second_frame_of_an_animated_gif() -> None:
    found = await transformed(fx.animated("GIF"), "image/gif", operation="convert", format="png", frame=2)
    assert (found.facts["frame"], found.facts["frames"]) == (2, 3)


async def test_an_exif_rotated_crop_reads_the_displayed_image_and_keeps_gps() -> None:
    body = fx.marked_jpeg(6, gps=(45.5, -122.6))
    found = await transformed(body, "image/jpeg", operation="crop", region=["pixels", 0, 0, 10, 10])
    image = opened(found)
    red, green, blue = image.convert("RGB").getpixel((5, 5))  # type: ignore[misc]
    assert red > 200
    assert max(green, blue) < 70
    assert found.facts["orientation_applied"] == "rotate-90"
    assert image.getexif().get_ifd(fx.GPS_IFD)[1] == "N"


async def test_a_styled_svg_converts_and_says_its_styles_were_not_applied() -> None:
    svg = f'<svg {NS} width="40" height="20"><style>rect{{fill:red}}</style><rect width="40" height="20"/></svg>'
    found = await transformed(svg.encode(), "image/svg+xml", operation="convert", format="png")
    assert found.facts["styled"] is True
    assert opened(found).size == (40, 20)
    inspected = await worker(svg.encode(), "image/svg+xml", "inspect", {})
    assert isinstance(inspected, Inspected), inspected
    assert inspected.svg is not None
    assert inspected.svg["styled"] is True


@pytest.mark.gate("D-G05")
async def test_an_entity_bomb_is_unsupported() -> None:
    laughs = (
        '<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        f'<svg {NS} width="10" height="10"><text>&b;</text></svg>'
    )
    found = await worker(laughs.encode(), "image/svg+xml", "transform", {"transform": {"operation": "convert"}})
    assert isinstance(found, HostFailure), found
    assert found.code == "unsupported"


@pytest.mark.gate("D-G05")
async def test_use_fan_out_is_refused_quickly() -> None:
    groups = "".join(
        f'<g id="g{level}">' + "".join(f'<use xlink:href="#g{level - 1}"/>' for _ in range(10)) + "</g>"
        for level in range(1, 10)
    )
    svg = f'<svg {NS} width="10" height="10"><defs><g id="g0"><rect width="1" height="1"/></g>{groups}</defs>'
    svg += '<use xlink:href="#g9"/></svg>'
    started = time.monotonic()
    found = await worker(svg.encode(), "image/svg+xml", "transform", {"transform": {"operation": "convert"}})
    assert isinstance(found, HostFailure), found
    assert found.code == "limit"
    assert time.monotonic() - started < 5


@pytest.mark.gate("D-G05")
async def test_a_huge_svg_is_scaled_within_max_pixels() -> None:
    svg = f'<svg {NS} width="1000000" height="1000000"><rect width="10" height="10"/></svg>'
    found = await transformed(svg.encode(), "image/svg+xml", operation="convert", format="png")
    image = opened(found)
    assert image.width * image.height <= 50_000_000


async def test_image_ocr_reads_a_drawn_png() -> None:
    pytest.importorskip("tesserocr")
    from grenslan.extraction.ocr import tessdata_directory

    tessdata = tessdata_directory(["eng"])
    if tessdata is None or not FONT.exists():
        pytest.skip("English Tesseract data or the DejaVu Sans font is not installed")
    picture = Image.new("RGB", (800, 200), "white")
    ImageDraw.Draw(picture).text((40, 70), "Invoice 2048", fill="black", font=ImageFont.truetype(str(FONT), 48))
    fields = {"frames": [1], "languages": ["eng"], "tessdata": str(tessdata)}
    found = await worker(fx.encode(picture, "PNG"), "image/png", "ocr", fields, format="png")
    assert isinstance(found, Document), found
    assert "2048" in " ".join(block.text for block in found.blocks)
    assert {block.page for block in found.blocks} == {1}


@pytest.mark.gate("D-G05")
async def test_a_pathological_transform_ends_within_its_deadline() -> None:
    body = fx.encode(Image.effect_noise((6000, 6000), 64).convert("RGB"), "PNG")
    tight = WorkerLimits(
        memory_bytes=1 << 30,
        cpu_seconds=2,
        output_bytes=1 << 30,
        input_bytes=1 << 28,
        recursion=64,
        items=1000,
        pixels=400_000_000,
    )
    started = time.monotonic()
    with pytest.raises(ExtractionFailed) as failure:
        await worker(
            body,
            "image/png",
            "transform",
            {"transform": {"operation": "rotate", "degrees": 33, "format": "png"}},
            limits=tight,
            seconds=10,
        )
    assert failure.value.code in ("resource_limit", "timeout")
    assert time.monotonic() - started < 15
