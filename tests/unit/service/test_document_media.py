"""``document_media`` over PDF: embedded images, each once, checked before they are published (TC-030)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import OTHER_USER, Harness, make_harness
from document_support import Detector, call, core, provider_data, upload
from pdf_support import PdfWorker, checking

from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import families
from grenslan.extraction.replies import Detected
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.service import recheck
from grenslan.service.document_tools import DocumentMediaHandler
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

EMBEDDED = ((1, "PNG", 8), (1, "JPEG", 8), (2, "PNG", 4000), (3, "PNG", 8))


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


async def setup(
    h: Harness, monkeypatch: pytest.MonkeyPatch, worker: PdfWorker, **limits: int
) -> tuple[DocumentMediaHandler, str]:
    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", worker)
    monkeypatch.setattr(recheck, "run_extraction", checking)
    data = provider_data(pdf=True)
    data["providers"]["pdf"]["limits"] = {"max_pixels": 1_000_000, **limits}
    registry = builtin_registry()
    config = validate_provider_config(data, registry.specs())
    providing = await ProviderSet.start(config, registry, resolver=system_resolver)
    derivations = Derivations(h.store, providing)
    uploads = Uploads(h.store, UploadSettings(), detect=Detector(Detected("pdf")))
    handler = DocumentMediaHandler(core(h, providing, derivations), derivations, uploads)
    uri = await upload(h, b"%PDF-1.7 stand-in", label="report.pdf", media_type="application/pdf")
    return handler, uri


def codes(outcome: Any) -> list[str]:
    return [issue.code.value for issue in outcome.issues]


async def media(handler: DocumentMediaHandler, uri: str, context: Any = None, **arguments: Any) -> Any:
    if context is None:
        return await call(handler, "document_media", artifact_uri=uri, **arguments)
    return await call(handler, "document_media", context, artifact_uri=uri, **arguments)


async def test_each_image_is_extracted_once_with_its_page_and_placement(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3, embedded=EMBEDDED))
    outcome = await media(handler, uri, selection={"pages": [1, 3]})
    assert outcome.status.value == "completed"
    found = outcome.result["media"]
    assert [entry["locator"]["page"] for entry in found] == [1, 1, 3]
    assert found[0]["locator"]["region"] == {
        "coordinate_space": "points",
        "x": 72.0,
        "y": 80.0,
        "width": 120.0,
        "height": 80.0,
    }
    assert [entry["artifact"]["media_type"] for entry in found] == ["image/png", "image/jpeg", "image/png"]
    assert {entry["artifact"]["representation"] for entry in found} == {"image"}
    assert found[0]["name"] == "Im1"
    assert found[0]["artifact"]["processing"]["method"] == "media"


async def test_an_image_over_max_pixels_is_listed_not_extracted(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3, embedded=EMBEDDED))
    outcome = await media(handler, uri)
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["resource_limit"]
    assert "on pages 2" in outcome.issues[0].message
    assert [entry["locator"]["page"] for entry in outcome.result["media"]] == [1, 1, 3]
    assert outcome.result["coverage"]["omitted"][0]["page"] == 2


async def test_media_types_filter(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3, embedded=EMBEDDED))
    outcome = await media(handler, uri, selection={"pages": [1]}, media_types=["image/jpeg"])
    assert [entry["artifact"]["media_type"] for entry in outcome.result["media"]] == ["image/jpeg"]


async def test_media_continue_past_max_items(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3, embedded=EMBEDDED))
    first = await media(handler, uri, selection={"pages": [1, 3]}, max_items=2)
    assert [entry["locator"]["page"] for entry in first.result["media"]] == [1, 1]
    token = first.result["continuation"]
    rest = await media(handler, uri, selection={"pages": [1, 3]}, max_items=2, continuation=token)
    assert [entry["locator"]["page"] for entry in rest.result["media"]] == [3]
    assert "continuation" not in rest.result
    other = await media(handler, uri, selection={"pages": [1]}, max_items=2, continuation=token)
    assert codes(other) == ["invalid_request"]


async def test_another_contexts_media_is_not_found(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3, embedded=EMBEDDED))
    assert codes(await media(handler, uri, OTHER_USER)) == ["not_found"]


async def test_media_refuses_other_selectors(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3, embedded=EMBEDDED))
    assert codes(await media(handler, uri, selection={"section": "1"})) == ["invalid_request"]
    assert codes(await media(handler, uri, selection={"pages": [9]})) == ["invalid_request"]
