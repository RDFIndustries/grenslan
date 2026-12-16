"""Selection, reading and finding over a validated document, in the service (gates E-G03, E-G04, E-G06)."""

from __future__ import annotations

import time

import pytest

from grenslan.extraction.replies import Block, Document
from grenslan.extraction.representation import Representation, SelectionError
from grenslan.providers.contract import Locator, Range, Selection

pytestmark = pytest.mark.gate("E-G04")


def doc(format: str, *blocks: Block) -> Representation:
    return Representation.of(Document(format, {}, blocks, (), (), (), False))


ARTICLE = doc(
    "markdown",
    Block("paragraph", "Preface."),
    Block("heading", "Intro", level=1),
    Block("paragraph", "First words."),
    Block("heading", "Details", level=2),
    Block("paragraph", "Detail text."),
    Block("heading", "Intro", level=2),
    Block("paragraph", "Second intro."),
    Block("heading", "Next", level=1),
    Block("paragraph", "The end."),
)


def texts(representation: Representation, blocks: tuple[int, ...]) -> list[str]:
    return [representation.blocks[index].text for index in blocks]


def test_blocks_are_joined_by_a_blank_line_with_their_offsets() -> None:
    representation = doc("text", Block("paragraph", "ab"), Block("paragraph", "çd"))
    assert representation.text == "ab\n\nçd"
    assert representation.ranges == (Range(0, 2), Range(4, 6))


def test_sections_follow_heading_levels() -> None:
    assert [(s.id, s.heading, s.level, s.first, s.end) for s in ARTICLE.sections] == [
        ("1", "Intro", 1, 1, 7),
        ("2", "Details", 2, 3, 5),
        ("3", "Intro", 2, 5, 7),
        ("4", "Next", 1, 7, 9),
    ]


def test_a_paragraph_locator_names_its_innermost_section() -> None:
    assert ARTICLE.locator(4) == Locator(
        type="paragraph", paragraph=5, section="2", heading="Details", character_range=ARTICLE.ranges[4]
    )
    assert ARTICLE.locator(0) == Locator(type="paragraph", paragraph=1, character_range=Range(0, 8))


def test_section_selection_includes_subsections() -> None:
    scope = ARTICLE.select(Selection(section="1"))
    assert texts(ARTICLE, scope.blocks) == [
        "Intro",
        "First words.",
        "Details",
        "Detail text.",
        "Intro",
        "Second intro.",
    ]


def test_a_repeated_heading_selects_every_section_with_it() -> None:
    scope = ARTICLE.select(Selection(heading="Intro"))
    assert texts(ARTICLE, scope.blocks) == [
        "Intro",
        "First words.",
        "Details",
        "Detail text.",
        "Intro",
        "Second intro.",
    ]
    assert texts(ARTICLE, ARTICLE.select(Selection(section="3")).blocks) == ["Intro", "Second intro."]


def test_an_unknown_section_selects_nothing() -> None:
    scope = ARTICLE.select(Selection(section="99"))
    assert scope.blocks == ()


def test_paragraph_range_is_one_based_half_open() -> None:
    assert texts(ARTICLE, ARTICLE.select(Selection(paragraphs=Range(2, 4))).blocks) == ["Intro", "First words."]


def test_character_range_narrows_a_section() -> None:
    start = ARTICLE.ranges[2].start + 6
    scope = ARTICLE.select(Selection(section="1", character_range=Range(start, ARTICLE.ranges[4].end)))
    assert texts(ARTICLE, scope.blocks) == ["First words.", "Details", "Detail text."]
    pieces, following = ARTICLE.read(scope, 1000)
    assert [ARTICLE.text[s:e] for _, s, e in pieces] == ["words.", "Details", "Detail text."]
    assert following is None


JSON = doc(
    "json",
    Block("value", "1", path="/a/b"),
    Block("value", "2", path="/a/c"),
    Block("value", "3", path="/ab"),
)


def test_path_selection_takes_descendants_only() -> None:
    assert texts(JSON, JSON.select(Selection(path="/a")).blocks) == ["1", "2"]
    assert texts(JSON, JSON.select(Selection(path="/a/c")).blocks) == ["2"]


def test_path_and_whole_locators() -> None:
    assert JSON.locator(1) == Locator(type="path", path="/a/c", paragraph=2, character_range=JSON.ranges[1])
    scalar = doc("json", Block("value", "42"))
    assert scalar.locator(0) == Locator(type="whole", paragraph=1, character_range=Range(0, 2))


