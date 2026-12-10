"""Recognition of bot-detection challenge pages.

A marker names an interstitial: a page whose purpose is to hold the visitor at
a challenge. Many vendors load scripts on every page of a protected site, and
reCAPTCHA, hCaptcha and Turnstile widgets sit on ordinary contact and login
forms, so those scripts and widgets are never markers on their own. A marker
is a challenge-specific header, element or frame. A widget counts only inside
one of those interstitials. A vendor's block header is a marker too: PerimeterX
builds its interstitial with script, so the document it serves carries no
structural marker, only ``x-px-blocked``. Matching reads headers, script and frame sources
and element ids and classes, never prose, so a page that discusses a challenge
service is not taken for a challenge.

``CHALLENGE_MARKERS_VERSION`` identifies the list and changes whenever a
marker is added, removed or altered.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from html.parser import HTMLParser

from grenslan.retrieval.html_signals import decode_prefix

CHALLENGE_MARKERS_VERSION = "2"

# Every response header name ``detect_challenge`` reads, lower-case.
CHALLENGE_SIGNAL_HEADERS = frozenset({"cf-mitigated", "x-px-blocked"})
# The longest header value reported as a signal header.
SIGNAL_HEADER_VALUE_LIMIT = 1024

_CLOUDFLARE_PLATFORM = "/cdn-cgi/challenge-platform/"
# The declared types a browser renders as a page. ``unknown/unknown`` and
# ``application/unknown`` declare nothing, and a browser sniffs them.
_MARKUP_TYPES = frozenset({"text/html", "application/xhtml+xml", "unknown/unknown", "application/unknown"})
_MEDIA_TYPE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*")


def body_may_hold_markers(content_type: str | None) -> bool:
    """Whether a body served with ``content_type`` is read for challenge markers.

    Markers are element structure, so only a body a browser would treat as a
    page can carry them: one declared HTML or XHTML, or one with no
    recognizable type or a declared unknown type (``unknown/unknown``,
    ``application/unknown``), which a browser sniffs. In any other body, such as
    plain text, Markdown or a script, markup is quoted text, and reading it
    would take a page that discusses a challenge for a challenge. Headers are
    checked whatever the type.
    """
    if content_type is None:
        return True
    essence = content_type.split(";", 1)[0].strip().lower()
    return essence in _MARKUP_TYPES or not _MEDIA_TYPE.fullmatch(essence)


class _Structure(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sources: list[str] = []
        self.frame_sources: list[str] = []
        self.names: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for key, value in attrs:
            if not value:
                continue
            lowered = value.strip().lower()
            if key == "src" and tag in ("script", "iframe"):
                self.sources.append(lowered)
                if tag == "iframe":
                    self.frame_sources.append(lowered)
            elif key == "id":
                self.names.add(lowered)
            elif key == "class":
                self.names.update(lowered.split())


def _structure(body: bytes | None, limit: int) -> _Structure:
    parsed = _Structure()
    if not body:
        return parsed
    window = body[: max(limit, 0)]
    parsed.feed(decode_prefix(window, complete=len(window) == len(body)))
    parsed.close()
    return parsed


def is_signal_header_value(value: object) -> bool:
    """Whether ``value`` is a string short enough, and free of control characters, to report as a signal header."""
    return (
        isinstance(value, str)
        and len(value) <= SIGNAL_HEADER_VALUE_LIMIT
        and not any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    )


def signal_header_values(headers: Sequence[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """The challenge signal headers of a response, as (name, value) pairs sorted by name.

    Names are lower-cased and only those in ``CHALLENGE_SIGNAL_HEADERS`` are kept. Of a repeated header the first
    value that carries a challenge marker is kept, else the first value, so a marker in any value is seen. A value
    over ``SIGNAL_HEADER_VALUE_LIMIT`` characters or holding a control character is omitted.
    """
    values: dict[str, list[str]] = {}
    for name, value in headers:
        lowered = name.lower()
        if lowered in CHALLENGE_SIGNAL_HEADERS:
            values.setdefault(lowered, []).append(value)
    kept: dict[str, str] = {}
    for name, candidates in values.items():
        marked = (value for value in candidates if detect_challenge({name: value}, None, limit=0))
        value = next(marked, candidates[0])
        if is_signal_header_value(value):
            kept[name] = value
    return tuple(sorted(kept.items()))


def detect_challenge(headers: Mapping[str, str], body: bytes | None, *, limit: int) -> tuple[str, ...]:
    """Return the sorted names of the challenge markers present.

    ``body`` may be ``None`` when the response body was not kept; headers are
    still checked. Only the first ``limit`` bytes of the body are read.
    """
    found: set[str] = set()
    lowered = {name.lower(): value for name, value in headers.items()}
    if lowered.get("cf-mitigated", "").strip().lower() == "challenge":
        found.add("cloudflare.header")
    if lowered.get("x-px-blocked", "").strip() == "1":
        found.add("perimeterx.header")
    page = _structure(body, limit)
    platform = any(_CLOUDFLARE_PLATFORM in source for source in page.sources)
    if (
        "cf-challenge-running" in page.names
        or any(name.startswith("cf-chl") for name in page.names)
        or (platform and "challenge-form" in page.names)
    ):
        found.add("cloudflare.interstitial")
    if "px-captcha" in page.names:
        found.add("perimeterx.captcha")
    if any("captcha-delivery.com" in source for source in page.sources):
        found.add("datadome.captcha")
    if any("_incapsula_resource" in source for source in page.frame_sources):
        found.add("imperva.resource")
    if "sec-if-cpt-container" in page.names or any("/_sec/cp_challenge/" in source for source in page.sources):
        found.add("akamai.interstitial")
    return tuple(sorted(found))
