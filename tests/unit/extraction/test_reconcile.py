"""Characters for a layout region come from the PDF's own text, not from Docling's (D-G03)."""

from __future__ import annotations

from typing import cast

import pytest

from grenslan.extraction.reconcile import characters, differs

pytestmark = pytest.mark.gate("D-G03")


def row(text: str, x: float = 100.0, y: float = 100.0, width: float = 6.0) -> list[tuple[str, tuple[float, ...]]]:
    return [(character, (x + i * width, y, x + (i + 1) * width, y + 10)) for i, character in enumerate(text)]


def test_reconcile_takes_pymupdf_characters() -> None:
    chars = row("T = \u221240")
    text, ambiguous = characters((90.0, 95.0, 100.0, 20.0), chars)
    assert text == "T = \u221240"
    assert not ambiguous
    assert differs(text, "T = -40")


def test_characters_outside_the_region_are_left_out() -> None:
    chars = row("left") + row("right", x=300.0)
    text, ambiguous = characters((90.0, 95.0, 60.0, 20.0), chars)
    assert (text, ambiguous) == ("left", False)


def test_a_straddling_character_makes_the_match_ambiguous() -> None:
    chars = row("abcd")
    # The region's right edge cuts "c" (112 to 118) at 115: half of it on each side.
    text, ambiguous = characters((95.0, 95.0, 20.0, 20.0), chars)
    assert ambiguous
    assert text.startswith("ab")


def test_whitespace_runs_are_one_space_and_lines_are_kept_apart() -> None:
    chars = [*row("one  two"), ("\n", (0.0, 0.0, 0.0, 0.0)), *row("three", y=112.0)]
    text, _ = characters((90.0, 95.0, 200.0, 40.0), chars)
    assert text == "one two\nthree"


def test_whitespace_alone_is_no_difference() -> None:
    assert not differs("a  b\nc", "a b c")
    assert differs("10⁻³", "10-3")


def _layout_page(text: str) -> object:
    """A one-paragraph Docling document stand-in for page 1, its paragraph at (90, 95) to (190, 115)."""
    from types import SimpleNamespace

    origin = SimpleNamespace(value="TOPLEFT")
    box = SimpleNamespace(coord_origin=origin, l=90.0, t=95.0, r=190.0, b=115.0)
    item = SimpleNamespace(prov=[SimpleNamespace(page_no=1, bbox=box)], text=text, label=SimpleNamespace(value="text"))
    return SimpleNamespace(
        pages={1: SimpleNamespace(size=SimpleNamespace(height=792.0))},
        iterate_items=lambda **_: [(item, 0)],
    )


def _built(chars: list[tuple[str, tuple[float, ...]]], reader: object = None) -> list[dict[str, object]]:
    import pytest

    pytest.importorskip("docling_core")
    from grenslan.extraction.document import DocumentBuilder
    from grenslan.extraction.layout_convert import add_page

    builder = DocumentBuilder("pdf", output_bytes=1 << 20, max_items=100)
    assert add_page(builder, _layout_page("garbled"), 1, chars, [], reader)  # type: ignore[arg-type]
    return cast(list[dict[str, object]], builder.reply()["blocks"])


def test_unmapped_characters_are_never_exact() -> None:
    (block,) = _built(row(""))
    assert block.get("uncertain") is True


def test_unmapped_characters_are_recognized_when_ocr_reads_the_region() -> None:
    (block,) = _built(row(""), reader=lambda region: ("Ohm", 0.8))
    assert (block["text"], block.get("source"), block.get("uncertain")) == ("Ohm", "ocr", True)
