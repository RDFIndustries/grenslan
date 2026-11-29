"""Tracker removal with ClearURLs rules (SEARXNG-EGRESS.md T1, T2, T5; TC-012)."""

from __future__ import annotations

import hashlib
import json
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest

from grenslan.providers.contract import Discovery
from grenslan.search import tracker_rules
from grenslan.search.tracker_rules import (
    MAX_PATTERN_CHARS,
    TrackerCleaner,
    TrackerRulesError,
    bundled_rules,
    clean_url,
    load_rules_file,
    parse_rules,
)

from fixture_providers import FixtureBehaviour
from search_fixtures import searcher, urls


def ruleset(**providers: dict[str, Any]) -> tracker_rules.RuleSet:
    return parse_rules(json.dumps({"providers": providers}).encode(), description="test rules")


GLOBAL = {"urlPattern": ".*", "rules": ["utm_[a-z]+", "fbclid", "id"], "referralMarketing": ["ref"]}


# Cleaning


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://a.test/p?utm_source=x&b=1&utm_medium=y", "https://a.test/p?b=1"),
        ("https://a.test/p?utm_source=x", "https://a.test/p"),
        ("https://a.test/p?UTM_SOURCE=x&B=%20a+b", "https://a.test/p?B=%20a+b"),  # case-insensitive; encoding kept
        ("https://a.test/p?b=2&a=1&fbclid=z", "https://a.test/p?b=2&a=1"),  # order kept
        ("https://a.test/p?uid=1&idx=2&id=3", "https://a.test/p?uid=1&idx=2"),  # whole names only
        ("https://a.test/p?ref=x#top", "https://a.test/p#top"),  # referral marketing; plain fragment kept
        ("https://a.test/p#utm_source=x&section=2", "https://a.test/p#section=2"),
        ("https://a.test/p#utm_source=x", "https://a.test/p"),
        ("https://a.test/p?utm%5Fsource=x", "https://a.test/p"),  # names are compared decoded
        ("https://a.test/p?b=1", "https://a.test/p?b=1"),
        ("https://a.test/p", "https://a.test/p"),
    ],
)
def test_tracking_parameters_are_removed(url: str, expected: str) -> None:
    assert clean_url(ruleset(global_rules=GLOBAL), url) == expected


def test_providers_apply_only_where_their_pattern_matches_and_no_exception_does() -> None:
    rules = ruleset(
        shop={
            "urlPattern": r"^https?:\/\/(?:[a-z0-9-]+\.)*?shop\.test",
            "rules": ["tag"],
            "exceptions": [r"^https?:\/\/checkout\.shop\.test"],
        }
    )
    assert clean_url(rules, "https://www.shop.test/x?tag=1&q=2") == "https://www.shop.test/x?q=2"
    assert clean_url(rules, "https://checkout.shop.test/x?tag=1") == "https://checkout.shop.test/x?tag=1"
    assert clean_url(rules, "https://other.test/x?tag=1") == "https://other.test/x?tag=1"


def test_raw_rules_remove_matches_from_the_url() -> None:
    rules = ruleset(shop={"urlPattern": "shop\\.test", "rawRules": [r"\/ref=[^\/?]*"], "rules": ["qid"]})
    assert clean_url(rules, "https://shop.test/dp/B1/ref=sr_1?qid=5&k=v") == "https://shop.test/dp/B1?k=v"


def test_redirect_wrappers_are_unwrapped_decoded_and_cleaned() -> None:
    rules = ruleset(
        wrapper={
            "urlPattern": r"^https:\/\/out\.test",
            "redirections": [r"^https:\/\/out\.test\/url\?(?:.*&)?q=([^&]*)"],
        },
        global_rules=GLOBAL,
    )
    wrapped = "https://out.test/url?sa=D&q=https%3A%2F%2Fa.test%2Fpage%3Futm_source%3Dg%26x%3D1&usg=abc"
    assert clean_url(rules, wrapped) == "https://a.test/page?x=1"
    double = "https://out.test/url?q=https%253A%252F%252Fa.test%252Fp"
    assert clean_url(rules, double) == "https://a.test/p"


@pytest.mark.parametrize("target", ["javascript%3Aalert(1)", "%2Frelative", "", "ftp%3A%2F%2Fa.test%2F"])
def test_a_redirect_to_anything_but_a_web_url_is_not_followed(target: str) -> None:
    rules = ruleset(
        wrapper={"urlPattern": "out\\.test", "redirections": [r"out\.test\/url\?q=([^&]*)"], "rules": ["q"]}
    )
    assert clean_url(rules, f"https://out.test/url?q={target}") == "https://out.test/url"


