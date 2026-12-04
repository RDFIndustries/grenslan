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

``has_shadow_roots`` reads a CDP ``DOM.getDocument(depth=-1, pierce=True)``
tree, which also shows closed shadow roots that no page script can see. That
read returns the whole document at once, every text and comment node and every
attribute value included, so it is made only for a page within
``SHADOW_CHECK_MAX_ELEMENTS`` elements, ``SHADOW_CHECK_MAX_DEPTH`` levels,
``SHADOW_CHECK_MAX_NODES`` nodes of any kind and ``SHADOW_CHECK_MAX_CHARS``
characters: the extraction counts them with a walk that stops as soon as any
bound is passed, and ``shadow_check_bounded`` reads that count.

This module needs neither Playwright nor a browser.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# At most this many headings, links and elements are reported. One more is collected, so the core can tell that
# a page had more than it may report.
MAX_ITEMS = 200
COLLECT_LIMIT = MAX_ITEMS + 1
# Every string but the page text is cut to this many characters in the page, before it is transferred. That is
# well above the core's own bounds (512 for names and texts, 2048 for URLs, 1024 for titles), so the core still
# sees which values exceed them; it only keeps a hostile page from sending arbitrarily long strings.
STRING_CHARS = 8192

# The whole-document shadow-root check is made only for a page of at most this many elements, nested at most this
# many levels deep (the root element is level 1), of at most this many nodes of any kind (elements, text, comments,
# the doctype, shadow roots and template contents) and at most this many characters (element and attribute names,
# attribute values and the data of text, comment and other character nodes), because the browser answers the read
# in one message the service parses: the read of a page of 100 000 elements took about 114 MiB of the service's
# memory, and text, comments and attribute values are returned in full. Above any bound the check is not made and
# the observation reports that it could not determine whether there are shadow roots. (A page nested about 1 800
# levels deep also crashes its renderer, whether or not it is read; that is a lost page.)
SHADOW_CHECK_MAX_ELEMENTS = 25_000
SHADOW_CHECK_MAX_DEPTH = 256
SHADOW_CHECK_MAX_NODES = 50_000
SHADOW_CHECK_MAX_CHARS = 8 * 1024 * 1024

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

