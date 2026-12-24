"""Model-assisted OCR: an OCR instance that asks an intelligence instance to read a frame or page (TC-057, PC-063).

Conventional OCR is the default. A model-assisted instance is used only when the call opts in, the caller holds
the intelligence permission and the intelligence instance may be sent the image; otherwise conventional OCR
answers with the reason. Its blocks are uncertain, carry no confidence and name the requested frame or page.
"""

from __future__ import annotations

import base64
import dataclasses
import io
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from artifact_support import APP_A, Harness, make_harness
from document_support import Detector, call, core, provider_data, started, upload
from image_support import LIMIT, detect, image_original
from in_process_worker import in_process
from pdf_support import PdfWorker, recognize_with
from PIL import Image
from test_image_ocr import FrameWorker, still

from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import families, ocr_provider
from grenslan.extraction.replies import Detected
from grenslan.intelligence import model_ocr
from grenslan.providers.builtin import builtin_registry
from grenslan.service import recheck
from grenslan.service.continuations import ContinuationStore
from grenslan.service.document_tools import DocumentReadHandler
from grenslan.service.image_tools import ImageOcrHandler
from grenslan.service.intelligence import Interpreter
from grenslan.service.profiles import profile_tools
from grenslan.service.quotation_tool import QuotationVerifyHandler
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

from intelligence_fixtures import add_intelligence, disclosure
from model_fixtures import ModelServer, Reply, model_server

pytestmark = pytest.mark.gate("A-G06", "A-G08")

MODEL_OCR = {
    "family": "ocr",
    "implementation": "model-ocr",
    "enabled": True,
    "limits": {},
    "ocr": {"model_assisted": True, "intelligence_provider": "model-a"},
}
TESSERACT = {
    "family": "ocr",
    "implementation": "tesseract",
    "enabled": True,
    "limits": {},
    "ocr": {"model_assisted": False, "languages": ["eng"]},
}


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.fixture
def server() -> Iterator[ModelServer]:
    with model_server("ollama") as running:
        yield running


def holder(*, intelligence: bool = True) -> Any:
    extra = {"image_ocr", "document_read", "quotation_verify"} | ({"intelligence"} if intelligence else set())
    return dataclasses.replace(APP_A, permissions=APP_A.permissions | extra)


async def confined(*args: object) -> None:
    return None


async def configured(monkeypatch: pytest.MonkeyPatch, server: ModelServer, *, pdf: bool, **kw: Any) -> tuple[Any, Any]:
    """Started providers and their configuration: a content processor, ``reader`` (Tesseract) and ``model-ocr-1``
    (routed first, so only the opt-in rule keeps it out), the latter reading through the intelligence ``model-a``."""
    monkeypatch.setattr(model_ocr, "confinement_problem", confined)
    data = provider_data(pdf=pdf, max_input_bytes=LIMIT, max_output_bytes=LIMIT, max_memory_bytes=1 << 30)
    if not pdf:
        data["providers"]["image"] = {"family": "content", "implementation": "image", "enabled": True, "limits": {}}
        data["routing"]["content"] = [*data["routing"]["content"], "image"]
    add_intelligence(data, {"model-a": (server, "ollama")}, **kw)
    data["providers"]["reader"] = TESSERACT
    data["providers"]["model-ocr-1"] = MODEL_OCR
    data["routing"]["ocr"] = ["model-ocr-1", "reader"]
    providing = await started(data)
    return providing, validate_provider_config(data, builtin_registry().specs())


async def image_ocr(h: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer, **kw: Any) -> ImageOcrHandler:
    monkeypatch.setattr(families, "run_extraction", in_process)
    monkeypatch.setattr(recheck, "run_extraction", in_process)
    monkeypatch.setattr(model_ocr, "run_extraction", in_process)
    monkeypatch.setattr(ocr_provider, "run_extraction", FrameWorker())
    recognize_engine(monkeypatch)
    providing, config = await configured(monkeypatch, server, pdf=False, **kw)
    derivations = Derivations(h.store, providing)
    uploads = Uploads(h.store, UploadSettings(max_bytes=LIMIT), detect=detect)
    interpreter = Interpreter(providing, config, profile=profile_tools("full"))
    continuations = ContinuationStore(lifetime_seconds=900.0, clock=h.clock)
    return ImageOcrHandler(
        core(h, providing, derivations), derivations, uploads, continuations, interpreter=interpreter
    )


def recognize_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr_provider, "_engine_version", lambda: "5.5.4")
    monkeypatch.setattr(ocr_provider, "missing_languages", lambda languages, *rest: [])
    monkeypatch.setattr(ocr_provider, "tessdata_directory", lambda languages, *rest: Path("/tessdata"))


def codes(outcome: Any) -> list[str]:
    return [issue.code.value for issue in outcome.issues]


