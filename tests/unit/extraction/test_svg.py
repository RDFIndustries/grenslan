"""The SVG guard, inspection, text and rasterization in the parser worker."""

from __future__ import annotations

import time

import pytest

from grenslan.extraction.document import LimitExceeded, Malformed, Unsupported
from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import Document, HostFailure, Inspected, parse_frame
from grenslan.extraction.svg import STYLESHEETS_NOT_APPLIED, open_svg, rasterize_svg, scan_svg

NS = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'
LAUGHS = (
    b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa">'
    + b"".join(b'<!ENTITY %c "%s">' % (98 + i, (b"&%c;" % (97 + i)) * 10) for i in range(9))
    + b']><svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><text>&j;</text></svg>'
)
W3C_DOCTYPE = (
    b'<?xml version="1.0"?>\n<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
    b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n'
    b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="5" height="5"/></svg>'
)


def _fanout(width: int, levels: int) -> bytes:
    groups = "".join(
        f'<g id="g{level + 1}">' + "".join(f'<use xlink:href="#g{level}"/>' for _ in range(width)) + "</g>"
        for level in range(levels)
    )
    return (
        f'<svg {NS} width="10" height="10"><defs><g id="g0"><rect width="1" height="1"/></g>{groups}</defs>'
        f'<use xlink:href="#g{levels}"/></svg>'
    ).encode()


USE_CYCLE = f'<svg {NS} width="10" height="10"><g id="a"><use xlink:href="#a"/></g></svg>'.encode()
STYLED_WITH_EXTERNAL = (
    f'<svg {NS} width="200" height="100"><style>rect{{fill:red}}</style><rect width="10" height="10"/>'
    '<image xlink:href="file:///etc/passwd" width="1" height="1"/>'
    '<image href="http://127.0.0.1:9/x.png" width="1" height="1"/>'
    '<image href="data:image/png;base64,AAAA" width="1" height="1"/></svg>'
).encode()
CLASS_ONLY = f'<svg {NS} width="10" height="10"><rect class="series-1" width="5" height="5"/></svg>'.encode()
PLAIN = f'<svg {NS} width="10" height="10"><rect fill="red" width="5" height="5"/></svg>'.encode()
HUGE = f'<svg {NS} width="1000000" height="1000000"><rect width="10" height="10"/></svg>'.encode()
MINUS_TEXT = f'<svg {NS} width="200" height="40"><text x="5" y="20">Offset \u22125 dB</text></svg>'.encode()


def _nested(depth: int) -> bytes:
    return f'<svg {NS} width="10" height="10">'.encode() + b"<g>" * depth + b"</g>" * depth + b"</svg>"


def scan(body: bytes, **bounds: int) -> object:
    return scan_svg(body, max_elements=bounds.get("max_elements", 100_000), max_depth=bounds.get("max_depth", 64))


def test_billion_laughs_is_refused() -> None:
    with pytest.raises(Unsupported, match="declares entities"):
        scan(LAUGHS)


def test_public_doctype_is_allowed_and_not_resolved() -> None:
    facts = scan_svg(W3C_DOCTYPE, max_elements=100, max_depth=8)
    assert facts.styled is False
    assert facts.external_references == 0


def test_use_fanout_is_refused() -> None:
    with pytest.raises(LimitExceeded, match="<use>"):
        scan(_fanout(10, 9))


def test_modest_use_is_allowed() -> None:
    scan(_fanout(3, 3))


def test_use_cycle_is_refused() -> None:
    with pytest.raises(Malformed, match="cycle"):
        scan(USE_CYCLE)


def test_depth_and_element_bounds() -> None:
    with pytest.raises(LimitExceeded, match="nests deeper"):
        scan(_nested(65), max_depth=64)
    with pytest.raises(LimitExceeded, match="elements"):
        scan(_nested(20), max_elements=10)


def test_a_root_other_than_svg_is_malformed() -> None:
    with pytest.raises(Malformed):
        scan(b"<html><body/></html>")


def test_styled_and_external_are_found() -> None:
    facts = scan_svg(STYLED_WITH_EXTERNAL, max_elements=100, max_depth=8)
    assert facts.styled is True
    assert facts.external_references == 2


