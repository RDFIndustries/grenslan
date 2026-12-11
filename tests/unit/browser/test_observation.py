"""The extraction's data is parsed as untrusted, including whether it found an open shadow root.

These tests need no browser: ``parse_extraction`` and ``has_open_shadow_root``
take plain data shaped like what the extraction function returns.
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from grenslan.browser.observation import (
    COLLECT_LIMIT,
    DOM_SERIALIZE_SCRIPT,
    ELEMENT_PROPERTY,
    EXTRACTION_SCRIPT,
    FACT_NAME_CHARS,
    FACT_OPTIONS,
    FACT_STRING_CHARS,
    FRAME_PLACE_SCRIPT,
    MAX_ITEMS,
    OPEN_SHADOW_SEARCH_MAX_NODES,
    ROLE_ACTIONS,
    Clip,
    Extraction,
    FramePlace,
    PageGeometry,
    Rect,
    bounded_clip,
    capture_clip,
    has_open_shadow_root,
    has_unread_shadow_content,
    parse_box,
    parse_extraction,
    parse_frame_place,
    parse_geometry,
    rect_of,
    region_rect,
    screenshot_clip,
    visible_part,
)
from grenslan.providers.contract import ElementFacts, FormFacts, Region
from grenslan.service.interaction_policy import PAYMENT_MARKERS


def payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"title": "t", "text": "body", "headings": [], "links": [], "elements": []}
    data.update(overrides)
    return data


def test_the_bounds_and_the_role_table() -> None:
    assert (MAX_ITEMS, COLLECT_LIMIT) == (200, 201)
    assert ROLE_ACTIONS == {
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


def test_parse_drops_malformed_entries() -> None:
    parsed = parse_extraction(
        payload(
            headings=[
                {"level": 0, "text": "zero"},
                {"level": 1, "text": "One"},
                {"level": 7, "text": "seven"},
                {"level": 2, "text": 5},
                {"level": True, "text": "bool"},
                "not a mapping",
                {"level": 3, "text": "Three"},
            ],
            links=[
                {"href": "/a", "resolved": "https://x.test/a", "text": "A"},
                {"href": 1, "resolved": "https://x.test/b", "text": "B"},
                {"href": "mailto:x@y", "resolved": None, "text": "M"},
                {"href": "/c", "resolved": "https://x.test/c", "text": None},
            ],
            elements=[
                {"role": "slider", "name": "s", "text": None, "actions": ["click"], "password": False},
                {"role": "button", "name": "Go", "text": "Go", "actions": ["click"], "password": False},
                {"role": "button", "name": 3, "text": None, "actions": ["click"], "password": False},
                {"role": "checkbox", "name": "C", "text": None, "actions": ["click"], "password": False},
            ],
        )
    )
    assert parsed == Extraction(
        title="t",
        text="body",
        headings=((1, "One"), (3, "Three")),
        links=(("/a", "https://x.test/a", "A"), ("mailto:x@y", None, "M")),
        elements=((1, "button", "Go", "Go", ("click",)), (3, "checkbox", "C", None, ("click",))),
    )


def test_actions_are_limited_to_the_role_table() -> None:
    parsed = parse_extraction(
        payload(
            elements=[
                {"role": "link", "name": "L", "text": "L", "actions": ["click", "fill"], "password": False},
                {"role": "menuitem", "name": "M", "text": "M", "actions": ["click"], "password": False},
            ]
        )
    )
    assert parsed is not None
    assert [element[4] for element in parsed.elements] == [("click",), ()]


def test_a_password_entry_has_no_text_and_no_fill() -> None:
    parsed = parse_extraction(
        payload(elements=[{"role": "textbox", "password": True, "text": "hunter2", "actions": ["fill", "press"]}])
    )
    assert parsed is not None
    assert parsed.elements == ((0, "textbox", None, None, ("press",)),)


def test_a_payload_without_the_expected_keys_is_none() -> None:
    data: object
    for data in (None, [], {"title": "x"}, "text", payload(headings="h"), payload(text=3)):
        assert parse_extraction(data) is None


def test_a_password_entry_is_always_a_textbox() -> None:
    parsed = parse_extraction(
        payload(elements=[{"role": "searchbox", "password": True, "text": "hunter2", "actions": ["fill", "press"]}])
    )
    assert parsed is not None
    assert parsed.elements == ((0, "textbox", None, None, ("press",)),)


def test_the_script_lists_a_password_input_as_a_textbox_whatever_its_role() -> None:
    assert 'const role = password ? "textbox" : roleOf(el);' in EXTRACTION_SCRIPT


def test_lists_longer_than_the_collect_limit_are_cut() -> None:
    many = COLLECT_LIMIT + 50
    parsed = parse_extraction(
        payload(
            headings=[{"level": 1, "text": "h"}] * many,
            links=[{"href": "/a", "resolved": None, "text": "a"}] * many,
            elements=[{"role": "button", "name": "b", "text": None, "actions": ["click"], "password": False}] * many,
        )
    )
    assert parsed is not None
    assert (len(parsed.headings), len(parsed.links), len(parsed.elements)) == (COLLECT_LIMIT,) * 3


def test_a_password_entry_keeps_its_name_and_only_press() -> None:
    parsed = parse_extraction(
        payload(
            elements=[
                {"role": "textbox", "name": "Password", "text": None, "actions": ["fill", "press"], "password": True},
                {"role": "textbox", "name": "User", "text": "me", "actions": ["fill", "press"], "password": False},
            ]
        )
    )
    assert parsed is not None
    assert parsed.elements == (
        (0, "textbox", "Password", None, ("press",)),
        (1, "textbox", "User", "me", ("fill", "press")),
    )


def test_the_script_skips_hidden_headings_and_links_and_recognises_masked_password_fields() -> None:
    assert "if (hidden(heading)) continue;" in EXTRACTION_SCRIPT
    assert "!(link instanceof HTMLAnchorElement) || hidden(link)" in EXTRACTION_SCRIPT
    for marker in ("current-password", "new-password", "-webkit-text-security"):
        assert marker in EXTRACTION_SCRIPT


def test_screenshot_clip_values() -> None:
    assert screenshot_clip(1000, 5000, 1.0, (1280, 16384), 10_000_000) == (1000, 5000, False)
    assert screenshot_clip(2000, 30000, 1.0, (1280, 16384), 10_000_000) == (1280, 7812, True)
    assert screenshot_clip(800, 20000, 2.0, (1280, 16384), 10_000_000) == (640, 3906, True)
    assert screenshot_clip(0, 0, 1.0, (1280, 16384), 10_000_000) == (1, 1, True)


def test_screenshot_clip_stays_within_both_bounds_after_rounding_up_device_pixels() -> None:
    assert screenshot_clip(2000, 30000, 1.5, (1280, 16384), 10_000_000) == (853, 5208, True)
    assert screenshot_clip(2000, 30000, 1.25, (1280, 16384), 10_000_000) == (1024, 6249, True)
    for scale in (1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0):
        for pixels in (1_000_003, 4_000_000, 10_000_000):
            width, height, cut = screenshot_clip(5000, 40000, scale, (1280, 16384), pixels)
            device_width, device_height = math.ceil(width * scale), math.ceil(height * scale)
            assert cut
            assert device_width <= 1280, (scale, pixels)
            assert device_height <= 16384, (scale, pixels)
            assert device_width * device_height <= pixels, (scale, pixels)


def test_the_reported_size_is_kept_only_when_it_is_two_positive_integers() -> None:
    assert parse_extraction(payload(size=[1024, 3000])).size == (1024, 3000)  # type: ignore[union-attr]
    for size in ([0, 5], [-1, 5], [1.5, 5], [True, 5], [1], [1, 2, 3], "ab", None, {"w": 1}):
        parsed = parse_extraction(payload(size=size))
        assert parsed is not None
        assert parsed.size is None, size
    parsed = parse_extraction(payload())
    assert parsed is not None
    assert parsed.size is None


def test_the_open_shadow_root_search_is_bounded_and_pinned() -> None:
    assert OPEN_SHADOW_SEARCH_MAX_NODES == 50_000
    assert f"const OPEN_SHADOW_MAX_NODES = {OPEN_SHADOW_SEARCH_MAX_NODES};" in EXTRACTION_SCRIPT
    assert "__OPEN_SHADOW" not in EXTRACTION_SCRIPT
    assert f"visited > {OPEN_SHADOW_SEARCH_MAX_NODES}" in DOM_SERIALIZE_SCRIPT
    assert "__OPEN_SHADOW" not in DOM_SERIALIZE_SCRIPT


def test_only_a_reported_true_is_an_open_shadow_root() -> None:
    assert has_open_shadow_root(payload(open_shadow_root=True)) is True
    for reported in (False, None, 1, "true", [True], {"open": True}):
        assert has_open_shadow_root(payload(open_shadow_root=reported)) is False, reported
    assert has_open_shadow_root(payload()) is False
    assert has_open_shadow_root(None) is False
    assert has_open_shadow_root([True]) is False


def test_only_a_reported_true_is_unread_shadow_content() -> None:
    assert has_unread_shadow_content(payload(shadow_unread=True)) is True
    for reported in (False, None, 1, "true", [True]):
        assert has_unread_shadow_content(payload(shadow_unread=reported)) is False, reported
    assert has_unread_shadow_content(payload()) is False
    assert has_unread_shadow_content(None) is False


def test_the_extraction_searches_child_nodes_and_open_shadow_roots_only() -> None:
    """The search goes over child nodes of every kind and into open shadow roots, which are the only ones a page
    script can see; it counts the nodes it visits and stops at the bound. It reads no attribute or text."""
    for marker in ("parent.firstChild", "child.nextSibling", "child.shadowRoot", "OPEN_SHADOW_MAX_NODES"):
        assert marker in EXTRACTION_SCRIPT, marker
    for absent in ("TREE_MAX", "nodeValue.length", "attributes[index]"):
        assert absent not in EXTRACTION_SCRIPT, absent


def test_each_listed_element_is_wrapped_in_a_plain_object_under_a_non_enumerable_property() -> None:
    """The node list holds one plain object per listed element, never the element itself, so a CDP reply that
    names a list entry describes it as "Object" rather than by the element's tag, id and class list. The element
    sits in a non-enumerable property, which no object preview shows."""
    assert ELEMENT_PROPERTY == "element"
    assert (
        'const wrap = (el) =>\n    Object.defineProperty({}, "element", '
        "{ value: el, enumerable: false, writable: false });"
    ) in EXTRACTION_SCRIPT
    assert "nodes.push(wrap(el));" in EXTRACTION_SCRIPT
    assert "nodes.push(el)" not in EXTRACTION_SCRIPT


FORM = {
    "method": "get",
    "action_url": "https://example.org/search",
    "has_textarea": False,
    "has_contenteditable": False,
    "has_payment_field": False,
    "has_file_field": False,
    "has_password_field": False,
    "password_fields": 0,
    "has_new_password": False,
    "has_username_field": False,
    "form_key": "fk-1",
}


def raw_facts(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "tag": "input",
        "frame_origin": "https://example.org",
        "input_type": "search",
        "autocomplete": None,
        "name": "q",
        "element_id": None,
        "href": None,
        "aria_expanded": False,
        "is_submit": False,
        "form": dict(FORM),
        "options": [],
    }
    data.update(changes)
    return data


def element_entry(role: str = "searchbox", **facts: Any) -> dict[str, Any]:
    return {
        "role": role,
        "name": "Search",
        "text": "",
        "actions": ["fill", "press", "click", "select"],
        "password": False,
        "facts": raw_facts(**facts),
    }


def test_facts_are_parsed_for_each_element() -> None:
    parsed = parse_extraction(payload(elements=[element_entry()]))
    assert parsed is not None
    assert parsed.facts == {
        0: ElementFacts(
            tag="input",
            frame_origin="https://example.org",
            input_type="search",
            name="q",
            form=FormFacts(
                method="get",
                action_url="https://example.org/search",
                has_textarea=False,
                has_contenteditable=False,
                has_payment_field=False,
                has_file_field=False,
                has_password_field=False,
                form_key="fk-1",
            ),
        )
    }


def test_a_login_form_s_fields_and_key_are_parsed() -> None:
    form = {**FORM, "method": "post", "has_password_field": True, "password_fields": 1, "has_username_field": True}
    parsed = parse_extraction(payload(elements=[element_entry(form=form)]))
    assert parsed is not None
    parsed_form = parsed.facts[0].form
    assert parsed_form is not None
    assert (parsed_form.password_fields, parsed_form.has_new_password, parsed_form.has_username_field) == (
        1,
        False,
        True,
    )
    assert parsed_form.form_key == "fk-1"


@pytest.mark.parametrize(
    "change",
    [
        {"password_fields": "1"},
        {"password_fields": -1},
        {"password_fields": True},
        {"has_username_field": None},
        {"has_new_password": 1},
        {"form_key": 7},
        {"form_key": "k" * 65},
    ],
)
def test_malformed_login_form_fields_drop_the_facts(change: dict[str, Any]) -> None:
    parsed = parse_extraction(payload(elements=[element_entry(form={**FORM, **change})]))
    assert parsed is not None
    assert parsed.facts == {}


def test_an_element_without_facts_has_none() -> None:
    parsed = parse_extraction(
        payload(elements=[{"role": "button", "name": "b", "text": None, "actions": ["click"], "password": False}])
    )
    assert parsed is not None
    assert parsed.facts == {}
    assert len(parsed.elements) == 1


def test_textarea_elements_are_not_fillable() -> None:
    parsed = parse_extraction(payload(elements=[element_entry("textbox", tag="textarea", input_type=None)]))
    assert parsed is not None
    assert parsed.elements[0][4] == ("press",)


def test_an_editable_region_is_not_fillable() -> None:
    parsed = parse_extraction(payload(elements=[element_entry("textbox", tag="div", input_type=None, form=None)]))
    assert parsed is not None
    assert parsed.elements[0][4] == ("press",)


def test_tabs_are_clickable() -> None:
    entry = {**element_entry("tab", tag="button", input_type=None, form=None), "actions": ["click"]}
    parsed = parse_extraction(payload(elements=[entry]))
    assert parsed is not None
    assert parsed.elements[0][4] == ("click",)


def test_oversize_facts_are_truncated() -> None:
    long_href = "https://example.org/" + "a" * 5000
    parsed = parse_extraction(
        payload(
            elements=[
                element_entry(
                    "combobox",
                    tag="select",
                    input_type=None,
                    name="n" * 1000,
                    element_id="i" * 1000,
                    href=long_href,
                    autocomplete="x" * 5000,
                    options=["o" * 5000] * (FACT_OPTIONS + 100),
                )
            ]
        )
    )
    assert parsed is not None
    found = parsed.facts[0]
    assert found.name == "n" * FACT_NAME_CHARS
    assert found.element_id == "i" * FACT_NAME_CHARS
    assert found.href == long_href[:FACT_STRING_CHARS]
    assert found.autocomplete == "x" * FACT_STRING_CHARS
    assert len(found.options) == FACT_OPTIONS
    assert found.options[0] == "o" * FACT_STRING_CHARS
    assert (FACT_NAME_CHARS, FACT_STRING_CHARS, FACT_OPTIONS) == (256, 2048, 500)


@pytest.mark.parametrize(
    "facts",
    [
        "not a mapping",
        raw_facts(tag=5),
        raw_facts(frame_origin=None),
        raw_facts(aria_expanded="yes"),
        raw_facts(is_submit=1),
        raw_facts(options="a,b"),
        raw_facts(options=[1, 2]),
        raw_facts(form="form"),
        raw_facts(form={**FORM, "method": "put"}),
        raw_facts(form={**FORM, "has_textarea": "no"}),
        raw_facts(form={key: value for key, value in FORM.items() if key != "action_url"}),
    ],
)
def test_facts_of_the_wrong_shape_drop_the_element(facts: Any) -> None:
    entry = {**element_entry(), "facts": facts}
    good = element_entry()
    parsed = parse_extraction(payload(elements=[entry, good]))
    assert parsed is not None
    assert [element[0] for element in parsed.elements] == [1]
    assert set(parsed.facts) == {1}


def test_the_page_cuts_fact_strings_and_reads_no_select_options() -> None:
    """A page with hundreds of selects of long options must not make the extraction's reply large."""
    assert f"const FACT_STRING_CHARS = {FACT_STRING_CHARS};" in EXTRACTION_SCRIPT
    assert "options: []," in EXTRACTION_SCRIPT
    facts_part = EXTRACTION_SCRIPT[
        EXTRACTION_SCRIPT.index("const factsOf") : EXTRACTION_SCRIPT.index("const inLoginForm")
    ]
    assert "el.options" not in facts_part
    assert "cut(" not in facts_part.replace("factCut(", "")


