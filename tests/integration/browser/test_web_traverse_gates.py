"""``web_traverse`` end to end over HTTPS REST and MCP, with the real confined Chromium (gate R-G16).

The service runs in the lab of ``test_web_open_gates``, started from configuration files and called only through
its public interfaces; every answer is checked against the published output schema. Each page of a traversal is
acquired as a ``web_open`` item, so a page whose content is built by script is rendered for a caller holding
``browser_render``, and its links are read from the rendered document it publishes, never from a frame's.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_browser_provider import ORIGIN, Lab, in_lab
from test_web_open_gates import SHADOW, Gate, deployed, item_of
from web_open_fixtures import HTML

pytestmark = [pytest.mark.browser, pytest.mark.integration]

TOOLS = ("web_traverse",)


def _article(text: str) -> bytes:
    return f"<!doctype html><title>{text}</title><body><article><p>{text}</p></article></body>".encode()


# Links and a frame exist only once the script has run; the served HTML holds no anchor and no frame.
SCRIPT_BUILT = b"""<!doctype html><title>index</title><body><script>
for (const name of ['a', 'b']) {
  const link = document.createElement('a');
  link.href = '/t/' + name;
  link.textContent = 'Chapter ' + name;
  document.body.appendChild(link);
}
const frame = document.createElement('iframe');
frame.src = '/t/frame';
document.body.appendChild(frame);
</script></body>"""

FRAME = b"<!doctype html><title>frame</title><body><a href='/t/framed'>Only in the frame</a></body>"

# A self-clearing challenge whose page, once it shows, links to a chapter.
CHALLENGED = b"""<!doctype html><title>Just a moment...</title><body>
<div id="cf-challenge-running">Checking your browser</div>
<script>
setTimeout(() => {
  document.getElementById('cf-' + 'challenge-running').remove();
  const link = document.createElement('a');
  link.href = '/t/a';
  link.textContent = 'The repair article';
  document.body.appendChild(link);
}, 1500);
</script></body>"""

PAGES: dict[str, tuple[int, list[tuple[str, str]], bytes]] = {
    "/t/index": (200, HTML, SCRIPT_BUILT),
    "/t/a": (200, HTML, _article("Chapter a body")),
    "/t/b": (200, HTML, _article("Chapter b body")),
    "/t/frame": (200, HTML, FRAME),
    "/t/framed": (200, HTML, _article("Framed")),
    "/t/challenged": (200, HTML, CHALLENGED),
}


async def traverse(gate: Gate, caller: str, *, via: str = "rest", **arguments: Any) -> dict[str, Any]:
    return await gate.call(caller, "web_traverse", {"max_depth": 1, "max_pages": 10, **arguments}, via=via)


def visited(envelope: dict[str, Any]) -> list[str]:
    return [item["requested_url"] for item in envelope["result"]["items"]]


@pytest.mark.gate("R-G16")
def test_script_built_page_is_rendered_and_its_links_followed() -> None:
    """A page whose links exist only after its scripts run is rendered on ``auto`` for a caller holding
    ``browser_render``, and the links of the document it publishes are followed, in document order."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, tools=TOOLS) as gate:
            lab.server.routes.responses.update(PAGES)
            return {"envelope": await traverse(gate, "renderer", url=f"{ORIGIN}/t/index", via="mcp")}

    envelope = in_lab(scenario)["envelope"]
    assert envelope["status"] == "completed", envelope
    assert visited(envelope) == [f"{ORIGIN}/t/index", f"{ORIGIN}/t/a", f"{ORIGIN}/t/b"]
    start = item_of(envelope)
    assert start["method"] == "browser"
    assert start["conditions"] == ["auto_escalated:script_shell", SHADOW]
    chapters = [item_of(envelope, index) for index in (1, 2)]
    assert [chapter["method"] for chapter in chapters] == ["http", "http"]
    assert [chapter["content"] for chapter in chapters] == [["Chapter a body"], ["Chapter b body"]]
    assert envelope["result"]["coverage"]["complete"] is True


