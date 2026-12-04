"""What a browser observation reads from a page, and how its answer is checked.

``EXTRACTION_SCRIPT`` is the one function the controller runs to observe a
page. It runs in an isolated JavaScript world of the main frame, which shares
the page's document but not its scripts, so a page cannot redefine the
built-ins it calls. The page still controls its own document, so everything
the function returns is parsed here as untrusted: ``parse_extraction`` drops
any entry of the wrong shape, any role outside ``ROLE_ACTIONS`` and any action
the role does not allow. Strings are not cut or cleaned here; the core does
that, and decides each link's relation.

Headings, links and elements that are hidden from people (not rendered,
``visibility: hidden`` or under ``aria-hidden="true"``) are not collected. A
password field is a ``type=password`` input, a text-entry input whose
``autocomplete`` names ``current-password`` or ``new-password``, or one whose
computed ``-webkit-text-security`` masks it; its value is never read.

Shadow roots are not entered. The extraction reports whether it found an open
shadow root (``has_open_shadow_root``); closed shadow roots are invisible to
every page script, isolated worlds included, and no CDP command locates them
with replies bounded independently of the page's content (the whole-document
``DOM.getDocument(pierce=true)`` returns their content in full, the node pushes
of ``DOM.getSearchResults`` carry the full attributes of every sibling on the
path, and ``DOM.describeNode`` of a host carries the host's attributes in full).
So the controller never asks the browser for the document's nodes, and whether
a page has content in closed shadow roots is always left undetermined.

Each listed element is returned wrapped in a plain object of the isolated
world, under the non-enumerable property ``ELEMENT_PROPERTY``. The browser
describes a DOM node's remote object by its tag, id and class list, and
``DOM.describeNode`` by all of its attributes, both as long as the page makes
them; a wrapper is described only as "Object", and an object preview leaves out
non-enumerable properties. Later calls reach the element through the wrapper,
in the same isolated world.

This module needs neither Playwright nor a browser.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass

# At most this many headings, links and elements are reported. One more is collected, so the core can tell that
# a page had more than it may report.
MAX_ITEMS = 200
COLLECT_LIMIT = MAX_ITEMS + 1
# Every string but the page text is cut to this many characters in the page, before it is transferred. That is
# well above the core's own bounds (512 for names and texts, 2048 for URLs, 1024 for titles), so the core still
# sees which values exceed them; it only keeps a hostile page from sending arbitrarily long strings.
STRING_CHARS = 8192

# The extraction looks for an open shadow root among at most this many nodes of the document, so the search's work
# is bounded however large the page is. A page whose first open shadow root lies beyond them is reported like one
# without, as undetermined.
OPEN_SHADOW_SEARCH_MAX_NODES = 50_000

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

# The non-enumerable property of a listed element's wrapper that holds the element.
ELEMENT_PROPERTY = "element"

# Called with Runtime.callFunctionOn in the isolated world, with one argument {max_chars, limit}. It returns
# {data, nodes}: data is plain JSON, read back by value; nodes are the wrappers of the listed elements, aligned
# with data.elements, read back by reference so the controller can keep each wrapper as the element's handle.
EXTRACTION_SCRIPT = (
    """function (args) {
  const ROLE_ACTIONS = __ROLE_ACTIONS__;
  const STRING_CHARS = __STRING_CHARS__;
  const OPEN_SHADOW_MAX_NODES = __OPEN_SHADOW_MAX_NODES__;
  const INPUT_ROLES = {
    text: "textbox", email: "textbox", tel: "textbox", url: "textbox", password: "textbox",
    search: "searchbox", checkbox: "checkbox", radio: "radio",
    button: "button", submit: "button", reset: "button", image: "button",
  };
  const VALUE_NAMED = ["button", "submit", "reset"];
  const wrap = (el) =>
    Object.defineProperty({}, "__ELEMENT_PROPERTY__", { value: el, enumerable: false, writable: false });
  const limit = args.limit;
  const cut = (value) => (typeof value === "string" ? value.slice(0, STRING_CHARS) : null);
  const textOf = (el) => (typeof el.innerText === "string" ? el.innerText.trim() : "");
  const hidden = (el) =>
    !el.checkVisibility({ visibilityProperty: true }) || el.closest('[aria-hidden="true"]') !== null;
  const disabled = (el) =>
    el.disabled === true || el.matches(":disabled") || el.getAttribute("aria-disabled") === "true";
  const roleOf = (el) => {
    const explicit = (el.getAttribute("role") || "").trim().split(/\\s+/)[0].toLowerCase();
    if (Object.hasOwn(ROLE_ACTIONS, explicit)) return explicit;
    switch (el.localName) {
      case "a": return el.hasAttribute("href") ? "link" : null;
      case "button": return "button";
      case "select": return "combobox";
      case "textarea": return "textbox";
      case "input": return Object.hasOwn(INPUT_ROLES, el.type) ? INPUT_ROLES[el.type] : null;
      default: return null;
    }
  };
  const NOT_TEXT_ENTRY = [
    "checkbox", "radio", "button", "submit", "reset", "image", "hidden", "file", "range", "color",
  ];
  const isPassword = (el) => {
    if (!(el instanceof HTMLInputElement) || NOT_TEXT_ENTRY.includes(el.type)) return false;
    if (el.type === "password") return true;
    const tokens = (el.getAttribute("autocomplete") || "").toLowerCase().trim().split(/\\s+/);
    if (tokens.includes("current-password") || tokens.includes("new-password")) return true;
    const security = getComputedStyle(el).getPropertyValue("-webkit-text-security").trim();
    return security !== "" && security !== "none";
  };
  const nameOf = (el) => {
    const candidates = [el.getAttribute("aria-label")];
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      candidates.push(labelledBy.trim().split(/\\s+/)
        .map((id) => document.getElementById(id)).filter((ref) => ref !== null)
        .map((ref) => textOf(ref)).join(" "));
    }
    if (el.labels && el.labels.length > 0) candidates.push(textOf(el.labels[0]));
    candidates.push(el.getAttribute("placeholder"), el.getAttribute("title"), textOf(el));
    if (el instanceof HTMLInputElement && VALUE_NAMED.includes(el.type)) candidates.push(el.value);
    for (const candidate of candidates) {
      if (typeof candidate === "string" && candidate.trim() !== "") return candidate.trim();
    }
    return null;
  };
  const textFor = (el, role) => {
    if (isPassword(el)) return null;
    if (el instanceof HTMLInputElement) {
      return VALUE_NAMED.includes(el.type) || role === "textbox" || role === "searchbox" ? el.value : null;
    }
    if (el instanceof HTMLTextAreaElement) return el.value;
    if (el instanceof HTMLSelectElement) {
      const selected = el.selectedOptions[0];
      return selected ? selected.text : null;
    }
    const text = textOf(el);
    return text === "" ? null : text;
  };

  const headings = [];
  for (const heading of document.querySelectorAll("h1, h2, h3, h4, h5, h6")) {
    if (headings.length >= limit) break;
    if (hidden(heading)) continue;
    headings.push({ level: Number(heading.localName.slice(1)), text: cut(textOf(heading)) });
  }
  const links = [];
  for (const link of document.querySelectorAll("a[href]")) {
    if (links.length >= limit) break;
    if (!(link instanceof HTMLAnchorElement) || hidden(link)) continue;
    links.push({ href: cut(link.getAttribute("href")), resolved: cut(link.href), text: cut(textOf(link)) });
  }
  const elements = [];
  const nodes = [];
  for (const el of document.querySelectorAll("a[href], button, input, select, textarea, [role]")) {
    if (elements.length >= limit) break;
    if (!(el instanceof HTMLElement)) continue;
    const password = isPassword(el);
    const role = password ? "textbox" : roleOf(el);
    if (role === null || hidden(el) || disabled(el)) continue;
    elements.push({
      role,
      name: cut(nameOf(el)),
      text: cut(textFor(el, role)),
      actions: ROLE_ACTIONS[role].slice(),
      password,
    });
    nodes.push(wrap(el));
  }
  // Whether the document has an open shadow root: a walk over child nodes of every kind, from the document down
  // and into the open shadow roots it meets, that stops at the first open root or after OPEN_SHADOW_MAX_NODES
  // nodes. Closed shadow roots are invisible here (child.shadowRoot is null for them in every world).
  const openShadowRoot = () => {
    let visited = 0;
    const pending = [document];
    while (pending.length > 0) {
      const parent = pending.pop();
      for (let child = parent.firstChild; child !== null; child = child.nextSibling) {
        visited += 1;
        if (visited > OPEN_SHADOW_MAX_NODES) return false;
        if (child.nodeType !== Node.ELEMENT_NODE) continue;
        if (child.shadowRoot) return true;
        pending.push(child);
      }
    }
    return false;
  };
  const body = document.body ? document.body.innerText : "";
  const root = document.documentElement;
  return {
    data: {
      title: cut(document.title),
      text: typeof body === "string" ? body.slice(0, args.max_chars + 1) : "",
      headings,
      links,
      elements,
      size: root ? [root.scrollWidth, root.scrollHeight] : null,
      open_shadow_root: openShadowRoot(),
    },
    nodes,
  };
}""".replace("__ROLE_ACTIONS__", json.dumps({role: list(actions) for role, actions in ROLE_ACTIONS.items()}))
    .replace("__STRING_CHARS__", str(STRING_CHARS))
    .replace("__OPEN_SHADOW_MAX_NODES__", str(OPEN_SHADOW_SEARCH_MAX_NODES))
    .replace("__ELEMENT_PROPERTY__", ELEMENT_PROPERTY)
)

# The rendered DOM is serialized in the isolated world as the doctype followed by the root element's outerHTML,
# which is what Playwright's page.content() returns, and is held there as one string. The size script reports the
# string's length in UTF-16 units and its UTF-8 length in bytes (a lone surrogate encodes as U+FFFD, three bytes),
# or null when the document has no root element. The slice script reads at most ``stop - start`` units from
# ``start``, one fewer when the slice would end inside a surrogate pair, and says where the next slice starts.
DOM_SERIALIZE_SCRIPT = """function () {
  const root = document.documentElement;
  if (!root) return { html: null };
  const doctype = document.doctype ? new XMLSerializer().serializeToString(document.doctype) : "";
  return { html: doctype + root.outerHTML };
}"""
DOM_SIZE_SCRIPT = """function () {
  if (typeof this.html !== "string") return null;
  return { length: this.html.length, bytes: new TextEncoder().encode(this.html).length };
}"""
DOM_SLICE_SCRIPT = """function (start, stop) {
  const html = this.html;
  let end = Math.min(stop, html.length);
  if (end < html.length && end > start + 1) {
    const last = html.charCodeAt(end - 1);
    if (last >= 0xd800 && last <= 0xdbff) end -= 1;
  }
  return { text: html.slice(start, end), next: end };
}"""
# The rendered DOM is read out of the browser in slices of this many UTF-16 units.
DOM_SLICE_UNITS = 64 * 1024

_KEYS = frozenset({"title", "text", "headings", "links", "elements"})


@dataclass(frozen=True)
class Extraction:
    """The parsed extraction. Element tuples are ``(node_index, role, name, text, actions)``, where ``node_index``
    is the element's position in the extraction's node list."""

    title: str | None
    text: str
    headings: tuple[tuple[int, str], ...]
    links: tuple[tuple[str, str | None, str], ...]
    elements: tuple[tuple[int, str, str | None, str | None, tuple[str, ...]], ...]
    # The document's scroll width and height in CSS pixels; None when the page did not report a valid size.
    size: tuple[int, int] | None = None


def screenshot_clip(
    width: int, height: int, scale: float, screenshot_max: tuple[int, int], max_pixels: int
) -> tuple[int, int, bool]:
    """The clip of a full-page screenshot of a ``width`` x ``height`` page, in CSS pixels, and whether it cut.

    The limits are in device pixels, which are CSS pixels times ``scale`` rounded up, as the browser rounds them:
    the worker's ``screenshot_max`` bounds each side and ``max_pixels`` bounds the area. The clip is never
    smaller than 1 x 1.
    """
    clip_width = max(1, min(width, math.floor(screenshot_max[0] / scale)))
    while clip_width > 1 and math.ceil(clip_width * scale) > screenshot_max[0]:
        clip_width -= 1
    device_width = math.ceil(clip_width * scale)
    clip_height = max(
        1, min(height, math.floor(screenshot_max[1] / scale), math.floor(max_pixels // device_width / scale))
    )
    while clip_height > 1 and (
        math.ceil(clip_height * scale) > screenshot_max[1] or device_width * math.ceil(clip_height * scale) > max_pixels
    ):
        clip_height -= 1
    return clip_width, clip_height, (clip_width, clip_height) != (width, height)


def _size(value: object) -> tuple[int, int] | None:
    """A page's reported ``[width, height]`` when both are positive integers; otherwise None."""
    if isinstance(value, list) and len(value) == 2 and all(type(side) is int and side > 0 for side in value):
        return value[0], value[1]
    return None


