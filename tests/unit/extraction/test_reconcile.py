"""Characters for a layout region come from the PDF's own text, not from Docling's (D-G03)."""

from __future__ import annotations

from grenslan.extraction.reconcile import characters, differs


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
