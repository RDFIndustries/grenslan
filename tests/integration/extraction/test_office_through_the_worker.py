"""DOCX, XLSX and PPTX through the real confined worker: reading, inspection, images and hostile packages.

Each request runs in a new confined worker with no network, as the ``office``
processor runs it. A hostile package ends as a refusal or a bounded failure
within its deadline, never a hang, and nothing it links to is fetched.
"""

from __future__ import annotations

import asyncio
import dataclasses
import subprocess
import sys
import time
from typing import Any

import binary_fixtures as fx
import pytest

from grenslan.extraction.replies import Document, HostFailure, Inspected, Media
from grenslan.extraction.worker import ExtractionFailed, WorkerLimits, run_extraction
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

pytestmark = [pytest.mark.slow, pytest.mark.gate("D-G04")]

LIMITS = WorkerLimits(
    memory_bytes=1 << 30,
    cpu_seconds=20,
    output_bytes=8 << 20,
    input_bytes=1 << 26,
    recursion=64,
    items=1000,
    pixels=50_000_000,
    expansion_bytes=64 << 20,
)
SECONDS = 30.0


class Never:
    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await asyncio.Event().wait()


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


async def worker(body: bytes, operation: str = "parse", *, limits: WorkerLimits = LIMITS, **fields: Any) -> object:
    started = time.monotonic()
    found = await run_extraction(
        "application/octet-stream",
        None,
        body,
        limits=limits,
        deadline_monotonic=started + SECONDS,
        cancellation=Never(),
        operation=operation,  # type: ignore[arg-type]
        fields=fields,
    )
    assert time.monotonic() - started < SECONDS
    return found


async def parsed(body: bytes, **fields: Any) -> Document:
    found = await worker(body, **fields)
    assert isinstance(found, Document), found
    return found


async def refused(body: bytes, operation: str = "parse", **fields: Any) -> HostFailure:
    found = await worker(body, operation, **fields)
    assert isinstance(found, HostFailure), found
    return found


async def test_a_docx_is_read_with_its_parts() -> None:
    document = await parsed(fx.docx_rich())
    assert document.format == "docx"
    assert document.blocks[0].text == "Annual plan"
    assert {block.part for block in document.blocks} >= {"header", "footer", "footnote"}


async def test_an_xlsx_is_read_one_sheet_at_a_time() -> None:
    sales = await parsed(fx.xlsx_rich(), sheet="Sales")
    assert {block.sheet for block in sales.blocks} == {"Sales"}
    formula = next(block for block in sales.blocks if block.cell == "B4")
    assert (formula.formula, formula.text) == ("=SUM(B2:B3)", "5.5")
    hidden = await parsed(fx.xlsx_rich(), sheet="Hidden")
    assert all(block.hidden for block in hidden.blocks)


async def test_a_pptx_is_read_by_slide_and_object() -> None:
    document = await parsed(fx.pptx_rich())
    assert (document.blocks[0].slide, document.blocks[0].object) == (1, "Title 1 #2")
    assert any(block.hidden and block.slide == 2 for block in document.blocks)


@pytest.mark.gate("D-G05")
async def test_inspection_lists_structure_and_inert_content() -> None:
    found = await worker(fx.office_with_inert_content(), "inspect")
    assert isinstance(found, Inspected), found
    assert found.office is not None
    assert found.office["inert"]["macros"] == 1  # type: ignore[index]
    assert found.office["inert"]["ole_objects"] == 1  # type: ignore[index]
    assert found.office["inert"]["external_links"] == 1  # type: ignore[index]


@pytest.mark.gate("D-G05")
async def test_a_macro_enabled_document_is_read_without_running_anything() -> None:
    document = await parsed(fx.docm_file())
    assert document.format == "docx"


