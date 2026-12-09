"""Recognition of bot-detection challenge pages.

A marker names an interstitial: a page whose purpose is to hold the visitor at
a challenge. Many vendors load scripts on every page of a protected site, and
reCAPTCHA, hCaptcha and Turnstile widgets sit on ordinary contact and login
forms, so those scripts and widgets are never markers on their own. A marker
is a challenge-specific header, element or frame. A widget counts only inside
one of those interstitials. Matching reads headers, script and frame sources
and element ids and classes, never prose, so a page that discusses a challenge
service is not taken for a challenge.

``CHALLENGE_MARKERS_VERSION`` identifies the list and changes whenever a
marker is added, removed or altered.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from html.parser import HTMLParser

from grenslan.retrieval.html_signals import decode_prefix

CHALLENGE_MARKERS_VERSION = "1"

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


def detect_challenge(headers: Mapping[str, str], body: bytes | None, *, limit: int) -> tuple[str, ...]:
    """Return the sorted names of the challenge markers present.

    ``body`` may be ``None`` when the response body was not kept; headers are
    still checked. Only the first ``limit`` bytes of the body are read.
    """
    found: set[str] = set()
    lowered = {name.lower(): value for name, value in headers.items()}
    if lowered.get("cf-mitigated", "").strip().lower() == "challenge":
        found.add("cloudflare.header")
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
