"""``web_search`` with ``retrieve`` end to end over HTTPS REST and MCP, with the real confined Chromium (gate R-G17).

The service runs in the lab of ``test_web_open_gates``, started from configuration files and called only through
its public interfaces; every answer is checked against the published output schema. The search provider is a
fixture whose results point at lab pages; each result read is acquired as a ``web_open`` item would be.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_browser_provider import ORIGIN, Lab, in_lab
from test_web_open_gates import Gate, deployed
from web_open_fixtures import HTML

from grenslan.providers.contract import Discovery

pytestmark = [pytest.mark.browser, pytest.mark.integration]

WORDS = "Torque the head bolts in three stages to the specified values. " * 6


def _article(text: str) -> bytes:
    return f"<!doctype html><title>{text[:20]}</title><body><article><p>{text}</p></article></body>".encode()


# The page's text exists only once the script has run; the served HTML shows a short placeholder.
SCRIPT_BUILT = f"""<!doctype html><title>shell</title><body><p>Loading...</p><script>
const article = document.createElement('article');
article.textContent = {WORDS!r};
document.body.appendChild(article);
</script></body>""".encode()

CHALLENGED = b"""<!doctype html><title>Just a moment...</title><body>
<div id="cf-challenge-running">Checking your browser</div></body>"""

PAGES: dict[str, tuple[int, list[tuple[str, str]], bytes]] = {
    "/s/a": (200, HTML, _article("Page a " + WORDS)),
    "/s/b": (200, HTML, _article("Page b " + WORDS)),
    "/s/c": (200, HTML, _article("Page c " + WORDS)),
    "/s/shell": (200, HTML, SCRIPT_BUILT),
    "/s/challenged": (200, HTML, CHALLENGED),
}


def results(*paths: str) -> tuple[Discovery, ...]:
    return tuple(
        Discovery(original_rank=n, url=f"{ORIGIN}/s/{path}", title=path, snippet=f"snippet of {path}")
        for n, path in enumerate(paths, 1)
    )


async def search(gate: Gate, caller: str, *, via: str = "rest", **retrieve: Any) -> dict[str, Any]:
    return await gate.call(
        caller, "web_search", {"query": "944 head bolts", "retrieve": {"max_sources": 1, **retrieve}}, via=via
    )


def retrieved(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    """Each retrieved item as plain data: URL, status, issue codes, route, the result it came from and its text."""
    out = []
    for item in envelope["result"].get("retrieved", ()):
        retrieval = item.get("retrieval") or {}
        out.append(
            {
                "url": item["requested_url"],
                "status": item["status"],
                "codes": [issue["code"] for issue in item["issues"]],
                "method": (retrieval.get("capture") or {}).get("method"),
                "source": item["discovery_source_id"],
                "text": "".join(entry.get("text", "") for entry in retrieval.get("content", ())),
            }
        )
    return out


@pytest.mark.gate("R-G17")
def test_mcp_and_rest_retrieve_the_same_pages() -> None:
    """The same search with ``retrieve`` over REST and over MCP reads the same three pages, in result order, each
    linked to its discovery result, with text read from the page and never from the search snippet."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, search=results("a", "b", "c")) as gate:
            lab.server.routes.responses.update(PAGES)
            rest = await search(gate, "renderer", max_sources=3)
            mcp = await search(gate, "renderer", via="mcp", max_sources=3, representation="text")
            return {"rest": rest, "mcp": mcp}

    result = in_lab(scenario)
    for envelope in (result["rest"], result["mcp"]):
        assert envelope["status"] == "completed", envelope
        sources = [entry["source_id"] for entry in envelope["result"]["results"]]
        items = retrieved(envelope)
        assert [item["url"] for item in items] == [f"{ORIGIN}/s/{path}" for path in ("a", "b", "c")]
        assert [item["source"] for item in items] == sources
        assert [item["method"] for item in items] == ["http", "http", "http"]
        for item, path in zip(items, ("a", "b", "c"), strict=True):
            assert item["text"].startswith(f"Page {path}")
            assert "snippet" not in item["text"]
    rest_items = [(item["url"], item["text"]) for item in retrieved(result["rest"])]
    assert rest_items == [(item["url"], item["text"]) for item in retrieved(result["mcp"])]


@pytest.mark.gate("R-G17")
def test_script_shell_result_is_rendered_with_browser_render() -> None:
    """A result whose text is built by script is rendered for a caller holding ``browser_render`` and counts as
    read. For a caller without it the page stays on direct HTTP, is not readable, and the next result is read."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, search=results("shell", "a")) as gate:
            lab.server.routes.responses.update(PAGES)
            return {"renderer": await search(gate, "renderer"), "plain": await search(gate, "plain")}

    result = in_lab(scenario)
    rendered = retrieved(result["renderer"])
    assert [item["url"] for item in rendered] == [f"{ORIGIN}/s/shell"]
    assert rendered[0]["method"] == "browser"
    assert WORDS.strip() in rendered[0]["text"]
    assert result["renderer"]["status"] == "completed"
    plain = retrieved(result["plain"])
    assert [item["url"] for item in plain] == [f"{ORIGIN}/s/shell", f"{ORIGIN}/s/a"]
    assert plain[0]["method"] == "http"
    assert "unsupported_capability" in plain[0]["codes"]
    assert plain[1]["text"].startswith("Page a")
    assert result["plain"]["status"] == "completed"


@pytest.mark.gate("R-G17")
def test_refused_challenge_falls_through_to_the_next_result() -> None:
    """Under the default ``refuse`` a challenged result fails ``access_restricted`` and is kept as an attempt; the
    next result is read in its place."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, search=results("challenged", "a")) as gate:
            lab.server.routes.responses.update(PAGES)
            return {"envelope": await search(gate, "renderer")}

    envelope = in_lab(scenario)["envelope"]
    items = retrieved(envelope)
    assert [item["url"] for item in items] == [f"{ORIGIN}/s/challenged", f"{ORIGIN}/s/a"]
    assert items[0]["status"] == "failed"
    assert items[0]["codes"] == ["access_restricted"]
    assert items[1]["text"].startswith("Page a")
    assert envelope["status"] == "completed"
    assert [issue.get("item_index") for issue in envelope["issues"] if issue.get("item_index") is not None] == [0]
