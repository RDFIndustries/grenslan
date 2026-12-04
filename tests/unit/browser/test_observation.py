"""The extraction's data is parsed as untrusted, and shadow roots are found in a CDP document tree.

These tests need no browser: ``parse_extraction``, ``shadow_check_bounded`` and ``has_shadow_roots``
take plain data shaped like what the extraction function and
``DOM.getDocument`` return.
"""

from __future__ import annotations

import math
from typing import Any

from grenslan.browser.observation import (
    COLLECT_LIMIT,
    EXTRACTION_SCRIPT,
    MAX_ITEMS,
    ROLE_ACTIONS,
    SHADOW_CHECK_MAX_CHARS,
    SHADOW_CHECK_MAX_DEPTH,
    SHADOW_CHECK_MAX_ELEMENTS,
    SHADOW_CHECK_MAX_NODES,
    Extraction,
    has_shadow_roots,
    parse_extraction,
    screenshot_clip,
    shadow_check_bounded,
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


def test_user_agent_shadow_roots_do_not_count() -> None:
    def tree(kind: str, nested: str | None = None) -> dict[str, Any]:
        inner: dict[str, Any] = {"nodeName": "SPAN", "children": []}
        if nested is not None:
            inner["shadowRoots"] = [{"nodeName": "#document-fragment", "shadowRootType": nested, "children": []}]
        return {
            "nodeName": "#document",
            "children": [
                {
                    "nodeName": "HTML",
                    "children": [
                        {
                            "nodeName": "INPUT",
                            "shadowRoots": [
                                {"nodeName": "#document-fragment", "shadowRootType": kind, "children": [inner]}
                            ],
                        }
                    ],
                }
            ],
        }

    assert has_shadow_roots({"nodeName": "#document", "children": []}) is False
    assert has_shadow_roots(tree("user-agent")) is False
    assert has_shadow_roots(tree("user-agent", nested="closed")) is True
    assert has_shadow_roots(tree("open")) is True
    assert has_shadow_roots(tree("closed")) is True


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


def tree_of(**counts: object) -> dict[str, object]:
    """An extraction's tree count of a small page, with ``counts`` replacing any of its values."""
    return {"elements": 12, "depth": 5, "nodes": 30, "chars": 400, **counts}


def test_the_shadow_check_s_bounds_are_pinned() -> None:
    assert (SHADOW_CHECK_MAX_ELEMENTS, SHADOW_CHECK_MAX_DEPTH) == (25_000, 256)
    assert (SHADOW_CHECK_MAX_NODES, SHADOW_CHECK_MAX_CHARS) == (50_000, 8_388_608)


def test_the_shadow_check_is_bounded_by_the_extraction_s_count() -> None:
    within = tree_of(
        elements=SHADOW_CHECK_MAX_ELEMENTS,
        depth=SHADOW_CHECK_MAX_DEPTH,
        nodes=SHADOW_CHECK_MAX_NODES,
        chars=SHADOW_CHECK_MAX_CHARS,
    )
    assert shadow_check_bounded(payload(tree=within))
    assert shadow_check_bounded(payload(tree=tree_of(elements=0, depth=0, nodes=0, chars=0)))
    for tree in (
        tree_of(elements=SHADOW_CHECK_MAX_ELEMENTS + 1),
        tree_of(depth=SHADOW_CHECK_MAX_DEPTH + 1),
        tree_of(elements=-1),
        tree_of(elements=True),
        tree_of(elements=1.0),
        {"elements": 1},
        [1, 1],
        None,
    ):
        assert not shadow_check_bounded(payload(tree=tree)), tree
    assert not shadow_check_bounded(payload())
    assert not shadow_check_bounded(None)


def test_a_page_of_more_nodes_than_the_bound_is_not_read_whatever_its_elements() -> None:
    """Comments and text are nodes the whole-document read returns, so a page of one element and many comments
    is over the bound by its node count alone."""
    assert shadow_check_bounded(payload(tree=tree_of(elements=1, nodes=SHADOW_CHECK_MAX_NODES)))
    assert not shadow_check_bounded(payload(tree=tree_of(elements=1, nodes=SHADOW_CHECK_MAX_NODES + 1)))
    for nodes in (-1, True, 1.0, "many", None):
        assert not shadow_check_bounded(payload(tree=tree_of(nodes=nodes))), nodes
    missing = tree_of()
    del missing["nodes"]
    assert not shadow_check_bounded(payload(tree=missing))


def test_a_page_of_more_characters_than_the_bound_is_not_read_whatever_its_nodes() -> None:
    """One element with a very large attribute, or one very large text node, is over the bound by its characters
    alone."""
    assert shadow_check_bounded(payload(tree=tree_of(elements=1, nodes=3, chars=SHADOW_CHECK_MAX_CHARS)))
    assert not shadow_check_bounded(payload(tree=tree_of(elements=1, nodes=3, chars=SHADOW_CHECK_MAX_CHARS + 1)))
    for chars in (-1, True, 1.0, "many", None):
        assert not shadow_check_bounded(payload(tree=tree_of(chars=chars))), chars
    missing = tree_of()
    del missing["chars"]
    assert not shadow_check_bounded(payload(tree=missing))


def test_the_extraction_carries_the_shadow_check_s_bounds() -> None:
    assert f"const TREE_MAX_ELEMENTS = {SHADOW_CHECK_MAX_ELEMENTS};" in EXTRACTION_SCRIPT
    assert f"const TREE_MAX_DEPTH = {SHADOW_CHECK_MAX_DEPTH};" in EXTRACTION_SCRIPT
    assert f"const TREE_MAX_NODES = {SHADOW_CHECK_MAX_NODES};" in EXTRACTION_SCRIPT
    assert f"const TREE_MAX_CHARS = {SHADOW_CHECK_MAX_CHARS};" in EXTRACTION_SCRIPT
    assert "__TREE_MAX" not in EXTRACTION_SCRIPT


def test_the_extraction_s_walk_counts_every_node_attribute_and_character() -> None:
    """The walk goes over child nodes of every kind, not only elements, and into open shadow roots and template
    contents; it adds the characters of names, attribute names and values, and character data."""
    for marker in (
        "parent.firstChild",
        "child.nextSibling",
        "child.shadowRoot",
        "HTMLTemplateElement",
        "attributes[index].name.length + attributes[index].value.length",
        "child.nodeValue.length",
    ):
        assert marker in EXTRACTION_SCRIPT, marker
    assert "firstElementChild" not in EXTRACTION_SCRIPT
