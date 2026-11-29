"""Conservative URL comparison and source identity (AD-373, PC-018)."""

from __future__ import annotations

import pytest

from grenslan.search.urls import comparison_key, host_of, source_id

pytestmark = pytest.mark.gate("F-G08")


@pytest.mark.parametrize(
    ("url", "key"),
    [
        pytest.param("HTTPS://Example.ORG/Path", "https://example.org/Path", id="scheme-and-host-case"),
        pytest.param("https://example.org:443/a", "https://example.org/a", id="default-https-port"),
        pytest.param("http://example.org:80/a", "http://example.org/a", id="default-http-port"),
        pytest.param("https://example.org", "https://example.org/", id="empty-path"),
        pytest.param("https://example.org/a#section", "https://example.org/a", id="fragment"),
        pytest.param("https://example.org./a", "https://example.org/a", id="trailing-dot"),
        pytest.param("https://bücher.example/", "https://xn--bcher-kva.example/", id="idna"),
        pytest.param("https://[0:0::1]:8443/", "https://[::1]:8443/", id="ipv6-literal"),
    ],
)
def test_differences_that_cannot_change_the_resource_are_removed(url: str, key: str) -> None:
    assert comparison_key(url) == key


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("https://example.org/a?id=1", "https://example.org/a?id=2", id="query"),
        pytest.param("https://example.org/a?x=1&y=2", "https://example.org/a?y=2&x=1", id="query-order"),
        pytest.param("https://example.org/a", "https://example.org/a/", id="trailing-slash"),
        pytest.param("https://example.org/A", "https://example.org/a", id="path-case"),
        pytest.param("https://example.org/a", "http://example.org/a", id="scheme"),
        pytest.param("https://example.org:8443/a", "https://example.org/a", id="non-default-port"),
        pytest.param("https://www.example.org/a", "https://example.org/a", id="www"),
    ],
)
def test_differences_that_may_select_other_content_are_kept(first: str, second: str) -> None:
    assert comparison_key(first) != comparison_key(second)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.org/",
        "javascript:alert(1)",
        "https://user:pw@example.org/",
        "https:///no-host",
        "https://example.org:99999/",
        "/relative/path",
        "https://" + "a" * 9000 + ".org/",
    ],
)
def test_unusable_urls_have_no_key(url: str) -> None:
    assert comparison_key(url) is None


def test_host_of_a_key() -> None:
    assert host_of("https://[::1]:8443/") == "::1"
    assert host_of("https://docs.example.org/a") == "docs.example.org"


def test_source_ids_are_stable_opaque_and_distinct() -> None:
    first = source_id("https://example.org/a")
    assert first == source_id("https://example.org/a")
    assert first != source_id("https://example.org/b")
    assert first.startswith("src_")
    assert len(first) == 36
    assert "example" not in first