# Called with Runtime.callFunctionOn in the isolated world, with one argument {max_chars, limit}. It returns
# {data, nodes}: data is plain JSON, read back by value; nodes are the listed elements, aligned with
# data.elements, read back by reference so the controller can keep each one's backendNodeId.
EXTRACTION_SCRIPT = (
    """function (args) {
  const ROLE_ACTIONS = __ROLE_ACTIONS__;
  const STRING_CHARS = __STRING_CHARS__;
  const TREE_MAX_ELEMENTS = __TREE_MAX_ELEMENTS__;
  const TREE_MAX_DEPTH = __TREE_MAX_DEPTH__;
  const TREE_MAX_NODES = __TREE_MAX_NODES__;
  const TREE_MAX_CHARS = __TREE_MAX_CHARS__;
  const INPUT_ROLES = {
    text: "textbox", email: "textbox", tel: "textbox", url: "textbox", password: "textbox",
    search: "searchbox", checkbox: "checkbox", radio: "radio",
    button: "button", submit: "button", reset: "button", image: "button",
  };
  const VALUE_NAMED = ["button", "submit", "reset"];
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
    nodes.push(el);
  }
  // Everything the whole-document read would return, counted from the document down: nodes of every kind, the
  // contents of open shadow roots and templates included, the elements among them and their deepest nesting, and
  // the characters of element and attribute names, attribute values and character data. Each node is counted when
  // it is queued and the walk stops as soon as any bound is passed, so it never visits more than TREE_MAX_NODES + 1
  // nodes, nor reads more than one attribute past TREE_MAX_CHARS, however large the page is.
  const treeOf = () => {
    const tree = { elements: 0, depth: 0, nodes: 0, chars: 0 };
    const over = () =>
      tree.elements > TREE_MAX_ELEMENTS || tree.depth > TREE_MAX_DEPTH ||
      tree.nodes > TREE_MAX_NODES || tree.chars > TREE_MAX_CHARS;
    const pending = [[document, 0]];
    while (pending.length > 0) {
      const [parent, depth] = pending.pop();
      for (let child = parent.firstChild; child !== null; child = child.nextSibling) {
        tree.nodes += 1;
        if (child.nodeType === Node.ELEMENT_NODE) {
          tree.elements += 1;
          if (depth + 1 > tree.depth) tree.depth = depth + 1;
          tree.chars += child.localName.length;
          const attributes = child.attributes;
          for (let index = 0; index < attributes.length && !over(); index++) {
            tree.chars += attributes[index].name.length + attributes[index].value.length;
          }
          pending.push([child, depth + 1]);
          if (child.shadowRoot) {
            tree.nodes += 1;
            pending.push([child.shadowRoot, depth + 1]);
          }
          if (child instanceof HTMLTemplateElement) {
            tree.nodes += 1;
            pending.push([child.content, depth + 1]);
          }
        } else if (child.nodeType === Node.DOCUMENT_TYPE_NODE) {
          tree.chars += child.name.length + child.publicId.length + child.systemId.length;
        } else if (typeof child.nodeValue === "string") {
          tree.chars += child.nodeValue.length;
        }
        if (over()) return tree;
      }
    }
    return tree;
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
      tree: treeOf(),
    },
    nodes,
  };
}""".replace("__ROLE_ACTIONS__", json.dumps({role: list(actions) for role, actions in ROLE_ACTIONS.items()}))
    .replace("__STRING_CHARS__", str(STRING_CHARS))
    .replace("__TREE_MAX_ELEMENTS__", str(SHADOW_CHECK_MAX_ELEMENTS))
    .replace("__TREE_MAX_DEPTH__", str(SHADOW_CHECK_MAX_DEPTH))
    .replace("__TREE_MAX_NODES__", str(SHADOW_CHECK_MAX_NODES))
    .replace("__TREE_MAX_CHARS__", str(SHADOW_CHECK_MAX_CHARS))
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


def shadow_check_bounded(data: object) -> bool:
    """Whether the extraction's ``data`` reports a page within ``SHADOW_CHECK_MAX_ELEMENTS`` elements,
    ``SHADOW_CHECK_MAX_DEPTH`` levels, ``SHADOW_CHECK_MAX_NODES`` nodes and ``SHADOW_CHECK_MAX_CHARS`` characters.
    Anything else, a missing or malformed count included, is not within them."""
    tree = data.get("tree") if isinstance(data, Mapping) else None
    if not isinstance(tree, Mapping):
        return False
    bounds = (
        ("elements", SHADOW_CHECK_MAX_ELEMENTS),
        ("depth", SHADOW_CHECK_MAX_DEPTH),
        ("nodes", SHADOW_CHECK_MAX_NODES),
        ("chars", SHADOW_CHECK_MAX_CHARS),
    )
    for key, bound in bounds:
        count = tree.get(key)
        if type(count) is not int or not 0 <= count <= bound:
            return False
    return True


def has_shadow_roots(document: Mapping[str, Any]) -> bool:
    """True when a CDP document tree has an open or closed shadow root; the browser's own (user-agent) roots,
    such as those of form controls, do not count. The tree is walked iteratively, so its depth is no concern."""
    pending: list[object] = [document]
    while pending:
        node = pending.pop()
        if not isinstance(node, Mapping):
            continue
        if node.get("shadowRootType") in ("open", "closed"):
            return True
        for key in ("children", "shadowRoots"):
            nested = node.get(key)
            if isinstance(nested, list):
                pending.extend(nested)
        content = node.get("contentDocument")
        if content is not None:
            pending.append(content)
    return False