def test_the_script_reads_facts_and_lists_summaries_as_buttons() -> None:
    assert 'case "summary": return "button";' in EXTRACTION_SCRIPT
    assert "facts: factsOf(el)" in EXTRACTION_SCRIPT
    for marker in PAYMENT_MARKERS:
        assert f'"{marker}"' in EXTRACTION_SCRIPT


GEOMETRY = PageGeometry(1000, 4000, 800, 600, 0, 120)


def test_a_region_in_points_is_in_page_coordinates() -> None:
    assert region_rect(Region("points", 10, 20, 100, 50), GEOMETRY, 1.0) == Rect(10, 20, 100, 50)


def test_a_region_in_pixels_is_divided_by_the_scale() -> None:
    assert region_rect(Region("pixels", 20, 40, 200, 100), GEOMETRY, 2.0) == Rect(10, 20, 100, 50)


def test_a_normalized_region_is_a_fraction_of_the_page() -> None:
    assert region_rect(Region("normalized", 0.5, 0.25, 0.5, 0.5), GEOMETRY, 1.0) == Rect(500, 1000, 500, 2000)


def test_fractional_edges_are_widened_to_whole_pixels() -> None:
    assert rect_of(10.4, 20.6, 5.2, 5.2) == Rect(10, 20, 6, 6)


