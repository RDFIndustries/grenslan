"""SVG in the parser worker: a guard that scans the XML before anything renders it, then MuPDF.

MuPDF renders SVG without fetching anything (external images are ignored and scripts are not run) and reads its
text exactly, but it does not apply CSS stylesheets, and an SVG whose ``<use>`` references fan out exponentially
keeps it busy without bound. So before MuPDF opens an SVG, the guard reads it with expat, which never resolves an
external entity here, and refuses one that declares entities, nests deeper than the request allows, holds too
many elements, or expands to too many elements through ``<use>``. On the way it notes whether the SVG is styled
(so every render can say its stylesheets were not applied) and how many external references it makes.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from xml.parsers import expat

from grenslan.extraction.document import LimitExceeded, Malformed, Unsupported

if TYPE_CHECKING:
    from PIL import Image

SVG_NAMESPACE = "http://www.w3.org/2000/svg"
XLINK_NAMESPACE = "http://www.w3.org/1999/xlink"
MAX_USES = 100_000
"""The most elements an SVG may add through ``<use>`` references, counting each nested reference's own."""
MIN_ELEMENT_BOUND = 100_000
STYLESHEETS_NOT_APPLIED = (
    "The SVG's stylesheets were not applied, so colors and visibility may differ from a browser's; "
    "its text is exact and the original is available."
)
EXTERNAL_NOT_LOADED = "The SVG refers to external files or addresses, which were not loaded."
_REFERENCING = frozenset({"image", "use", "feImage", "script"})
_SEPARATOR = " "


@dataclass(frozen=True, slots=True)
class SvgFacts:
    """What the guard noted: whether stylesheets shape the SVG, and how many external references it makes."""

    styled: bool
    external_references: int


def element_bound(max_items: int) -> int:
    """The most elements an SVG may hold for a request whose item limit is ``max_items``."""
    return max(MIN_ELEMENT_BOUND, max_items * 100)


def _local(name: str) -> tuple[str, str]:
    namespace, _, local = name.rpartition(_SEPARATOR)
    return namespace, local


def _external(reference: str) -> bool:
    reference = reference.strip()
    return bool(reference) and not reference.startswith(("#", "data:"))


_URL = re.compile(r"""url\(\s*['"]?([^)'"]*)""")


def _urls(text: str) -> int:
    """How many ``url(...)`` or ``@import`` references in CSS text point outside the document, in one pass."""
    return text.count("@import") + sum(_external(found.group(1)) for found in _URL.finditer(text))


class _Scan:
    def __init__(self, max_elements: int, max_depth: int) -> None:
        self.max_elements = max_elements
        self.max_depth = max_depth
        self.children: list[list[int]] = []
        self.uses: list[str] = []
        """Each element's ``<use>`` target id, or an empty string."""
        self.ids: dict[str, int] = {}
        self.open: list[int] = []
        self.styled = False
        self.external = 0
        self.in_style = 0
        self.style_text: list[str] = []
        self.root_seen = False

    def doctype(self, name: str, system_id: str | None, public_id: str | None, has_internal_subset: int) -> None:
        if has_internal_subset:
            raise Unsupported("an SVG that declares entities is not processed")

    def entity(self, *args: object) -> None:
        raise Unsupported("an SVG that declares entities is not processed")

    def instruction(self, target: str, data: str) -> None:
        if target == "xml-stylesheet":
            self.styled = True
            self.external += 1

    def start(self, name: str, attributes: dict[str, str]) -> None:
        namespace, local = _local(name)
        index = len(self.children)
        if index >= self.max_elements:
            raise LimitExceeded(f"the SVG has more than {self.max_elements} elements")
        if len(self.open) >= self.max_depth:
            raise LimitExceeded(f"the SVG nests deeper than {self.max_depth} elements")
        if not self.root_seen:
            if local != "svg" or namespace not in ("", SVG_NAMESPACE):
                raise Malformed("the document's root element is not svg")
            self.root_seen = True
        if self.open:
            self.children[self.open[-1]].append(index)
        self.children.append([])
        target = ""
        for attribute, value in attributes.items():
            attribute_namespace, attribute_local = _local(attribute)
            if attribute_local in ("style", "class") and not attribute_namespace:
                self.styled = True
                if attribute_local == "style":
                    self.external += _urls(value)
            elif attribute_local == "id" and not attribute_namespace:
                self.ids.setdefault(value, index)
            elif attribute_local == "href" and attribute_namespace in ("", XLINK_NAMESPACE):
                if local == "use" and value.startswith("#"):
                    target = value[1:]
                elif local in _REFERENCING and _external(value):
                    self.external += 1
        if local == "style":
            self.styled = True
            self.in_style += 1
        self.uses.append(target)
        self.open.append(index)

    def end(self, name: str) -> None:
        self.open.pop()
        if _local(name)[1] == "style":
            self.in_style -= 1
            if not self.in_style:
                self.external += _urls("".join(self.style_text))
                self.style_text.clear()

    def characters(self, text: str) -> None:
        if self.in_style:
            self.style_text.append(text)

    def expanded(self, max_uses: int) -> int:
        """How many elements the SVG draws once every ``<use>`` is replaced by what it refers to.

        Raises ``Malformed`` for a reference cycle and ``LimitExceeded`` once the count passes the elements plus
        ``max_uses``; counts are capped there, so a fan-out of any size costs one walk of the tree.
        """
        bound = len(self.children) + max_uses
        counts: list[int | None] = [None] * len(self.children)
        on_path = [False] * len(self.children)

        referred = [self.ids.get(target, -1) if target else -1 for target in self.uses]

        def edge(node: int, position: int) -> int | None:
            """The node's ``position``-th edge: its children, then what its ``<use>`` refers to; None past them."""
            children = self.children[node]
            if position < len(children):
                return children[position]
            if position == len(children) and referred[node] >= 0:
                return referred[node]
            return None

        for root in range(len(self.children)):
            if counts[root] is not None:
                continue
            stack: list[tuple[int, int]] = [(root, 0)]
            on_path[root] = True
            while stack:
                node, position = stack[-1]
                child = edge(node, position)
                if child is not None:
                    stack[-1] = (node, position + 1)
                    if on_path[child]:
                        raise Malformed("the SVG's <use> references form a cycle")
                    if counts[child] is None:
                        on_path[child] = True
                        stack.append((child, 0))
                    continue
                total = 1 + sum(counts[child] or 0 for child in self.children[node])
                if referred[node] >= 0:
                    total += counts[referred[node]] or 0
                counts[node] = min(total, bound + 1)
                on_path[node] = False
                stack.pop()
        drawn = counts[0] if counts else 0
        if drawn is not None and drawn > bound:
            raise LimitExceeded(f"the SVG's <use> references add more than {max_uses} elements")
        return drawn or 0


