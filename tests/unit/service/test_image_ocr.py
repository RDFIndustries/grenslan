"""``image_ocr``: text recognized in an image's frames, at most 8 frames a call, the rest answered by the
service's continuation (TC-033, TC-034, PC-047)."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import Harness, make_harness
from document_support import call
from image_support import image_original, image_tools
from PIL import Image, ImageDraw, ImageFont

from grenslan.extraction import ocr_provider
from grenslan.extraction.replies import Block, Document
from grenslan.service.continuations import ContinuationStore
from grenslan.service.image_tools import ImageOcrHandler

FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


class FrameWorker:
    """A stand-in for the confined worker as the ``tesseract`` provider runs it: one block per requested frame."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Document:
        fields = kwargs["fields"]
        self.calls.append(fields)
        blocks = tuple(
            Block(
                "paragraph",
                f"frame {frame}",
                page=frame,
                region=(1.0, 2.0, 30.0, 10.0),
                source="ocr",
                confidence=0.9,
                uncertain=True,
            )
            for frame in fields["frames"]
        )
        return Document(format or "png", {}, blocks, (), (), (), False)


def animated(count: int) -> bytes:
    frames = [Image.new("RGB", (20, 20), (index * 20 % 256, 0, 0)) for index in range(count)]
    out = io.BytesIO()
    frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:], duration=50)
    return out.getvalue()


def still() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(out, format="PNG")
    return out.getvalue()


async def handler_with(
    h: Harness, monkeypatch: pytest.MonkeyPatch, worker: Any = None
) -> tuple[ImageOcrHandler, FrameWorker]:
    core, derivations, uploads = await image_tools(h, monkeypatch, tesseract=True)
    stand_in = worker or FrameWorker()
    if worker is None:
        monkeypatch.setattr(ocr_provider, "run_extraction", stand_in)
    continuations = ContinuationStore(lifetime_seconds=900.0, clock=h.clock)
    return ImageOcrHandler(core, derivations, uploads, continuations), stand_in


async def test_twelve_frames_take_two_calls(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(12), "image/gif")
    first = await call(handler, "image_ocr", artifact_uri=uri)
    assert first.status.value == "completed", first.issues
    result = first.result
    assert [block["text"] for block in result["blocks"]] == [f"frame {n}" for n in range(1, 9)]
    assert result["blocks"][0]["locator"] == {
        "type": "frame",
        "frame": 1,
        "region": {"coordinate_space": "pixels", "x": 1.0, "y": 2.0, "width": 30.0, "height": 10.0},
    }
    assert result["coverage"]["inspected"] == [{"type": "frame", "frame": n} for n in range(1, 9)]
    assert result["coverage"]["omitted"] == [{"type": "frame", "frame": n} for n in range(9, 13)]
    assert result["coverage"]["complete"] is False
    assert result["processing"]["kind"] == "ocr"
    second = await call(handler, "image_ocr", artifact_uri=uri, continuation=result["continuation"])
    assert second.status.value == "completed", second.issues
    assert [block["text"] for block in second.result["blocks"]] == [f"frame {n}" for n in range(9, 13)]
    assert "continuation" not in second.result
    assert second.result["coverage"]["complete"] is True
    assert [call_fields["frames"] for call_fields in worker.calls] == [list(range(1, 9)), list(range(9, 13))]


async def test_named_frames_are_read_and_others_refused(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(3), "image/gif")
    outcome = await call(handler, "image_ocr", artifact_uri=uri, selection={"frames": [3, 1]})
    assert outcome.status.value == "completed", outcome.issues
    assert worker.calls[-1]["frames"] == [3, 1]
    outcome = await call(handler, "image_ocr", artifact_uri=uri, selection={"frames": [4]})
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code == "invalid_request"
    outcome = await call(handler, "image_ocr", artifact_uri=uri, selection={"pages": [1]})
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code == "invalid_request"


async def test_token_from_another_request_is_refused(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, _ = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(12), "image/gif")
    other = await image_original(harness, animated(12), "image/gif")
    first = await call(handler, "image_ocr", artifact_uri=uri)
    token = first.result["continuation"]
    for arguments in ({"artifact_uri": other}, {"artifact_uri": uri, "languages": ["deu"]}):
        refused = await call(handler, "image_ocr", continuation=token, **arguments)
        assert refused.status.value == "failed"
        assert refused.issues[0].code == "invalid_request"


async def test_single_frame_locator_is_region(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, _ = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    [block] = outcome.result["blocks"]
    assert block["locator"] == {
        "type": "region",
        "region": {"coordinate_space": "pixels", "x": 1.0, "y": 2.0, "width": 30.0, "height": 10.0},
    }
    assert (block["confidence"], block["confidence_method"]) == (0.9, "tesseract-word-mean")
    assert outcome.result["coverage"] == {"complete": True, "inspected": [{"type": "whole"}], "omitted": []}


async def test_languages_override_and_missing(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", artifact_uri=uri, languages=["osd"])
    assert outcome.status.value == "completed", outcome.issues
    assert worker.calls[-1]["languages"] == ["osd"]
    missing = await call(handler, "image_ocr", artifact_uri=uri, languages=["zzz", "eng"])
    assert missing.status.value == "failed"
    assert missing.issues[0].code == "unsupported_capability"
    assert "zzz" in missing.issues[0].message


async def test_model_assisted_is_unsupported(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", artifact_uri=uri, allow_model_assisted=True)
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code == "unsupported_capability"
    assert worker.calls == []


async def test_blocks_past_the_output_limit_are_omitted(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, _ = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(8), "image/gif")
    outcome = await call(handler, "image_ocr", artifact_uri=uri, execution={"max_output_bytes": 2500})
    assert outcome.status.value == "partial"
    assert outcome.result["omitted"] is True
    assert 0 < len(outcome.result["blocks"]) < 8
    assert outcome.issues[0].code == "resource_limit"


async def test_real_tesseract_reads_a_png(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("tesserocr")
    if not FONT.exists():
        pytest.skip("the DejaVu Sans font is not installed")
    from in_process_worker import in_process

    handler, _ = await handler_with(harness, monkeypatch, worker=in_process)
    picture = Image.new("RGB", (800, 200), "white")
    ImageDraw.Draw(picture).text((40, 70), "Invoice 2048", fill="black", font=ImageFont.truetype(str(FONT), 48))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    uri = await image_original(harness, out.getvalue(), "image/png")
    outcome = await call(handler, "image_ocr", artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    assert "2048" in " ".join(block["text"] for block in outcome.result["blocks"])
    assert all(block["locator"]["type"] == "region" for block in outcome.result["blocks"])


async def test_many_omitted_frames_are_summarized(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, _ = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(300), "image/gif")
    outcome = await call(handler, "image_ocr", artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    coverage = outcome.result["coverage"]
    assert coverage["omitted"] == [{"type": "frame", "frame": n} for n in range(9, 9 + 64)]
    assert "228 more frames" in coverage["description"]


async def test_a_region_of_another_artifact_is_refused(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, still(), "image/png")
    region = {"coordinate_space": "pixels", "x": 0, "y": 0, "width": 5, "height": 5, "reference_artifact_uri": uri}
    outcome = await call(handler, "image_ocr", artifact_uri=uri, selection={"region": region})
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code.value == "unsupported_capability"
    assert worker.calls == []
