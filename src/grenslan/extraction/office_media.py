"""The images placed in an Office file, extracted in the parser worker, each once at its first placement (PC-045).

Images are taken in reference order: a DOCX's body drawings; each selected
slide's pictures in shape order, groups included; each selected sheet's
drawing's pictures. Each is named by the object that places it: its name and
id, with the slide or sheet it is on. An image is read from its package part
and decoded once, within ``max_pixels``: PNG and JPEG keep their bytes, and
GIF, TIFF and WebP become PNG. One over the bound, or that is no raster image
this worker decodes (such as a metafile), is listed as not extracted. A picture
linked from outside the file is listed by its target and never fetched.
"""

from __future__ import annotations

import io
from collections.abc import Iterator, Sequence
from xml.etree.ElementTree import Element

from grenslan.extraction.document import InvalidRequest, clean
from grenslan.extraction.image import check_image
from grenslan.extraction.office import KIND, OfficePackage, parse_part
from grenslan.extraction.ooxml import OfficeFormat
from grenslan.extraction.protocol import OBJECT_CHARS
from grenslan.search.urls import MAX_URL_CHARS

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
_XDR = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_EXTERNAL_LISTED = 64
_KEPT = frozenset({"image/png", "image/jpeg"})

type Placement = tuple[dict[str, object], Element, str]
"""Where a picture is placed (its slide or sheet and object), its blip, and the part whose relationships it uses."""


def _object(properties: Element | None) -> str:
    if properties is None:
        return "picture"
    name = clean(properties.get("name")) or "picture"
    identifier = properties.get("id")
    return (f"{name} #{identifier}" if identifier else name)[:OBJECT_CHARS]


def _docx(package: OfficePackage) -> Iterator[Placement]:
    part = package.main()
    for element in parse_part(package.read(part)).iter():
        if element.tag not in (f"{_WP}inline", f"{_WP}anchor"):
            continue
        name = _object(element.find(f"{_WP}docPr"))
        for blip in element.iter(f"{_A}blip"):
            yield {"object": name}, blip, part


def _pictures(tree: Element, namespace: str) -> Iterator[tuple[str, Element]]:
    """Each picture's object name and blip, in document order, at any depth of groups."""
    for element in tree.iter(f"{namespace}pic"):
        blip = element.find(f".//{_A}blip")
        if blip is not None:
            yield _object(element.find(f"{namespace}nvPicPr/{namespace}cNvPr")), blip


def _pptx(package: OfficePackage, slides: Sequence[int] | None) -> Iterator[Placement]:
    presentation = package.main()
    targets = {rid: target for rid, _, target, external in package.relationships(presentation) if not external}
    order = [targets.get(item.get(f"{_R}id", "")) for item in parse_part(package.read(presentation)).iter(f"{_P}sldId")]
    count = len(order)
    for number in slides if slides is not None else range(1, count + 1):
        if not 1 <= number <= count:
            raise InvalidRequest(f"the presentation has {count} slides; slide {number} is not one of them")
    chosen = set(slides) if slides is not None else None
    for number, part in enumerate(order, start=1):
        if part is None or part not in package.names or (chosen is not None and number not in chosen):
            continue
        for name, blip in _pictures(parse_part(package.read(part)), _P):
            yield {"slide": number, "object": name}, blip, part


def _xlsx(package: OfficePackage, sheet: str | None) -> Iterator[Placement]:
    sheets = package.sheets()
    if sheet is not None and sheet not in {name for name, _, _ in sheets}:
        raise InvalidRequest(f"the workbook has no sheet named {sheet!r}")
    for name, _, part in sheets:
        if sheet is not None and name != sheet:
            continue
        for _, kind, target, external in package.relationships(part):
            if kind != KIND + "drawing" or external or target not in package.names:
                continue
            for label, blip in _pictures(parse_part(package.read(target)), _XDR):
                yield {"sheet": name, "object": label}, blip, target


def _as_png(data: bytes) -> bytes:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as picture:
        picture.seek(0)
        converted = picture.convert("RGBA" if "A" in picture.getbands() or "transparency" in picture.info else "RGB")
        buffer = io.BytesIO()
        converted.save(buffer, "PNG")
        return buffer.getvalue()


def office_media(
    body: bytes,
    format: OfficeFormat,
    *,
    start: int,
    max_items: int,
    media_types: Sequence[str],
    max_pixels: int,
    slides: Sequence[int] | None = None,
    sheet: str | None = None,
) -> tuple[list[tuple[dict[str, object], bytes, str]], int | None, list[dict[str, object]], list[str]]:
    """The images an Office file places, from the ``start``-th, at most ``max_items`` listed or not extracted.

    Returns the extracted images (their placement, bytes and media type), the index to continue from or None,
    the placements of images not extracted, and the targets of linked images, which are never fetched. An image
    filtered out by ``media_types`` counts but is not listed.
    """
    import zipfile

    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        package = OfficePackage(archive)
        if format == "docx":
            placements = _docx(package)
        elif format == "pptx":
            placements = _pptx(package, slides)
        else:
            placements = _xlsx(package, sheet)
        listed: list[tuple[dict[str, object], bytes, str]] = []
        oversized: list[dict[str, object]] = []
        external: list[str] = []
        seen: set[str] = set()
        index = 0
        relationships: dict[str, dict[str, tuple[str, bool]]] = {}
        for place, blip, part in placements:
            if part not in relationships:
                relationships[part] = {
                    rid: (target, outside) for rid, _, target, outside in package.relationships(part)
                }
            linked = relationships[part].get(blip.get(f"{_R}link", ""))
            if linked is not None and linked[1] and linked[0] not in external and len(external) < _EXTERNAL_LISTED:
                external.append(clean(linked[0])[:MAX_URL_CHARS])
            found = relationships[part].get(blip.get(f"{_R}embed", ""))
            if found is None or found[1] or found[0] in seen or found[0] not in package.names:
                continue
            seen.add(found[0])
            position, index = index, index + 1
            if position < start:
                continue
            if len(listed) + len(oversized) >= max_items:
                return listed, position, oversized, external
            data = package.read(found[0])
            checked = check_image(data, max_pixels)
            media_type = checked["media_type"]
            if not isinstance(media_type, str):
                oversized.append(place)
                continue
            if media_type not in _KEPT:
                data, media_type = _as_png(data), "image/png"
            if media_types and media_type not in media_types:
                continue
            listed.append((place, data, media_type))
    return listed, None, oversized, [item for item in external if item]
