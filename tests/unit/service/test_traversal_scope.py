"""Visited-page keys and the traversal boundary (TC-018 Boundary, Visited pages)."""

from __future__ import annotations

from grenslan.search.urls import MAX_URL_CHARS
from grenslan.service.traversal_scope import TraversalScope, visit_key


def test_visit_key_merges_trailing_slash_fragment_case_and_default_port() -> None:
    same = {
        visit_key("https://Docs.Example/a/b/"),
        visit_key("https://docs.example:443/a/b"),
        visit_key("HTTPS://docs.example/a/b#part"),
    }
    assert same == {"https://docs.example/a/b"}
    assert visit_key("http://docs.example:80/") == "http://docs.example/"
    assert visit_key("https://docs.example") == "https://docs.example/"
    assert visit_key("https://docs.example:8443/x/") == "https://docs.example:8443/x"


def test_visit_key_keeps_query() -> None:
    assert visit_key("https://forum.example/t?page=2") != visit_key("https://forum.example/t?page=3")
    assert visit_key("https://forum.example/t/?page=2") == "https://forum.example/t?page=2"


def test_visit_key_refuses_mailto_javascript_data_and_overlong() -> None:
    assert visit_key("mailto:a@b.example") is None
    assert visit_key("javascript:void(0)") is None
    assert visit_key("data:text/html,x") is None
    assert visit_key("https://[::1") is None
    assert visit_key("https://site.example/" + "a" * MAX_URL_CHARS) is None


def test_include_domains_match_host_and_subdomains_only() -> None:
    scope = TraversalScope("https://code.example/org/project", ["Example.com."])
    assert scope.contains("https://code.example/org/other")
    assert scope.contains("https://example.com/x")
    assert scope.contains("https://docs.example.com/x")
    assert not scope.contains("https://badexample.com/x")
    assert not scope.contains("https://sub.code.example/x")
    assert not scope.contains("mailto:a@example.com")


def test_www_start_redirect_joins_the_boundary_and_others_do_not() -> None:
    scope = TraversalScope("https://site.example/start", [])
    assert scope.admit_start_redirect("https://www.site.example/start")
    assert scope.contains("https://www.site.example/next")
    back = TraversalScope("https://www.other.example/", [])
    assert back.admit_start_redirect("https://other.example/")
    assert back.contains("https://other.example/a")
    elsewhere = TraversalScope("https://site.example/start", [])
    assert not elsewhere.admit_start_redirect("https://login.example/sso")
    assert not elsewhere.contains("https://login.example/x")
    assert elsewhere.admit_start_redirect("https://site.example/moved")


def test_an_include_domains_entry_in_any_script_matches_its_encoded_link_hosts() -> None:
    """Link hosts are compared in their IDNA form, so an entry written in its own script must be too."""
    scope = TraversalScope("https://start.example/", ["Bücher.de"])
    assert scope.contains("https://xn--bcher-kva.de/x")
    assert scope.contains("https://shop.xn--bcher-kva.de/x")
    assert scope.contains("https://bücher.de/x")
    assert not scope.contains("https://xn--bcher-kva.de.evil.example/x")
