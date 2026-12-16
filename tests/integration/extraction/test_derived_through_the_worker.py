"""Representations derived through the confined worker, stored once and resolved the same way afterwards."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from derivation_fixtures import PAGES, Bench, bench, require_namespaces

from grenslan.extraction.replies import document_bytes

pytestmark = [pytest.mark.slow]

GOLDEN = [
    ("golden-article.html", "text/html", "velocity"),
    ("golden.md", "text/markdown", "velocity"),
    ("golden.csv", "text/csv", "windy"),
    ("golden.json", "application/json", "Calm"),
]


@pytest.fixture
async def derivations(tmp_path: Path) -> AsyncIterator[Bench]:
    require_namespaces()
    async with bench(tmp_path) as made:
        yield made


@pytest.mark.gate("E-G04")
@pytest.mark.parametrize(("name", "media_type", "query"), GOLDEN)
async def test_a_found_locator_resolves_to_the_same_text_on_a_later_use(
    derivations: Bench, name: str, media_type: str, query: str
) -> None:
    page = await derivations.capture((PAGES / name).read_bytes(), media_type)
    first = await derivations.derive(page["artifact_id"])
    scope = first.representation.select(None)
    found, _ = first.representation.find(scope, query, False, 5, 10)
    assert found
    later = await derivations.derive(page["artifact_id"])
    assert later.structured["artifact_id"] == first.structured["artifact_id"]
    for item in found:
        assert later.representation.text[item.start : item.end] == first.representation.text[item.start : item.end]
        assert later.representation.locator(item.block, item.start, item.end) == first.representation.locator(
            item.block, item.start, item.end
        )
    assert await derivations.content(first.text["artifact_id"]) == first.representation.text.encode()
    assert await derivations.content(first.structured["artifact_id"]) == document_bytes(first.document)
