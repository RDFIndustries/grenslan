"""PDF pages recognized by the ``tesseract`` OCR provider, through the real parser code run in this process
(D-G03, D-G05, T-405, T-456)."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from artifact_support import Harness, make_harness
from document_support import Detector, call, core, provider_data, upload
from pdf_fixtures import MIXED_NATIVE, SCANNED_TEXT, mixed, scanned
from PIL import Image

from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import families, ocr_provider
from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import Detected, parse_frame
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.service.document_tools import DocumentReadHandler
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

pytest.importorskip("tesserocr")

LIMIT = 8 << 20


async def in_process(media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Any:
    """The worker's own request handling, run in this process in place of a confined worker."""
    limits = kwargs["limits"]
    header: dict[str, Any] = {
        **(kwargs.get("fields") or {}),
        "operation": kwargs.get("operation", "parse"),
        "media_type": media_type,
        "max_items": limits.items,
        "max_recursion": limits.recursion,
        "max_output": limits.output_bytes,
        "max_pixels": limits.pixels,
        "max_expansion": limits.expansion_bytes,
    }
    if format is not None:
        header["format"] = format
    if kwargs.get("pages") is not None:
        header["pages"] = list(kwargs["pages"])
    if kwargs.get("method") is not None:
        header["method"] = kwargs["method"]
    reply, attachments = handle(header, body)
    return parse_frame(encode_reply(reply, attachments), max_items=limits.items)


def mixed_kind() -> bytes:
    """One page with a native paragraph above a picture covering most of the page."""
    document = pymupdf.open()
    page = document.new_page()
    page.insert_textbox(pymupdf.Rect(72, 40, 540, 120), MIXED_NATIVE, fontsize=12, fontname="helv")
    picture = io.BytesIO()
    Image.new("RGB", (400, 400), (255, 255, 255)).save(picture, format="PNG")
    page.insert_image(pymupdf.Rect(40, 140, 570, 780), stream=picture.getvalue())
    return bytes(document.tobytes())


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


async def reader(h: Harness, monkeypatch: pytest.MonkeyPatch, *, tesseract: bool) -> DocumentReadHandler:
    monkeypatch.setattr(families, "run_extraction", in_process)
    monkeypatch.setattr(ocr_provider, "run_extraction", in_process)
    data = provider_data(pdf=True, max_input_bytes=LIMIT, max_output_bytes=LIMIT, max_memory_bytes=1 << 30)
    if tesseract:
        data["providers"]["reader"] = {
            "family": "ocr",
            "implementation": "tesseract",
            "enabled": True,
            "limits": {},
            "ocr": {"model_assisted": False, "languages": ["eng"]},
        }
        data["routing"]["ocr"] = ["reader"]
    registry = builtin_registry()
    providing = await ProviderSet.start(
        validate_provider_config(data, registry.specs()), registry, resolver=system_resolver
    )
    derivations = Derivations(h.store, providing)
    documents = Uploads(h.store, UploadSettings(max_bytes=LIMIT), detect=Detector(Detected("pdf")))
    return DocumentReadHandler(core(h, providing, derivations), derivations, documents)


def words(text: str) -> set[str]:
    return {word.strip(".,").lower() for word in text.split() if len(word) > 3}


def recognized(outcome: Any) -> str:
    return " ".join(item["text"] for item in outcome.result["content"] if item["processing"]["kind"] == "ocr")


async def test_the_ocr_method_recognizes_a_scanned_page(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    read = await reader(harness, monkeypatch, tesseract=True)
    uri = await upload(harness, scanned(), label="scan.pdf", media_type="application/pdf")
    outcome = await call(read, "document_read", artifact_uri=uri, method="ocr", selection={"pages": [1]})
    assert outcome.status == "completed", outcome.issues
    assert len(words(recognized(outcome)) & words(SCANNED_TEXT)) >= len(words(SCANNED_TEXT)) * 0.8
    item = outcome.result["content"][0]
    assert item["processing"]["provider"] == "reader"
    assert item.get("uncertain") is True


async def test_auto_recognizes_a_scanned_page_without_layout(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    read = await reader(harness, monkeypatch, tesseract=True)
    uri = await upload(harness, mixed(), label="mixed.pdf", media_type="application/pdf")
    outcome = await call(read, "document_read", artifact_uri=uri, selection={"pages": [1, 2]})
    assert outcome.status == "completed", outcome.issues
    by_page = {item["locator"]["page"]: item["processing"]["kind"] for item in outcome.result["content"]}
    assert by_page == {1: "deterministic", 2: "ocr"}
    assert words(SCANNED_TEXT) & words(recognized(outcome))


async def test_ocr_provider_names_the_instance(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    read = await reader(harness, monkeypatch, tesseract=True)
    uri = await upload(harness, scanned(), label="scan.pdf", media_type="application/pdf")
    named = await call(
        read, "document_read", artifact_uri=uri, method="ocr", ocr_provider="reader", selection={"pages": [1]}
    )
    assert named.status == "completed", named.issues
    unknown = await call(
        read, "document_read", artifact_uri=uri, method="ocr", ocr_provider="other", selection={"pages": [1]}
    )
    assert unknown.status == "failed"
    assert [issue.code.value for issue in unknown.issues] == ["unsupported_capability"]


async def test_without_ocr_a_scanned_page_reports_its_text_unread(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = await reader(harness, monkeypatch, tesseract=False)
    uri = await upload(harness, mixed(), label="mixed.pdf", media_type="application/pdf")
    outcome = await call(read, "document_read", artifact_uri=uri, selection={"pages": [1, 2]})
    assert outcome.status == "partial"
    assert "provider_unavailable" in [issue.code.value for issue in outcome.issues]
    assert words(MIXED_NATIVE) <= words(" ".join(item["text"] for item in outcome.result["content"]))
    explicit = await call(read, "document_read", artifact_uri=uri, method="ocr", selection={"pages": [2]})
    assert explicit.status == "failed"
    assert [issue.code.value for issue in explicit.issues] == ["unsupported_capability"]


async def test_auto_keeps_a_mixed_pages_native_text(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    read = await reader(harness, monkeypatch, tesseract=True)
    uri = await upload(harness, mixed_kind(), label="figure.pdf", media_type="application/pdf")
    outcome = await call(read, "document_read", artifact_uri=uri, selection={"pages": [1]})
    text = " ".join(item["text"] for item in outcome.result["content"])
    assert words(MIXED_NATIVE) <= words(text)
    native = [item for item in outcome.result["content"] if item["processing"]["kind"] == "deterministic"]
    assert native
    assert not any(item.get("uncertain") for item in native)
