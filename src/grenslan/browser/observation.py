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

Open shadow roots are read as part of the page: text, headings and links in
them are read in place, in composed order, as people see them, and slotted
content once; elements in them are not listed. The search for them visits at
most ``OPEN_SHADOW_SEARCH_MAX_NODES`` nodes, and the extraction reports when
open shadow content may lie beyond what it read (``has_unread_shadow_content``).
Closed shadow roots are invisible to every page script, isolated worlds
included, and no CDP command locates them with replies bounded independently of
the page's content (the whole-document ``DOM.getDocument(pierce=true)`` returns
their content in full, the node pushes of ``DOM.getSearchResults`` carry the
full attributes of every sibling on the path, and ``DOM.describeNode`` of a
host carries the host's attributes in full). So the controller never asks the
browser for the document's nodes, and whether a page has content in closed
shadow roots is always left undetermined.

``FRAME_PLACE_SCRIPT`` runs in an isolated world of each frame and answers
where the frame sits among its parent's frames and which of its own child
frames its document shows; the controller reads the frames shown with the
same extraction, each in an isolated world of its own document.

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
from dataclasses import dataclass, field
from typing import Literal, cast

from grenslan.providers.contract import ElementFacts, FormFacts, Region
from grenslan.providers.effects import PAYMENT_MARKERS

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
# The most shown ``object`` and ``embed`` elements an extraction lists, to be named as content it did not read.
EMBEDDED_MAX = 16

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
    "tab": ("click",),
}

_HEADING_LEVELS = range(1, 7)

# The non-enumerable property of a listed element's wrapper that holds the element.
ELEMENT_PROPERTY = "element"

# An element's facts, which the core classifies its actions by, are bounded here whatever the page sent: names
# and IDs to FACT_NAME_CHARS characters, other strings to FACT_STRING_CHARS, a select's options to FACT_OPTIONS
# values. A form's fields are examined up to FORM_FIELDS_SCANNED of them.
FACT_NAME_CHARS = 256
FACT_STRING_CHARS = 2048
FACT_OPTIONS = 500
FORM_FIELDS_SCANNED = 1000

_FACT_HELPERS = (
    """  const STRING_CHARS = __STRING_CHARS__;
  const PAYMENT_MARKERS = __PAYMENT_MARKERS__;
  const FORM_FIELDS_SCANNED = __FORM_FIELDS_SCANNED__;
  const cut = (value) => (typeof value === "string" ? value.slice(0, STRING_CHARS) : null);
  // Facts are cut here, in the page, so a page cannot make the reply large with long attributes.
  const FACT_STRING_CHARS = __FACT_STRING_CHARS__;
  const FACT_NAME_CHARS = __FACT_NAME_CHARS__;
  const factCut = (value, limit = FACT_STRING_CHARS) => (typeof value === "string" ? value.slice(0, limit) : null);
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
  const attr = (el, name, limit) => factCut(el.getAttribute(name), limit);
  const isPayment = (el) => {
    const tokens = (el.getAttribute("autocomplete") || "").toLowerCase().trim().split(/\\s+/);
    if (tokens.some((token) => token.startsWith("cc-"))) return true;
    const values = [el.getAttribute("type"), el.getAttribute("name"), el.id].map((v) => (v || "").toLowerCase());
    return values.some((value) => PAYMENT_MARKERS.some((marker) => value.includes(marker)));
  };
  // A form's own properties can be shadowed by its controls (an input named "elements", "action" or "method"),
  // so they are read through the prototype's getters.
  const FORM_GETTERS = Object.fromEntries(
    ["elements", "action", "method"].map((name) => [
      name, Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, name).get,
    ]),
  );
  // Each form gets a random key in this isolated world, which the page cannot read or change; it lasts as long
  // as the world, which is one page state.
  const FORM_KEYS = globalThis.__formKeys || (globalThis.__formKeys = new WeakMap());
  const formKey = (form) => {
    if (!FORM_KEYS.has(form)) {
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      FORM_KEYS.set(form, Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join(""));
    }
    return FORM_KEYS.get(form);
  };
  const tokensOf = (el) => (el.getAttribute("autocomplete") || "").toLowerCase().trim().split(/\\s+/);
  const isUsername = (el) => el instanceof HTMLInputElement && !isPassword(el) &&
    (el.type === "text" || el.type === "email" || tokensOf(el).some((t) => t === "username" || t === "email"));
  const isSubmitControl = (el) =>
    (el instanceof HTMLButtonElement && el.type === "submit") ||
    (el instanceof HTMLInputElement && (el.type === "submit" || el.type === "image"));
  // The submission an element makes: a submit control's own formaction and formmethod override its form's, and
  // any other element of the form submits (as Enter in a field does) with the form's first submit control.
  const formFacts = (form, el) => {
    const fields = Array.from(FORM_GETTERS.elements.call(form)).slice(0, FORM_FIELDS_SCANNED);
    const submitter = isSubmitControl(el) ? el : fields.find((field) => isSubmitControl(field));
    const method = submitter && submitter.hasAttribute("formmethod")
      ? submitter.formMethod
      : FORM_GETTERS.method.call(form);
    const action = submitter && submitter.hasAttribute("formaction")
      ? submitter.formAction
      : FORM_GETTERS.action.call(form);
    return {
      method,
      action_url: factCut(action),
      has_textarea: form.querySelector("textarea") !== null,
      has_contenteditable: form.querySelector('[contenteditable]:not([contenteditable="false"])') !== null,
      has_payment_field: fields.some((field) => field instanceof HTMLElement && isPayment(field)),
      has_file_field: fields.some((field) => field instanceof HTMLInputElement && field.type === "file"),
      has_password_field: fields.some((field) => isPassword(field)),
      password_fields: fields.filter((field) => isPassword(field)).length,
      has_new_password: fields.some(
        (field) => field instanceof HTMLInputElement && tokensOf(field).includes("new-password"),
      ),
      has_username_field: fields.some((field) => isUsername(field)),
      form_key: formKey(form),
    };
  };
  const factsOf = (el) => {
    const form = el.form instanceof HTMLFormElement ? el.form : el.closest("form");
    return {
      tag: el.localName,
      frame_origin: factCut(location.origin),
      input_type: el instanceof HTMLInputElement ? el.type : null,
      autocomplete: attr(el, "autocomplete"),
      name: attr(el, "name", FACT_NAME_CHARS),
      element_id: el.id ? factCut(el.id, FACT_NAME_CHARS) : null,
      href: el instanceof HTMLAnchorElement && el.hasAttribute("href") ? factCut(el.href) : null,
      aria_expanded: el.hasAttribute("aria-expanded"),
      is_submit: isSubmitControl(el),
      form: form instanceof HTMLFormElement ? formFacts(form, el) : null,
      // A select's options are not recorded: the browser checks a chosen value against them when it acts.
      options: [],
    };
  };
  // A text field of a form with a password field may hold a typed login, so its value is never reported.
  const inLoginForm = (el) => {
    if (!(el instanceof HTMLInputElement) || NOT_TEXT_ENTRY.includes(el.type)) return false;
    const form = el.form;
    return form instanceof HTMLFormElement &&
      Array.from(FORM_GETTERS.elements.call(form)).slice(0, FORM_FIELDS_SCANNED).some((field) => isPassword(field));
  };
""".replace("__STRING_CHARS__", str(STRING_CHARS))
    .replace("__FACT_STRING_CHARS__", str(FACT_STRING_CHARS))
    .replace("__FACT_NAME_CHARS__", str(FACT_NAME_CHARS))
    .replace("__PAYMENT_MARKERS__", json.dumps(list(PAYMENT_MARKERS)))
    .replace("__FORM_FIELDS_SCANNED__", str(FORM_FIELDS_SCANNED))
)
"""The functions that read an element's facts, shared by the extraction and the actions so both read them alike."""