def test_a_rect_outside_the_page_has_no_visible_part() -> None:
    assert visible_part(Rect(1000, 0, 10, 10), GEOMETRY) is None
    assert visible_part(region_rect(Region("normalized", 1.0, 0, 0.5, 0.5), GEOMETRY, 1.0), GEOMETRY) is None


@pytest.mark.parametrize(
    "region",
    [
        Region("points", 1e308, 0, 1e308, 10),
        Region("points", math.inf, 0, 10, 10),
        Region("normalized", 1e306, 0, 1, 1),
        Region("pixels", 0, 1e308, 10, math.inf),
    ],
)
def test_a_region_beyond_any_page_has_no_visible_part(region: Region) -> None:
    assert visible_part(region_rect(region, GEOMETRY, 2.0), GEOMETRY) is None


@pytest.mark.parametrize(
    "region",
    [Region("points", 0, 0, 1e308, 1e308), Region("normalized", 0, 0, 1e306, math.inf)],
)
def test_a_huge_region_from_the_page_is_cut_to_the_page(region: Region) -> None:
    assert visible_part(region_rect(region, GEOMETRY, 1.0), GEOMETRY) == Rect(0, 0, GEOMETRY.width, GEOMETRY.height)


def test_a_box_far_beyond_the_page_has_no_visible_part() -> None:
    box = parse_box([1.7e308, 0, 1.7e308, 10])
    assert box is not None
    assert visible_part(box, GEOMETRY) is None