def _optional_str(value: object) -> tuple[bool, str | None]:
    """Whether ``value`` is a string or None, and the value if so."""
    if value is None or isinstance(value, str):
        return True, value
    return False, None


def _heading(entry: object) -> tuple[int, str] | None:
    if not isinstance(entry, Mapping):
        return None
    level, text = entry.get("level"), entry.get("text")
    if type(level) is not int or level not in _HEADING_LEVELS or not isinstance(text, str):
        return None
    return level, text


def _link(entry: object) -> tuple[str, str | None, str] | None:
    if not isinstance(entry, Mapping):
        return None
    href, text = entry.get("href"), entry.get("text")
    valid, resolved = _optional_str(entry.get("resolved"))
    if not isinstance(href, str) or not isinstance(text, str) or not valid:
        return None
    return href, resolved, text


def _element(index: int, entry: object) -> tuple[int, str, str | None, str | None, tuple[str, ...]] | None:
    if not isinstance(entry, Mapping):
        return None
    role = entry.get("role")
    if not isinstance(role, str) or role not in ROLE_ACTIONS:
        return None
    named, name = _optional_str(entry.get("name"))
    texted, text = _optional_str(entry.get("text"))
    claimed = entry.get("actions", [])
    password = entry.get("password", False)
    if not named or not texted or not isinstance(claimed, list) or not isinstance(password, bool):
        return None
    actions = tuple(action for action in ROLE_ACTIONS[role] if action in claimed)
    if password:
        # A password field is always a textbox, never shown with its value, and cannot be filled.
        role = "textbox"
        text = None
        actions = tuple(action for action in ROLE_ACTIONS[role] if action in claimed and action != "fill")
    return index, role, name, text, actions