# Called with Runtime.callFunctionOn in the isolated world, with one argument {max_chars, limit,
# withhold_values}; with withhold_values no field's value is read. It returns {data, nodes}: data is plain JSON,
# read back by value; nodes are the wrappers of the listed elements, aligned with data.elements, read back by
# reference so the controller can keep each wrapper as the element's handle.
EXTRACTION_SCRIPT = (
    """function (args) {
  const ROLE_ACTIONS = __ROLE_ACTIONS__;
  const OPEN_SHADOW_MAX_NODES = __OPEN_SHADOW_MAX_NODES__;
__FACT_HELPERS__  const INPUT_ROLES = {
    text: "textbox", email: "textbox", tel: "textbox", url: "textbox", password: "textbox",
    search: "searchbox", checkbox: "checkbox", radio: "radio",
    button: "button", submit: "button", reset: "button", image: "button",
  };
  const VALUE_NAMED = ["button", "submit", "reset"];
  const wrap = (el) =>
    Object.defineProperty({}, "__ELEMENT_PROPERTY__", { value: el, enumerable: false, writable: false });
  const limit = args.limit;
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
      case "summary": return "button";
      case "input": return Object.hasOwn(INPUT_ROLES, el.type) ? INPUT_ROLES[el.type] : null;
      default: return null;
    }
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
    if (isPassword(el) || inLoginForm(el)) return null;
    if (args.withhold_values && (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement)) return null;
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

  // The open shadow roots of the document: a walk over child nodes of every kind, from the document down and into
  // the open shadow roots it meets, that stops after OPEN_SHADOW_MAX_NODES nodes. Closed shadow roots are
  // invisible here (child.shadowRoot is null for them in every world). "exceeded" says the walk stopped early, so
  // open shadow roots beyond it were not found.
  const findHosts = () => {
    let visited = 0;
    const hosts = [];
    const pending = [document];
    while (pending.length > 0) {
      const parent = pending.pop();
      for (let child = parent.firstChild; child !== null; child = child.nextSibling) {
        visited += 1;
        if (visited > OPEN_SHADOW_MAX_NODES) return { hosts, exceeded: true };
        if (child.nodeType !== Node.ELEMENT_NODE) continue;
        if (child.shadowRoot) {
          hosts.push(child);
          pending.push(child.shadowRoot);
        }
        pending.push(child);
      }
    }
    return { hosts, exceeded: false };
  };
  const found = findHosts();
  // Every node on the composed path from an open shadow host up to the document: their content is read by walking
  // the composed tree. Elsewhere in the light tree the browser's own innerText is used, so a page without open
  // shadow roots is read entirely through innerText.
  const onPath = new Set();
  for (const host of found.hosts) {
    for (let node = host; node !== null && !onPath.has(node); node = node.parentNode || node.host || null) {
      onPath.add(node);
    }
  }
  const inShadow = (node) => node.getRootNode() instanceof ShadowRoot;
  // The children of a node in the composed tree: a host's shadow root's, a slot's assigned nodes (or its own
  // children when nothing is assigned), and otherwise its own.
  const composedChildren = (node) => {
    if (node.nodeType === Node.ELEMENT_NODE && node.shadowRoot) return Array.from(node.shadowRoot.childNodes);
    if (node instanceof HTMLSlotElement) {
      const assigned = node.assignedNodes({ flatten: true });
      return assigned.length > 0 ? assigned : Array.from(node.childNodes);
    }
    return Array.from(node.childNodes);
  };
  // Each pass over the composed tree (headings, links, text) visits at most twice the nodes the search for open
  // shadow roots may visit, since it revisits them and adds their shadow content; walkCut records that a pass
  // stopped early.
  let walked = 0;
  let walkCut = false;
  const step = () => {
    walked += 1;
    if (walked <= 2 * OPEN_SHADOW_MAX_NODES) return true;
    walkCut = true;
    return false;
  };
  const shown = (el) => el.checkVisibility({ visibilityProperty: true });
  // An element with display: contents (a slot's default) has no box, so checkVisibility is false for it although its
  // content is shown: it is walked through, its children judged on their own, and text directly in it is shown when
  // its computed visibility is.
  const boxless = (el) => getComputedStyle(el).display === "contents";
  const textShown = (parent) => (boxless(parent) ? getComputedStyle(parent).visibility === "visible" : shown(parent));
  // The text of the composed tree under start, in order. The walk keeps its own stack, so a page nested however
  // deep is read up to the step bound and never exhausts the script's call stack: each entry is a node to read or
  // the newline that closes a block element whose children are still on the stack.
  const composedText = (start) => {
    const pieces = [];
    const pending = [start];
    const enter = (children) => {
      for (let index = children.length - 1; index >= 0; index--) pending.push(children[index]);
    };
    while (pending.length > 0) {
      const node = pending.pop();
      if (typeof node === "string") {
        pieces.push(node);
        continue;
      }
      if (!step()) break;
      if (node.nodeType === Node.TEXT_NODE) {
        const parent = node.parentElement;
        if (parent === null || textShown(parent)) pieces.push(node.data.replace(/\\s+/g, " "));
        continue;
      }
      if (node.nodeType !== Node.ELEMENT_NODE) {
        if (node instanceof ShadowRoot || node instanceof Document) enter(composedChildren(node));
        continue;
      }
      if (node.localName === "br") {
        pieces.push("\\n");
        continue;
      }
      const through = node instanceof HTMLSlotElement || boxless(node);
      if (!through && !shown(node)) continue;
      const display = getComputedStyle(node).display;
      const block = !display.startsWith("inline") && display !== "contents";
      if (!onPath.has(node) && !inShadow(node) && !through) {
        const inner = typeof node.innerText === "string" ? node.innerText : "";
        pieces.push(block ? "\\n" + inner + "\\n" : inner);
        continue;
      }
      if (block) {
        pieces.push("\\n");
        pending.push("\\n");
      }
      enter(composedChildren(node));
    }
    return pieces.join("");
  };
  const tidy = (text) =>
    text.split("\\n").map((line) => line.replace(/ {2,}/g, " ").trim()).join("\\n")
      .replace(/\\n{3,}/g, "\\n\\n").trim();
  // The elements of the document matching selector, in composed order when the page has open shadow roots.
  const matching = (selector) => {
    if (found.hosts.length === 0) return Array.from(document.querySelectorAll(selector));
    const out = [];
    // In document order, each element before the elements inside it, on an explicit stack: depth never exhausts the
    // script's call stack.
    const pending = [];
    const enter = (node) => {
      const children = composedChildren(node);
      for (let index = children.length - 1; index >= 0; index--) pending.push(children[index]);
    };
    walked = 0;
    enter(document);
    while (pending.length > 0) {
      const child = pending.pop();
      if (!step()) break;
      if (child.nodeType !== Node.ELEMENT_NODE) continue;
      if (child.matches(selector)) out.push(child);
      enter(child);
    }
    return out;
  };

  const headings = [];
  for (const heading of matching("h1, h2, h3, h4, h5, h6")) {
    if (headings.length >= limit) break;
    if (hidden(heading)) continue;
    headings.push({ level: Number(heading.localName.slice(1)), text: cut(textOf(heading)) });
  }
  const links = [];
  for (const link of matching("a[href]")) {
    if (links.length >= limit) break;
    if (!(link instanceof HTMLAnchorElement) || hidden(link)) continue;
    links.push({ href: cut(link.getAttribute("href")), resolved: cut(link.href), text: cut(textOf(link)) });
  }
  const elements = [];
  const nodes = [];
  for (const el of document.querySelectorAll("a[href], button, input, select, textarea, summary, [role]")) {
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
      facts: factsOf(el),
    });
    nodes.push(wrap(el));
  }
  // Addresses of the shown object and embed elements: what they show is not read, so the page names them.
  const embedded = [];
  for (const el of document.querySelectorAll("object[data], embed[src]")) {
    if (embedded.length >= __EMBEDDED_MAX__) break;
    if (!shown(el)) continue;
    const box = el.getBoundingClientRect();
    if (box.width < 2 || box.height < 2) continue;
    embedded.push(String(el instanceof HTMLObjectElement ? el.data : el.src).slice(0, __STRING_CHARS__));
  }
  let body;
  if (found.hosts.length === 0) {
    body = document.body ? document.body.innerText : "";
  } else {
    walked = 0;
    body = document.body ? tidy(composedText(document.body)) : "";
  }
  const root = document.documentElement;
  return {
    data: {
      title: cut(document.title),
      text: typeof body === "string" ? body.slice(0, args.max_chars + 1) : "",
      headings,
      links,
      elements,
      size: root ? [root.scrollWidth, root.scrollHeight] : null,
      open_shadow_root: found.hosts.length > 0,
      shadow_unread: found.hosts.length > 0 && (found.exceeded || walkCut),
      embedded,
    },
    nodes,
  };
}""".replace("__FACT_HELPERS__", _FACT_HELPERS)
    .replace("__ROLE_ACTIONS__", json.dumps({role: list(actions) for role, actions in ROLE_ACTIONS.items()}))
    .replace("__STRING_CHARS__", str(STRING_CHARS))
    .replace("__OPEN_SHADOW_MAX_NODES__", str(OPEN_SHADOW_SEARCH_MAX_NODES))
    .replace("__EMBEDDED_MAX__", str(EMBEDDED_MAX))
    .replace("__PAYMENT_MARKERS__", json.dumps(list(PAYMENT_MARKERS)))
    .replace("__FORM_FIELDS_SCANNED__", str(FORM_FIELDS_SCANNED))
    .replace("__ELEMENT_PROPERTY__", ELEMENT_PROPERTY)
)