def test_redirect_loops_are_bounded() -> None:
    rules = ruleset(loop={"urlPattern": "loop\\.test", "redirections": [r"^https:\/\/loop\.test\/\?u=(.*)$"]})
    url = "https://loop.test/?u=" * 20 + "https%3A%2F%2Fend.test%2F"
    assert clean_url(rules, url).startswith("https://loop.test/?u=")


def test_blocking_providers_never_drop_or_change_a_url_by_themselves() -> None:
    rules = ruleset(blocked={"urlPattern": "ads\\.test", "completeProvider": True, "forceRedirection": True})
    assert clean_url(rules, "https://ads.test/x?y=1") == "https://ads.test/x?y=1"


def test_very_long_urls_are_left_unchanged() -> None:
    url = "https://a.test/?" + "x" * tracker_rules.MAX_URL_CHARS + "&utm_source=1"
    assert clean_url(ruleset(global_rules=GLOBAL), url) == url


# The bundled copy


@pytest.mark.gate("F-G19")
def test_the_bundled_rules_are_the_recorded_pinned_copy() -> None:
    bundle = files("grenslan.search") / "clearurls"
    source = json.loads(bundle.joinpath("SOURCE.json").read_text())
    raw = bundle.joinpath("data.min.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == source["sha256"]
    assert source["license"] == "LGPL-3.0"
    for name in (*source["license_files"], "NOTICE.txt"):
        assert bundle.joinpath(name).is_file()
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in bundle.joinpath("LICENSE").read_text()
    assert "GNU GENERAL PUBLIC LICENSE" in bundle.joinpath("COPYING").read_text()
    rules = bundled_rules()
    assert rules.description == f"bundled ClearURLs rules, commit {source['commit'][:12]}"
    assert len(rules.providers) == 206


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.org/a?utm_source=x&id=5&utm_medium=y#top", "https://example.org/a?id=5#top"),
        ("https://news.example.com/story?fbclid=IwAR0&gclid=1&page=2", "https://news.example.com/story?page=2"),
        (
            "https://www.google.com/url?q=https%3A%2F%2Fexample.org%2Fpage%3Futm_source%3Dg%26x%3D1&sa=D&usg=abc",
            "https://example.org/page?x=1",
        ),
        ("https://www.youtube.com/watch?v=abc&feature=share&si=xyz", "https://www.youtube.com/watch?v=abc"),
        ("https://mail.google.com/mail/u/0/?ved=1", "https://mail.google.com/mail/u/0/?ved=1"),  # an exception
        ("https://example.org/plain", "https://example.org/plain"),
    ],
)
def test_the_bundled_rules_clean_common_trackers(url: str, expected: str) -> None:
    assert clean_url(bundled_rules(), url) == expected


@pytest.mark.gate("F-G19")
def test_a_tampered_bundle_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bundle = tmp_path / "grenslan_search" / "clearurls"
    bundle.mkdir(parents=True)
    real = files("grenslan.search") / "clearurls"
    bundle.joinpath("SOURCE.json").write_text(real.joinpath("SOURCE.json").read_text())
    bundle.joinpath("data.min.json").write_bytes(real.joinpath("data.min.json").read_bytes() + b" ")
    monkeypatch.setattr(tracker_rules, "files", lambda _package: bundle.parent)
    with pytest.raises(TrackerRulesError, match="do not match their recorded digest"):
        bundled_rules()


# Validation of a rules file


@pytest.mark.parametrize(
    ("document", "reason"),
    [
        (b"not json", "strict UTF-8 JSON"),
        (b'{"providers": {"a": {"urlPattern": "x"}}, "providers": {}}', "strict UTF-8 JSON"),
        (b'{"providers": {"a": {"urlPattern": "x", "rules": [NaN]}}}', "strict UTF-8 JSON"),
        (b"\xff", "strict UTF-8 JSON"),
        (b"[]", '"providers" object'),
        (b'{"providers": {}, "extra": 1}', '"providers" object'),
        (b'{"providers": {}}', "1 to 2000 providers"),
        (b'{"providers": {"a": {"rules": []}}}', "with a urlPattern"),
        (b'{"providers": {"a": {"urlPattern": "x", "script": "y"}}}', "unknown provider field"),
        (b'{"providers": {"a": {"urlPattern": "x", "completeProvider": "yes"}}}', "true or false"),
        (b'{"providers": {"a": {"urlPattern": "x", "rules": "utm"}}}', "list of patterns"),
        (b'{"providers": {"a": {"urlPattern": "x", "rules": [5]}}}', "a pattern must be a string"),
        (b'{"providers": {"a": {"urlPattern": "("}}}', "does not compile"),
        (b'{"providers": {"a": {"urlPattern": "x", "exceptions": ["[z-a]"]}}}', "does not compile"),
    ],
)
def test_invalid_rules_files_are_refused_by_location(document: bytes, reason: str) -> None:
    with pytest.raises(TrackerRulesError, match=reason):
        parse_rules(document, description="test")