def parse_extraction(data: object) -> Extraction | None:
    """The extraction's data as an ``Extraction``, or None when it is not the expected mapping.

    Each list is cut to ``COLLECT_LIMIT`` entries before it is read, whatever the page sent. Malformed entries
    are dropped one by one; the elements keep their positions in the node list.
    """
    if not isinstance(data, Mapping) or not all(key in data for key in _KEYS):
        return None
    title_valid, title = _optional_str(data["title"])
    text, headings, links, elements = data["text"], data["headings"], data["links"], data["elements"]
    if not title_valid or not isinstance(text, str):
        return None
    if not isinstance(headings, list) or not isinstance(links, list) or not isinstance(elements, list):
        return None
    return Extraction(
        title=title,
        text=text,
        headings=tuple(found for found in map(_heading, headings[:COLLECT_LIMIT]) if found is not None),
        links=tuple(found for found in map(_link, links[:COLLECT_LIMIT]) if found is not None),
        elements=tuple(
            found for found in (_element(i, e) for i, e in enumerate(elements[:COLLECT_LIMIT])) if found is not None
        ),
        size=_size(data.get("size")),
    )


def has_open_shadow_root(data: object) -> bool:
    """Whether the extraction's ``data`` reports an open shadow root; anything but ``true`` does not."""
    return isinstance(data, Mapping) and data.get("open_shadow_root") is True