# An action reaches its element through the element's wrapper: called with Runtime.callFunctionOn on the wrapper,
# in the isolated world that made it, with an operation name and its argument. It answers null when the element is
# gone from the document, and otherwise:
# - "facts": the element's facts, read as the extraction reads them;
# - "point": scrolls the element into view and answers the viewport point at its centre, or null when the element
#   has no box or another element is on top of it there (its own labels excepted);
# - "focus": focuses the element, with its text selected when the argument is true, and says whether it has focus;
# - "box": the element's box in document coordinates, [left, top, width, height], without scrolling;
# - "focused": whether the element still has focus in a document of the argument's origin;
# - "length": whether the element's value has as many characters as the argument, without reading the value out;
# - "set": sets a date or time field's value to the argument, with input and change events;
# - "select": chooses the option whose value is the argument, with input and change events.
ELEMENT_SCRIPT = """function (op, arg) {
__FACT_HELPERS__
  const el = this.__ELEMENT_PROPERTY__;
  if (!(el instanceof HTMLElement) || !el.isConnected) return null;
  const changed = () => {
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  };
  switch (op) {
    case "facts":
      return factsOf(el);
    case "point": {
      el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
      const box = el.getBoundingClientRect();
      if (!(box.width > 0) || !(box.height > 0)) return null;
      const x = box.left + box.width / 2;
      const y = box.top + box.height / 2;
      const hit = document.elementFromPoint(x, y);
      const labels = el.labels ? Array.from(el.labels) : [];
      const reached = hit !== null &&
        (hit === el || el.contains(hit) || labels.some((label) => label === hit || label.contains(hit)));
      return reached ? [x, y] : null;
    }
    case "focus":
      el.focus();
      if (document.activeElement !== el) return false;
      if (arg === true) {
        try { el.select(); } catch (error) { el.value = ""; }
      }
      return true;
    case "box": {
      const box = el.getBoundingClientRect();
      return [box.left + scrollX, box.top + scrollY, box.width, box.height];
    }
    case "focused":
      return document.activeElement === el && document.hasFocus() && location.origin === arg;
    case "length":
      return typeof el.value === "string" && el.value.length === arg;
    case "set":
      if (!(el instanceof HTMLInputElement)) return false;
      el.value = arg;
      changed();
      return el.value === arg;
    case "select": {
      if (!(el instanceof HTMLSelectElement)) return false;
      if (!Array.from(el.options).some((option) => option.value === arg)) return false;
      el.value = arg;
      changed();
      return el.value === arg;
    }
    default:
      return null;
  }
}""".replace("__FACT_HELPERS__", _FACT_HELPERS).replace("__ELEMENT_PROPERTY__", ELEMENT_PROPERTY)

