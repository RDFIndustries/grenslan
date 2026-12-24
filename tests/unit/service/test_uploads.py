"""Upload ingest: stage, detect in a confined worker, then commit or keep nothing (TC-033, D-G06)."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, NO_FETCH, WALL, Harness, _validator, assert_valid, invocation, make_harness

from grenslan.extraction.replies import Detected, HostFailure
from grenslan.extraction.worker import ExtractionFailed, ExtractionUnavailable
from grenslan.service.profiles import PERMISSION_NAMES, PROFILES, UPLOAD_PERMISSION
from grenslan.service.uploads import UploadAnswer, Uploads, UploadSettings

pytestmark = pytest.mark.gate("D-G06")

UPLOAD_RESULT = _validator("UploadResult")


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


class Detector:
    """A stand-in for the confined detection worker: one answer, every call recorded."""

    def __init__(self, answer: Detected | HostFailure | Exception) -> None:
        self.answer = answer
        self.calls: list[tuple[bytes, str]] = []

    async def __call__(self, data: bytes, media_type: str, **kwargs: Any) -> Detected | HostFailure:
        self.calls.append((data, media_type))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


async def body(pieces: Iterable[bytes]) -> AsyncIterator[bytes]:
    for piece in pieces:
        yield piece


def uploads(h: Harness, detector: Detector, **settings: int) -> Uploads:
    return Uploads(h.store, UploadSettings(**settings), detect=detector, wall=lambda: WALL)


async def ingest(
    service: Uploads,
    data: bytes = b"a,b\n1,2\n",
    *,
    label: str | None = "data.csv",
    content_length: int | None = None,
    context: Any = APP_A,
) -> UploadAnswer:
    answer = await service.ingest(invocation(context), body([data]), raw_label=label, content_length=content_length)
    assert_valid(UPLOAD_RESULT, answer.body)
    return answer


def stored(h: Harness) -> list[Path]:
    return [path for path in h.directory.iterdir() if path.is_file()]


def issue_codes(answer: UploadAnswer) -> list[str]:
    return [issue["code"] for issue in answer.body["issues"]]


async def test_ingest_publishes_only_after_detection(harness: Harness) -> None:
    detector = Detector(Detected("csv"))
    answer = await ingest(uploads(harness, detector))
    assert answer.status_code == 201
    assert detector.calls == [(b"a,b\n1,2\n", "text/csv")]
    artifact, capture = answer.body["artifact"], answer.body["capture"]
    assert artifact["media_type"] == "text/csv"
    assert artifact["representation"] == "original"
    assert capture["origin"] == "supplied"
    assert capture["supplied_label"] == "data.csv"
    assert capture["captured_at"] == "2027-01-15T08:00:00Z"
    assert harness.store.describe(APP_A, artifact["artifact_id"]).artifact == artifact


async def test_label_chooses_csv_and_records_the_condition(harness: Harness) -> None:
    answer = await ingest(uploads(harness, Detector(Detected("csv"))))
    assert answer.body["capture"]["retrieval_conditions"] == ["format_from_label"]
    assert answer.body["capture"]["media_type"] == "text/csv"


async def test_without_a_label_text_is_plain(harness: Harness) -> None:
    detector = Detector(Detected("text"))
    answer = await ingest(uploads(harness, detector), b"words", label=None)
    assert detector.calls[0][1] == "text/plain"
    assert answer.body["artifact"]["media_type"] == "text/plain"
    assert "retrieval_conditions" not in answer.body["capture"]
    assert "supplied_label" not in answer.body["capture"]


async def test_an_html_body_named_csv_is_html(harness: Harness) -> None:
    answer = await ingest(uploads(harness, Detector(Detected("html"))), b"<html><p>x</p></html>")
    assert answer.body["artifact"]["media_type"] == "text/html"
    # The capture keeps what the label declared, so the disagreement stays visible.
    assert answer.body["capture"]["media_type"] == "text/csv"


async def test_a_binary_format_gets_its_own_media_type(harness: Harness) -> None:
    answer = await ingest(uploads(harness, Detector(Detected("pdf"))), b"%PDF-1.7 ...", label="report.pdf")
    assert answer.body["artifact"]["media_type"] == "application/pdf"
    assert answer.body["capture"]["media_type"] == "application/pdf"


async def test_detection_sees_only_the_prefix_unless_the_content_is_an_archive(harness: Harness) -> None:
    detector = Detector(Detected("text"))
    service = uploads(harness, detector, max_bytes=1 << 20)
    await ingest(service, b"x" * 200_000, label=None)
    await ingest(service, b"PK\x03\x04" + b"x" * 200_000, label=None)
    assert [len(data) for data, _ in detector.calls] == [65536, 200_004]


async def test_an_unsupported_upload_is_415_and_leaves_nothing(harness: Harness) -> None:
    answer = await ingest(uploads(harness, Detector(HostFailure("unsupported", "no"))), b"\x7fELF")
    assert answer.status_code == 415
    assert issue_codes(answer) == ["unsupported_capability"]
    assert stored(harness) == []
    assert harness.budget.used == 0


async def test_content_length_over_max_is_413_before_reading(harness: Harness) -> None:
    detector = Detector(Detected("csv"))
    read = False

    async def never() -> AsyncIterator[bytes]:
        nonlocal read
        read = True
        yield b"x"

    answer = await uploads(harness, detector, max_bytes=10).ingest(
        invocation(), never(), raw_label=None, content_length=11
    )
    assert answer.status_code == 413
    assert issue_codes(answer) == ["resource_limit"]
    assert not read


async def test_a_streamed_body_over_max_is_413_and_leaves_nothing(harness: Harness) -> None:
    answer = await ingest(uploads(harness, Detector(Detected("csv")), max_bytes=4), b"a,b\n1,2\n")
    assert answer.status_code == 413
    assert stored(harness) == []
    assert harness.budget.used == 0


async def test_an_interrupted_upload_leaves_nothing(harness: Harness) -> None:
    async def dropped() -> AsyncIterator[bytes]:
        yield b"a,b\n"
        raise ConnectionResetError

    with pytest.raises(ConnectionResetError):
        await uploads(harness, Detector(Detected("csv"))).ingest(
            invocation(), dropped(), raw_label=None, content_length=None
        )
    assert stored(harness) == []
    assert harness.budget.used == 0


async def test_cancellation_during_detection_leaves_nothing(harness: Harness) -> None:
    import anyio

    class Slow(Detector):
        async def __call__(self, data: bytes, media_type: str, **kwargs: Any) -> Detected | HostFailure:
            await anyio.sleep(10)
            raise AssertionError("not reached")

    service = uploads(harness, Slow(Detected("csv")))
    with anyio.move_on_after(0.2):
        await service.ingest(invocation(), body([b"a,b\n"]), raw_label=None, content_length=None)
    assert stored(harness) == []
    assert harness.budget.used == 0


async def test_unconfinable_detection_is_503(harness: Harness) -> None:
    answer = await ingest(uploads(harness, Detector(ExtractionUnavailable("no namespaces"))))
    assert answer.status_code == 503
    assert issue_codes(answer) == ["provider_unavailable"]
    assert stored(harness) == []


async def test_an_unconfined_host_refuses_before_reading(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    from grenslan.service import uploads as module

    async def unconfined(*args: object) -> str:
        return "the parser worker could not be confined on this host"

    monkeypatch.setattr(module, "confinement_problem", unconfined)
    service = uploads(harness, Detector(Detected("csv")))
    await service.initialize(time.monotonic() + 5)
    read = False

    async def never() -> AsyncIterator[bytes]:
        nonlocal read
        read = True
        yield b"x"

    answer = await service.ingest(invocation(), never(), raw_label=None, content_length=None)
    assert answer.status_code == 503
    assert not read


async def test_a_detection_that_runs_out_of_time_or_memory_keeps_nothing(harness: Harness) -> None:
    for failure, status in (
        (ExtractionFailed("timeout", "slow"), 413),
        (ExtractionFailed("resource_limit", "big"), 413),
    ):
        answer = await ingest(uploads(harness, Detector(failure)))
        assert answer.status_code == status
        assert issue_codes(answer) == ["resource_limit"]
    assert stored(harness) == []


async def test_a_context_that_cannot_fetch_is_refused_and_keeps_nothing(harness: Harness) -> None:
    answer = await ingest(uploads(harness, Detector(Detected("csv"))), context=NO_FETCH)
    assert answer.status_code == 403
    assert issue_codes(answer) == ["access_restricted"]
    assert stored(harness) == []


def test_uploads_section_defaults() -> None:
    settings = UploadSettings.from_service({})
    assert settings == UploadSettings(
        max_bytes=104_857_600,
        stall_ms=30_000,
        detect_memory_bytes=268_435_456,
        detect_timeout_ms=10_000,
        max_concurrent_detections=2,
    )
    assert UploadSettings.from_service({"uploads": {"max_bytes": 5}}).max_bytes == 5


def test_upload_is_a_permission_not_a_tool() -> None:
    assert UPLOAD_PERMISSION == "upload"
    assert UPLOAD_PERMISSION in PERMISSION_NAMES
    assert UPLOAD_PERMISSION in PROFILES["advanced"]
    assert UPLOAD_PERMISSION in PROFILES["full"]
    assert UPLOAD_PERMISSION not in PROFILES["technical"]


async def test_an_upload_canceled_before_it_is_kept_leaves_nothing(harness: Harness) -> None:
    from grenslan.service.execution import CancelReason

    class Cancelling(Detector):
        async def __call__(self, data: bytes, media_type: str, **kwargs: Any) -> Detected | HostFailure:
            kwargs["cancellation"].cancel(CancelReason.DISCONNECTED)
            return Detected("csv")

    answer = await ingest(uploads(harness, Cancelling(Detected("csv"))))
    assert issue_codes(answer) == ["cancelled"]
    assert stored(harness) == []
    assert harness.budget.used == 0


async def test_a_json_start_keeps_the_declared_text_type(harness: Harness) -> None:
    """Detection sees only a JSON start, so the parser, not the upload, decides whether the content is JSON."""
    service = uploads(harness, Detector(Detected("json")))
    unlabeled = await ingest(service, b"[general]\nname = demo\n", label=None)
    assert unlabeled.status_code == 201
    assert unlabeled.body["artifact"]["media_type"] == "text/plain"
    labeled = await ingest(service, b"[a],b\n1,2\n", label="data.csv")
    assert labeled.body["artifact"]["media_type"] == "text/csv"


async def test_detection_input_is_read_only_while_a_detection_slot_is_held(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio

    from grenslan.service import uploads as uploads_module

    reads: list[int] = []
    read = uploads_module._detection_input

    def counted(staged: Any) -> bytes:
        reads.append(staged.size)
        return read(staged)

    monkeypatch.setattr(uploads_module, "_detection_input", counted)
    release = anyio.Event()

    class Held(Detector):
        async def __call__(self, data: bytes, media_type: str, **kwargs: Any) -> Detected | HostFailure:
            await release.wait()
            return await super().__call__(data, media_type, **kwargs)

    service = uploads(harness, Held(Detected("text")), max_concurrent_detections=1)
    async with anyio.create_task_group() as group:
        group.start_soon(
            ingest,
            service,
            b"one",
        )
        group.start_soon(ingest, service, b"two")
        await anyio.sleep(0.2)
        assert len(reads) == 1
        release.set()
    assert len(reads) == 2


async def test_a_crashed_detection_is_a_retryable_503(harness: Harness) -> None:
    for failure in (ExtractionFailed("crashed", "gone"), ExtractionFailed("protocol", "odd")):
        answer = await ingest(uploads(harness, Detector(failure)))
        assert answer.status_code == 503
        assert issue_codes(answer) == ["provider_unavailable"]
        assert answer.body["issues"][0]["retryable"] is True
    assert stored(harness) == []


async def test_a_stored_originals_format_is_detected_once(harness: Harness) -> None:
    detector = Detector(Detected("pdf"))
    service = uploads(harness, detector)
    answer = await ingest(service, b"%PDF-1.7 ...", label="report.pdf")
    artifact_id = answer.body["artifact"]["artifact_id"]
    for _ in range(3):
        assert await service.detect_artifact(invocation(), artifact_id, "application/pdf") == "pdf"
    assert len(detector.calls) == 1
