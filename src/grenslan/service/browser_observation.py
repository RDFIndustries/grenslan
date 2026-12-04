"""The core's rules for a browser observation, applied to any provider's answer (TOOL_CONTRACT TC-020; R-G06).

A provider's observation is page-controlled data. Before it reaches a consumer
the core re-checks it, whatever the provider already did:

- every string is made inert by removing C0 and C1 control characters other
  than ``\\n`` and ``\\t``, and by replacing each lone UTF-16 surrogate, which
  a page script can make and which has no UTF-8 encoding, with U+FFFD;
- the text is cut to ``max_chars``; heading text, link anchor text and element
  names and texts to ``NAME_LIMIT`` characters;
- at most ``MAX_ITEMS`` headings, links and elements are kept;
- a link whose ``original_url`` is empty or longer than ``URL_LIMIT`` is
  dropped. A resolved URL is kept only when it is an http(s) URL of at most
  ``URL_LIMIT`` characters made only of characters a URI may carry; otherwise
  the link keeps its ``original_url`` with relation ``unknown``;
- roles and actions are checked against ``ROLE_ACTIONS``. It repeats the
  browser package's table, because the core does not depend on that optional
  package.

A part that was not requested is None. A requested part is always present,
empty when the page had none of it; a requested part the provider did not
return at all is also empty, and is named in ``Cleaned.missing``. Every bound
that cuts something is reported in ``Cleaned.cut``. ``bound_output`` then keeps
a whole result within the effective output limit, leaving a part it cuts to
nothing present and empty.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from grenslan.providers import contract as pc

__all__ = [
    "DEFAULT_INCLUDE",
    "DEFAULT_MAX_CHARS",
    "MAX_ITEMS",
    "NAME_LIMIT",
    "ROLE_ACTIONS",
    "URL_LIMIT",
    "Cleaned",
    "ElementView",
    "HeadingView",
    "LinkView",
    "bound_output",
    "clean",
    "inert",
    "output_size",
    "relation",
    "without_surrogates",
]

DEFAULT_INCLUDE = ("text", "headings", "links", "elements")
DEFAULT_MAX_CHARS = 16_000
MAX_ITEMS = 200
NAME_LIMIT = 512
URL_LIMIT = 2048

ROLE_ACTIONS: Mapping[str, tuple[str, ...]] = {
    "link": ("click",),
    "button": ("click",),
    "textbox": ("fill", "press"),
    "searchbox": ("fill", "press"),
    "combobox": ("select",),
    "checkbox": ("click",),
    "radio": ("click",),
    "switch": ("click",),
    "option": (),
    "menuitem": (),
    "tab": (),
}

_HEADING_LEVELS = range(1, 7)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# A code point in the surrogate range can only be half of a UTF-16 pair that lost its other half; Python strings
# hold valid pairs as single code points.
_SURROGATE = re.compile(r"[\ud800-\udfff]")
# The characters RFC 3986 allows in a URI. A browser's serialized URL percent-encodes everything else, so a
# resolved URL with any other character did not come from one and is not passed on.
_URI = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
# The parts of a result that bound_output cuts, in order: whole trailing items first, the text last.
_CUT_ORDER = ("elements", "links", "headings")

Relation = Literal["internal", "external", "unknown"]


@dataclass(frozen=True, slots=True)
class HeadingView:
    text: str
    level: int


@dataclass(frozen=True, slots=True)
class LinkView:
    original_url: str
    resolved_url: str | None
    anchor_text: str | None
    relation: Relation


@dataclass(frozen=True, slots=True)
class ElementView:
    element_id: str
    """The core's opaque element ID; empty until the session store mints one."""
    role: str
    name: str | None
    text: str | None
    actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Cleaned:
    """The parts of an observation; a part that was not requested is None."""

    text: str | None
    headings: tuple[HeadingView, ...] | None
    links: tuple[LinkView, ...] | None
    elements: tuple[tuple[str, ElementView], ...] | None
    """Each kept element as (provider handle, view)."""
    cut: tuple[str, ...]
    """One entry per bound that cut something, such as ``"links beyond 200"``."""
    missing: tuple[str, ...] = ()
    """The requested parts the provider did not return, such as ``"text"``."""


def without_surrogates(text: str) -> str:
    """``text`` with each lone surrogate replaced by U+FFFD, so that it always has a UTF-8 encoding."""
    return _SURROGATE.sub("\ufffd", text)


def inert(text: str) -> str:
    """``text`` without C0 and C1 control characters, keeping ``\\n`` and ``\\t``, and without lone surrogates."""
    return without_surrogates(_CONTROL.sub("", text))


def _bounded(text: str | None) -> str | None:
    return None if text is None else inert(text)[:NAME_LIMIT]


def _web_url(url: str | None) -> str | None:
    """``url`` if it is an http(s) URL with a host, at most ``URL_LIMIT`` long and made of URI characters."""
    if url is None or len(url) > URL_LIMIT or _URI.fullmatch(url) is None:
        return None
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    return url