def test_a_rect_partly_outside_the_page_is_cut_to_it() -> None:
    assert visible_part(Rect(900, -20, 200, 100), GEOMETRY) == Rect(900, 0, 100, 80)


def test_a_clip_keeps_its_origin_and_is_bounded_by_the_limits() -> None:
    assert bounded_clip(Rect(5, 7, 1280, 20000), 1.0, (1280, 16384), 10**9) == (Rect(5, 7, 1280, 16384), True)
    assert bounded_clip(Rect(0, 0, 1280, 2000), 1.0, (1280, 16384), 1280 * 1000) == (Rect(0, 0, 1280, 1000), True)
    assert bounded_clip(Rect(0, 0, 100, 50), 2.0, (1280, 16384), 10**9) == (Rect(0, 0, 100, 50), False)


@pytest.mark.parametrize(
    "value",
    [None, [1, 2, 3, 4, 5], [0, 1, 1, 1, 0, 0], [1, 1, 1, 1, -1, 0], [1, 1, 1, 1, 0, True], [1.5, 1, 1, 1, 0, 0]],
)
def test_a_malformed_geometry_is_refused(value: object) -> None:
    assert parse_geometry(value) is None


def test_a_geometry_of_six_integers_is_read() -> None:
    assert parse_geometry([1000, 4000, 800, 600, 0, 120]) == GEOMETRY


