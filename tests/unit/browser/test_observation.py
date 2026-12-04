"""The extraction's data is parsed as untrusted, including whether it found an open shadow root.

These tests need no browser: ``parse_extraction`` and ``has_open_shadow_root``
take plain data shaped like what the extraction function returns.
"""

from __future__ import annotations

import math
from typing import Any

from grenslan.browser.observation import (
    COLLECT_LIMIT,
    ELEMENT_PROPERTY,
    EXTRACTION_SCRIPT,
    MAX_ITEMS,
    OPEN_SHADOW_SEARCH_MAX_NODES,
    ROLE_ACTIONS,
    Extraction,
    has_open_shadow_root,
    parse_extraction,
    screenshot_clip,
)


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
        "tab": (),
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
                {"role": "tab", "name": "T", "text": "T", "actions": ["click"], "password": False},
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


def test_only_a_reported_true_is_an_open_shadow_root() -> None:
    assert has_open_shadow_root(payload(open_shadow_root=True)) is True
    for reported in (False, None, 1, "true", [True], {"open": True}):
        assert has_open_shadow_root(payload(open_shadow_root=reported)) is False, reported
    assert has_open_shadow_root(payload()) is False
    assert has_open_shadow_root(None) is False
    assert has_open_shadow_root([True]) is False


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
