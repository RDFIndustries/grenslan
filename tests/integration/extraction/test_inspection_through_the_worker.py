"""``web_read``, ``web_find`` and ``web_links`` over captures parsed by the confined worker (E-G04, E-G05, E-G06)."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from derivation_fixtures import CONTEXT, PAGES, Bench, bench, capture_schema, require_namespaces

from grenslan.contracts.envelope import Status
from grenslan.service.continuations import ContinuationStore
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.web_inspect import Inspection, WebFindHandler, WebLinksHandler, WebReadHandler

pytestmark = [pytest.mark.slow]

GOLDEN = [
    ("golden-article.html", "text/html", "velocity"),
    ("golden.md", "text/markdown", "velocity"),
    ("golden.csv", "text/csv", "windy"),
    ("golden.json", "application/json", "Calm"),
]


class Tools:
    def __init__(self, made: Bench) -> None:
        self.bench = made
        inspection = Inspection(
            made.store,
            made.service,
            ContinuationStore(lifetime_seconds=900),
            made.providers,
            {"max_output_bytes": 1 << 20, "timeout_ms": 60_000},
        )
        self.read = WebReadHandler(inspection)
        self.find = WebFindHandler(inspection)
        self.links = WebLinksHandler(inspection)

    async def call(self, tool: str, **arguments: Any) -> ToolOutcome:
        handler: Any = {"web_read": self.read, "web_find": self.find, "web_links": self.links}[tool]
        outcome: ToolOutcome = await handler(
            Invocation(
                request_id="req_" + secrets.token_hex(8),
                tool=tool,
                arguments=arguments,
                context=CONTEXT,
                principal="p",
            )
        )
        return outcome


@pytest.fixture
async def tools(tmp_path: Path) -> AsyncIterator[Tools]:
    require_namespaces()
    async with bench(tmp_path) as made:
        yield Tools(made)


@pytest.mark.gate("E-G04")
@pytest.mark.parametrize(("name", "media_type", "query"), GOLDEN)
async def test_every_found_locator_reads_back_its_text(tools: Tools, name: str, media_type: str, query: str) -> None:
    page = await tools.bench.capture((PAGES / name).read_bytes(), media_type)
    found = await tools.call("web_find", resource_uri=page["uri"], query=query)
    assert found.status is Status.COMPLETED, found.issues
    assert found.result is not None
    assert found.result["matches"]
    for match in found.result["matches"]:
        read = await tools.call(
            "web_read", resource_uri=page["uri"], character_range=match["locator"]["character_range"]
        )
        assert read.result is not None
        assert "".join(item["text"] for item in read.result["content"]) == match["text"]


@pytest.mark.gate("E-G06")
async def test_a_capped_read_resumes_to_the_end_with_the_capture_on_every_page(tools: Tools) -> None:
    page = await tools.bench.capture((PAGES / "golden-article.html").read_bytes(), "text/html")
    whole = await tools.call("web_read", resource_uri=page["uri"])
    assert whole.result is not None
    expected = "".join(item["text"] for item in whole.result["content"])
    sections = {item["locator"].get("section") for item in whole.result["content"]} - {None}
    assert len(sections) > 1
    pieces: list[str] = []
    outcome = await tools.call("web_read", resource_uri=page["uri"], max_chars=120)
    pages = 0
    while True:
        assert outcome.status is Status.COMPLETED
        assert outcome.result is not None
        assert outcome.result["capture"] == whole.result["capture"]
        pieces += [item["text"] for item in outcome.result["content"]]
        pages += 1
        token = outcome.result.get("continuation")
        if token is None:
            break
        assert outcome.result["omitted"] is True
        outcome = await tools.call("web_read", resource_uri=page["uri"], max_chars=120, continuation=token)
    assert pages > 2
    assert "".join(pieces) == expected


@pytest.mark.gate("E-G05")
async def test_results_carry_the_acquisition_record(tools: Tools) -> None:
    page = await tools.bench.capture(
        (PAGES / "golden-article.html").read_bytes(), "text/html", requested_url="https://example.test/start"
    )
    validator = capture_schema()
    for tool, arguments in (("web_read", {}), ("web_find", {"query": "flow"}), ("web_links", {})):
        outcome = await tools.call(tool, resource_uri=page["uri"], **arguments)
        assert outcome.result is not None
        capture = outcome.result["capture"]
        assert not list(validator.iter_errors(capture))
        assert capture["requested_url"] == "https://example.test/start"
        assert capture["final_url"] == "https://example.test/page"
        assert capture["method"] == "http"
        assert capture["cache_status"] == "live"
        assert capture["media_type"] == "text/html"
        assert "captured_at" in capture


async def test_links_of_a_golden_page_are_resolved(tools: Tools) -> None:
    page = await tools.bench.capture((PAGES / "golden-article.html").read_bytes(), "text/html")
    outcome = await tools.call("web_links", resource_uri=page["uri"])
    assert outcome.status is Status.COMPLETED
    assert outcome.result is not None
    listed = outcome.result["links"]
    assert listed
    for link in listed:
        if "resolved_url" in link:
            assert link["resolved_url"].startswith(("http://", "https://"))
