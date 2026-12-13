"""The core's rules for a browser observation: inert, bounded strings, link relations, counts and output size
(R-G06)."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from grenslan.providers import contract as pc
from grenslan.service.browser_observation import (
    DEFAULT_INCLUDE,
    MAX_ITEMS,
    NAME_LIMIT,
    URL_LIMIT,
    ElementView,
    FrameView,
    HeadingView,
    LinkView,
    bound_output,
    clean,
    inert,
    output_size,
    relation,
)

PAGE_URL = "https://example.test/page"
EVERYTHING = frozenset(DEFAULT_INCLUDE)


def got[T](part: T | None) -> T:
    """A requested part, which is never None."""
    assert part is not None
    return part


def page(url: str = PAGE_URL) -> pc.BrowserPage:
    return pc.BrowserPage("handle", "p1", url, "2026-12-03T10:00:00Z", True, "Title")


def heading(text: str, level: int | None = 1) -> pc.Heading:
    return pc.Heading(text, pc.Locator(type="element"), level)


def link(original: str, resolved: str | None, text: str | None = "anchor") -> pc.Link:
    return pc.Link(original, resolved, "unknown", text)


def observed(**parts: Any) -> pc.Observation:
    return pc.Observation(page=page(), **parts)


@pytest.mark.gate("R-G06")
def test_observation_strings_are_inert_and_bounded() -> None:
    assert inert("\x00a\x1bb\x85c\td\ne") == "abc\td\ne"
    assert inert("\x7f\x9f\x0b\x0c\r") == ""
    cleaned = clean(
        observed(
            text="body\x00 text\x9b",
            headings=(heading("Head\x1bing" + "h" * 600, 2),),
            links=(link("/a\x00", "https://example.test/a", "an\x85chor" + "a" * 600),),
            elements=(pc.Element("p1:e1", "button", "n\x07" + "n" * 600, "t\x01" + "t" * 600, ("click",)),),
        ),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=100,
    )
    assert cleaned.text == "body text"
    [text_heading] = got(cleaned.headings)
    assert text_heading.text == ("Heading" + "h" * 600)[:NAME_LIMIT]
    assert text_heading.level == 2
    [kept_link] = got(cleaned.links)
    assert kept_link.original_url == "/a"
    assert kept_link.anchor_text == ("anchor" + "a" * 600)[:NAME_LIMIT]
    [(handle, element)] = got(cleaned.elements)
    assert handle == "p1:e1"
    assert element.element_id == ""
    assert element.name == ("n" + "n" * 600)[:NAME_LIMIT]
    assert element.text == ("t" + "t" * 600)[:NAME_LIMIT]
    assert len(element.name) == NAME_LIMIT
    assert cleaned.cut == ()


@pytest.mark.gate("R-G06")
def test_text_beyond_max_chars_is_cut_and_reported() -> None:
    cleaned = clean(observed(text="x" * 101), page_url=PAGE_URL, include=EVERYTHING, max_chars=100)
    assert cleaned.text == "x" * 100
    assert cleaned.cut == ("text beyond 100 characters",)
    exact = clean(observed(text="x" * 100), page_url=PAGE_URL, include=EVERYTHING, max_chars=100)
    assert exact.cut == ()


@pytest.mark.gate("R-G06")
def test_link_schemes_lengths_and_relations() -> None:
    assert relation("javascript:alert(1)", PAGE_URL) == "unknown"
    assert relation("mailto:a@example.test", PAGE_URL) == "unknown"
    assert relation(None, PAGE_URL) == "unknown"
    assert relation("https://EXAMPLE.test/other", PAGE_URL) == "internal"
    assert relation("http://example.test:8080/x", PAGE_URL) == "internal"
    assert relation("https://other.test/", PAGE_URL) == "external"
    assert relation("https://sub.example.test/", PAGE_URL) == "external"

    long_original = "/" + "a" * URL_LIMIT
    long_resolved = "https://example.test/" + "b" * URL_LIMIT
    cleaned = clean(
        observed(
            links=(
                link("javascript:alert(1)", "javascript:alert(1)"),
                link("mailto:a@example.test", "mailto:a@example.test"),
                link("/in", "https://example.test/in"),
                link("https://other.test/", "https://other.test/"),
                link(long_original, "https://example.test/long"),
                link("", "https://example.test/"),
                link("\x00", "https://example.test/"),
                link("/long-resolved", long_resolved),
                link("/spaced", "https://example.test/a b"),
            )
        ),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=100,
    )
    assert [(item.original_url, item.resolved_url, item.relation) for item in got(cleaned.links)] == [
        ("javascript:alert(1)", None, "unknown"),
        ("mailto:a@example.test", None, "unknown"),
        ("/in", "https://example.test/in", "internal"),
        ("https://other.test/", "https://other.test/", "external"),
        ("/long-resolved", None, "unknown"),
        ("/spaced", None, "unknown"),
    ]
    assert len(long_original) == URL_LIMIT + 1
    kept = clean(
        observed(links=(link("/" + "a" * (URL_LIMIT - 1), "https://example.test/x"),)),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=100,
    )
    assert len(got(kept.links)) == 1


@pytest.mark.gate("R-G06")
def test_counts_over_200_are_cut_and_reported() -> None:
    links = tuple(link(f"/l{i}", f"https://example.test/l{i}") for i in range(MAX_ITEMS + 1))
    cleaned = clean(observed(links=links), page_url=PAGE_URL, include=EVERYTHING, max_chars=100)
    assert len(got(cleaned.links)) == MAX_ITEMS
    assert got(cleaned.links)[-1].original_url == f"/l{MAX_ITEMS - 1}"
    assert cleaned.cut == ("links beyond 200",)

    everything = clean(
        observed(
            text="x" * 11,
            headings=tuple(heading(f"h{i}") for i in range(MAX_ITEMS + 1)),
            links=links,
            elements=tuple(pc.Element(f"p1:e{i}", "button", "b", None, ("click",)) for i in range(MAX_ITEMS + 1)),
        ),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=10,
    )
    assert everything.cut == (
        "text beyond 10 characters",
        "headings beyond 200",
        "links beyond 200",
        "elements beyond 200",
    )
    assert (len(got(everything.headings)), len(got(everything.links)), len(got(everything.elements))) == (200, 200, 200)


@pytest.mark.gate("R-G06")
def test_only_included_parts_are_kept() -> None:
    cleaned = clean(
        observed(
            text="body",
            headings=(heading("h"),),
            links=(link("/a", "https://example.test/a"),),
            elements=(pc.Element("p1:e1", "button", "b", None, ("click",)),),
        ),
        page_url=PAGE_URL,
        include=frozenset({"links"}),
        max_chars=100,
    )
    assert (cleaned.text, cleaned.headings, cleaned.elements) == (None, None, None)
    assert cleaned.links is not None
    assert len(cleaned.links) == 1


@pytest.mark.gate("R-G06")
def test_unknown_roles_and_disallowed_actions_are_dropped() -> None:
    elements = (
        pc.Element("p1:e1", "button", "Go", None, ("click", "fill")),
        pc.Element("p1:e2", "textbox", "Query", "typed", ("press", "fill", "select")),
        pc.Element("p1:e3", "iframe", "Frame", None, ("click",)),
        pc.Element("p1:e4", None, "No role", None, ()),
        pc.Element("p1:e5", "option", "One", None, ("click",)),
        pc.Element("p1:e6", "combobox", "", "chosen", ("select",)),
        pc.Element("p1:e7", "link", "\x00\x01", None, ("click",)),
    )
    cleaned = clean(observed(elements=elements), page_url=PAGE_URL, include=EVERYTHING, max_chars=100)
    assert [(handle, view) for handle, view in got(cleaned.elements)] == [
        ("p1:e1", ElementView("", "button", "Go", None, ("click",))),
        ("p1:e2", ElementView("", "textbox", "Query", "typed", ("fill", "press"))),
        ("p1:e5", ElementView("", "option", "One", None, ())),
        ("p1:e6", ElementView("", "combobox", None, "chosen", ("select",))),
        ("p1:e7", ElementView("", "link", None, None, ("click",))),
    ]


@pytest.mark.gate("R-G06")
def test_headings_without_a_valid_level_are_dropped() -> None:
    cleaned = clean(
        observed(headings=(heading("ok", 6), heading("none", None), heading("zero", 0), heading("seven", 7))),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=100,
    )
    assert [(item.text, item.level) for item in got(cleaned.headings)] == [("ok", 6)]


def result_of(text: str, links: int, elements: int) -> dict[str, Any]:
    return {
        "page": {"browser_session_id": "bs_1", "page_state_id": "ps_1", "url": PAGE_URL, "complete": True},
        "text": text,
        "headings": [{"text": "h", "level": 1}],
        "links": [{"original_url": f"/l{i}", "relation": "unknown"} for i in range(links)],
        "elements": [{"element_id": f"el_{i}", "role": "button", "actions": ["click"]} for i in range(elements)],
    }


def size(result: dict[str, Any]) -> int:
    return len(json.dumps(result, ensure_ascii=False).encode())


@pytest.mark.gate("R-G06")
def test_bound_output_drops_elements_first_and_reports_it() -> None:
    result = result_of("t" * 100, links=10, elements=10)
    limit = size(result) - 20
    assert bound_output(result, limit) == ("elements",)
    assert size(result) <= limit
    assert len(result["elements"]) == 9
    assert len(result["links"]) == 10
    assert result["text"] == "t" * 100


@pytest.mark.gate("R-G06")
def test_bound_output_cuts_in_order_until_it_fits() -> None:
    result = result_of("é" * 100_000, links=500, elements=200)
    limit = 4096
    assert bound_output(result, limit) == ("elements", "links", "headings", "text")
    assert size(result) <= limit
    assert result["elements"] == []
    assert result["links"] == []
    assert result["headings"] == []
    assert 0 < len(result["text"]) < 100_000

    untouched = result_of("t", links=1, elements=1)
    assert bound_output(untouched, size(untouched)) == ()
    assert untouched == result_of("t", links=1, elements=1)


@pytest.mark.gate("R-G06")
def test_a_trailing_dot_does_not_make_a_host_external() -> None:
    assert relation("https://example.test./a", PAGE_URL) == "internal"
    assert relation("https://example.test/a", "https://Example.Test./page") == "internal"
    assert relation("https://other.test./a", PAGE_URL) == "external"


@pytest.mark.gate("R-G06")
def test_requested_parts_the_provider_did_not_return_are_reported_missing() -> None:
    returned = pc.Observation(page=page(), text=None, headings=cast("Any", None), links=(), elements=())
    cleaned = clean(returned, page_url=PAGE_URL, include=EVERYTHING, max_chars=100)
    assert (cleaned.text, cleaned.headings, cleaned.links, cleaned.elements) == ("", (), (), ())
    assert cleaned.missing == ("text", "headings")
    unrequested = clean(returned, page_url=PAGE_URL, include=frozenset({"links"}), max_chars=100)
    assert (unrequested.text, unrequested.headings, unrequested.elements) == (None, None, None)
    assert unrequested.links == ()
    assert unrequested.missing == ()


@pytest.mark.gate("R-G06")
def test_lone_surrogates_become_replacement_characters() -> None:
    """A page can make a string holding half of a UTF-16 surrogate pair, which has no UTF-8 encoding. Every string
    of the observation carries U+FFFD in its place, so the result can always be encoded; a valid pair is kept."""
    assert inert("a\ud800b\udfffc") == "a\ufffdb\ufffdc"
    assert inert("\U0001f600") == "\U0001f600"
    cleaned = clean(
        observed(
            text="body\ud800",
            headings=(heading("Head\udc00ing", 2),),
            links=(link("/a\ud800", "https://example.test/a", "an\udfffchor"),),
            elements=(pc.Element("p1:e1", "button", "na\ud800me", "te\udbffxt", ("click",)),),
        ),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=100,
    )
    assert cleaned.text == "body\ufffd"
    assert got(cleaned.headings)[0].text == "Head\ufffding"
    (only_link,) = got(cleaned.links)
    assert (only_link.original_url, only_link.anchor_text) == ("/a\ufffd", "an\ufffdchor")
    ((_, element),) = got(cleaned.elements)
    assert (element.name, element.text) == ("na\ufffdme", "te\ufffdxt")
    parts = {
        "text": cleaned.text,
        "headings": [heading.text for heading in got(cleaned.headings)],
        "links": [only_link.original_url, only_link.anchor_text],
        "elements": [element.name, element.text],
    }
    assert output_size(parts) > 0


def frame(url: str, text: str | None = None, **parts: Any) -> pc.FrameContent:
    return pc.FrameContent(url, False, text, **parts)


def test_frame_text_shares_max_chars_page_first() -> None:
    cleaned = clean(
        observed(text="p" * 90, frames=(frame("https://a.test/1", "a" * 30), frame("https://b.test/2", "b" * 30))),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=100,
    )
    assert cleaned.text == "p" * 90
    assert [view.text for view in got(cleaned.frames)] == ["a" * 10, ""]
    assert cleaned.cut == ("frame text beyond 100 characters",)


def test_frame_headings_and_links_share_the_item_cap() -> None:
    cleaned = clean(
        observed(
            headings=tuple(heading(f"h{index}") for index in range(150)),
            links=tuple(link(f"/{index}", None) for index in range(199)),
            frames=(
                frame(
                    "https://a.test/1",
                    headings=tuple(heading(f"f{index}") for index in range(60)),
                    links=(link("/x", None), link("/y", None)),
                ),
                frame("https://b.test/2", headings=(heading("late"),), links=(link("/z", None),)),
            ),
        ),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=100,
    )
    first, second = got(cleaned.frames)
    assert [view.text for view in got(first.headings)] == [f"f{index}" for index in range(50)]
    assert [view.original_url for view in got(first.links)] == ["/x"]
    assert (got(second.headings), got(second.links)) == ((), ())
    assert cleaned.cut == (f"headings beyond {MAX_ITEMS}", f"links beyond {MAX_ITEMS}")


def test_frame_link_relation_is_judged_against_the_top_page() -> None:
    consent = "https://cdn.privacy-mgmt.com/index.html"
    cleaned = clean(
        pc.Observation(
            page=page("https://www.bbc.com/news"),
            frames=(
                frame(
                    consent,
                    "Accept",
                    links=(
                        link("/privacy", "https://cdn.privacy-mgmt.com/privacy"),
                        link("https://www.bbc.com/usingthebbc", "https://www.bbc.com/usingthebbc"),
                    ),
                ),
            ),
        ),
        page_url="https://www.bbc.com/news",
        include=EVERYTHING,
        max_chars=100,
    )
    (view,) = got(cleaned.frames)
    assert [item.relation for item in got(view.links)] == ["external", "internal"]


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "about:srcdoc", "https://a.test/" + "x" * URL_LIMIT, "https://a.test/\x00x"]
)
def test_frame_urls_are_bounded_and_inert(url: str) -> None:
    cleaned = clean(
        observed(text="page", frames=(frame(url, "hidden"), frame("https://ok.test/f", "shown"))),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=100,
    )
    assert [(view.url, view.text) for view in got(cleaned.frames)] == [("https://ok.test/f", "shown")]
    assert cleaned.cut == ("frames whose address is not a web address of at most 2048 characters",)


def test_frames_carry_only_the_requested_parts() -> None:
    cleaned = clean(
        observed(
            text="page",
            frames=(pc.FrameContent("https://a.test/1", True, "words", (heading("H"),), (link("/x", None),)),),
        ),
        page_url=PAGE_URL,
        include=frozenset({"headings"}),
        max_chars=100,
    )
    assert cleaned.frames == (FrameView("https://a.test/1", True, None, (HeadingView("H", 1),), None),)
    nothing = clean(
        observed(frames=(frame("https://a.test/1", "w"),)),
        page_url=PAGE_URL,
        include=frozenset({"elements"}),
        max_chars=100,
    )
    assert nothing.frames is None


def test_frame_links_are_cleaned_like_page_links() -> None:
    cleaned = clean(
        observed(frames=(frame("https://a.test/1", links=(link("/a\x00", "https://a.test/a", "an\x85chor"),)),)),
        page_url=PAGE_URL,
        include=EVERYTHING,
        max_chars=100,
    )
    (view,) = got(cleaned.frames)
    assert got(view.links) == (LinkView("/a", "https://a.test/a", "anchor", "external"),)


def test_bound_output_cuts_frames_before_elements() -> None:
    result: dict[str, Any] = {
        "text": "t",
        "elements": [{"element_id": "el", "role": "button"}],
        "frames": [{"url": "https://a.test/1", "inline": False, "text": "x" * 500}],
    }
    cut = bound_output(result, output_size(result) - 10)
    assert cut == ("frames",)
    assert result["frames"] == []
    assert result["elements"] == [{"element_id": "el", "role": "button"}]


def test_core_caps_frames_at_sixteen() -> None:
    frames = tuple(frame(f"https://f{index}.test/", f"frame {index}") for index in range(20))
    cleaned = clean(observed(text="page", frames=frames), page_url=PAGE_URL, include=EVERYTHING, max_chars=10_000)
    assert [view.text for view in got(cleaned.frames)] == [f"frame {index}" for index in range(16)]
    assert cleaned.cut == ("frames beyond the first 16",)
