"""Provenance of derived representations: which observation they came from, and how duplicates, identical bytes
and related pages stay distinct without anything claiming that sources agree (T-391, T-411)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from derivation_fixtures import CAPTURED_AT, Bench, bench, capture_schema, require_namespaces

pytestmark = [pytest.mark.slow]

ARTICLE = b"<p>" + b"The river carries silt to the delta every spring. " * 12 + b"</p>"


def page(head: bytes = b"") -> bytes:
    return (
        b"<html><head><title>Delta</title>" + head + b"</head><body><article>" + ARTICLE + b"</article></body></html>"
    )


@pytest.fixture
async def derivations(tmp_path: Path) -> AsyncIterator[Bench]:
    require_namespaces()
    async with bench(tmp_path) as made:
        yield made


def identities(descriptor: dict[str, Any]) -> tuple[str, str, str]:
    return descriptor["source_id"], descriptor["capture_id"], descriptor["artifact_id"]


@pytest.mark.gate("E-G02")
async def test_identical_bytes_at_two_urls_keep_distinct_identities(derivations: Bench) -> None:
    one = await derivations.capture(page(), "text/html", final_url="https://one.example/delta")
    two = await derivations.capture(page(), "text/html", final_url="https://two.example/delta")
    assert one["sha256"] == two["sha256"]
    assert set(identities(one)).isdisjoint(identities(two))
    first, second = await derivations.derive(one["artifact_id"]), await derivations.derive(two["artifact_id"])
    assert first.text["sha256"] == second.text["sha256"]
    assert set(identities(first.text)).isdisjoint(identities(second.text))
    assert first.text["parent_artifact_ids"] == [one["artifact_id"]]
    assert second.text["parent_artifact_ids"] == [two["artifact_id"]]


@pytest.mark.gate("E-G02")
async def test_the_same_url_observed_twice_is_one_source_and_two_captures(derivations: Bench) -> None:
    one = await derivations.capture(page(), "text/html")
    two = await derivations.capture(page(), "text/html")
    assert one["source_id"] == two["source_id"]
    assert one["capture_id"] != two["capture_id"]
    first, second = await derivations.derive(one["artifact_id"]), await derivations.derive(two["artifact_id"])
    assert first.text["artifact_id"] != second.text["artifact_id"]
    assert (first.capture["capture_id"], second.capture["capture_id"]) == (one["capture_id"], two["capture_id"])


@pytest.mark.gate("E-G02")
async def test_same_text_in_different_bytes_matches_only_by_text_digest(derivations: Bench) -> None:
    origin = await derivations.capture(page(), "text/html", final_url="https://origin.example/delta")
    copy = await derivations.capture(
        page(b'<meta name="generator" content="syndication">'), "text/html", final_url="https://copy.example/delta"
    )
    assert origin["sha256"] != copy["sha256"]
    first, second = await derivations.derive(origin["artifact_id"]), await derivations.derive(copy["artifact_id"])
    assert first.text["sha256"] == second.text["sha256"]
    assert set(identities(first.text)).isdisjoint(identities(second.text))


@pytest.mark.gate("E-G02")
async def test_a_redirect_is_visible_in_the_capture(derivations: Bench) -> None:
    moved = await derivations.capture(
        page(), "text/html", requested_url="https://old.example/delta", final_url="https://new.example/delta"
    )
    direct = await derivations.capture(page(), "text/html", final_url="https://new.example/delta")
    capture = (await derivations.derive(moved["artifact_id"])).capture
    assert (capture["requested_url"], capture["final_url"]) == (
        "https://old.example/delta",
        "https://new.example/delta",
    )
    assert moved["source_id"] == direct["source_id"]
    assert moved["capture_id"] != direct["capture_id"]


@pytest.mark.gate("E-G02")
async def test_a_declared_canonical_url_is_kept_as_the_pages_claim(derivations: Bench) -> None:
    copy = await derivations.capture(
        page(b'<link rel="canonical" href="https://origin.example/delta">'),
        "text/html",
        final_url="https://copy.example/delta",
    )
    derived = await derivations.derive(copy["artifact_id"])
    assert derived.document.metadata["canonical_url"] == "https://origin.example/delta"
    assert derived.capture["final_url"] == "https://copy.example/delta"
    for descriptor in (derived.structured, derived.text):
        assert "origin.example" not in repr(descriptor)


def keys(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for name, item in value.items():
            yield str(name)
            yield from keys(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from keys(item)


@pytest.mark.gate("E-G02")
async def test_nothing_counts_or_claims_agreement(derivations: Bench) -> None:
    one = await derivations.capture(page(), "text/html", final_url="https://one.example/delta")
    two = await derivations.capture(page(), "text/html", final_url="https://two.example/delta")
    named: list[str] = []
    for original in (one, two):
        derived = await derivations.derive(original["artifact_id"])
        for value in (original, derived.structured, derived.text, derived.capture, derived.document.metadata):
            named += keys(value)
    for word in ("corroborat", "agree", "confirm", "verified_by", "duplicate_of", "consensus"):
        assert not [name for name in named if word in name.lower()], word


@pytest.mark.gate("E-G05")
@pytest.mark.parametrize(
    ("method", "cache_status", "session"),
    [("http", "live", None), ("http", "hit", None), ("http", "revalidated", None), ("browser", "live", "bs_1")],
)
async def test_results_carry_the_capture_facts(
    derivations: Bench, method: str, cache_status: str, session: str | None
) -> None:
    original = await derivations.capture(
        page(),
        "text/html",
        requested_url="https://example.test/start",
        final_url="https://example.test/page",
        method=method,
        cache_status=cache_status,
        browser_session_id=session,
    )
    capture = (await derivations.derive(original["artifact_id"])).capture
    errors = [error.message for error in capture_schema().iter_errors(capture)]
    assert not errors, errors
    assert capture["requested_url"] == "https://example.test/start"
    assert capture["final_url"] == "https://example.test/page"
    assert capture["method"] == method
    assert capture["cache_status"] == cache_status
    assert capture["media_type"] == "text/html"
    assert capture["captured_at"] == datetime.fromtimestamp(CAPTURED_AT, UTC).isoformat().replace("+00:00", "Z")
