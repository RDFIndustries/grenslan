"""The ``pdf``, ``image`` and ``office`` providers: registration, inspection results and failure mapping."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import importlib.metadata
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from retrieval_fixtures import Cancel, limits

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import families
from grenslan.extraction.replies import Block, Document, HostFailure, Inspected, parse_reply
from grenslan.extraction.worker import ExtractionFailed, ExtractionUnavailable
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import (
    ContentRequest,
    Format,
    ImageInfo,
    InputResource,
    LifecycleContext,
    Locator,
    Metadata,
    ProviderExecutionContext,
    ReadRequest,
    Selection,
    StagedResource,
)
from grenslan.providers.registry import ProviderRegistrationError

pytestmark = pytest.mark.gate("D-G02")

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
PDF_BYTES = b"%PDF-1.7\n"


def configured(implementation: str, **overrides: Any) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    provider: dict[str, Any] = {"family": "content", "implementation": implementation, "enabled": True, "limits": {}}
    provider.update(overrides)
    data["providers"]["binary"] = provider
    data["routing"]["content"] = ["binary"]
    return data


def create(implementation: str = "pdf", **overrides: Any) -> families.InspectingProvider:
    registry = builtin_registry()
    config = validate_provider_config(configured(implementation, **overrides), registry.specs())
    provider, _ = registry.create("binary", config, resolver=system_resolver)
    assert isinstance(provider, families.InspectingProvider)
    return provider


class Resources:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        yield self.data

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        raise AssertionError("inspect stages nothing")


def request(data: bytes = PDF_BYTES, media_type: str = "application/pdf") -> ContentRequest:
    return ContentRequest(InputResource("res_1", media_type, len(data), hashlib.sha256(data).hexdigest(), "pdf"))


def execution(data: bytes = PDF_BYTES, **limit_overrides: int) -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="binary",
        deadline_monotonic=time.monotonic() + 30,
        limits=limits(**limit_overrides),
        budget_handle="budget",
        resource_scope=(),
        resources=Resources(data),
        cancellation=Cancel(),
        network_scope_id="none",
        disclosure_scope_id="none",
    )


def answering(monkeypatch: pytest.MonkeyPatch, reply: object) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    async def worker(*args: object, **kwargs: object) -> object:
        calls.append(kwargs)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(families, "run_extraction", worker)
    return calls


@pytest.mark.parametrize(
    ("implementation", "formats"),
    [
        ("pdf", ("pdf",)),
        ("image", ("png", "jpeg", "webp", "tiff", "gif", "svg")),
        ("office", ("docx", "xlsx", "pptx")),
    ],
)
def test_each_family_declares_its_capabilities_for_its_formats(implementation: str, formats: tuple[str, ...]) -> None:
    registry = builtin_registry()
    config = validate_provider_config(configured(implementation), registry.specs())
    _, description = registry.create("binary", config, resolver=system_resolver)
    expected = {
        "pdf": ("content.inspect", "content.read", "content.find", "content.tables", "content.render", "content.media"),
        "image": ("content.inspect", "content.read", "content.transform"),
        "office": ("content.inspect", "content.read", "content.find", "content.tables", "content.media"),
    }[implementation]
    narrowed = {"image": {"content.read": ("svg",)}}.get(implementation, {})
    assert [(item.capability, item.formats) for item in description.capabilities] == [
        (capability, narrowed.get(capability, formats)) for capability in expected
    ]


def test_svg_is_declared_with_its_stylesheet_limitation() -> None:
    assert "svg" in families.IMAGE.formats
    assert any("without its stylesheets" in item for item in families.IMAGE.limitations)


@pytest.mark.parametrize("implementation", ["pdf", "image", "office"])
def test_network_settings_are_refused(implementation: str) -> None:
    registry = builtin_registry()
    data = configured(implementation, network_scope="arxiv_api", disclosure_scope="search_queries")
    config = validate_provider_config(data, registry.specs())
    with pytest.raises(ProviderRegistrationError, match="network_scope"):
        registry.create("binary", config, resolver=system_resolver)


async def test_pdf_inspection_maps_metadata_and_page_count(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answering(
        monkeypatch,
        Inspected("pdf", {"title": "Report", "author": "A. Writer", "language": "en"}, {"pages": 3}, None, False),
    )
    result = await create("pdf").inspect(request(), execution())
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.detected_format == "pdf"
    assert result.value.metadata == Metadata(title="Report", authors=("A. Writer",), language="en", page_count=3)
    assert result.value.coverage.complete
    assert calls[0]["operation"] == "inspect"


async def test_a_repaired_pdf_has_incomplete_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, Inspected("pdf", {}, {"pages": 2}, None, False, repaired=True))
    result = await create("pdf").inspect(request(), execution())
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.coverage.complete is False
    assert result.value.coverage.description is not None
    assert "repaired" in result.value.coverage.description


async def test_image_inspection_maps_image_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    facts = {"width": 64, "height": 48, "mode": "RGB", "dpi_x": 300.0, "dpi_y": 300.0}
    answering(monkeypatch, Inspected("png", {}, {"frames": 1}, facts, False))
    result = await create("image").inspect(request(media_type="image/png"), execution())
    assert result.value is not None
    assert result.value.image == ImageInfo(
        width=64, height=48, color_space="RGB", dpi_x=300.0, dpi_y=300.0, frame_count=1
    )


async def test_image_inspection_fills_orientation_transparency_and_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    facts = {
        "width": 40,
        "height": 30,
        "mode": "RGBA",
        "color_space": "rgba",
        "transparency": True,
        "orientation": "rotate-90",
        "metadata": [{"name": "Orientation", "value": "6"}, {"name": "GPSLatitudeRef", "value": "N"}],
        "metadata_truncated": False,
    }
    answering(monkeypatch, Inspected("jpeg", {}, {"frames": 1}, facts, False))
    result = await create("image").inspect(request(media_type="image/jpeg"), execution())
    assert result.value is not None
    assert result.value.image == ImageInfo(
        width=40,
        height=30,
        color_space="rgba",
        transparency=True,
        orientation="rotate-90",
        frame_count=1,
        embedded_metadata=(("Orientation", "6"), ("GPSLatitudeRef", "N")),
    )


async def test_office_inspection_maps_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, Inspected("xlsx", {"title": "Budget"}, {"sheets": 2}, None, False))
    result = await create("office").inspect(request(), execution())
    assert result.value is not None
    assert (result.value.detected_format, result.value.metadata.sheet_count) == ("xlsx", 2)


async def test_text_content_routed_to_pdf_provider_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, HostFailure("unsupported", "this worker does not inspect text content"))
    result = await create("pdf").inspect(request(b"plain words", "text/plain"), execution(b"plain words"))
    assert [issue.code for issue in result.issues] == ["unsupported_capability"]


async def test_another_familys_format_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, Inspected("png", {}, {"frames": 1}, {"width": 1, "height": 1, "mode": "L"}, False))
    result = await create("pdf").inspect(request(), execution())
    assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["unsupported_capability"])


async def test_a_document_reply_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, Document("html", {}, (), (), (), (), False))
    result = await create("pdf").inspect(request(), execution())
    assert [issue.code for issue in result.issues] == ["extraction_failed"]


FAILURES: list[tuple[BaseException | HostFailure, str, str]] = [
    (HostFailure("malformed", "bad"), "failed", "extraction_failed"),
    (HostFailure("unsupported", "the PDF is encrypted and needs a password"), "failed", "unsupported_capability"),
    (HostFailure("limit", "big"), "failed", "resource_limit"),
    (ExtractionFailed("timeout", "late"), "timed_out", "timeout"),
    (ExtractionFailed("cancelled", "stop"), "cancelled", "cancelled"),
    (ExtractionFailed("resource_limit", "big"), "failed", "resource_limit"),
    (ExtractionFailed("crashed", "died"), "failed", "extraction_failed"),
    (ExtractionFailed("protocol", "garbage"), "failed", "extraction_failed"),
    (ExtractionUnavailable("no namespaces"), "failed", "provider_unavailable"),
]


@pytest.mark.parametrize(("failure", "outcome", "code"), FAILURES)
async def test_failure_maps_to_issue(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException | HostFailure, outcome: str, code: str
) -> None:
    answering(monkeypatch, failure)
    result = await create("pdf").inspect(request(), execution())
    assert (result.outcome, [issue.code for issue in result.issues]) == (outcome, [code])


async def test_oversize_input_is_refused_without_a_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answering(monkeypatch, AssertionError("no worker may start"))
    data = b"x" * 4096
    result = await create("pdf").inspect(request(data), execution(data, max_input_bytes=1024))
    assert [issue.code for issue in result.issues] == ["resource_limit"]
    assert calls == []


async def test_concurrency_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    running = peak = 0

    async def slow(*args: object, **kwargs: object) -> Inspected:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        return Inspected("pdf", {}, {"pages": 1}, None, False)

    monkeypatch.setattr(families, "run_extraction", slow)
    provider = create("pdf", limits={"max_concurrency": 2})
    results = await asyncio.gather(*(provider.inspect(request(), execution()) for _ in range(6)))
    assert all(result.outcome == "completed" for result in results)
    assert peak == 2


@pytest.mark.gate("D-G08")
async def test_family_provider_is_unavailable_where_confinement_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(*args: object, **kwargs: object) -> str:
        return "the parser worker could not be confined on this host"

    monkeypatch.setattr(families, "confinement_problem", refused)
    provider = create("office")
    context = LifecycleContext(provider_id="binary", deadline_monotonic=time.monotonic() + 10, cancellation=Cancel())
    result = await provider.initialize(context)
    assert [issue.code for issue in result.issues] == ["provider_unavailable"]
    health = await provider.health(context)
    assert (health.state, health.unavailable_capabilities) == ("unavailable", families.OFFICE.capabilities)


class StagingResources(Resources):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.staged: list[bytes] = []

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        self.staged.append(b"".join([chunk async for chunk in chunks]))
        return StagedResource(f"staged_{len(self.staged)}", media_type, len(self.staged[-1]), "0" * 64)


def office_request(format: Format, selection: Selection | None = None) -> ContentRequest:
    data = b"PK\x03\x04"
    return ContentRequest(
        InputResource("res_1", "application/octet-stream", len(data), hashlib.sha256(data).hexdigest(), format),
        selection=selection,
    )


def office() -> families.OfficeProvider:
    provider = create("office")
    assert isinstance(provider, families.OfficeProvider)
    return provider


def staging_execution() -> tuple[ProviderExecutionContext, StagingResources]:
    resources = StagingResources(b"PK\x03\x04")
    return dataclasses.replace(execution(b"PK\x03\x04"), resources=resources), resources


def test_office_limitations_are_scoped_per_capability() -> None:
    media = families.OFFICE.limitations_of("content.media")
    inspect = families.OFFICE.limitations_of("content.inspect")
    assert any("linked images are listed" in item for item in media)
    assert not any("A sheet is read up to the reply bound" in item for item in inspect)
    assert any(
        "A sheet is read up to the reply bound" in item for item in families.OFFICE.limitations_of("content.read")
    )
    assert not any("Only inspection" in item for item in families.OFFICE.limitations)


async def test_an_xlsx_read_needs_a_sheet(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answering(monkeypatch, AssertionError("no worker may start"))
    context, _ = staging_execution()
    result = await office().read(ReadRequest(office_request("xlsx"), "structured"), context)
    assert (result.outcome, result.issues[0].code) == ("failed", "invalid_request")
    assert not calls


async def test_an_xlsx_read_names_its_sheet_to_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    sheet = Document(
        "xlsx", {}, (Block("cell", "1", sheet="Sales", cell="A1", cached=True, value_type="number"),), (), (), (), False
    )
    calls = answering(monkeypatch, sheet)
    context, _ = staging_execution()
    content = office_request("xlsx", Selection(sheet="Sales"))
    result = await office().read(ReadRequest(content, "structured"), context)
    assert result.outcome == "completed"
    assert calls[0]["fields"] == {"sheet": "Sales"}
    assert result.value is not None
    (passage,) = result.value.passages
    assert ("sheet", "Sales") in passage.processing.material_configuration
    assert ("openpyxl", importlib.metadata.version("openpyxl")) in passage.processing.material_configuration


async def test_a_docx_read_returns_one_structured_passage(monkeypatch: pytest.MonkeyPatch) -> None:
    document = Document("docx", {}, (Block("paragraph", "Body"),), (), (), (), False)
    calls = answering(monkeypatch, document)
    context, resources = staging_execution()
    result = await office().read(ReadRequest(office_request("docx"), "structured"), context)
    assert result.value is not None
    (passage,) = result.value.passages
    assert passage.locator == Locator(type="whole")
    assert parse_reply(resources.staged[0], max_items=10) == document
    assert "fields" not in calls[0] or not calls[0]["fields"]
    assert ("python-docx", importlib.metadata.version("python-docx")) in passage.processing.material_configuration


async def test_a_read_of_another_format_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, Document("pptx", {}, (), (), (), (), False))
    context, _ = staging_execution()
    result = await office().read(ReadRequest(office_request("docx"), "structured"), context)
    assert (result.outcome, result.issues[0].code) == ("failed", "unsupported_capability")


async def test_office_inspection_nodes_mark_hidden_sheets_and_slides(monkeypatch: pytest.MonkeyPatch) -> None:
    office = {
        "sheets": [{"name": "Sales", "hidden": False, "dimension": "A1:D9"}, {"name": "Hidden", "hidden": True}],
        "named_ranges": [{"name": "Total", "sheet": "Sales", "cells": "B4"}],
        "tables": [{"name": "Items", "sheet": "Sales", "cells": "A1:B3"}],
        "inert": dict.fromkeys(
            ("macros", "ole_objects", "activex", "external_links", "data_connections", "embedded_fonts"), 0
        ),
    }
    answering(monkeypatch, Inspected("xlsx", {}, {"sheets": 2}, None, False, office=office))
    result = await create("office").inspect(request(), execution())
    assert result.value is not None
    nodes = [(node.type, node.label, node.locator) for node in result.value.structure]
    assert nodes == [
        ("sheet", "visible", Locator(type="sheet", sheet="Sales", cells="A1:D9")),
        ("sheet", "hidden", Locator(type="sheet", sheet="Hidden")),
        ("named_range", "Total", Locator(type="sheet", sheet="Sales", cells="B4")),
        ("table", "Items", Locator(type="sheet", sheet="Sales", cells="A1:B3")),
    ]
    assert result.value.coverage.complete is True


async def test_office_inspection_lists_sections_and_slides(monkeypatch: pytest.MonkeyPatch) -> None:
    inert = dict.fromkeys(
        ("macros", "ole_objects", "activex", "external_links", "data_connections", "embedded_fonts"), 0
    )
    answering(
        monkeypatch,
        Inspected("docx", {}, {}, None, False, office={"sections": [{"level": 2, "title": "Goals"}], "inert": inert}),
    )
    result = await create("office").inspect(request(), execution())
    assert result.value is not None
    (node,) = result.value.structure
    assert (node.type, node.label, node.locator) == ("section", "Goals", Locator(type="section", section="1"))
    answering(
        monkeypatch,
        Inspected(
            "pptx",
            {},
            {"slides": 1},
            None,
            False,
            office={"slides": [{"number": 1, "title": "Plan", "hidden": True}], "inert": inert},
        ),
    )
    result = await create("office").inspect(request(), execution())
    assert result.value is not None
    (node,) = result.value.structure
    assert (node.type, node.label, node.locator) == ("slide", "hidden", Locator(type="slide", slide=1))


async def test_inert_content_is_described_without_marking_coverage_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    inert = {
        "macros": 1,
        "ole_objects": 1,
        "activex": 0,
        "external_links": 2,
        "data_connections": 0,
        "embedded_fonts": 0,
    }
    answering(monkeypatch, Inspected("docx", {}, {}, None, False, office={"inert": inert}))
    result = await create("office").inspect(request(), execution())
    assert result.value is not None
    coverage = result.value.coverage
    assert coverage.complete is True
    assert coverage.description == (
        "The file holds a macro project (not run), 1 embedded object (not opened) and 2 external links (not followed)."
    )


async def test_office_media_notes_reach_the_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    from grenslan.extraction.replies import Media
    from grenslan.providers.contract import MediaRequest

    note = "These hidden slides are left out unless named: slide 2."
    answering(monkeypatch, Media((), (), None, notes=(note,)))
    context, _ = staging_execution()
    result = await office().extract_media(MediaRequest(content=office_request("pptx")), context)
    assert result.outcome == "completed"
    assert note in (result.value.coverage.description or "")  # type: ignore[union-attr]


def test_an_office_images_record_names_where_it_is_placed() -> None:
    from grenslan.extraction.replies import PlacedImage

    on_slide = families.office_media_processing("pptx", PlacedImage(None, None, slide=3, object="Picture #4"))
    on_sheet = families.office_media_processing("xlsx", PlacedImage(None, None, sheet="Sales", object="Logo #2"))
    in_document = families.office_media_processing("docx", PlacedImage(None, None, object="Figure #1"))
    assert on_slide.material_configuration[-2:] == (("slide", 3), ("object", "Picture #4"))
    assert on_sheet.material_configuration[-2:] == (("sheet", "Sales"), ("object", "Logo #2"))
    assert in_document.material_configuration[-1:] == (("object", "Figure #1"),)


def _deck() -> Document:
    return Document(
        "pptx",
        {},
        (
            Block("paragraph", "Shown point", slide=1, object="Body #3"),
            Block("paragraph", "Hidden point", slide=2, object="Body #3", hidden=True),
        ),
        (),
        (),
        (),
        False,
    )


async def test_office_find_keeps_to_the_selection_and_names_what_it_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    from grenslan.providers.contract import FindRequest

    answering(monkeypatch, _deck())
    everywhere = await office().find(
        FindRequest(office_request("pptx"), "point", False, "literal", 10, 20), execution(b"PK\x03\x04")
    )
    assert [match.text for match in everywhere.value.matches] == ["point"]  # type: ignore[union-attr]
    assert "Hidden slide 2" in (everywhere.value.coverage.description or "")  # type: ignore[union-attr]
    named = await office().find(
        FindRequest(office_request("pptx", Selection(slides=(2,))), "Hidden", False, "literal", 10, 20),
        execution(b"PK\x03\x04"),
    )
    assert [match.locator.slide for match in named.value.matches] == [2]  # type: ignore[union-attr]


async def test_office_tables_keep_to_the_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(monkeypatch, _deck())
    refused = await office().extract_tables(office_request("pptx", Selection(sheet="Sales")), execution(b"PK\x03\x04"))
    assert refused.outcome == "failed"
    assert [issue.code for issue in refused.issues] == ["invalid_request"]
