"""Turn a captured challenge page into a regression fixture that holds only what the detector reads.

``grenslan.retrieval.challenges`` matches headers, element ids and classes, and
the sources of scripts and frames, never prose. A fixture keeps exactly those:
one empty element per element that has an ``id``, a ``class`` or (on ``script`` and
``iframe``) a ``src``, with the query and fragment of every source removed.
Text, comments, inline scripts and styles, ``meta`` and every other attribute
are dropped, so a fixture carries no site content, cookies, tokens or client
identifiers. Only the first ``READ_LIMIT`` bytes are read, as the detector
reads them, so a marker beyond that window cannot enter a fixture.

A fixture is refused (``FixtureRefused``) when its stripped body still looks
like it holds a token or identifier (``leaks``: a long token-like run, a UUID,
a word of 12 or more letters and digits that holds a digit, query characters,
or a denylisted name, in a tag name or a kept value), or when it does not give the
same markers as the raw page did.
"""

from __future__ import annotations

import dataclasses
import html
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.retrieval.challenges import CHALLENGE_MARKERS_VERSION, body_may_hold_markers, detect_challenge
from grenslan.retrieval.html_signals import decode_prefix

# How much of a body the service reads for markers, by default.
READ_LIMIT = RetrievalSettings().auto_render_inspect_bytes

_PREAMBLE = b"<!doctype html><html><body>"
_CLOSING = b"</body></html>"
_SOURCE_TAGS = ("script", "iframe")
# A run this long of token characters inside one class name, id or source segment looks like an identifier.
_TOKEN_RUN = re.compile(r"[A-Za-z0-9+_]{24,}")
# A word of 12 or more letters and digits that holds a digit looks like a generated identifier (a hex request ID, a
# number, a token segment); vendor words such as ``px-captcha-error-message`` hold no digit.
_IDENTIFIER = re.compile(r"[A-Za-z0-9]{12,}")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_DENYLIST = ("cid", "cookie", "hsh", "_pxuuid")


class FixtureRefused(Exception):
    """A captured page that cannot become a fixture; the message says why."""


def _bare_source(value: str) -> str:
    parts = urlsplit(value.strip())
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


class _Kept(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, list[tuple[str, str]]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value for key, value in attrs if value}
        kept: list[tuple[str, str]] = [(key, values[key]) for key in ("id", "class") if key in values]
        if tag in _SOURCE_TAGS and "src" in values:
            kept.append(("src", _bare_source(values["src"])))
        if kept:
            self.tags.append((tag, kept))


def strip_page(raw: bytes, *, limit: int = READ_LIMIT) -> bytes:
    """The fixture body of ``raw``: an empty element per kept element of its first ``limit`` bytes."""
    window = raw[: max(limit, 0)]
    parser = _Kept()
    parser.feed(decode_prefix(window, complete=len(window) == len(raw)))
    parser.close()
    out = [_PREAMBLE]
    for tag, kept in parser.tags:
        attributes = "".join(f' {key}="{html.escape(value, quote=True)}"' for key, value in kept)
        # Each element is closed at once: an open ``script`` or ``style`` would make the parser read every later
        # tag as its text.
        out.append(f"<{tag}{attributes}></{tag}>".encode())
    out.append(_CLOSING)
    return b"".join(out)


class _Attributes(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.values: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # A tag name is copied from the page as it is, so a custom element's name is checked like a value.
        self.values.append(("tag", tag))
        self.values.extend((key, value) for key, value in attrs if value)


def leaks(stripped: bytes) -> list[str]:
    """Why ``stripped`` might still hold a token or identifier; empty when it looks safe."""
    problems: list[str] = []
    text = stripped.decode("utf-8", "replace")
    lowered = text.lower()
    problems.extend(f"contains {word!r}" for word in _DENYLIST if word in lowered)
    parser = _Attributes()
    parser.feed(text)
    parser.close()
    for key, value in parser.values:
        if any(character in value for character in "?=&"):
            problems.append(f"{key} value carries query characters")
        pieces = value.split("/") if key == "src" else value.split()
        problems.extend(f"{key} value holds a token-like run" for piece in pieces if _TOKEN_RUN.search(piece))
        if _UUID.search(value) or any(
            any(character.isdigit() for character in word) for word in _IDENTIFIER.findall(value)
        ):
            problems.append(f"{key} value holds an identifier-like word")
    return problems


@dataclass(frozen=True)
class Sidecar:
    """What is known about a fixture's capture, and the markers it must give."""

    vendor: str
    site: str
    path: str
    route: str
    captured_on: str
    http_status: int | None
    content_type: str | None
    signal_headers: tuple[tuple[str, str], ...]
    headers_captured: bool
    user_agent: str
    markers_version_at_capture: str
    expected_markers: tuple[str, ...]
    kind: str

    def to_json(self) -> str:
        return json.dumps(dataclasses.asdict(self), indent=1) + "\n"

    @classmethod
    def from_json(cls, text: str) -> Sidecar:
        data = json.loads(text)
        data["signal_headers"] = tuple((str(name), str(value)) for name, value in data["signal_headers"])
        data["expected_markers"] = tuple(data["expected_markers"])
        return cls(**data)


def _markers(headers: Mapping[str, str], body: bytes, content_type: str | None) -> tuple[str, ...]:
    return detect_challenge(headers, body if body_may_hold_markers(content_type) else None, limit=READ_LIMIT)


def make_fixture(
    raw: bytes, sidecar_fields: Mapping[str, object], *, headers: Mapping[str, str]
) -> tuple[bytes, Sidecar]:
    """Strip ``raw`` and describe it; raises ``FixtureRefused`` when the result leaks or changes the markers."""
    content_type = sidecar_fields.get("content_type")
    if content_type is not None and not isinstance(content_type, str):
        raise FixtureRefused("content_type must be a string or None")
    body = strip_page(raw)
    problems = leaks(body)
    if problems:
        raise FixtureRefused("the stripped page may hold identifiers: " + "; ".join(problems))
    found = _markers(headers, body, content_type)
    original = _markers(headers, raw, content_type)
    if found != original:
        raise FixtureRefused(f"stripping changed the markers from {original} to {found}")
    fields = {**sidecar_fields, "expected_markers": found, "markers_version_at_capture": CHALLENGE_MARKERS_VERSION}
    return body, Sidecar(**fields)  # type: ignore[arg-type]


def write_fixture(directory: Path, name: str, body: bytes, sidecar: Sidecar) -> None:
    """Write ``name.html`` and ``name.json`` into ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.html").write_bytes(body)
    (directory / f"{name}.json").write_text(sidecar.to_json(), encoding="utf-8")
