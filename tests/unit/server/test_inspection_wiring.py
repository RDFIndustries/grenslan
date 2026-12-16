"""The inspection tools are served: they need a content reader, run sync or async, and explain their limits."""

from __future__ import annotations

from grenslan.server.runner import ASYNC_TOOLS, TOOL_REQUIREMENTS
from grenslan.service.web_inspect import inspection_note

TOOLS = ("web_read", "web_find", "web_links")


def test_each_tool_needs_a_content_reader_and_may_run_async() -> None:
    for tool in TOOLS:
        assert TOOL_REQUIREMENTS[tool] == ("content.read",)
        assert tool in ASYNC_TOOLS


def test_each_note_states_what_the_tool_does_not_do() -> None:
    assert "never acquiring it again" in inspection_note("web_read")()
    assert "regular expressions are not supported" in inspection_note("web_find")()
    assert "main content only" in inspection_note("web_links")()
    assert all("artifact_get" in inspection_note(tool)() for tool in TOOLS)