async def test_without_opting_in_the_model_is_never_asked(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await image_ocr(harness, monkeypatch, server)
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", holder(), artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    assert [block["text"] for block in outcome.result["blocks"]] == ["frame 1"]
    assert "model_assisted" not in outcome.result["processing"]
    assert server.chats == []


async def test_opting_in_reads_the_image_with_the_model(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await image_ocr(harness, monkeypatch, server)
    server.script(Reply.text("NORTH GATE\n\nOpen 9 to 5"))
    uri = await image_original(harness, still(), "image/png")
    region = {"coordinate_space": "pixels", "x": 0, "y": 0, "width": 10, "height": 10}
    outcome = await call(handler, "image_ocr", holder(), artifact_uri=uri, allow_model_assisted=True,
                         selection={"region": region})  # fmt: skip
    assert outcome.status.value == "completed", outcome.issues
    blocks = outcome.result["blocks"]
    assert [block["text"] for block in blocks] == ["NORTH GATE", "Open 9 to 5"]
    processing = outcome.result["processing"]
    assert (processing["kind"], processing["model_assisted"], processing["provider"]) == ("ocr", True, "model-ocr-1")
    for block in blocks:
        assert "confidence" not in block
        assert block["locator"]["type"] == "region"
        assert block["locator"]["region"]["width"] == 10.0
    (body,) = server.chat_bodies()
    assert len(body["messages"][1]["images"]) == 1


async def test_opting_in_without_the_permission_answers_conventional_ocr(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await image_ocr(harness, monkeypatch, server)
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", holder(intelligence=False), artifact_uri=uri,
                         allow_model_assisted=True)  # fmt: skip
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["access_restricted"]
    assert [block["text"] for block in outcome.result["blocks"]] == ["frame 1"]
    assert server.chats == []


async def test_a_scope_without_images_answers_conventional_ocr(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await image_ocr(harness, monkeypatch, server, scopes={"model-a": disclosure(allow_images=False)})
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", holder(), artifact_uri=uri, allow_model_assisted=True)
    assert codes(outcome) == ["access_restricted"]
    assert [block["text"] for block in outcome.result["blocks"]] == ["frame 1"]
    assert server.chats == []


async def test_a_model_that_is_down_leaves_conventional_ocr(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    server.healthy = False
    handler = await image_ocr(harness, monkeypatch, server)
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", holder(), artifact_uri=uri, allow_model_assisted=True)
    assert codes(outcome) == ["provider_unavailable"]
    assert [block["text"] for block in outcome.result["blocks"]] == ["frame 1"]


async def test_a_model_failing_mid_call_leaves_conventional_ocr(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await image_ocr(harness, monkeypatch, server)
    server.script(Reply.status_only(503))
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", holder(), artifact_uri=uri, allow_model_assisted=True)
    assert codes(outcome) == ["provider_unavailable"]
    assert [block["text"] for block in outcome.result["blocks"]] == ["frame 1"]
    assert len(server.chats) == 1


async def test_naming_a_model_instance_without_opting_in_is_refused(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await image_ocr(harness, monkeypatch, server)
    uri = await image_original(harness, still(), "image/png")
    outcome = await call(handler, "image_ocr", holder(), artifact_uri=uri, provider="model-ocr-1")
    assert outcome.status.value == "failed"
    assert codes(outcome) == ["invalid_request"]
    assert server.chats == []


async def pdf_tools(
    h: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> tuple[DocumentReadHandler, QuotationVerifyHandler, str]:
    worker = PdfWorker(2, kinds={1: "scanned", 2: "scanned"})
    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", worker)
    monkeypatch.setattr(model_ocr, "run_extraction", worker)
    recognize_with(monkeypatch, worker)
    providing, config = await configured(monkeypatch, server, pdf=True)
    derivations = Derivations(h.store, providing)
    shared = core(h, providing, derivations)
    uploads = Uploads(h.store, UploadSettings(), detect=Detector(Detected("pdf")))
    interpreter = Interpreter(providing, config, profile=profile_tools("full"))
    read = DocumentReadHandler(shared, derivations, uploads, interpreter=interpreter)
    verify = QuotationVerifyHandler(shared, derivations, uploads)
    uri = await upload(h, b"%PDF-1.7 stand-in", label="scan.pdf", media_type="application/pdf")
    return read, verify, uri


async def test_document_pages_are_read_by_the_named_model_instance(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    read, _, uri = await pdf_tools(harness, monkeypatch, server)
    server.script(Reply.text("Gauge reads 40 kPa"), Reply.text("Valve closed"))
    outcome = await call(read, "document_read", holder(), artifact_uri=uri, method="ocr", selection={"pages": [1, 2]},
                         allow_model_assisted_ocr=True, ocr_provider="model-ocr-1")  # fmt: skip
    assert outcome.status.value == "completed", outcome.issues
    content = outcome.result["content"]
    assert [item["text"] for item in content] == ["Gauge reads 40 kPa", "Valve closed"]
    assert [item["locator"]["page"] for item in content] == [1, 2]
    for item in content:
        assert item["uncertain"] is True
        assert "confidence" not in item
        assert item["processing"]["model_assisted"] is True
        assert item["processing"]["provider"] == "model-ocr-1"
    assert len(server.chats) == 2


async def test_document_ocr_without_opting_in_uses_conventional_ocr(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    read, _, uri = await pdf_tools(harness, monkeypatch, server)
    outcome = await call(read, "document_read", holder(), artifact_uri=uri, method="ocr", selection={"pages": [1]})
    assert outcome.status.value == "completed", outcome.issues
    assert "model_assisted" not in outcome.result["content"][0]["processing"]
    assert server.chats == []


async def test_a_quotation_of_model_read_text_is_inconclusive(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    read, verify, uri = await pdf_tools(harness, monkeypatch, server)
    server.script(Reply.text("Gauge reads 40 kPa"))
    first = await call(read, "document_read", holder(), artifact_uri=uri, method="ocr", selection={"pages": [1]},
                       allow_model_assisted_ocr=True)  # fmt: skip
    assert first.result["content"][0]["text"] == "Gauge reads 40 kPa"
    outcome = await call(verify, "quotation_verify", holder(), artifact_uri=uri, quotation="Gauge reads 40 kPa",
                         selection={"pages": [1]})  # fmt: skip
    assert outcome.result["finding"] == "inconclusive"


async def test_document_ocr_opted_in_without_the_permission_is_conventional(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    read, _, uri = await pdf_tools(harness, monkeypatch, server)
    outcome = await call(read, "document_read", holder(intelligence=False), artifact_uri=uri, method="ocr",
                         selection={"pages": [1]}, allow_model_assisted_ocr=True)  # fmt: skip
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["access_restricted"]
    assert "model_assisted" not in outcome.result["content"][0]["processing"]
    assert server.chats == []


async def test_document_ocr_naming_a_model_instance_without_opting_in_is_refused(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    read, _, uri = await pdf_tools(harness, monkeypatch, server)
    outcome = await call(read, "document_read", holder(), artifact_uri=uri, method="ocr", selection={"pages": [1]},
                         ocr_provider="model-ocr-1")  # fmt: skip
    assert outcome.status.value == "failed"
    assert codes(outcome) == ["invalid_request"]
    assert server.chats == []


async def test_text_a_model_read_is_not_sent_to_a_model_again(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    read, _, uri = await pdf_tools(harness, monkeypatch, server)
    server.script(Reply.text("Gauge reads 40 kPa"))
    outcome = await call(read, "document_read", holder(), artifact_uri=uri, method="ocr", selection={"pages": [1]},
                         allow_model_assisted_ocr=True, interpretation={"capability": "summarization"})  # fmt: skip
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["unsupported_capability"]
    assert [item["text"] for item in outcome.result["content"]] == ["Gauge reads 40 kPa"]
    assert outcome.result["content"][0]["processing"]["model_assisted"] is True
    assert len(server.chats) == 1


async def test_a_region_sent_to_the_model_stays_within_its_pixel_limit(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await image_ocr(harness, monkeypatch, server, limits={"model-a": {"max_pixels": 100}})
    server.script(Reply.text("NORTH GATE"))
    uri = await image_original(harness, still(), "image/png")
    region = {"coordinate_space": "pixels", "x": 0, "y": 0, "width": 20, "height": 20}
    outcome = await call(handler, "image_ocr", holder(), artifact_uri=uri, allow_model_assisted=True,
                         selection={"region": region})  # fmt: skip
    assert outcome.status.value == "completed", outcome.issues
    (body,) = server.chat_bodies()
    sent = Image.open(io.BytesIO(base64.b64decode(body["messages"][1]["images"][0])))
    assert sent.width * sent.height <= 100
    assert outcome.result["blocks"][0]["locator"]["region"]["width"] == 20.0


async def test_model_ocr_and_interpretation_share_the_models_concurrency(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    from grenslan.service.intelligence import Material

    limits = {"model-a": {"timeout_ms": 5000, "max_concurrency": 1}}
    handler = await image_ocr(harness, monkeypatch, server, limits=limits)
    server.default = Reply.slow(0.3, Reply.text("NORTH GATE"))
    uri = await image_original(harness, still(), "image/png")
    interpreter = handler._interpreter
    assert interpreter is not None
    reading: list[Any] = []

    async def interpret() -> None:
        invocation = dataclasses.replace(await_invocation(), context=holder())
        reading.append(await interpreter.interpret(invocation, "summarization", Material(text="Open 9 to 5"),
                                                   prompt=None, target_language=None, provider=None,
                                                   deadline=time.monotonic() + 5))  # fmt: skip

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(interpret)
        ocr = await call(handler, "image_ocr", holder(), artifact_uri=uri, allow_model_assisted=True)
    assert ocr.status.value == "completed", ocr.issues
    assert reading[0].passage is not None
    assert len(server.chats) == 2
    assert server.max_in_flight == 1


def await_invocation() -> Any:
    from grenslan.service.dispatch import Invocation

    return Invocation(request_id="req-shared", tool="image_ocr", arguments={}, context=holder())