def test_a_pixels_region_is_captured_exactly_in_fractional_css_pixels() -> None:
    region = Region("pixels", 21, 41, 201, 101)
    clip = region_rect(region, GEOMETRY, 2.0)
    assert capture_clip(region, clip, 2.0) == Clip(10.5, 20.5, 100.5, 50.5)


def test_a_cut_pixels_region_keeps_its_exact_edges_inside_the_cut() -> None:
    region = Region("pixels", 1999, 7, 400, 10)
    clip = visible_part(region_rect(region, GEOMETRY, 2.0), GEOMETRY)
    assert clip == Rect(999, 3, 1, 6)
    assert capture_clip(region, clip, 2.0) == Clip(999.5, 3.5, 0.5, 5.0)


def test_a_clipped_pixels_region_ends_at_the_limit() -> None:
    region = Region("pixels", 1, 1, 400, 400)
    clip, cut = bounded_clip(region_rect(region, GEOMETRY, 2.0), 2.0, (100, 100), 10**9)
    assert cut
    assert capture_clip(region, clip, 2.0) == Clip(0.5, 0.5, clip.width - 0.5, clip.height - 0.5)


@pytest.mark.parametrize("region", [None, Region("points", 10.5, 20, 100, 50), Region("normalized", 0, 0, 0.5, 0.5)])
def test_other_clips_are_the_whole_pixel_clip(region: Region | None) -> None:
    assert capture_clip(region, Rect(10, 20, 101, 50), 2.0) == Clip(10, 20, 101, 50)