# Before an action, a probe in a new isolated world of the main frame counts the document's mutations and the
# scroll events of the document and its elements; PROBE_READ_SCRIPT, called on the probe, stops it and answers
# [mutations, scrolls]. A probe whose document was replaced cannot be read.
PROBE_SCRIPT = """function () {
  const state = { mutations: 0, scrolls: 0 };
  const observer = new MutationObserver((records) => { state.mutations += records.length; });
  observer.observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
  const scrolled = () => { state.scrolls += 1; };
  document.addEventListener("scroll", scrolled, { capture: true, passive: true });
  const read = () => {
    state.mutations += observer.takeRecords().length;
    observer.disconnect();
    document.removeEventListener("scroll", scrolled, { capture: true });
    return [state.mutations, state.scrolls];
  };
  return Object.defineProperty({}, "read", { value: read, enumerable: false, writable: false });
}"""
PROBE_READ_SCRIPT = "function () { return this.read(); }"


# The rendered DOM is serialized in the isolated world as the doctype followed by the root element's outerHTML,
# which is what Playwright's page.content() returns, and is held there as one string. The size script reports the
# string's length in UTF-16 units and its UTF-8 length in bytes (a lone surrogate encodes as U+FFFD, three bytes),
# or null when the document has no root element. The slice script reads at most ``stop - start`` units from
# ``start``, one fewer when the slice would end inside a surrogate pair, and says where the next slice starts.
# The DOM is serialized with the open shadow roots a bounded search finds (the extraction's search: child nodes of
# every kind, into open shadow roots, at most OPEN_SHADOW_SEARCH_MAX_NODES nodes) as declarative shadow DOM; a
# document without any is serialized as its outerHTML.
DOM_SERIALIZE_SCRIPT = (
    """function () {
  const root = document.documentElement;
  if (!root) return { html: null };
  const doctype = document.doctype ? new XMLSerializer().serializeToString(document.doctype) : "";
  const roots = [];
  let visited = 0;
  const pending = [document];
  search: while (pending.length > 0) {
    const parent = pending.pop();
    for (let child = parent.firstChild; child !== null; child = child.nextSibling) {
      visited += 1;
      if (visited > __OPEN_SHADOW_MAX_NODES__) break search;
      if (child.nodeType !== Node.ELEMENT_NODE) continue;
      if (child.shadowRoot) {
        roots.push(child.shadowRoot);
        pending.push(child.shadowRoot);
      }
      pending.push(child);
    }
  }
  if (roots.length === 0) return { html: doctype + root.outerHTML };
  // getHTML serializes the element's contents; the element's own tags come from a shallow copy of it.
  const outer = root.cloneNode(false).outerHTML;
  const close = outer.lastIndexOf("</");
  return { html: doctype + outer.slice(0, close) + root.getHTML({ shadowRoots: roots }) + outer.slice(close) };
}"""
).replace("__OPEN_SHADOW_MAX_NODES__", str(OPEN_SHADOW_SEARCH_MAX_NODES))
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