def test_class_attribute_counts_as_styled() -> None:
    assert scan_svg(CLASS_ONLY, max_elements=100, max_depth=8).styled is True
    assert scan_svg(PLAIN, max_elements=100, max_depth=8).styled is False


def test_huge_svg_rasterizes_within_max_pixels() -> None:
    document, _ = open_svg(HUGE, max_items=1000, max_depth=64)
    image = rasterize_svg(document, max_pixels=4_000_000)
    assert image.width * image.height <= 4_000_000
    assert image.mode == "RGBA"


def _reply(header: dict[str, object], body: bytes) -> object:
    reply, attachments = handle({"max_items": 100, "max_recursion": 64, **header}, body)
    return parse_frame(encode_reply(reply, attachments), max_items=100)


def test_svg_text_is_exact() -> None:
    document = _reply({"operation": "parse", "media_type": "image/svg+xml"}, MINUS_TEXT)
    assert isinstance(document, Document)
    assert document.format == "svg"
    assert "Offset \u22125 dB" in [block.text for block in document.blocks]


def test_svg_inspection_reply() -> None:
    found = _reply({"operation": "inspect", "media_type": "image/svg+xml"}, STYLED_WITH_EXTERNAL)
    assert isinstance(found, Inspected)
    assert found.format == "svg"
    assert found.svg == {"styled": True, "external_references": 2}
    assert found.image is not None
    assert (found.image["width"], found.image["height"]) == (200, 100)
    assert found.image["transparency"] is True
    assert found.counts == {"frames": 1}


def test_the_stylesheet_notice_says_what_is_exact() -> None:
    assert "stylesheets were not applied" in STYLESHEETS_NOT_APPLIED
    assert "original is available" in STYLESHEETS_NOT_APPLIED


def test_text_beyond_the_viewport_is_read_whole() -> None:
    narrow = f'<svg {NS} width="40" height="20"><text x="2" y="15">Load \u22124 kN at the pier</text></svg>'.encode()
    document = _reply({"operation": "parse", "media_type": "image/svg+xml"}, narrow)
    assert isinstance(document, Document)
    assert [block.text for block in document.blocks] == ["Load \u22124 kN at the pier"]


def test_a_flat_svg_of_many_elements_scans_in_linear_time() -> None:
    body = f"<svg {NS}>".encode() + b"<g/>" * 99_998 + b"</svg>"
    started = time.monotonic()
    scan_svg(body, max_elements=1_000_000, max_depth=64)
    assert time.monotonic() - started < 2


def test_many_unclosed_urls_scan_in_linear_time() -> None:
    style = "url(" * 400_000
    body = f'<svg {NS}><rect style="{style}"/><style>{style}</style></svg>'.encode()
    started = time.monotonic()
    facts = scan_svg(body, max_elements=1_000_000, max_depth=64)
    assert time.monotonic() - started < 2
    assert facts.styled


def test_external_urls_in_styles_are_counted() -> None:
    style = "fill:url(#g);background:url( 'https://example.test/a.png' );mask:url(\"data:x\")"
    body = f"<svg {NS}><style>{style}</style></svg>".encode()
    assert scan_svg(body, max_elements=1000, max_depth=64).external_references == 1


@pytest.mark.parametrize("size", [(1e9, 1.0), (1.0, 1e9), (3e5, 0.5)])
def test_an_extreme_aspect_ratio_still_fits_max_pixels(size: tuple[float, float]) -> None:
    from grenslan.extraction.svg import raster_scale

    scale = raster_scale(size, 50_000_000)
    width, height = max(size[0] * scale, 1.0), max(size[1] * scale, 1.0)
    assert width * height <= 50_000_000
    assert width * height > 10_000_000 or size == (3e5, 0.5)


@pytest.mark.parametrize("width", ["3000000000", "1e40"])
def test_a_declared_size_past_the_reply_bound_is_a_limit(width: str) -> None:
    body = f'<svg {NS} width="{width}" height="10"><rect width="1" height="1"/></svg>'.encode()
    found = _reply({"operation": "inspect", "media_type": "image/svg+xml"}, body)
    assert isinstance(found, HostFailure), found
    assert found.code == "limit"
