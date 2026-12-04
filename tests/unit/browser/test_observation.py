"""The extraction's data is parsed as untrusted, and shadow roots are found in a CDP document tree.

These tests need no browser: ``parse_extraction`` and ``has_shadow_roots``
take plain data shaped like what the extraction function and
``DOM.getDocument`` return.
"""

from __future__ import annotations

from typing import Any

from grenslan.browser.observation import (
    COLLECT_LIMIT,
    MAX_ITEMS,
    ROLE_ACTIONS,
    Extraction,
    has_shadow_roots,
    parse_extraction,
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
