"""The ``tesseract`` OCRProvider: what it declares, what it refuses and how it reports recognized text (PC-047)."""

from __future__ import annotations

import copy
import hashlib
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from retrieval_fixtures import Cancel, limits

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import ocr_provider
from grenslan.extraction.replies import Block, Document, HostFailure
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import (
    InputResource,
    LifecycleContext,
    Locator,
    OCRRequest,
    ProviderExecutionContext,
    Region,
    Selection,
    StagedResource,
)

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
PDF_BYTES = b"%PDF-1.7\n"


def create(**ocr: Any) -> ocr_provider.TesseractProvider:
    data = copy.deepcopy(read_config_data(SAMPLE))
    provider: dict[str, Any] = {"family": "ocr", "implementation": "tesseract", "enabled": True, "limits": {}}
    provider["ocr"] = {"model_assisted": False, **ocr}
    data["providers"]["reader"] = provider
    data["routing"]["ocr"] = ["reader"]
    registry = builtin_registry()
    config = validate_provider_config(data, registry.specs())
    created, _ = registry.create("reader", config, resolver=system_resolver)
    assert isinstance(created, ocr_provider.TesseractProvider)
    return created


class Resources:
    async def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        yield PDF_BYTES

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        raise AssertionError("OCR stages nothing")


def execution() -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="reader",
        deadline_monotonic=time.monotonic() + 30,
        limits=limits(),
        budget_handle="budget",
        resource_scope=(),
        resources=Resources(),
        cancellation=Cancel(),
        network_scope_id="none",
        disclosure_scope_id="none",
    )


def request(selection: Selection | None = None, languages: tuple[str, ...] = ()) -> OCRRequest:
    resource = InputResource("res_1", "application/pdf", len(PDF_BYTES), hashlib.sha256(PDF_BYTES).hexdigest(), "pdf")
    return OCRRequest(resource, selection=selection or Selection(pages=(1,)), languages=languages)


@pytest.fixture
def tessdata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "tessdata"
    directory.mkdir()
    for language in ("eng", "osd", "deu"):
        (directory / f"{language}.traineddata").write_bytes(b"x")
    monkeypatch.setattr(ocr_provider, "TESSDATA_DIRECTORIES", (str(directory),))
    return directory


def answering(monkeypatch: pytest.MonkeyPatch, reply: object) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    async def worker(*args: object, **kwargs: object) -> object:
        calls.append(kwargs)
        return reply

    monkeypatch.setattr(ocr_provider, "run_extraction", worker)
    return calls


RECOGNIZED = Document(
    format="pdf",
    metadata={},
    links=(),
    nodes=(),
    columns=(),
    truncated=False,
    blocks=(
        Block(
            "paragraph",
            "Total due 1,250.00",
            page=1,
            region=(72.0, 90.0, 200.0, 18.0),
            source="ocr",
            confidence=0.91,
            uncertain=True,
        ),
    ),
)


def test_it_declares_recognition_for_pdf(tessdata: Path) -> None:
    description = create().describe()
    assert (description.implementation_id, description.family) == ("tesseract", "ocr")
    [declaration] = description.capabilities
    assert declaration.capability == "ocr.recognize"
    assert "pdf" in declaration.formats


async def test_ocr_blocks_are_uncertain_and_scored(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, RECOGNIZED)
    result = await create().recognize(request(), execution())
    assert result.outcome == "completed", result.issues
    assert result.value is not None
    [block] = result.value.blocks
    assert (block.text, block.confidence, block.confidence_method) == (
        "Total due 1,250.00",
        0.91,
        "tesseract-word-mean",
    )
    assert block.locator == Locator(type="page", page=1, region=Region("points", 72.0, 90.0, 200.0, 18.0))
    processing = result.value.processing
    assert (processing.kind, processing.method, processing.implementation_id) == ("ocr", "ocr", "tesseract")
    configuration = dict(processing.material_configuration)
    assert configuration["engine"] == "tesseract"
    assert configuration["languages"] == "eng"
    assert configuration["tesserocr"] == "2.13.0"