def test_a_box_needs_four_finite_numbers_and_an_area() -> None:
    assert parse_box([1.5, 2, 3, 4]) == Rect(1, 2, 4, 4)
    assert parse_box([0, 0, 0, 4]) is None
    assert parse_box([0, 0, float("inf"), 4]) is None
    assert parse_box("x") is None


def test_a_frame_place_is_parsed() -> None:
    place = parse_frame_place(
        {"path": [0, 2], "url": "about:srcdoc", "error": False, "shown": [{"index": 1, "src": "https://a.example/x"}]}
    )
    assert place == FramePlace((0, 2), "about:srcdoc", False, {1: "https://a.example/x"})
    assert place.inline is True
    assert parse_frame_place({"path": None, "url": "https://a.example/", "error": True, "shown": []}) == FramePlace(
        None, "https://a.example/", True, {}
    )


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {"path": [0], "url": 1, "error": False, "shown": []},
        {"path": [0], "url": "x", "error": "no", "shown": []},
        {"path": [True], "url": "x", "error": False, "shown": []},
        {"path": [-1], "url": "x", "error": False, "shown": []},
        {"path": "0", "url": "x", "error": False, "shown": []},
        {"path": [0], "url": "x", "error": False, "shown": [{"index": "1", "src": ""}]},
        {"path": [0], "url": "x", "error": False, "shown": [{"index": 1, "src": 2}]},
        {"path": [0], "url": "x", "error": False, "shown": {}},
    ],
)
def test_a_malformed_frame_place_is_none(data: object) -> None:
    assert parse_frame_place(data) is None


@pytest.mark.parametrize(
    ("url", "inline"),
    [
        ("about:srcdoc", True),
        ("about:blank", True),
        ("data:text/html,x", True),
        ("blob:https://a.example/1", True),
        ("https://a.example/", False),
        ("chrome-error://chromewebdata/", False),
    ],
)
def test_inline_frames_are_those_without_an_address_of_their_own(url: str, inline: bool) -> None:
    assert FramePlace((), url, False, {}).inline is inline


def test_the_frame_place_script_is_bounded_by_the_frame_limits() -> None:
    assert "__" not in FRAME_PLACE_SCRIPT