def scan_svg(body: bytes, *, max_elements: int, max_depth: int, max_uses: int = MAX_USES) -> SvgFacts:
    """Scan ``body`` as SVG without resolving anything; raises ``LimitExceeded``, ``Unsupported`` or ``Malformed``."""
    scan = _Scan(max_elements, max_depth)
    parser = expat.ParserCreate(namespace_separator=_SEPARATOR)
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = scan.doctype
    parser.EntityDeclHandler = scan.entity
    parser.UnparsedEntityDeclHandler = scan.entity
    parser.ProcessingInstructionHandler = scan.instruction
    parser.StartElementHandler = scan.start
    parser.EndElementHandler = scan.end
    parser.CharacterDataHandler = scan.characters
    try:
        parser.Parse(body, True)
    except expat.ExpatError as error:
        raise Malformed(f"the SVG is not well-formed XML ({expat.ErrorString(error.code)})") from error
    except RecursionError as error:
        raise LimitExceeded("the SVG nests deeper than the parser can follow") from error
    if not scan.root_seen:
        raise Malformed("the document has no svg element")
    scan.expanded(max_uses)
    return SvgFacts(styled=scan.styled, external_references=scan.external)


def open_svg(body: bytes, *, max_items: int, max_depth: int) -> tuple[Any, SvgFacts]:
    """The SVG opened by MuPDF after the guard passed it, and what the guard noted."""
    import pymupdf

    facts = scan_svg(body, max_elements=element_bound(max_items), max_depth=max_depth)
    pymupdf.TOOLS.mupdf_display_errors(False)
    try:
        document = pymupdf.open(stream=body, filetype="svg")
    except Exception as error:
        raise Malformed("the SVG could not be opened") from error
    if document.page_count != 1:
        document.close()
        raise Malformed("the SVG could not be opened")
    return document, facts


MAX_SIDE = 1 << 31
"""The largest width or height, in CSS pixels, an SVG may declare."""


def svg_size(document: Any) -> tuple[float, float]:
    """The SVG's size in CSS pixels; raises ``LimitExceeded`` for a side past ``MAX_SIDE``."""
    rect = document[0].rect
    width, height = float(rect.width), float(rect.height)
    if not (math.isfinite(width) and math.isfinite(height)) or max(width, height) > MAX_SIDE:
        raise LimitExceeded(f"the SVG declares a side longer than {MAX_SIDE} pixels")
    return width, height


def raster_scale(size: tuple[float, float], max_pixels: int, scale: float = 1.0) -> float:
    """``scale``, lowered until an image of ``size`` at that scale has at most ``max_pixels`` pixels."""
    width, height = size
    area = max(width * scale, 1.0) * max(height * scale, 1.0)
    if area <= max_pixels:
        return scale
    shorter, longer = sorted((width * scale, height * scale))
    factor = math.sqrt(max_pixels / (shorter * longer)) if shorter > 0 else 0.0
    if shorter * factor < 1:
        # The shorter side is drawn at least one pixel: the longer side alone takes the budget.
        factor = max_pixels / longer
    return scale * factor * 0.999


def rasterize_svg(document: Any, *, max_pixels: int, scale: float = 1.0) -> Image.Image:
    """The SVG drawn as an RGBA image at ``scale``, or smaller so that it has at most ``max_pixels`` pixels."""
    import pymupdf
    from PIL import Image

    page = document[0]
    chosen = raster_scale(svg_size(document), max_pixels, scale)
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(chosen, chosen), alpha=True)
    return Image.frombytes("RGBA", (pixmap.width, pixmap.height), pixmap.samples)


def svg_text(document: Any) -> list[str]:
    """The SVG's text, line by line, as MuPDF reads it: exactly the characters the file holds, including text
    placed beyond its viewport, which a browser would not show."""
    import pymupdf

    flags = pymupdf.TEXT_PRESERVE_LIGATURES | pymupdf.TEXT_PRESERVE_WHITESPACE
    text = document[0].get_text(flags=flags, clip=pymupdf.INFINITE_RECT())
    return [line.strip() for line in str(text).splitlines() if line.strip()]