async def test_languages_come_from_the_instance_settings(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answering(monkeypatch, RECOGNIZED)
    result = await create(languages=["deu", "eng"]).recognize(request(), execution())
    assert result.outcome == "completed", result.issues
    fields = calls[0]["fields"]
    assert isinstance(fields, dict)
    assert fields["languages"] == ["deu", "eng"]
    assert fields["tessdata"] == str(tessdata)


async def test_a_missing_language_is_refused(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answering(monkeypatch, RECOGNIZED)
    result = await create().recognize(request(languages=("fra", "eng")), execution())
    assert result.outcome == "failed"
    [issue] = result.issues
    assert issue.code == "unsupported_capability"
    assert "fra" in issue.message
    assert calls == []


async def test_a_region_is_passed_in_points(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answering(monkeypatch, RECOGNIZED)
    selection = Selection(pages=(2,), region=Region("points", 10.0, 20.0, 300.0, 40.0))
    result = await create().recognize(request(selection), execution())
    assert result.outcome == "completed", result.issues
    assert calls[0]["pages"] == [2]
    fields = calls[0]["fields"]
    assert isinstance(fields, dict)
    assert fields["region"] == [10.0, 20.0, 300.0, 40.0]


@pytest.mark.parametrize(
    "selection",
    [
        Selection(),
        Selection(pages=(1, 2), region=Region("points", 0.0, 0.0, 10.0, 10.0)),
        Selection(pages=(1,), region=Region("normalized", 0.0, 0.0, 0.5, 0.5)),
    ],
)
async def test_a_selection_without_pages_or_with_a_region_off_one_page_is_refused(
    tessdata: Path, monkeypatch: pytest.MonkeyPatch, selection: Selection
) -> None:
    answering(monkeypatch, RECOGNIZED)
    result = await create().recognize(request(selection), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "invalid_request"


async def test_native_text_from_the_worker_is_refused(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    native = Document(
        format="pdf",
        metadata={},
        blocks=(Block("paragraph", "own text", page=1),),
        links=(),
        nodes=(),
        columns=(),
        truncated=False,
    )
    answering(monkeypatch, native)
    result = await create().recognize(request(), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "extraction_failed"


async def test_recognized_text_without_a_confidence_is_refused(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    unscored = Document(
        format="pdf",
        metadata={},
        blocks=(Block("paragraph", "read text", page=1, source="ocr", uncertain=True),),
        links=(),
        nodes=(),
        columns=(),
        truncated=False,
    )
    answering(monkeypatch, unscored)
    result = await create().recognize(request(), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "extraction_failed"


async def test_a_worker_failure_is_reported(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, HostFailure("malformed", "the PDF's page tree could not be read"))
    result = await create().recognize(request(), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "extraction_failed"


async def test_it_is_unavailable_without_tesseract_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr_provider, "TESSDATA_DIRECTORIES", (str(tmp_path / "absent"),))

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(ocr_provider, "confinement_problem", confined)
    context = LifecycleContext(provider_id="reader", deadline_monotonic=time.monotonic() + 5, cancellation=Cancel())
    result = await create().initialize(context)
    assert result.outcome == "failed"
    assert "eng" in result.issues[0].message


def image_request(selection: Selection | None, format: str = "png") -> OCRRequest:
    resource = InputResource("res_1", f"image/{format}", 10, hashlib.sha256(b"").hexdigest(), format)  # type: ignore[arg-type]
    return OCRRequest(resource, selection=selection)


async def test_image_ocr_requires_frames(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answering(monkeypatch, RECOGNIZED)
    result = await create().recognize(image_request(None), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "invalid_request"
    assert "frames" in result.issues[0].message
    assert calls == []


async def test_points_region_refused_for_images(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, RECOGNIZED)
    selection = Selection(frames=(1,), region=Region("points", 0.0, 0.0, 10.0, 10.0))
    result = await create().recognize(image_request(selection), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == "invalid_request"


async def test_image_frames_and_region_reach_the_worker(tessdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    framed = Document(
        format="gif",
        metadata={},
        links=(),
        nodes=(),
        columns=(),
        truncated=False,
        blocks=(Block("paragraph", "Gate 4", page=2, region=(5.0, 6.0, 50.0, 12.0), source="ocr", confidence=0.8),),
        notes=("a note",),
    )
    calls = answering(monkeypatch, framed)
    selection = Selection(frames=(2,), region=Region("normalized", 0.0, 0.0, 0.5, 1.0))
    result = await create().recognize(image_request(selection, "gif"), execution())
    assert result.outcome == "completed", result.issues
    assert result.value is not None
    fields = calls[0]["fields"]
    assert isinstance(fields, dict)
    assert (fields["frames"], fields["region"]) == ([2], ["normalized", 0.0, 0.0, 0.5, 1.0])
    [block] = result.value.blocks
    assert block.locator == Locator(type="frame", frame=2, region=Region("pixels", 5.0, 6.0, 50.0, 12.0))
    assert [(issue.code, issue.message) for issue in result.issues] == [("unsupported_capability", "a note")]


def test_it_declares_recognition_for_images(tessdata: Path) -> None:
    [declaration] = create().describe().capabilities
    assert declaration.formats == ("pdf", "png", "jpeg", "webp", "tiff", "gif", "svg")
