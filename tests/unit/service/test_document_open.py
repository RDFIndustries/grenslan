"""``document_open``: a document's capture, original, format and what each document tool can do with it."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, APP_B, Harness, make_harness
from document_support import Detector as StandInDetector
from document_support import PdfWorker, call, core, providers, upload, uploads
from inspect_support import DOCUMENT, Worker, original

from grenslan.contracts.envelope import Issue
from grenslan.extraction import families
from grenslan.extraction import provider as native_text
from grenslan.extraction.replies import Detected, HostFailure
from grenslan.extraction.worker import ExtractionFailed
from grenslan.service.document_tools import DocumentOpenHandler
from grenslan.service.representations import Derivations

pytestmark = pytest.mark.gate("D-G06")


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Worker:
    fake = Worker()

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(native_text, "confinement_problem", confined)
    monkeypatch.setattr(native_text, "run_extraction", fake)
    monkeypatch.setattr(families, "confinement_problem", confined)
    return fake


async def opener(
    h: Harness, *, detector: StandInDetector | None = None, pdf: bool = False, web_open: Any = None
) -> DocumentOpenHandler:
    providing = await providers(pdf=pdf)
    derivations = Derivations(h.store, providing)
    return DocumentOpenHandler(
        core(h, providing, derivations),
        derivations,
        uploads(h, detector or StandInDetector()),
        providing,
        web_open=web_open,
    )


def by_name(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["name"]: item for item in result["capabilities"]}


async def test_open_an_html_capture(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    outcome = await call(await opener(harness), "document_open", artifact_uri=uri)
    result = outcome.result
    assert result["original"]["uri"] == uri
    assert result["capture"]["origin"] == "web"
    assert result["detected_format"] == "html"
    assert result["reported_media_type"] == "text/html"
    assert result["format_mismatch"] is False
    assert result["metadata"] == {"title": "Flow"}
    capabilities = by_name(result)
    for tool in ("document_inspect", "document_read", "document_find", "document_tables"):
        assert capabilities[tool]["status"] == "enabled"
        assert capabilities[tool]["formats"] == ["html"]
        assert capabilities[tool]["providers"] == ["text"]
    assert capabilities["document_render"]["status"] == "unsupported"
    assert capabilities["document_media"]["status"] == "unsupported"
    assert "content" not in result


async def test_open_an_upload_offline(harness: Harness, worker: Worker) -> None:
    uri = await upload(harness, b"a,b\n1,2\n", label="data.csv", media_type="text/csv")
    worker.document = DOCUMENT.__class__("csv", {}, (), (), (), ("a", "b"), False)
    outcome = await call(
        await opener(harness, detector=StandInDetector(Detected("csv"))), "document_open", artifact_uri=uri
    )
    result = outcome.result
    assert result["capture"]["origin"] == "supplied"
    assert result["detected_format"] == "csv"
    assert result["metadata"] == {"filename": "data.csv"}


async def test_open_reports_format_mismatch(harness: Harness, worker: Worker) -> None:
    uri = await original(harness, media_type="text/csv")
    outcome = await call(await opener(harness), "document_open", artifact_uri=uri)
    assert outcome.result["detected_format"] == "html"
    assert outcome.result["reported_media_type"] == "text/csv"
    assert outcome.result["format_mismatch"] is True


async def test_open_a_pdf_upload_without_a_pdf_provider(harness: Harness, worker: Worker) -> None:
    uri = await upload(harness, b"%PDF-1.7 ...", media_type="application/pdf")
    handler = await opener(harness, detector=StandInDetector(Detected("pdf")))
    outcome = await call(handler, "document_open", artifact_uri=uri)
    result = outcome.result
    assert result["detected_format"] == "pdf"
    assert result["original"]["media_type"] == "application/pdf"
    assert {name: item["status"] for name, item in by_name(result).items()} == {
        "document_inspect": "unsupported",
        "document_read": "unsupported",
        "document_find": "unsupported",
        "document_tables": "unsupported",
        "document_render": "unsupported",
        "document_media": "unsupported",
    }
    assert "metadata" not in result
    assert worker.calls == []


async def test_open_a_pdf_upload_with_a_pdf_provider(
    harness: Harness, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_worker = PdfWorker()
    monkeypatch.setattr(families, "run_extraction", pdf_worker)
    uri = await upload(harness, b"%PDF-1.7 ...", media_type="application/pdf")
    handler = await opener(harness, detector=StandInDetector(Detected("pdf")), pdf=True)
    outcome = await call(handler, "document_open", artifact_uri=uri)
    result = outcome.result
    capabilities = by_name(result)
    assert capabilities["document_inspect"]["status"] == "enabled"
    assert capabilities["document_inspect"]["providers"] == ["pdf"]
    assert capabilities["document_read"]["status"] == "enabled"
    assert capabilities["document_read"]["providers"] == ["pdf"]
    assert result["metadata"] == {
        "title": "Annual report",
        "author": ["A. Writer"],
        "language": "en",
        "page_count": 12,
    }
    assert pdf_worker.calls == 1


async def test_open_a_derived_uri_opens_its_original(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    handler = await opener(harness)
    first = await call(handler, "document_open", artifact_uri=uri)
    # The text representation a read derived stands for the same original.
    from document_support import invocation_for

    derived = await handler._derivations.representation(invocation_for(), uri.rsplit("/", 1)[1], timeout=5)
    assert not isinstance(derived, Issue)
    again = await call(handler, "document_open", artifact_uri=derived.text["uri"])
    assert again.result["original"] == first.result["original"]


async def test_another_contexts_upload_is_not_found(harness: Harness, worker: Worker) -> None:
    uri = await upload(harness, b"words")
    handler = await opener(harness)
    other = await call(handler, "document_open", APP_B, artifact_uri=uri)
    unknown = await call(handler, "document_open", APP_A, artifact_uri="grenslan://artifacts/art_" + "A" * 43)
    assert [issue.code.value for issue in other.issues] == ["not_found"]
    assert other.issues == unknown.issues


async def test_unconfinable_detection_answers_without_a_format(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    handler = await opener(harness)
    handler._uploads.problem = "the parser worker could not be confined on this host"
    outcome = await call(handler, "document_open", artifact_uri=uri)
    result = outcome.result
    assert "detected_format" not in result
    assert {item["status"] for item in result["capabilities"]} <= {"unavailable", "unsupported"}
    assert [issue.code.value for issue in outcome.issues] == ["provider_unavailable"]


async def test_content_of_no_supported_format_is_reported(harness: Harness, worker: Worker) -> None:
    uri = await original(harness, b"\x7fELF", media_type="application/octet-stream")
    handler = await opener(harness, detector=StandInDetector(HostFailure("unsupported", "no")))
    outcome = await call(handler, "document_open", artifact_uri=uri)
    assert "detected_format" not in outcome.result
    assert {item["status"] for item in outcome.result["capabilities"]} == {"unsupported"}


async def test_open_by_url_matches_web_open_acquisition(tmp_path: Path, worker: Worker) -> None:
    from document_support import invocation_for
    from test_web_open_handler import RENDERER, STATIC_URL, Page, rig

    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page()
        providing = await providers()
        derivations = Derivations(r.artifacts.store, providing)
        handler = DocumentOpenHandler(
            core(r.artifacts, providing, derivations),
            derivations,
            uploads(r.artifacts, StandInDetector()),
            providing,
            web_open=r.handler,
        )
        outcome = await handler(invocation_for(RENDERER, "document_open", url=STATIC_URL))
        assert outcome.result is not None
        result = outcome.result
        assert result["capture"]["requested_url"] == STATIC_URL
        assert result["capture"]["method"] == "http"
        assert result["original"]["representation"] == "original"
        assert result["detected_format"] == "html"
        assert r.site.requested == [STATIC_URL]


def test_a_host_path_is_refused() -> None:
    from grenslan.contracts.registry import ToolRegistry

    registry = ToolRegistry.load()
    for arguments in (
        {"url": "file:///etc/passwd"},
        {"artifact_uri": "/etc/passwd"},
        {"artifact_uri": "file:///etc/passwd"},
        {"artifact_uri": "grenslan://artifacts/../../etc/passwd"},
    ):
        assert registry.input_errors("document_open", arguments), arguments


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (ExtractionFailed("timeout", "slow"), "resource_limit"),
        (ExtractionFailed("crashed", "gone"), "provider_unavailable"),
    ],
)
async def test_a_failed_detection_is_partial_not_unsupported(
    harness: Harness, worker: Worker, failure: Exception, code: str
) -> None:
    uri = await upload(harness, b"%PDF-1.7", media_type="application/pdf")
    outcome = await call(await opener(harness, detector=StandInDetector(failure)), "document_open", artifact_uri=uri)
    assert outcome.status.value == "partial"
    assert [issue.code.value for issue in outcome.issues] == [code]
    assert {item["status"] for item in outcome.result["capabilities"]} == {"unavailable", "unsupported"}
    assert by_name(outcome.result)["document_inspect"]["status"] == "unavailable"


async def test_an_unlabeled_upload_claims_no_format(harness: Harness, worker: Worker) -> None:
    worker.document = DOCUMENT.__class__("json", {}, (DOCUMENT.blocks[1],), (), (), (), False)
    uri = await upload(harness, b"{}", media_type="text/plain")
    handler = await opener(harness, detector=StandInDetector(Detected("json")))
    outcome = await call(handler, "document_open", artifact_uri=uri)
    assert outcome.result["detected_format"] == "json"
    assert outcome.result["format_mismatch"] is False


async def test_published_at_takes_the_date_of_a_timestamp(harness: Harness, worker: Worker) -> None:
    worker.document = DOCUMENT.__class__("html", {"date": "2026-03-04T10:00:00Z"}, DOCUMENT.blocks, (), (), (), False)
    uri = await original(harness)
    outcome = await call(await opener(harness), "document_open", artifact_uri=uri)
    assert outcome.result["metadata"]["published_at"] == "2026-03-04"


async def test_opening_a_url_needs_web_open(tmp_path: Path, worker: Worker) -> None:
    from document_support import invocation_for
    from test_web_open_handler import RENDERER, STATIC_URL, Page, rig

    from grenslan.service.context import InvocationContext

    async with rig(tmp_path) as r:
        r.site.pages[STATIC_URL] = Page()
        providing = await providers()
        derivations = Derivations(r.artifacts.store, providing)
        handler = DocumentOpenHandler(
            core(r.artifacts, providing, derivations),
            derivations,
            uploads(r.artifacts, StandInDetector()),
            providing,
            web_open=r.handler,
        )
        without = InvocationContext(
            "app-a", "user-1", "agent-1", "i-1", permissions=(RENDERER.permissions - {"web_open"}) | {"document_open"}
        )
        outcome = await handler(invocation_for(without, "document_open", url=STATIC_URL))
        assert [issue.code.value for issue in outcome.issues] == ["access_restricted"]
        assert r.site.requested == []


async def test_an_acquisition_without_an_original_releases_what_it_acquired(harness: Harness, worker: Worker) -> None:
    import contextlib

    released: list[Any] = []
    settled: list[Any] = []
    item = {
        "requested_url": "https://example.org/a",
        "status": "completed",
        "issues": [],
        "retrieval": {"capture": {}, "artifacts": [{"artifact_id": "art_x", "representation": "text"}], "issues": []},
    }

    class Pages:
        async def open(self, index: int, url: str) -> dict[str, Any]:
            return item

        def release(self, items: Any) -> None:
            released.append(list(items))

        def settle(self, items: Any) -> None:
            settled.append(items)

    class WebOpen:
        refusal = None

        def receives(self, invocation: Any) -> bool:
            return True

        def may_open(self, invocation: Any) -> bool:
            return True

        @contextlib.asynccontextmanager
        async def open_pages(self, invocation: Any) -> Any:
            yield Pages()

    handler = await opener(harness, web_open=WebOpen())
    from document_support import invocation_for

    outcome = await handler(invocation_for(tool="document_open", url="https://example.org/a"))
    assert outcome.status.value == "failed"
    assert released == [[item]]
    assert settled == [None]