CSV = doc(
    "csv",
    Block("header", "a\tb"),
    Block("record", "1\tx", record=1),
    Block("record", "2\ty", record=2),
    Block("record", "4\tz", record=4),
)


def test_records_range_and_locator() -> None:
    assert texts(CSV, CSV.select(Selection(records=Range(2, 5))).blocks) == ["2\ty", "4\tz"]
    assert CSV.locator(1) == Locator(type="record", record=1, paragraph=2, character_range=CSV.ranges[1])


@pytest.mark.parametrize(
    ("representation", "selection"),
    [
        (ARTICLE, Selection(path="/a")),
        (ARTICLE, Selection(records=Range(1, 2))),
        (JSON, Selection(section="1")),
        (CSV, Selection(heading="a")),
        (ARTICLE, Selection(pages=(1,))),
        (ARTICLE, Selection(sheet="Sheet1")),
    ],
)
def test_an_incompatible_selector_is_refused(representation: Representation, selection: Selection) -> None:
    with pytest.raises(SelectionError):
        representation.select(selection)


def test_two_selectors_are_refused() -> None:
    with pytest.raises(SelectionError):
        ARTICLE.select(Selection(section="1", paragraphs=Range(1, 2)))


@pytest.mark.parametrize(
    "selection",
    [Selection(paragraphs=Range(0, 2)), Selection(paragraphs=Range(3, 2)), Selection(character_range=Range(-1, 4))],
)
def test_an_invalid_range_is_refused(selection: Selection) -> None:
    with pytest.raises(SelectionError):
        ARTICLE.select(selection)


def test_a_read_cut_at_max_chars_resumes_exactly() -> None:
    whole = ARTICLE.select(None)
    pieces, following = ARTICLE.read(whole, 15)
    assert [ARTICLE.text[s:e] for _, s, e in pieces] == ["Preface.", "Intro", "Fi"]
    assert following == ARTICLE.ranges[2].start + 2
    rest, done = ARTICLE.read(ARTICLE.select(Selection(character_range=Range(following, len(ARTICLE.text)))), 10_000)
    assert done is None
    read_back = [ARTICLE.text[s:e] for _, s, e in pieces + rest]
    assert "".join(read_back) == "".join(block.text for block in ARTICLE.blocks)


def test_a_read_that_ends_on_a_block_boundary_names_the_next_block() -> None:
    pieces, following = ARTICLE.read(ARTICLE.select(None), 8)
    assert [index for index, _, _ in pieces] == [0]
    assert following == ARTICLE.ranges[1].start


def test_find_returns_offsets_and_context_within_the_block() -> None:
    representation = doc("text", Block("paragraph", "alpha beta"), Block("paragraph", "beta gamma beta"))
    found, following = representation.find(representation.select(None), "beta", False, 10, 3)
    assert following is None
    assert [(f.block, representation.text[f.start : f.end], f.before, f.after) for f in found] == [
        (0, "beta", "ha ", ""),
        (1, "beta", "", " ga"),
        (1, "beta", "ma ", ""),
    ]


def test_case_insensitive_offsets_match_the_source() -> None:
    representation = doc("text", Block("paragraph", "İstanbul and STRAßE, then straße"))
    found, _ = representation.find(representation.select(None), "straße", False, 10, 0)
    assert [representation.text[f.start : f.end] for f in found] == ["STRAßE", "straße"]
    exact, _ = representation.find(representation.select(None), "straße", True, 10, 0)
    assert [representation.text[f.start : f.end] for f in exact] == ["straße"]


def test_matches_never_span_blocks() -> None:
    representation = doc("text", Block("paragraph", "end"), Block("paragraph", "start"))
    found, _ = representation.find(representation.select(None), "end\n\nstart", True, 10, 0)
    assert found == []


def test_max_matches_names_the_next_match() -> None:
    representation = doc("text", Block("paragraph", "x x x x"))
    found, following = representation.find(representation.select(None), "x", True, 2, 0)
    assert len(found) == 2
    assert following == 4


def test_find_stays_in_the_selection() -> None:
    found, _ = ARTICLE.find(ARTICLE.select(Selection(section="4")), "e", True, 100, 0)
    assert {f.block for f in found} == {7, 8}


def test_sections_of_many_headings_are_computed_in_linear_time() -> None:
    blocks = tuple(Block("heading", "h", level=1 + n % 3) for n in range(40_000))
    started = time.perf_counter()
    representation = doc("markdown", *blocks)
    assert time.perf_counter() - started < 1  # quadratic took minutes at this size
    assert len(representation.sections) == 40_000
    assert representation.sections[0].end == 3