@pytest.mark.gate("D-G05")
async def test_images_are_extracted_and_linked_ones_only_listed() -> None:
    found = await worker(fx.docx_with_images(), "media", start=0, media_types=[])
    assert isinstance(found, Media), found
    assert [attachment.media_type for attachment in found.attachments] == ["image/png", "image/jpeg"]
    assert len(found.oversized) == 1
    assert found.external == ("https://example.invalid/x.png",)


@pytest.mark.gate("D-G05")
async def test_an_external_workbook_link_is_never_followed() -> None:
    document = await parsed(fx.with_external_link(fx.xlsx_file()), sheet="Sheet 1")
    assert document.format == "xlsx"


@pytest.mark.parametrize("part", ["word/document.xml", "customXml/item1.xml"])
@pytest.mark.gate("D-G05")
async def test_a_document_type_declaration_is_refused(part: str) -> None:
    assert (await refused(fx.with_doctype(fx.docx_rich(), part))).code == "unsupported"


@pytest.mark.parametrize("operation", ["inspect", "media"])
@pytest.mark.gate("D-G05")
async def test_a_document_type_declaration_is_refused_before_inspection_and_media(operation: str) -> None:
    found = await refused(fx.with_doctype(fx.pptx_rich(), "ppt/presentation.xml"), operation, start=0, media_types=[])
    assert found.code == "unsupported"


@pytest.mark.gate("D-G05")
async def test_a_zip_bomb_by_ratio_is_refused() -> None:
    limits = dataclasses.replace(LIMITS, expansion_bytes=4 << 20)
    found = await worker(fx.zip_bomb_docx(expanded_bytes=32 << 20), limits=limits)
    assert isinstance(found, HostFailure), found
    assert found.code == "limit"


@pytest.mark.gate("D-G05")
async def test_too_many_entries_are_refused() -> None:
    limits = dataclasses.replace(LIMITS, items=200)
    found = await worker(fx.zip_bomb_docx(entries=400), limits=limits)
    assert isinstance(found, HostFailure), found
    assert found.code == "limit"


@pytest.mark.gate("D-G05")
async def test_tables_nested_past_the_recursion_bound_are_refused() -> None:
    limits = dataclasses.replace(LIMITS, recursion=8)
    found = await worker(fx.docx_nested_tables(12), limits=limits)
    assert isinstance(found, HostFailure), found
    assert found.code == "limit"


@pytest.mark.gate("D-G05")
async def test_groups_nested_past_the_recursion_bound_are_refused() -> None:
    limits = dataclasses.replace(LIMITS, recursion=8)
    found = await worker(fx.pptx_nested_groups(12), limits=limits)
    assert isinstance(found, HostFailure), found
    assert found.code == "limit"


@pytest.mark.gate("D-G05")
async def test_a_wide_sheet_past_the_output_bound_is_read_partially() -> None:
    limits = dataclasses.replace(LIMITS, output_bytes=200_000)
    document = await parsed(fx.xlsx_wide(2000, 30), limits=limits, sheet="Wide")
    assert document.truncated
    assert any("read through row" in note for note in document.notes)


@pytest.mark.gate("D-G05")
async def test_a_squeezed_worker_ends_within_its_deadline() -> None:
    limits = dataclasses.replace(LIMITS, cpu_seconds=1, memory_bytes=256 << 20)
    started = time.monotonic()
    ended: object
    try:
        ended = await worker(fx.xlsx_wide(20000, 50), limits=limits, sheet="Wide")
    except ExtractionFailed as failure:
        ended = failure
    assert time.monotonic() - started < SECONDS
    assert isinstance(ended, Document | HostFailure | ExtractionFailed)


@pytest.mark.parametrize("operation", ["inspect", "parse"])
@pytest.mark.gate("D-G05")
async def test_a_workbook_is_read_within_a_512_mib_worker(operation: str) -> None:
    limits = dataclasses.replace(LIMITS, memory_bytes=512 << 20)
    found = await worker(fx.xlsx_rich(), operation, limits=limits, sheet="Sales")
    assert isinstance(found, Inspected | Document), found
