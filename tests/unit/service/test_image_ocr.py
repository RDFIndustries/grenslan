"""``image_ocr``: text recognized in an image's frames, at most 8 frames a call, the rest answered by the
service's continuation (TC-033, TC-034, PC-047)."""

from __future__ import annotations

import asyncio
import dataclasses
import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, OTHER_USER, Harness, make_harness
from document_support import call
from image_support import image_original, image_tools
from PIL import Image, ImageDraw, ImageFont

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.extraction import ocr_provider
from grenslan.extraction.replies import Block, Document
from grenslan.service.artifacts import Published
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


async def test_model_assisted_without_intelligence_answers_conventional_ocr(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, _ = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", artifact_uri=uri, allow_model_assisted=True)
    assert outcome.status.value == "partial"
    assert [issue.code for issue in outcome.issues] == ["unsupported_capability"]
    assert "conventional OCR answered" in outcome.issues[0].message
    assert [block["text"] for block in outcome.result["blocks"]] == ["frame 1"]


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


def recognized(worker: FrameWorker) -> list[list[int]]:
    return [list(fields["frames"]) for fields in worker.calls]


def texts(outcome: Any) -> list[str]:
    assert outcome.status.value == "completed", outcome.issues
    return [block["text"] for block in outcome.result["blocks"]]


def stored_frames(h: Harness, root_uri: str) -> list[dict[str, Any]]:
    """The structured artifacts the store holds for the original ``root_uri`` names."""
    record = h.store._live[root_uri.rsplit("/", 1)[1]]
    return [child.descriptor() for child in record.children if child.representation == "structured"]


@pytest.mark.gate("A-G03")
async def test_recognized_frames_are_reused_without_the_provider(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(3), "image/gif")
    first = await call(handler, "image_ocr", artifact_uri=uri)
    second = await call(handler, "image_ocr", artifact_uri=uri)
    assert recognized(worker) == [[1, 2, 3]]
    assert second.result == first.result
    assert texts(second) == ["frame 1", "frame 2", "frame 3"]
    assert len(stored_frames(harness, uri)) == 3


@pytest.mark.gate("A-G03")
@pytest.mark.parametrize(
    "changed",
    [
        {"languages": ["osd"]},
        {"selection": {"region": {"coordinate_space": "pixels", "x": 0, "y": 0, "width": 10, "height": 10}}},
    ],
)
async def test_languages_or_region_change_recognizes_again(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, changed: dict[str, Any]
) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(2), "image/gif")
    await call(handler, "image_ocr", artifact_uri=uri)
    await call(handler, "image_ocr", artifact_uri=uri, **changed)
    assert recognized(worker) == [[1, 2], [1, 2]]


@pytest.mark.gate("A-G03")
async def test_a_window_mixing_stored_and_new_frames_answers_in_order(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(6), "image/gif")
    await call(handler, "image_ocr", artifact_uri=uri, selection={"frames": [2, 1, 3]})
    outcome = await call(handler, "image_ocr", artifact_uri=uri)
    assert recognized(worker) == [[2, 1, 3], [4, 5, 6]]
    assert texts(outcome) == [f"frame {n}" for n in range(1, 7)]
    assert outcome.result["coverage"]["complete"] is True
    assert outcome.result["coverage"]["inspected"] == [{"type": "frame", "frame": n} for n in range(1, 7)]
    assert reading_orders(outcome) == list(range(6))


@pytest.mark.gate("A-G03")
async def test_frames_stored_by_different_calls_answer_one_reading_order(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(4), "image/gif")
    await call(handler, "image_ocr", artifact_uri=uri, selection={"frames": [1, 2]})
    await call(handler, "image_ocr", artifact_uri=uri, selection={"frames": [3, 4]})
    outcome = await call(handler, "image_ocr", artifact_uri=uri)
    assert recognized(worker) == [[1, 2], [3, 4]]
    assert texts(outcome) == [f"frame {n}" for n in range(1, 5)]
    assert reading_orders(outcome) == list(range(4))


def reading_orders(outcome: Any) -> list[int]:
    assert outcome.result is not None, (outcome.status, outcome.issues)
    return [block["reading_order"] for block in outcome.result["blocks"]]


