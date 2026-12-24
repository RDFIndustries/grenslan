"""``citation_get`` and the citation every find match carries (TC-038, TC-055, AD-391, AD-392, T-414)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, APP_B, LIFETIME_SECONDS, Harness, make_harness
from document_support import call as document_call
from image_support import image_original
from inspect_support import Worker, inspection, original
from inspect_support import call as web_call
from office_support import office_setup
from pdf_support import PdfWorker
from test_document_office import workbook
from test_document_pdf import setup as pdf_setup
from test_image_ocr import animated, handler_with

from grenslan.extraction import families
from grenslan.service.artifacts import ARTIFACT_TOOL
from grenslan.service.citations import CitationIndex
from grenslan.service.context import InvocationContext
from grenslan.service.documents import Inspection
from grenslan.service.evidence_tools import CitationGetHandler
from grenslan.service.web_inspect import WebFindHandler

pytestmark = pytest.mark.gate("A-G04")

CITING = frozenset({ARTIFACT_TOOL, "citation_get"})
CITER_A = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=CITING)
"""The same owner as ``APP_A``, also permitted ``citation_get``."""
CITER_B = InvocationContext("app-b", "user-1", "agent-1", "i-1", permissions=CITING)


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


def citing(core: Inspection) -> CitationGetHandler:
    """``core`` citing for callers permitted ``citation_get``, and the tool that resolves its citations."""
    core.citations = CitationIndex(core.store)
    core.cites = lambda context: "citation_get" in context.permissions
    return CitationGetHandler(core, core._derivations, core.citations)


async def web_setup(h: Harness, monkeypatch: pytest.MonkeyPatch) -> tuple[WebFindHandler, CitationGetHandler, str]:
    monkeypatch.setattr(families, "run_extraction", Worker())
    core = await inspection(h)
    return WebFindHandler(core), citing(core), await original(h)


async def test_citation_get_by_id_and_by_locator_agree(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    find, get, uri = await web_setup(harness, monkeypatch)
    found = await web_call(find, "web_find", CITER_A, resource_uri=uri, query="downhill")
    match = found.result["matches"][0]
    citation = match["citation"]
    assert citation["excerpt"] == "downhill"
    assert citation["locator"] == match["locator"]
    by_id = await web_call(get, "citation_get", CITER_A, citation_id=citation["citation_id"])
    text_uri = "grenslan://artifacts/" + citation["artifact_id"]
    by_locator = await web_call(get, "citation_get", CITER_A, artifact_uri=text_uri, locator=match["locator"])
    assert by_id.status.value == by_locator.status.value == "completed"
    assert by_id.result["citation"] == by_locator.result["citation"] == citation
    by_original = await web_call(get, "citation_get", CITER_A, artifact_uri=uri, locator=match["locator"])
    assert by_original.result["citation"] == citation


async def test_pdf_page_match_cites_its_page(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    tools, uri = await pdf_setup(harness, monkeypatch, PdfWorker(5))
    get = citing(tools.find._core)
    found = await document_call(
        tools.find, "document_find", CITER_A, artifact_uri=uri, query="Ohm", selection={"pages": [4]}
    )
    match = found.result["matches"][0]
    citation = match["citation"]
    assert match["locator"]["page"] == 4
    assert "region" in match["locator"]
    assert citation["locator"] == match["locator"]
    assert citation["excerpt"] == "Ohm"
    names = {item["name"]: item["value"] for item in citation["processing"]["material_configuration"]}
    assert names["page"] == 4
    again = await document_call(get, "citation_get", CITER_A, citation_id=citation["citation_id"])
    assert again.result["citation"] == citation


async def test_sheet_match_cites_its_sheet(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    tools, uri, _ = await office_setup(harness, monkeypatch, "xlsx", workbook("Data", "Other"))
    citing(tools.find._core)
    found = await document_call(tools.find, "document_find", CITER_A, artifact_uri=uri, query="text")
    assert found.result["matches"], found.issues
    for match in found.result["matches"]:
        assert match["citation"]["locator"] == match["locator"]
        assert match["citation"]["representation"] == "text"


async def test_image_frame_citation_by_locator(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, _ = await handler_with(harness, monkeypatch)
    get = citing(handler._core)
    uri = await image_original(harness, animated(2), "image/gif")
    recognized = await document_call(handler, "image_ocr", artifact_uri=uri)
    assert recognized.status.value == "completed"
    locator: dict[str, Any] = {"type": "frame", "frame": 2, "paragraph": 1, "character_range": {"start": 0, "end": 5}}
    cited = await document_call(get, "citation_get", CITER_A, artifact_uri=uri, locator=locator)
    assert cited.status.value == "completed", cited.issues
    citation = cited.result["citation"]
    assert citation["excerpt"] == "frame"
    assert citation["representation"] == "structured"


@pytest.mark.parametrize("ending", ["released", "expired"])
async def test_citation_get_after_release_and_expiry(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    find, get, uri = await web_setup(harness, monkeypatch)
    found = await web_call(find, "web_find", CITER_A, resource_uri=uri, query="downhill")
    citation = found.result["matches"][0]["citation"]
    if ending == "released":
        harness.store.release(APP_A, uri.rsplit("/", 1)[1])
    else:
        harness.clock.advance(LIFETIME_SECONDS + 1)
    later = await web_call(get, "citation_get", CITER_A, citation_id=citation["citation_id"])
    assert later.status.value == "completed"
    assert later.result["citation"]["availability"] == {"released": "unavailable", "expired": "expired"}[ending]
    assert "excerpt" not in later.result["citation"]
    assert later.result["citation"]["captured_at"] == citation["captured_at"]


async def test_citation_get_refuses_an_unresolvable_locator(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    find, get, uri = await web_setup(harness, monkeypatch)
    await web_call(find, "web_find", CITER_A, resource_uri=uri, query="downhill")
    answer = await web_call(
        get, "citation_get", CITER_A, artifact_uri=uri, locator={"type": "paragraph", "paragraph": 999}
    )
    assert [issue.code.value for issue in answer.issues] == ["invalid_request"]


async def test_citation_get_without_held_text_is_unavailable(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(5)
    tools, uri = await pdf_setup(harness, monkeypatch, worker)
    get = citing(tools.find._core)
    before = len(worker.calls)
    answer = await document_call(get, "citation_get", CITER_A, artifact_uri=uri, locator={"type": "page", "page": 1})
    assert [issue.code.value for issue in answer.issues] == ["artifact_unavailable"]
    assert len(worker.calls) == before


async def test_wrong_context_citation_get(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    find, get, uri = await web_setup(harness, monkeypatch)
    found = await web_call(find, "web_find", CITER_A, resource_uri=uri, query="downhill")
    match = found.result["matches"][0]
    foreign_id = await web_call(get, "citation_get", CITER_B, citation_id=match["citation"]["citation_id"])
    unknown_id = await web_call(get, "citation_get", CITER_B, citation_id="cit_neverissued")
    assert foreign_id.issues == unknown_id.issues
    assert [issue.code.value for issue in foreign_id.issues] == ["not_found"]
    foreign_uri = await web_call(get, "citation_get", CITER_B, artifact_uri=uri, locator=match["locator"])
    unknown_uri = await web_call(
        get, "citation_get", CITER_B, artifact_uri="grenslan://artifacts/art_neverissued", locator=match["locator"]
    )
    assert foreign_uri.issues == unknown_uri.issues
    assert [issue.code.value for issue in foreign_uri.issues] == ["not_found"]


async def test_find_matches_carry_citations_only_when_citable(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    find, _, uri = await web_setup(harness, monkeypatch)
    index = find.inspection.citations
    assert index is not None
    plain = await web_call(find, "web_find", APP_A, resource_uri=uri, query="water")
    assert plain.result["matches"]
    assert all("citation" not in match for match in plain.result["matches"])
    assert len(index) == 0
    cited = await web_call(find, "web_find", CITER_A, resource_uri=uri, query="water")
    assert all("citation" in match for match in cited.result["matches"])
    assert len(index) == len(cited.result["matches"])


async def test_citations_are_not_shared_across_owners(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    find, _get, uri = await web_setup(harness, monkeypatch)
    theirs = await original(harness, context=APP_B)
    mine = await web_call(find, "web_find", CITER_A, resource_uri=uri, query="downhill")
    other = await web_call(find, "web_find", CITER_B, resource_uri=theirs, query="downhill")
    assert mine.result["matches"][0]["citation"]["citation_id"] != other.result["matches"][0]["citation"]["citation_id"]
