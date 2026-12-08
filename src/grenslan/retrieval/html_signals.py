"""Cheap structural signals from the start of an HTML document.

``inspect_html`` reads at most ``limit`` bytes and counts script elements and
visible text so a caller can tell a script-only shell from a server-rendered
page. It never raises: undecodable bytes are replaced and malformed markup is
tolerated.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from html.parser import HTMLParser

_HIDDEN_TEXT_TAGS = frozenset({"script", "style", "noscript", "template"})
_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.IGNORECASE)
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class HtmlSignals:
    """What the inspected prefix of a document showed."""

    script_elements: int
    visible_text_chars: int
    inspected_bytes: int
    cut: bool


class _Signals(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts = 0
        self.chars = 0
        self._hidden = 0
        self._after_space = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.scripts += 1
        if tag in _HIDDEN_TEXT_TAGS:
            self._hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN_TEXT_TAGS and self._hidden:
            self._hidden -= 1

    def handle_data(self, data: str) -> None:
        if self._hidden:
            return
        text = _WHITESPACE.sub(" ", data)
        for char in text:
            if char == " ":
                if self._after_space:
                    continue
                self._after_space = True
            else:
                self._after_space = False
            self.chars += 1


def decode_prefix(data: bytes, *, complete: bool = True) -> str:
    """Decode with a valid declared charset, else UTF-8 with replacement.

    When ``complete`` is false the bytes end at an arbitrary cut, so an
    unfinished trailing character is dropped instead of reported as damage.
    """
    name = "utf-8"
    match = _CHARSET.search(data[:4096])
    if match is not None:
        declared = match.group(1).decode("ascii", "replace")
        try:
            if codecs.lookup(declared)._is_text_encoding:
                name = declared
        except LookupError:
            pass
    try:
        return codecs.getincrementaldecoder(name)(errors="replace").decode(data, final=complete)
    except LookupError, ValueError:
        return data.decode("utf-8", errors="replace")


def inspect_html(data: bytes, *, limit: int) -> HtmlSignals:
    """Count script elements and visible text in the first ``limit`` bytes."""
    window = data[: max(limit, 0)]
    parser = _Signals()
    parser.feed(decode_prefix(window, complete=len(window) == len(data)))
    parser.close()
    return HtmlSignals(
        script_elements=parser.scripts,
        visible_text_chars=parser.chars,
        inspected_bytes=len(window),
        cut=len(data) > len(window),
    )
