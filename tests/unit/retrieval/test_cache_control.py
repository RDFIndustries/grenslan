"""Reading the no-store and private directives of a response's Cache-Control (TC-062 Freshness, PC-067)."""

from __future__ import annotations

import pytest

from grenslan.retrieval.cache_control import is_no_store, is_private, is_private_response


@pytest.mark.parametrize("value", ["no-store", "private, No-Store", "max-age=0, no-store", " no-store ,public"])
def test_no_store_is_found_in_any_position_and_case(value: str) -> None:
    assert is_no_store(value) is True


@pytest.mark.parametrize("value", [None, "", "no-cache", "no-storex", "private", 'x="no-store"', "max-age=60"])
def test_other_directives_are_not_no_store(value: str | None) -> None:
    assert is_no_store(value) is False


@pytest.mark.parametrize("value", ["private", "Private, max-age=0", "no-cache, PRIVATE", ' private="set-cookie"'])
def test_private_is_found_in_any_position_and_case(value: str) -> None:
    assert is_private(value) is True


@pytest.mark.parametrize("value", [None, "", "privatex", 'x="private"', "public", "no-store"])
def test_other_directives_are_not_private(value: str | None) -> None:
    assert is_private(value) is False


@pytest.mark.parametrize(
    "headers",
    [
        [("Set-Cookie", "a=b")],
        [("Set-Cookie", "a=b"), ("Cache-Control", "max-age=60")],
        [("set-cookie", "a=b"), ("Cache-Control", "public, private")],
        [("Set-Cookie", "a=b"), ("Cache-Control", "public\x01")],
        [("Set-Cookie", "a=b"), ("Cache-Control", 'x="public"')],
        [("Cache-Control", "PUBLIC"), ("Cache-Control", "Private")],
    ],
)
def test_a_cookie_without_public_or_with_private_is_private(headers: list[tuple[str, str]]) -> None:
    assert is_private_response(headers) is True


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("Cache-Control", "max-age=60")],
        [("Set-Cookie", "a=b"), ("Cache-Control", "public, max-age=86400")],
        [("SET-COOKIE", "a=b"), ("Set-Cookie", "c=d"), ("cache-control", "max-age=60"), ("Cache-Control", "Public")],
    ],
)
def test_a_cookie_on_a_response_marked_public_is_not_private(headers: list[tuple[str, str]]) -> None:
    assert is_private_response(headers) is False