@pytest.mark.gate("R-G16")
def test_without_browser_render_script_page_stays_direct_and_says_so() -> None:
    """For a caller without ``browser_render`` the script-built page stays on direct HTTP with an issue saying
    rendering might produce more; it holds no links, so nothing else is visited and no browser is opened."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, tools=TOOLS) as gate:
            lab.server.routes.responses.update(PAGES)
            before = gate.sessions()
            envelope = await traverse(gate, "plain", url=f"{ORIGIN}/t/index")
            return {"envelope": envelope, "sessions": gate.sessions() - before}

    result = in_lab(scenario)
    envelope = result["envelope"]
    assert visited(envelope) == [f"{ORIGIN}/t/index"]
    start = item_of(envelope)
    assert start["method"] == "http"
    assert start["codes"] == ["unsupported_capability"]
    assert "browser_render" in " ".join(message for _, message in start["issues"])
    assert envelope["status"] == "partial"
    assert result["sessions"] == 0


@pytest.mark.gate("R-G16")
def test_cached_render_still_yields_links() -> None:
    """A second traversal is answered from the retrieval cache, page for page, and the rendered page's links are
    still read from the document it kept: the same pages, in the same order, with no new browser session."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, tools=TOOLS) as gate:
            lab.server.routes.responses.update(PAGES)
            first = await traverse(gate, "renderer", url=f"{ORIGIN}/t/index")
            between = gate.sessions()
            second = await traverse(gate, "renderer", url=f"{ORIGIN}/t/index")
            return {"first": first, "second": second, "new_sessions": gate.sessions() - between}

    result = in_lab(scenario)
    assert (
        visited(result["second"])
        == visited(result["first"])
        == [
            f"{ORIGIN}/t/index",
            f"{ORIGIN}/t/a",
            f"{ORIGIN}/t/b",
        ]
    )
    statuses = [item_of(result["second"], index)["capture"]["cache_status"] for index in range(3)]
    assert statuses == ["hit", "hit", "hit"]
    assert result["new_sessions"] == 0
    assert result["second"]["status"] == "completed"


@pytest.mark.gate("R-G16")
def test_challenge_page_refused_under_refuse_and_rendered_under_pass() -> None:
    """Under the default ``refuse`` a challenged start page fails the call ``access_restricted`` and nothing is
    followed. Under ``allow_passive``, a caller holding ``browser_challenge`` who asks for ``pass`` gets the page
    the challenge shows once it clears, and its links are followed."""

    async def refused(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, tools=TOOLS) as gate:
            lab.server.routes.responses.update(PAGES)
            envelope = await traverse(gate, "challenger", url=f"{ORIGIN}/t/challenged", challenges="pass")
            return {"envelope": envelope, "chapter": gate.count("/t/a")}

    async def passed(lab: Lab) -> dict[str, Any]:
        settings = {"challenges": "allow_passive", "challenge_wait_ms": 4000}
        async with deployed(lab, retrieval=settings, tools=TOOLS) as gate:
            lab.server.routes.responses.update(PAGES)
            envelope = await traverse(gate, "challenger", url=f"{ORIGIN}/t/challenged", challenges="pass")
            return {"envelope": envelope}

    refusal = in_lab(refused)
    envelope = refusal["envelope"]
    assert envelope["status"] == "failed", envelope
    assert item_of(envelope)["codes"] == ["access_restricted"]
    assert visited(envelope) == [f"{ORIGIN}/t/challenged"]
    assert refusal["chapter"] == 0

    envelope = in_lab(passed)["envelope"]
    assert envelope["status"] == "completed", envelope
    assert visited(envelope) == [f"{ORIGIN}/t/challenged", f"{ORIGIN}/t/a"]
    start = item_of(envelope)
    assert start["method"] == "browser"
    assert "auto_escalated:challenge" in start["conditions"]


@pytest.mark.gate("R-G16")
def test_frame_links_are_not_followed() -> None:
    """A frame's links belong to another document: the rendered page's own links are followed, the link inside
    its frame is never requested, and the frame's address is not visited as a page."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, tools=TOOLS) as gate:
            lab.server.routes.responses.update(PAGES)
            envelope = await traverse(gate, "renderer", url=f"{ORIGIN}/t/index", max_depth=2)
            return {"envelope": envelope, "framed": gate.count("/t/framed")}

    result = in_lab(scenario)
    assert f"{ORIGIN}/t/framed" not in visited(result["envelope"])
    assert f"{ORIGIN}/t/frame" not in visited(result["envelope"])
    assert result["framed"] == 0
