"""Deterministic quotation matching: exact by default, reported normalization, occurrences across blocks and
artifacts, and findings that never prove presence or absence from uncertain or unread text (TC-041, TC-055)."""

from __future__ import annotations

import pytest

from grenslan.extraction.representation import SEPARATOR
from grenslan.service import quotations
from grenslan.service.quotations import GAP, Occurrence, Piece, finding, normalize

pytestmark = pytest.mark.gate("A-G04")


def piece(key: str, *texts: str, uncertain: frozenset[int] = frozenset()) -> Piece:
    blocks, position = [], 0
    for index, text in enumerate(texts):
        blocks.append((index, position, position + len(text)))
        position += len(text) + len(SEPARATOR)
    return Piece(key, SEPARATOR.join(texts), tuple(blocks), uncertain)


def occurrences(pieces: list[Piece], quotation: str, steps: list[quotations.Normalization] | None) -> list[Occurrence]:
    found, more = quotations.occurrences(pieces, quotation, steps)
    assert not more
    return found


def test_exact_occurrence_in_one_piece() -> None:
    found = occurrences([piece("a", "Water runs downhill.")], "runs", None)
    assert found == [Occurrence((("a", 6, 10),), uncertain=False, normalized=False)]


def test_every_occurrence_is_listed_without_overlap() -> None:
    found = occurrences([piece("a", "aaaa")], "aa", None)
    assert [occurrence.parts for occurrence in found] == [(("a", 0, 2),), (("a", 2, 4),)]


def test_exact_matching_is_case_sensitive() -> None:
    assert occurrences([piece("a", "Water")], "water", None) == []


def test_occurrence_spanning_blocks_and_pieces() -> None:
    pieces = [piece("p1", "Alpha beta"), piece("p2", "gamma delta")]
    found = occurrences(pieces, "beta" + SEPARATOR + "gamma", None)
    assert found == [Occurrence((("p1", 6, 10), ("p2", 0, 5)), uncertain=False, normalized=False)]
    within = occurrences([piece("p", "Alpha beta", "gamma")], "beta" + SEPARATOR + "gamma", None)
    assert within == [Occurrence((("p", 6, 17),), uncertain=False, normalized=False)]


def test_whitespace_normalization_maps_back() -> None:
    found = occurrences([piece("a", "a  \t b")], "a b", ["whitespace"])
    assert found == [Occurrence((("a", 0, 6),), uncertain=False, normalized=True)]


def test_normalize_reports_offsets() -> None:
    text, offsets = normalize("a  \t b", ["whitespace"])
    assert text == "a b"
    assert offsets == [0, 1, 5, 6]


def test_line_breaks_then_whitespace_in_order() -> None:
    assert normalize("a\r\n\r\nb", ["line_breaks"])[0] == "a\n\nb"
    assert normalize("a\r\n\r\nb", ["line_breaks", "whitespace"])[0] == "a b"
    assert normalize("a\r\n\r\nb", ["whitespace", "line_breaks"])[0] == "a b"
    assert normalize("a\rb", ["line_breaks"]) == ("a\nb", [0, 1, 2, 3])


def test_nfc_maps_combining_sequences() -> None:
    text = "Café au lait"
    assert normalize(text, ["unicode_nfc"]) == ("Café au lait", [0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 13])
    found = occurrences([piece("a", text)], "Café", ["unicode_nfc"])
    assert found == [Occurrence((("a", 0, 5),), uncertain=False, normalized=True)]


def test_whitespace_normalization_spans_blocks() -> None:
    found = occurrences([piece("p", "Alpha beta", "gamma")], "beta gamma", ["whitespace"])
    assert found == [Occurrence((("p", 6, 17),), uncertain=False, normalized=True)]


def test_exact_wins_over_normalized() -> None:
    found = occurrences([piece("a", "a b and a  b")], "a b", ["whitespace"])
    assert found == [Occurrence((("a", 0, 3),), uncertain=False, normalized=False)]
    assert finding(found, complete=True, any_uncertain=False) == "exact_match"


def test_uncertain_occurrence_is_inconclusive() -> None:
    found = occurrences([piece("a", "Clear text", "Scanned text", uncertain=frozenset({1}))], "Scanned", None)
    assert found == [Occurrence((("a", 12, 19),), uncertain=True, normalized=False)]
    assert finding(found, complete=True, any_uncertain=True) == "inconclusive"


def test_a_certain_occurrence_beside_an_uncertain_one_matches() -> None:
    pieces = [piece("a", "text here", "text there", uncertain=frozenset({1}))]
    found = occurrences(pieces, "text", None)
    assert [occurrence.uncertain for occurrence in found] == [False, True]
    assert finding(found, complete=True, any_uncertain=True) == "exact_match"


def test_normalized_finding() -> None:
    found = occurrences([piece("a", "a  b")], "a b", ["whitespace"])
    assert finding(found, complete=True, any_uncertain=False) == "normalized_match"


def test_absent_from_uncertain_scope_is_inconclusive() -> None:
    assert finding([], complete=True, any_uncertain=True) == "inconclusive"


def test_incomplete_scope_never_mismatch() -> None:
    assert finding([], complete=False, any_uncertain=False) == "inconclusive"


def test_mismatch_only_when_complete_and_certain() -> None:
    assert occurrences([piece("a", "Water")], "Fire", ["whitespace", "unicode_nfc"]) == []
    assert finding([], complete=True, any_uncertain=False) == "mismatch"


@pytest.mark.parametrize(
    ("quotation", "steps", "expected"),
    [
        ("Rivers carry it." + SEPARATOR, None, (22, 38)),
        (SEPARATOR + "Evaporation", None, (40, 51)),
        ("Rivers carry it. ", ["whitespace"], (22, 38)),
        (" Evaporation", ["whitespace"], (40, 51)),
    ],
)
def test_occurrence_never_starts_or_ends_in_a_separator(
    quotation: str, steps: list[quotations.Normalization] | None, expected: tuple[int, int]
) -> None:
    (found,) = occurrences(
        [piece("a", "Water runs downhill.", "Rivers carry it.", "Evaporation lifts.")], quotation, steps
    )
    assert found.parts == (("a", *expected),)


def test_separator_alone_is_no_occurrence() -> None:
    assert occurrences([piece("a", "One", "Two")], SEPARATOR, None) == []


def test_no_occurrence_crosses_a_gap() -> None:
    text = "Water runs downhill." + GAP + "Evaporation lifts."
    gapped = Piece("a", text, ((0, 0, 20), (2, 22, 40)), frozenset())
    assert occurrences([gapped], "downhill. Evaporation", ["whitespace"]) == []
    assert occurrences([gapped], "downhill." + GAP + "Evaporation", None) == []
    later = Piece("b", "Evaporation lifts.", ((0, 0, 18),), frozenset(), follows=False)
    assert occurrences([piece("a", "Water runs downhill."), later], "downhill. Evaporation", ["whitespace"]) == []


def test_occurrences_are_capped() -> None:
    found, more = quotations.occurrences([piece("a", "a" * 1000)], "a", None, limit=10)
    assert len(found) == 10
    assert more