def relation(resolved: str | None, page_url: str) -> Relation:
    """``internal`` when ``resolved`` is an http(s) URL on the page's host, ``external`` on another, else unknown."""
    checked = _web_url(resolved)
    if checked is None:
        return "unknown"
    host = _host(urllib.parse.urlsplit(checked).hostname)
    try:
        page_host = _host(urllib.parse.urlsplit(page_url).hostname)
    except ValueError:
        page_host = None
    return "internal" if host is not None and host == page_host else "external"


def _host(hostname: str | None) -> str | None:
    """``hostname`` without one trailing dot: ``example.test.`` and ``example.test`` are the same host."""
    if hostname is None:
        return None
    return hostname.removesuffix(".") or None


def _capped[T](items: list[T], name: str, cut: list[str]) -> tuple[T, ...]:
    if len(items) > MAX_ITEMS:
        cut.append(f"{name} beyond {MAX_ITEMS}")
    return tuple(items[:MAX_ITEMS])


def _heading(heading: object) -> HeadingView | None:
    if not isinstance(heading, pc.Heading) or not isinstance(heading.title, str):
        return None
    level = heading.level
    if type(level) is not int or level not in _HEADING_LEVELS:
        return None
    return HeadingView(inert(heading.title)[:NAME_LIMIT], level)


def _link(link: object, page_url: str) -> LinkView | None:
    if not isinstance(link, pc.Link) or not isinstance(link.original_url, str):
        return None
    original = inert(link.original_url)
    if not original or len(original) > URL_LIMIT:
        return None
    resolved = _web_url(link.resolved_url) if isinstance(link.resolved_url, str) else None
    anchor = _bounded(link.anchor_text) if isinstance(link.anchor_text, str) else None
    return LinkView(original, resolved, anchor or None, relation(resolved, page_url))


def _element(element: object) -> tuple[str, ElementView] | None:
    if not isinstance(element, pc.Element) or not isinstance(element.handle, str) or not element.handle:
        return None
    role = element.role
    if not isinstance(role, str) or role not in ROLE_ACTIONS:
        return None
    name = _bounded(element.name) if isinstance(element.name, str) else None
    text = _bounded(element.text) if isinstance(element.text, str) else None
    claimed = element.actions if isinstance(element.actions, tuple) else ()
    actions = tuple(action for action in ROLE_ACTIONS[role] if action in claimed)
    return element.handle, ElementView("", role, name or None, text, actions)


def clean(observation: pc.Observation, *, page_url: str, include: frozenset[str], max_chars: int) -> Cleaned:
    """The included parts of ``observation``, made inert and bounded, with what the bounds cut."""
    cut: list[str] = []
    missing: list[str] = []
    text: str | None = None
    if "text" in include:
        if isinstance(observation.text, str):
            text = inert(observation.text)
            if len(text) > max_chars:
                cut.append(f"text beyond {max_chars} characters")
                text = text[:max_chars]
        else:
            missing.append("text")
            text = ""
    headings: tuple[HeadingView, ...] | None = None
    if "headings" in include:
        returned_headings = _returned(observation.headings, "headings", missing)
        found_headings = [view for view in map(_heading, returned_headings) if view is not None]
        headings = _capped(found_headings, "headings", cut)
    links: tuple[LinkView, ...] | None = None
    if "links" in include:
        returned_links = _returned(observation.links, "links", missing)
        found_links = [view for view in (_link(link, page_url) for link in returned_links) if view is not None]
        links = _capped(found_links, "links", cut)
    elements: tuple[tuple[str, ElementView], ...] | None = None
    if "elements" in include:
        returned_elements = _returned(observation.elements, "elements", missing)
        found_elements = [pair for pair in map(_element, returned_elements) if pair is not None]
        elements = _capped(found_elements, "elements", cut)
    return Cleaned(text, headings, links, elements, tuple(cut), tuple(missing))


def _returned(items: object, name: str, missing: list[str]) -> tuple[object, ...]:
    """``items`` when the provider returned a list of them; otherwise none, with ``name`` recorded as missing."""
    if isinstance(items, (tuple, list)):
        return tuple(items)
    missing.append(name)
    return ()


def output_size(value: object) -> int:
    """The size in bytes of ``value``'s JSON encoding, as ``bound_output`` measures it."""
    return len(json.dumps(value, ensure_ascii=False).encode())


def bound_output(result: dict[str, Any], limit: int) -> tuple[str, ...]:
    """Cut ``result`` in place until its JSON encoding is at most ``limit`` bytes; returns the parts cut.

    Trailing ``elements`` go first, then ``links``, then ``headings``; then
    ``text`` is halved until it fits. A part cut to nothing stays present and
    empty. The page itself is never cut, so a result whose page alone exceeds
    ``limit`` stays over it; the caller checks ``output_size`` afterwards.
    """
    cut: list[str] = []
    size = output_size(result)
    while size > limit:
        part = next((name for name in _CUT_ORDER if result.get(name)), None)
        if part is not None:
            items: list[Any] = result[part]
            excess = size - limit
            # Each removed item takes its own encoding and its ", " separator with it; the whole result is
            # measured again afterwards, so this estimate only decides how many to drop at once.
            while items and excess > 0:
                excess -= output_size(items.pop()) + 2
        elif result.get("text"):
            part = "text"
            result["text"] = result["text"][: len(result["text"]) // 2]
        else:
            break
        if part not in cut:
            cut.append(part)
        size = output_size(result)
    return tuple(cut)