# An observation reads at most this many content frames, none nested deeper than MAX_FRAME_DEPTH.
MAX_FRAMES = 16
MAX_FRAME_DEPTH = 3
# A frame's position and the frames its document shows are read among at most this many child frames of a
# document; Chromium refuses to create more than 1 000 frames for a page.
FRAME_CHILDREN_MAX = 1024
# Frame element addresses are cut to this many characters, enough for their origin.
FRAME_SRC_CHARS = 4096

# Run in an isolated world of one frame (the main frame included), FRAME_PLACE_SCRIPT answers where the frame sits
# and which of its own child frames its document shows:
# - path: the frame's index among its parent's child frames, for each frame from the top down (the top's is []);
#   null when a frame on the way is not indexed by its parent, as a frame inside a shadow tree is not. A parent's
#   indexed child frames are in the document order of their frame elements, so paths sort in document order.
# - url: the document's URL, cut to STRING_CHARS; error: whether the document is the browser's own error page.
# - shown: each child frame whose frame element is rendered (not display: none, not visibility: hidden) and whose
#   box overlaps the document's scrollable area by at least 2x2 CSS pixels: its index and its element's address.
#   Only frame elements of the document itself are considered, not those in shadow trees, which are not indexed.
FRAME_PLACE_SCRIPT = (
    (
        """function () {
  const path = [];
  let current = window;
  while (current !== current.parent) {
    const parent = current.parent;
    const count = Math.min(parent.length, __CHILDREN__);
    let found = -1;
    for (let index = 0; index < count; index++) {
      if (parent[index] === current) { found = index; break; }
    }
    if (found < 0) { path.length = 0; path.push(null); break; }
    path.unshift(found);
    current = parent;
  }
  const url = String(document.URL);
  const indices = new Map();
  const count = Math.min(window.length, __CHILDREN__);
  for (let index = 0; index < count; index++) indices.set(window[index], index);
  const shown = [];
  const scroller = document.scrollingElement || document.documentElement;
  if (scroller && indices.size > 0) {
    const width = Math.max(scroller.scrollWidth, scroller.clientWidth);
    const height = Math.max(scroller.scrollHeight, scroller.clientHeight);
    for (const element of document.querySelectorAll("iframe, frame")) {
      const index = indices.get(element.contentWindow);
      if (index === undefined || !element.checkVisibility({ visibilityProperty: true })) continue;
      const box = element.getBoundingClientRect();
      const left = Math.max(box.left + window.scrollX, 0);
      const top = Math.max(box.top + window.scrollY, 0);
      const right = Math.min(box.right + window.scrollX, width);
      const bottom = Math.min(box.bottom + window.scrollY, height);
      if (right - left >= 2 && bottom - top >= 2) {
        shown.push({ index, src: String(element.src).slice(0, __SRC__) });
      }
    }
  }
  return {
    path: path.length === 1 && path[0] === null ? null : path,
    url: url.slice(0, __STRING__),
    error: url.startsWith("chrome-error:"),
    shown,
  };
}"""
    )
    .replace("__CHILDREN__", str(FRAME_CHILDREN_MAX))
    .replace("__SRC__", str(FRAME_SRC_CHARS))
    .replace("__STRING__", str(STRING_CHARS))
)

