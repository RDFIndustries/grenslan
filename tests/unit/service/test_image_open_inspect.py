"""``image_open`` and ``image_inspect``: an image's capture, artifact, format, facts and capabilities, on an
original or an image derived from one (TC-023, TC-031, PC-040)."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import image_fixtures as fx
import pytest
from artifact_support import APP_B, Harness, make_harness
from document_support import call
from image_support import derived_image, image_original, image_tools

from grenslan.extraction.svg import STYLESHEETS_NOT_APPLIED
from grenslan.service.image_tools import ImageInspectHandler, ImageOpenHandler

STYLED_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="120" height="40"><style>text{fill:red}</style>'
    b'<text x="5" y="25">Offset \xe2\x88\x925 dB</text></svg>'
)


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


class _Pages:
    def __init__(self, artifact_id: str) -> None:
        self.item = {
            "requested_url": "https://example.org/photo.png",
            "status": "completed",
            "issues": [],
            "retrieval": {"artifacts": [{"artifact_id": artifact_id, "representation": "original"}]},
        }

    async def open(self, index: int, url: str) -> dict[str, Any]:
        return self.item

    def release(self, items: Any) -> None:
        pass

    def settle(self, items: Any) -> None:
        pass


class _WebOpen:
    refusal = None

    def __init__(self, artifact_id: str) -> None:
        self.artifact_id = artifact_id

    def receives(self, invocation: Any) -> bool:
        return True

    def may_open(self, invocation: Any) -> bool:
        return True

    @contextlib.asynccontextmanager
    async def open_pages(self, invocation: Any) -> AsyncIterator[_Pages]:
        yield _Pages(self.artifact_id)


async def opener(h: Harness, monkeypatch: pytest.MonkeyPatch, web_open: Any = None) -> ImageOpenHandler:
    core, derivations, uploads = await image_tools(h, monkeypatch, tesseract=True)
    return ImageOpenHandler(core, derivations, uploads, web_open=web_open)


async def inspector(h: Harness, monkeypatch: pytest.MonkeyPatch) -> ImageInspectHandler:
    core, derivations, uploads = await image_tools(h, monkeypatch)
    return ImageInspectHandler(core, derivations, uploads)


def statuses(result: dict[str, Any]) -> dict[str, str]:
    return {item["name"]: item["status"] for item in result["capabilities"]}


@pytest.mark.gate("D-G04")
async def test_open_by_artifact_and_url(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    uri = await image_original(harness, fx.png("RGB", (64, 32)), "image/png", label="chart.png")
    handler = await opener(harness, monkeypatch, _WebOpen(uri.rsplit("/", 1)[1]))
    for arguments in ({"artifact_uri": uri}, {"url": "https://example.org/photo.png"}):
        outcome = await call(handler, "image_open", **arguments)
        assert outcome.status.value == "completed", outcome.issues
        result = outcome.result
        assert result["detected_format"] == "png"
        assert result["original"]["uri"] == uri
        description = "64\N{MULTIPLICATION SIGN}32 px, 1 frame, rgb"
        assert result["metadata"] == {"filename": "chart.png", "description": description}
        assert statuses(result) == {"image_inspect": "enabled", "image_transform": "enabled", "image_ocr": "enabled"}


async def test_open_non_image_points_to_document_open(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await opener(harness, monkeypatch)
    uri = await image_original(harness, b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n", "application/pdf")
    outcome = await call(handler, "image_open", artifact_uri=uri)
    assert outcome.status.value == "completed"
    assert outcome.result["detected_format"] == "pdf"
    assert set(statuses(outcome.result).values()) == {"unsupported"}
    [issue] = outcome.issues
    assert issue.code == "unsupported_capability"
    assert issue.message == "The content is pdf, not an image; document_open processes it."


@pytest.mark.gate("D-G04")
async def test_open_derived_image_reports_named_artifact_and_root_capture(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = await opener(harness, monkeypatch)
    root = await image_original(harness, fx.png("RGB", (64, 32)), "image/png", label="chart.png")
    derived = await derived_image(harness, root, fx.png("RGB", (16, 8)))
    outcome = await call(handler, "image_open", artifact_uri=derived["uri"])
    assert outcome.status.value == "completed", outcome.issues
    result = outcome.result
    assert result["original"]["artifact_id"] == derived["artifact_id"]
    assert result["capture"]["supplied_label"] == "chart.png"
    assert result["metadata"]["description"] == "16\N{MULTIPLICATION SIGN}8 px, 1 frame, rgb"


@pytest.mark.gate("D-G04")
async def test_cross_context_is_not_found(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await opener(harness, monkeypatch)
    inspect = await inspector(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB"), "image/png")
    for tool, made in (("image_open", handler), ("image_inspect", inspect)):
        outcome = await call(made, tool, APP_B, artifact_uri=uri)
        assert outcome.status.value == "failed"
        assert outcome.issues[0].code == "not_found"


async def test_inspect_reports_gps_and_orientation(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await inspector(harness, monkeypatch)
    uri = await image_original(harness, fx.jpeg_with_exif(orientation=6, gps=(45.5, -122.6)), "image/jpeg")
    outcome = await call(handler, "image_inspect", artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    image = outcome.result["image"]
    assert image["orientation"] == "rotate-90"
    assert image["frame_count"] == 1
    names = {item["name"]: item["value"] for item in image["embedded_metadata"]}
    assert names["GPSLatitudeRef"] == "N"
    assert names["GPSLongitudeRef"] == "W"
    assert "content" not in outcome.result


async def test_inspect_styled_svg_is_partial_with_text(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = await inspector(harness, monkeypatch)
    uri = await image_original(harness, STYLED_SVG, "image/svg+xml")
    outcome = await call(handler, "image_inspect", artifact_uri=uri)
    assert outcome.status.value == "partial"
    assert [issue.message for issue in outcome.issues] == [STYLESHEETS_NOT_APPLIED]
    result = outcome.result
    assert (result["image"]["width"], result["image"]["height"]) == (120, 40)
    [text] = result["content"]
    assert text["text"] == "Offset \N{MINUS SIGN}5 dB"
    assert text["locator"] == {"type": "whole"}
    assert text["processing"]["provider"] == "image"


async def test_interpretation_without_intelligence_answers_the_facts(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = await inspector(harness, monkeypatch)
    uri = await image_original(harness, fx.png("RGB"), "image/png")
    outcome = await call(handler, "image_inspect", artifact_uri=uri, interpretation={"capability": "vision"})
    assert outcome.status.value == "partial"
    assert [issue.code for issue in outcome.issues] == ["unsupported_capability"]
    assert "not configured" in outcome.issues[0].message
    assert outcome.result["image"]["width"] == 16
