"""PDF representations stored page by page: each page derived once, stored apart and reused (T-455)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from artifact_support import APP_A, OTHER_USER, Harness, invocation, make_harness
from pdf_support import PdfWorker, pdf_original, pdf_providers, recognize_with

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.extraction import families
from grenslan.extraction.replies import Block, Document
from grenslan.service.representations import Derivations, Derived, split_pages


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> PdfWorker:
    fake = PdfWorker()

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", fake)
    recognize_with(monkeypatch, fake)
    return fake


async def pages_of(
    service: Derivations, artifact_id: str, pages: list[int], *, method: str = "native", context: object = APP_A
) -> list[Derived | Issue]:
    return await service.pages(invocation(context), artifact_id, pages, method=method, timeout=30)  # type: ignore[arg-type]


def material(derived: Derived | Issue) -> dict[str, object]:
    assert isinstance(derived, Derived), derived
    return {item["name"]: item["value"] for item in derived.structured["processing"]["material_configuration"]}


@pytest.mark.gate("A-G03")
async def test_a_page_is_derived_once(harness: Harness, worker: PdfWorker) -> None:
    service = Derivations(harness.store, await pdf_providers())
    original = await pdf_original(harness)
    (first,) = await pages_of(service, original["artifact_id"], [4])
    (again,) = await pages_of(service, original["artifact_id"], [4])
    assert worker.parsed_pages == [[4]]
    assert isinstance(first, Derived)
    assert isinstance(again, Derived)
    assert again.structured["artifact_id"] == first.structured["artifact_id"]
    assert again.representation.text == first.representation.text == "Page 4\n\nBody of page 4 names Ohm Ω."
    assert first.document.page == 4


@pytest.mark.gate("A-G03")
async def test_pages_are_stored_apart(harness: Harness, worker: PdfWorker) -> None:
    service = Derivations(harness.store, await pdf_providers())
    original = await pdf_original(harness)
    four, five = await pages_of(service, original["artifact_id"], [4, 5])
    assert isinstance(four, Derived)
    assert isinstance(five, Derived)
    assert four.structured["artifact_id"] != five.structured["artifact_id"]
    assert (material(four)["page"], material(four)["method"]) == (4, "native")
    assert material(five)["page"] == 5
    assert four.text["processing"] == four.structured["processing"]
    assert four.structured["parent_artifact_ids"] == [original["artifact_id"]]
    assert {block.page for block in five.document.blocks} == {5}


async def test_only_missing_pages_are_asked_for(harness: Harness, worker: PdfWorker) -> None:
    service = Derivations(harness.store, await pdf_providers())
    original = await pdf_original(harness)
    await pages_of(service, original["artifact_id"], [4])
    answers = await pages_of(service, original["artifact_id"], [4, 5, 6])
    assert worker.parsed_pages == [[4], [5, 6]]
    assert [answer.document.page for answer in answers if isinstance(answer, Derived)] == [4, 5, 6]


@pytest.mark.gate("A-G03")
async def test_another_contexts_page_is_not_reused(harness: Harness, worker: PdfWorker) -> None:
    service = Derivations(harness.store, await pdf_providers())
    mine = await pdf_original(harness)
    theirs = await pdf_original(harness, OTHER_USER)
    await pages_of(service, mine["artifact_id"], [4])
    (answer,) = await pages_of(service, theirs["artifact_id"], [4], context=OTHER_USER)
    assert isinstance(answer, Derived)
    assert worker.parsed_pages == [[4], [4]]
    (refused,) = await pages_of(service, mine["artifact_id"], [4], context=OTHER_USER)
    assert isinstance(refused, Issue)
    assert refused.code is IssueCode.NOT_FOUND


@pytest.mark.gate("A-G03")
async def test_methods_are_stored_apart(harness: Harness, worker: PdfWorker) -> None:
    service = Derivations(harness.store, await pdf_providers(ocr=True))
    original = await pdf_original(harness)
    (native,) = await pages_of(service, original["artifact_id"], [2])
    (recognized,) = await pages_of(service, original["artifact_id"], [2], method="ocr")
    assert worker.calls[-1]["operation"] == "ocr"
    assert material(recognized)["method"] == "ocr"
    assert isinstance(native, Derived)
    assert isinstance(recognized, Derived)
    assert recognized.structured["processing"]["kind"] == "ocr"
    assert recognized.representation.certainty(0) == (True, 0.9, "tesseract-word-mean")


async def test_a_page_failure_is_answered_for_that_page_only(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = PdfWorker(10, failures={5: "limit"})

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", fake)
    service = Derivations(harness.store, await pdf_providers())
    original = await pdf_original(harness)
    four, five, eleven = await pages_of(service, original["artifact_id"], [4, 5, 11])
    assert isinstance(four, Derived)
    assert isinstance(five, Issue)
    assert five.code is IssueCode.RESOURCE_LIMIT
    assert isinstance(eleven, Issue)
    assert eleven.code is IssueCode.INVALID_REQUEST
    assert "10 pages" in eleven.message


def test_a_blank_page_in_a_cut_reply_is_blank_not_unfitted() -> None:
    blocks = (Block("paragraph", "one", page=1), Block("paragraph", "three", page=3))
    document = Document("pdf", {}, blocks, (), (), (), True)
    parts = split_pages(document, [1, 2, 3, 4])
    assert isinstance(parts[2], Document)
    assert parts[2].blocks == ()
    assert isinstance(parts[3], Document)
    assert parts[3].truncated
    assert isinstance(parts[4], Issue)
    assert parts[4].code is IssueCode.RESOURCE_LIMIT


@pytest.mark.gate("A-G03")
async def test_a_later_method_leaves_the_earlier_page_delivering(harness: Harness, worker: PdfWorker) -> None:
    service = Derivations(harness.store, await pdf_providers(ocr=True))
    original = await pdf_original(harness)
    (native,) = await pages_of(service, original["artifact_id"], [2])
    assert isinstance(native, Derived)
    async with harness.store.deliver(APP_A, native.structured["artifact_id"]) as delivery:
        before = await delivery.read_all()
    (recognized,) = await pages_of(service, original["artifact_id"], [2], method="ocr")
    assert isinstance(recognized, Derived)
    assert recognized.structured["artifact_id"] != native.structured["artifact_id"]
    async with harness.store.deliver(APP_A, native.structured["artifact_id"]) as delivery:
        assert await delivery.read_all() == before
    (again,) = await pages_of(service, original["artifact_id"], [2])
    assert isinstance(again, Derived)
    assert again.structured["artifact_id"] == native.structured["artifact_id"]
    assert material(again)["method"] == "native"