# Frames that load no address of their own: their content comes from the document that holds them.
_INLINE_SCHEMES = ("about:", "data:", "blob:")


@dataclass(frozen=True)
class FramePlace:
    """What ``FRAME_PLACE_SCRIPT`` answered for one frame: its path from the top (None when it cannot be placed),
    its document's URL, whether that is the browser's error page, and the address of each child frame its document
    shows, by the child's index."""

    path: tuple[int, ...] | None
    url: str
    error: bool
    shown: Mapping[int, str]

    @property
    def inline(self) -> bool:
        """Whether the frame's document has no address of its own (``about:srcdoc``, ``about:blank``, ``data:``,
        ``blob:``)."""
        return self.url.lower().startswith(_INLINE_SCHEMES)


def _index(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < FRAME_CHILDREN_MAX else None


def parse_frame_place(data: object) -> FramePlace | None:
    """``FRAME_PLACE_SCRIPT``'s answer, or None when any part of it has the wrong shape."""
    if not isinstance(data, Mapping):
        return None
    raw_path, url, error, raw_shown = data.get("path"), data.get("url"), data.get("error"), data.get("shown")
    if not isinstance(url, str) or not isinstance(error, bool) or not isinstance(raw_shown, list):
        return None
    path: tuple[int, ...] | None = None
    if raw_path is not None:
        if not isinstance(raw_path, list):
            return None
        indices = [_index(step) for step in raw_path]
        if any(index is None for index in indices):
            return None
        path = tuple(cast("list[int]", indices))
    shown: dict[int, str] = {}
    for entry in raw_shown:
        if not isinstance(entry, Mapping):
            return None
        index, src = _index(entry.get("index")), entry.get("src")
        if index is None or not isinstance(src, str):
            return None
        shown[index] = src[:FRAME_SRC_CHARS]
    return FramePlace(path, url[:STRING_CHARS], error, shown)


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
    # The facts of each element that reported them, by its node index.
    facts: Mapping[int, ElementFacts] = field(default_factory=dict)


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


# A screenshot's geometry is read in an isolated world of the main frame: the document's scroll width and height,
# its visible width and height (without scroll bars) and the scroll position, all in CSS pixels. They are read from
# the scrolling element, which is the body of a page in quirks mode, whose root element can be taller than the
# viewport.
GEOMETRY_SCRIPT = """function () {
  const root = document.scrollingElement || document.documentElement;
  if (!root) return null;
  return [root.scrollWidth, root.scrollHeight, root.clientWidth, root.clientHeight,
    Math.round(scrollX), Math.round(scrollY)];
}"""


@dataclass(frozen=True, slots=True)
class PageGeometry:
    """A page's size, its viewport's size and its scroll position, in CSS pixels."""

    width: int
    height: int
    viewport_width: int
    viewport_height: int
    scroll_x: int
    scroll_y: int


@dataclass(frozen=True, slots=True)
class Rect:
    """A rectangle of the document, in whole CSS pixels from its top left corner."""

    x: int
    y: int
    width: int
    height: int


def parse_geometry(value: object) -> PageGeometry | None:
    """``GEOMETRY_SCRIPT``'s answer, or None unless it is six integers with positive sizes and scrolls of 0 or more."""
    if not isinstance(value, list) or len(value) != 6 or not all(type(item) is int for item in value):
        return None
    width, height, viewport_width, viewport_height, scroll_x, scroll_y = value
    if min(width, height, viewport_width, viewport_height) <= 0 or min(scroll_x, scroll_y) < 0:
        return None
    return PageGeometry(width, height, viewport_width, viewport_height, scroll_x, scroll_y)


# Rectangle edges are bounded to this many CSS pixels either side of the origin before they are rounded, far past
# any page a browser lays out, so a huge or infinite region still lies outside the page or is cut to it.
_EDGE_BOUND = 2**31


def _edge(value: float) -> float:
    if math.isnan(value):
        return _EDGE_BOUND
    return min(max(value, -_EDGE_BOUND), _EDGE_BOUND)


def rect_of(x: float, y: float, width: float, height: float) -> Rect:
    """The smallest rectangle of whole CSS pixels that contains the given one, its edges bounded to ``_EDGE_BOUND``."""
    left, top = math.floor(_edge(x)), math.floor(_edge(y))
    right, bottom = math.ceil(_edge(x + width)), math.ceil(_edge(y + height))
    return Rect(left, top, right - left, bottom - top)


def region_rect(region: Region, geometry: PageGeometry, scale: float) -> Rect:
    """``region`` in the document's CSS pixels.

    ``points`` are CSS pixels of the page, ``pixels`` are the image's pixels (CSS pixels times the device scale
    factor ``scale``), and ``normalized`` values are fractions of the page's width and height.
    """
    if region.coordinate_space == "pixels":
        return rect_of(region.x / scale, region.y / scale, region.width / scale, region.height / scale)
    if region.coordinate_space == "normalized":
        return rect_of(
            region.x * geometry.width,
            region.y * geometry.height,
            region.width * geometry.width,
            region.height * geometry.height,
        )
    return rect_of(region.x, region.y, region.width, region.height)


def parse_box(value: object) -> Rect | None:
    """An element's ``[left, top, width, height]`` in document CSS pixels, or None unless it has an area."""
    if not isinstance(value, list) or len(value) != 4:
        return None
    if not all(type(item) in (int, float) and math.isfinite(item) for item in value):
        return None
    left, top, width, height = value
    if width <= 0 or height <= 0:
        return None
    return rect_of(left, top, width, height)


def visible_part(rect: Rect, geometry: PageGeometry) -> Rect | None:
    """The part of ``rect`` that lies on the page, or None when no part of it does."""
    left, top = max(rect.x, 0), max(rect.y, 0)
    right = min(rect.x + rect.width, geometry.width)
    bottom = min(rect.y + rect.height, geometry.height)
    if right <= left or bottom <= top:
        return None
    return Rect(left, top, right - left, bottom - top)


@dataclass(frozen=True, slots=True)
class Clip:
    """The rectangle a screenshot captures, in CSS pixels of the document, which may be fractional."""

    x: float
    y: float
    width: float
    height: float


def capture_clip(region: Region | None, clip: Rect, scale: float) -> Clip:
    """The rectangle to capture for ``clip``, the whole CSS pixels holding what is captured.

    A ``pixels`` region is captured exactly: its edges in image pixels, divided by the device scale factor
    ``scale``, are kept wherever they lie inside ``clip``, so the image has the region's size in pixels unless it
    was cut. Any other capture is ``clip`` itself.
    """
    if region is None or region.coordinate_space != "pixels":
        return Clip(clip.x, clip.y, clip.width, clip.height)
    left = max(_edge(region.x / scale), clip.x)
    top = max(_edge(region.y / scale), clip.y)
    right = min(_edge((region.x + region.width) / scale), clip.x + clip.width)
    bottom = min(_edge((region.y + region.height) / scale), clip.y + clip.height)
    return Clip(left, top, right - left, bottom - top)


def bounded_clip(rect: Rect, scale: float, screenshot_max: tuple[int, int], max_pixels: int) -> tuple[Rect, bool]:
    """``rect`` cut from its origin to the screenshot limits (as ``screenshot_clip``), and whether it was cut."""
    width, height, cut = screenshot_clip(rect.width, rect.height, scale, screenshot_max, max_pixels)
    return Rect(rect.x, rect.y, width, height), cut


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


_INVALID = object()
_FORM_METHODS = frozenset({"get", "post", "dialog"})
_LOGIN_FIELDS = ("password_fields", "has_new_password", "has_username_field", "form_key")
FORM_KEY_CHARS = 64
_FORM_FLAGS = ("has_textarea", "has_contenteditable", "has_payment_field", "has_file_field", "has_password_field")


def _fact_str(value: object, limit: int) -> tuple[bool, str | None]:
    """Whether ``value`` is a string or None, and the string cut to ``limit`` characters."""
    if value is None:
        return True, None
    if isinstance(value, str):
        return True, value[:limit]
    return False, None


def _form_facts(value: object) -> FormFacts | object | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        return _INVALID
    method = value.get("method")
    valid, action_url = _fact_str(value.get("action_url"), FACT_STRING_CHARS)
    flags = [value.get(name) for name in _FORM_FLAGS]
    if method not in _FORM_METHODS or not valid or action_url is None or not all(type(f) is bool for f in flags):
        return _INVALID
    textarea, editable, payment, file, password = cast("list[bool]", flags)
    count, new_password, username, key = (value.get(name) for name in _LOGIN_FIELDS)
    if (
        type(count) is not int
        or not 0 <= count <= FORM_FIELDS_SCANNED
        or type(new_password) is not bool
        or type(username) is not bool
        or not isinstance(key, str)
        or len(key) > FORM_KEY_CHARS
    ):
        return _INVALID
    return FormFacts(
        cast("Literal['get', 'post', 'dialog', 'other']", method),
        action_url,
        textarea,
        editable,
        payment,
        file,
        password,
        password_fields=count,
        has_new_password=new_password,
        has_username_field=username,
        form_key=key,
    )


def parse_facts(value: object) -> ElementFacts | None:
    """The facts ``ELEMENT_SCRIPT`` read for an element, bounded as the extraction's are; None when malformed."""
    found = _facts(value)
    return found if isinstance(found, ElementFacts) else None


def _facts(value: object) -> ElementFacts | object | None:
    """An element's reported facts, bounded; None when it reported none, ``_INVALID`` when they are malformed."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        return _INVALID
    tag, origin = value.get("tag"), value.get("frame_origin")
    if not isinstance(tag, str) or not isinstance(origin, str):
        return _INVALID
    strings = {
        "input_type": _fact_str(value.get("input_type"), FACT_STRING_CHARS),
        "autocomplete": _fact_str(value.get("autocomplete"), FACT_STRING_CHARS),
        "name": _fact_str(value.get("name"), FACT_NAME_CHARS),
        "element_id": _fact_str(value.get("element_id"), FACT_NAME_CHARS),
        "href": _fact_str(value.get("href"), FACT_STRING_CHARS),
    }
    expanded, submit, options = value.get("aria_expanded"), value.get("is_submit"), value.get("options", [])
    if not all(valid for valid, _ in strings.values()) or type(expanded) is not bool or type(submit) is not bool:
        return _INVALID
    if not isinstance(options, list) or not all(isinstance(option, str) for option in options[:FACT_OPTIONS]):
        return _INVALID
    form = _form_facts(value.get("form"))
    if form is _INVALID:
        return _INVALID
    return ElementFacts(
        tag=tag[:FACT_NAME_CHARS],
        frame_origin=origin[:FACT_STRING_CHARS],
        input_type=strings["input_type"][1],
        autocomplete=strings["autocomplete"][1],
        name=strings["name"][1],
        element_id=strings["element_id"][1],
        href=strings["href"][1],
        aria_expanded=expanded,
        is_submit=submit,
        form=cast("FormFacts | None", form),
        options=tuple(option[:FACT_STRING_CHARS] for option in options[:FACT_OPTIONS]),
    )


def _elements(
    entries: list[object],
) -> tuple[tuple[tuple[int, str, str | None, str | None, tuple[str, ...]], ...], dict[int, ElementFacts]]:
    """The well-formed elements, and the facts of those that reported them; malformed facts drop the element.

    An element that is not an ``input`` is never fillable: a ``textarea`` or an editable region takes comments
    and messages, which are never filled.
    """
    found: list[tuple[int, str, str | None, str | None, tuple[str, ...]]] = []
    facts: dict[int, ElementFacts] = {}
    for index, entry in enumerate(entries):
        element = _element(index, entry)
        if element is None:
            continue
        reported = _facts(entry.get("facts")) if isinstance(entry, Mapping) else None
        if reported is _INVALID:
            continue
        if isinstance(reported, ElementFacts):
            facts[index] = reported
            if reported.tag != "input":
                element = (*element[:4], tuple(action for action in element[4] if action != "fill"))
        found.append(element)
    return tuple(found), facts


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
    parsed_elements, element_facts = _elements(elements[:COLLECT_LIMIT])
    return Extraction(
        title=title,
        text=text,
        headings=tuple(found for found in map(_heading, headings[:COLLECT_LIMIT]) if found is not None),
        links=tuple(found for found in map(_link, links[:COLLECT_LIMIT]) if found is not None),
        elements=parsed_elements,
        size=_size(data.get("size")),
        facts=element_facts,
    )


def has_open_shadow_root(data: object) -> bool:
    """Whether the extraction's ``data`` reports an open shadow root; anything but ``true`` does not."""
    return isinstance(data, Mapping) and data.get("open_shadow_root") is True


def embedded_addresses(data: object) -> tuple[str, ...]:
    """The addresses of the shown ``object`` and ``embed`` elements the extraction's ``data`` lists, at most
    ``EMBEDDED_MAX`` of them; entries that are not strings are skipped."""
    raw = data.get("embedded") if isinstance(data, Mapping) else None
    if not isinstance(raw, list):
        return ()
    return tuple(entry[:STRING_CHARS] for entry in raw[:EMBEDDED_MAX] if isinstance(entry, str))


def has_unread_shadow_content(data: object) -> bool:
    """Whether the extraction's ``data`` says open shadow content may lie beyond what it read; only ``true`` does."""
    return isinstance(data, Mapping) and data.get("shadow_unread") is True