class PartialWorker(FrameWorker):
    """Recognizes every frame but the last, which it reports as not read."""

    async def __call__(self, media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Document:
        document = await super().__call__(media_type, format, body, **kwargs)
        return Document(document.format, {}, document.blocks[:-1], (), (), (), True)


@pytest.mark.gate("A-G03")
async def test_a_partial_recognition_is_not_kept(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PartialWorker()
    handler, _ = await handler_with(harness, monkeypatch, worker)
    monkeypatch.setattr(ocr_provider, "run_extraction", worker)
    uri = await image_original(harness, animated(2), "image/gif")
    first = await call(handler, "image_ocr", artifact_uri=uri)
    await call(handler, "image_ocr", artifact_uri=uri)
    assert first.result is not None, (first.status, first.issues)
    assert first.result["coverage"]["complete"] is False
    assert recognized(worker) == [[1, 2], [1, 2]]
    assert stored_frames(harness, uri) == []


@pytest.mark.gate("A-G02")
@pytest.mark.gate("A-G03")
async def test_a_full_store_still_answers_the_text_and_keeps_nothing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(2), "image/gif")
    publish = harness.store.publish_derived

    async def refused(*args: Any, **kwargs: Any) -> Published:
        if kwargs.get("representation") == "structured":
            return Published(None, Issue(IssueCode.RESOURCE_LIMIT, "the artifact store is full", retryable=True))
        return await publish(*args, **kwargs)

    monkeypatch.setattr(harness.store, "publish_derived", refused)
    first = await call(handler, "image_ocr", artifact_uri=uri)
    assert texts(first) == ["frame 1", "frame 2"]
    assert first.issues == []
    monkeypatch.setattr(harness.store, "publish_derived", publish)
    await call(handler, "image_ocr", artifact_uri=uri)
    assert recognized(worker) == [[1, 2], [1, 2]]


@pytest.mark.gate("A-G02")
@pytest.mark.gate("A-G03")
async def test_a_corrupt_stored_frame_is_an_integrity_error(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(1), "image/gif")
    await call(handler, "image_ocr", artifact_uri=uri)
    (frame,) = stored_frames(harness, uri)
    path = harness.store._live[frame["artifact_id"]].blob.path
    path.chmod(0o600)
    path.write_bytes(path.read_bytes().replace(b"frame 1", b"frame 9"))
    outcome = await call(handler, "image_ocr", artifact_uri=uri)
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code == "integrity_error"
    assert recognized(worker) == [[1]]


@pytest.mark.gate("A-G02")
@pytest.mark.gate("A-G03")
async def test_a_released_frame_is_recognized_again(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(2), "image/gif")
    await call(handler, "image_ocr", artifact_uri=uri)
    first, _ = sorted(stored_frames(harness, uri), key=lambda artifact: artifact["artifact_id"])
    harness.store.release(APP_A, first["artifact_id"])
    again = await call(handler, "image_ocr", artifact_uri=uri)
    assert texts(again) == ["frame 1", "frame 2"]
    assert len(recognized(worker)) == 2
    assert len(recognized(worker)[1]) == 1


@pytest.mark.gate("A-G03")
async def test_concurrent_identical_ocr_recognizes_once(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(2), "image/gif")
    one, two = await asyncio.gather(
        call(handler, "image_ocr", artifact_uri=uri), call(handler, "image_ocr", artifact_uri=uri)
    )
    assert recognized(worker) == [[1, 2]]
    assert one.result == two.result


@pytest.mark.gate("A-G03")
async def test_another_owner_recognizes_its_own(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    data = animated(2)
    await call(handler, "image_ocr", artifact_uri=await image_original(harness, data, "image/gif"))
    theirs = await image_original(harness, data, "image/gif", context=OTHER_USER)
    outcome = await call(handler, "image_ocr", OTHER_USER, artifact_uri=theirs)
    assert texts(outcome) == ["frame 1", "frame 2"]
    assert recognized(worker) == [[1, 2], [1, 2]]


@pytest.mark.gate("A-G03")
async def test_an_answer_from_stored_frames_tells_when_they_were_recognized(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, _ = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(2), "image/gif")
    first = await call(handler, "image_ocr", artifact_uri=uri)
    monkeypatch.setattr(handler._derivations, "_wall", lambda: 4_102_444_800.0)
    again = await call(handler, "image_ocr", artifact_uri=uri)
    assert again.result["processing"]["performed_at"] == first.result["processing"]["performed_at"]


@pytest.mark.gate("A-G03")
async def test_an_answer_from_stored_frames_keeps_the_coverage_description(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, worker = await handler_with(harness, monkeypatch)
    derivations = handler._derivations
    made = derivations.recognized_frames

    async def described(*args: Any, **kwargs: Any) -> Any:
        value = await made(*args, **kwargs)
        if isinstance(value, Issue):
            return value
        result, issues, provider_id = value
        coverage = dataclasses.replace(result.coverage, description="Read at twice its size.")
        return dataclasses.replace(result, coverage=coverage), issues, provider_id

    monkeypatch.setattr(derivations, "recognized_frames", described)
    uri = await image_original(harness, animated(2), "image/gif")
    first = await call(handler, "image_ocr", artifact_uri=uri)
    again = await call(handler, "image_ocr", artifact_uri=uri)
    assert recognized(worker) == [[1, 2]]
    assert first.result["coverage"]["description"] == "Read at twice its size."
    assert again.result["coverage"] == first.result["coverage"]