def test_problems_never_quote_the_file() -> None:
    with pytest.raises(TrackerRulesError) as raised:
        parse_rules(b'{"providers": {"secret-name": {"urlPattern": "(unclosed-secret"}}}', description="test")
    assert "secret" not in str(raised.value)
    assert str(raised.value) == "/providers/0/urlPattern: the pattern does not compile"


def test_size_and_pattern_bounds() -> None:
    long = "a" * (MAX_PATTERN_CHARS + 1)
    with pytest.raises(TrackerRulesError, match="1 to 2000 characters"):
        parse_rules(json.dumps({"providers": {"a": {"urlPattern": long}}}).encode(), description="test")
    with pytest.raises(TrackerRulesError, match="exceeds"):
        parse_rules(b" " * (tracker_rules.MAX_RULES_BYTES + 1), description="test")
    many = {"providers": {"a": {"urlPattern": "x", "rules": ["r"] * tracker_rules.MAX_PATTERNS}}}
    with pytest.raises(TrackerRulesError, match="more than"):
        parse_rules(json.dumps(many).encode(), description="test")


def test_an_operator_file_is_described_by_its_digest(tmp_path: Path) -> None:
    path = tmp_path / "rules.json"
    content = json.dumps({"providers": {"g": GLOBAL}}).encode()
    path.write_bytes(content)
    rules = load_rules_file(path)
    digest = hashlib.sha256(content).hexdigest()
    assert rules.description == f"operator rules file (SHA-256 {digest[:12]})"
    with pytest.raises(TrackerRulesError, match="cannot be read"):
        load_rules_file(tmp_path / "absent.json")


# In use


def test_the_cleaner_switches_rules_atomically_and_states_them() -> None:
    cleaner = TrackerCleaner(ruleset(global_rules=GLOBAL))
    assert cleaner.clean("https://a.test/?fbclid=1") == "https://a.test/"
    assert cleaner.statement() == "Tracking parameters are removed from result URLs using the test rules."
    cleaner.replace(ruleset(none={"urlPattern": "nothing-matches-this"}))
    assert cleaner.clean("https://a.test/?fbclid=1") == "https://a.test/?fbclid=1"


async def test_search_results_carry_only_the_cleaned_url_and_merge_on_it() -> None:
    alpha = FixtureBehaviour(results=(Discovery(original_rank=1, url="https://a.test/p?utm_source=alpha&k=1"),))
    beta = FixtureBehaviour(results=(Discovery(original_rank=1, url="https://a.test/p?k=1&fbclid=beta"),))
    search = await searcher({"alpha": alpha, "beta": beta}, cleaner=TrackerCleaner(ruleset(global_rules=GLOBAL)))
    envelope = await search()
    assert urls(envelope) == ["https://a.test/p?k=1"]
    assert [entry["provider"] for entry in envelope["result"]["results"][0]["attribution"]] == ["alpha", "beta"]
    assert "utm_source" not in json.dumps(envelope)


async def test_image_urls_are_cleaned_too() -> None:
    image = Discovery(
        original_rank=1,
        image_url="https://cdn.test/a.jpg?utm_source=x",
        source_page_url="https://site.test/a?fbclid=y",
        thumbnail_url="https://cdn.test/t.jpg?utm_medium=z",
    )
    behaviour = FixtureBehaviour(results=(image,), categories=("general", "images"))
    search = await searcher({"alpha": behaviour}, tool="image_search", cleaner=TrackerCleaner(ruleset(g=GLOBAL)))
    (record,) = (await search())["result"]["results"]
    assert (record["image_url"], record["source_page_url"], record["thumbnail_url"]) == (
        "https://cdn.test/a.jpg",
        "https://site.test/a",
        "https://cdn.test/t.jpg",
    )
