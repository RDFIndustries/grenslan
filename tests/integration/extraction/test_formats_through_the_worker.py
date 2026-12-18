"""Every native text format through the confined parser worker, then read and found in the service.

Gate E-G03 (each format's structure; mislabeled, malformed and unsupported
input), E-G04 (a find's locator reads back to the same text) and E-G08
(entity expansion, nesting and output limits inside the worker).
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import pytest

from grenslan.extraction.replies import Document, HostFailure, Reply
from grenslan.extraction.representation import Representation
from grenslan.extraction.worker import WorkerLimits, run_extraction
from grenslan.providers.contract import Range, Selection
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

PAGES = Path(__file__).resolve().parents[2] / "unit" / "extraction" / "pages"
LIMITS = WorkerLimits(
    memory_bytes=1 << 30, cpu_seconds=10, output_bytes=1 << 20, input_bytes=1 << 23, recursion=100, items=1000
)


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


async def extract(body: bytes, media_type: str, limits: WorkerLimits = LIMITS) -> Reply:
    return await run_extraction(
        media_type, None, body, limits=limits, deadline_monotonic=time.monotonic() + 30, cancellation=Never()
    )


async def document(body: bytes, media_type: str, limits: WorkerLimits = LIMITS) -> Document:
    result = await extract(body, media_type, limits)
    assert isinstance(result, Document), result
    return result


GOLDEN = [
    ("golden-article.html", "text/html", "html", "velocity", "paragraph"),
    ("golden.md", "text/markdown", "markdown", "velocity", "paragraph"),
    ("golden.txt", "text/plain", "text", "velocity", "paragraph"),
    ("golden.csv", "text/csv", "csv", "windy", "record"),
    ("golden.tsv", "text/tab-separated-values", "tsv", "2.010", "record"),
    ("golden.json", "application/json", "json", "Calm", "path"),
    ("golden.xml", "application/atom+xml", "xml", "cubic", "path"),
]


@pytest.mark.gate("E-G03")
@pytest.mark.gate("E-G04")
@pytest.mark.parametrize(("name", "media_type", "format", "query", "locator"), GOLDEN)
async def test_a_found_locator_reads_back_to_the_same_text(
    name: str, media_type: str, format: str, query: str, locator: str
) -> None:
    found_document = await document((PAGES / name).read_bytes(), media_type)
    assert found_document.format == format
    assert not found_document.truncated
    representation = Representation.of(found_document)
    matches, following = representation.find(representation.select(None), query, False, 10, 20)
    assert matches
    assert following is None
    first = representation.locator(matches[0].block, matches[0].start, matches[0].end)
    assert first.type == locator
    assert first.character_range is not None
    pieces, _ = representation.read(representation.select(Selection(character_range=first.character_range)), 1000)
    assert "".join(representation.text[start:end] for _, start, end in pieces).lower() == query.lower()


@pytest.mark.gate("E-G03")
async def test_html_sections_and_tables_through_the_worker() -> None:
    representation = Representation.of(await document((PAGES / "golden-article.html").read_bytes(), "text/html"))
    assert [section.heading for section in representation.sections] == [
        "Measuring River Flow",
        "The velocity-area method",
        "Worked example",
    ]
    scope = representation.select(Selection(heading="Worked example"))
    kinds = [representation.blocks[index].kind for index in scope.blocks]
    assert kinds.count("table_row") == 5
    assert "code" in kinds


@pytest.mark.gate("E-G03")
async def test_json_served_as_html_is_detected() -> None:
    assert (await document(b'{"a": [1, 2]}', "text/html")).format == "json"


@pytest.mark.gate("E-G03")
@pytest.mark.parametrize(
    ("body", "media_type", "code"),
    [
        (b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n", "text/html", "unsupported"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, "image/png", "unsupported"),
        (b"{broken", "application/json", "malformed"),
        (b"<a><b></a>", "application/xml", "malformed"),
        (b"caf\xe9", "text/plain", "malformed"),
    ],
    ids=["pdf as html", "png", "bad json", "bad xml", "undecodable text"],
)
@pytest.mark.gate("D-G05")
async def test_unsupported_and_malformed_content_is_explicit(body: bytes, media_type: str, code: str) -> None:
    result = await extract(body, media_type)
    assert isinstance(result, HostFailure)
    assert result.code == code


@pytest.mark.gate("E-G08")
@pytest.mark.parametrize("name", ["laughs.xml", "external-entity.xml"])
@pytest.mark.gate("D-G05")
async def test_entity_declarations_are_refused_in_the_worker(name: str) -> None:
    result = await extract((PAGES / name).read_bytes(), "application/xml")
    assert isinstance(result, HostFailure)
    assert result.code == "unsupported"


@pytest.mark.gate("E-G08")
@pytest.mark.parametrize(
    ("body", "media_type"),
    [(b"[" * 5000 + b"]" * 5000, "application/json"), (b"<a>" * 5000 + b"</a>" * 5000, "application/xml")],
    ids=["json", "xml"],
)
@pytest.mark.gate("D-G05")
async def test_deep_nesting_is_a_limit(body: bytes, media_type: str) -> None:
    result = await extract(body, media_type)
    assert isinstance(result, HostFailure)
    assert result.code == "limit"


@pytest.mark.gate("E-G08")
@pytest.mark.gate("D-G05")
async def test_deep_markdown_is_truncated_not_lost_silently() -> None:
    found = await document(b">" * 5000 + b" deep\n\nafter\n", "text/markdown")
    assert found.truncated


@pytest.mark.gate("E-G08")
@pytest.mark.gate("D-G05")
async def test_a_huge_csv_field_stays_within_the_output_limit() -> None:
    found = await document(b"a,b\n1," + b"x" * 3_000_000 + b"\n", "text/csv")
    assert found.truncated
    assert sum(len(block.text) for block in found.blocks) < LIMITS.output_bytes


@pytest.mark.gate("E-G08")
@pytest.mark.gate("D-G05")
async def test_text_larger_than_the_output_limit_is_cut_at_a_block() -> None:
    found = await document(b"A paragraph of text.\n\n" * 200_000, "text/plain")
    assert found.truncated
    assert all(block.text == "A paragraph of text." for block in found.blocks)


@pytest.mark.gate("E-G04")
async def test_a_continued_read_reproduces_the_whole_text() -> None:
    representation = Representation.of(await document((PAGES / "golden.md").read_bytes(), "text/markdown"))
    scope = representation.select(Selection(section="2"))
    collected = []
    start = scope.start
    while True:
        pieces, following = representation.read(
            representation.select(Selection(section="2", character_range=Range(start, scope.end))), 40
        )
        collected += [representation.text[s:e] for _, s, e in pieces]
        if following is None:
            break
        start = following
    whole, _ = representation.read(scope, 1 << 20)
    assert "".join(collected) == "".join(representation.text[s:e] for _, s, e in whole)
