"""Provider discoveries to public records (TC-010, PC-012, PC-058)."""

from __future__ import annotations

import datetime

import pytest

from grenslan.providers.contract import Discovery, Metadata
from grenslan.search.normalize import candidate, publication_date
from grenslan.search.urls import NoCleaning

pytestmark = pytest.mark.gate("F-G07")


class StripTracking:
    def clean(self, url: str) -> str:
        return url.replace("?utm_source=feed", "")


def test_only_supplied_facts_are_carried_over() -> None:
    found = candidate("p", Discovery(original_rank=3, url="https://example.org/a"), NoCleaning())
    assert found is not None
    assert found.record == {"url": "https://example.org/a"}
    assert (found.provider, found.provider_rank, found.upstream_engines, found.published) == ("p", 3, (), None)


def test_available_metadata_is_normalized() -> None:
    discovery = Discovery(
        original_rank=1,
        url="https://example.org/paper",
        title="A paper",
        snippet="",
        upstream_engine="crossref",
        organization="Example University",
        media_type="application/pdf",
        license="CC-BY-4.0",
        metadata=Metadata(authors=("Ada", " "), published_at="2025-06-30T12:00:00Z"),
        category_metadata=(("doi", "10.1000/xyz"), ("journal", "J. Tests")),
    )
    found = candidate("p", discovery, NoCleaning())
    assert found is not None
    assert found.record == {
        "url": "https://example.org/paper",
        "title": "A paper",
        "snippet": "",
        "published_at": "2025-06-30",
        "author": ["Ada"],
        "organization": "Example University",
        "media_type": "application/pdf",
        "category_metadata": {"doi": "10.1000/xyz", "journal": "J. Tests", "license": "CC-BY-4.0"},
    }
    assert found.published == datetime.date(2025, 6, 30)
    assert found.upstream_engines == ("crossref",)


def test_category_metadata_is_limited_to_public_names_and_types() -> None:
    discovery = Discovery(
        original_rank=1,
        url="https://example.org/",
        category_metadata=(
            ("doi", "10.1/a"),
            ("internal_score", 0.9),
            ("price", True),
            ("currency", " "),
            ("location", 5),
        ),
    )
    found = candidate("p", discovery, NoCleaning())
    assert found is not None
    assert found.record["category_metadata"] == {"doi": "10.1/a"}


@pytest.mark.parametrize(("price", "kept"), [(0, True), (12.5, True), (-1, False)])
def test_prices_must_be_nonnegative(price: float, kept: bool) -> None:
    discovery = Discovery(original_rank=1, url="https://example.org/", category_metadata=(("price", price),))
    found = candidate("p", discovery, NoCleaning())
    assert found is not None
    assert ("category_metadata" in found.record) is kept


def test_every_upstream_engine_is_kept_with_the_primary_first_and_not_published() -> None:
    discovery = Discovery(
        original_rank=1,
        url="https://example.org/",
        upstream_engine="wikipedia",
        category_metadata=(("upstream_engines", "wikipedia,duckduckgo,brave"),),
    )
    found = candidate("p", discovery, NoCleaning())
    assert found is not None
    assert found.upstream_engines == ("wikipedia", "brave", "duckduckgo")
    assert "category_metadata" not in found.record


def test_the_cleaned_url_is_returned_and_compared() -> None:
    discovery = Discovery(original_rank=1, url="https://example.org/a?utm_source=feed")
    found = candidate("p", discovery, StripTracking())
    assert found is not None
    assert (found.record["url"], found.key) == ("https://example.org/a", "https://example.org/a")


def test_a_source_page_stands_in_for_a_missing_url() -> None:
    discovery = Discovery(
        original_rank=1,
        image_url="https://img.example.org/x.png",
        source_page_url="https://example.org/gallery",
        thumbnail_url="https://img.example.org/t.png",
    )
    found = candidate("p", discovery, NoCleaning())
    assert found is not None
    assert found.record == {"url": "https://example.org/gallery"}  # no thumbnail is claimed as an artifact


@pytest.mark.parametrize(
    "discovery",
    [
        Discovery(original_rank=1, image_url="https://img.example.org/x.png"),
        Discovery(original_rank=1, url="ftp://example.org/file"),
        Discovery(original_rank=1, url="https://user:secret@example.org/"),
    ],
)
def test_discoveries_without_a_usable_web_url_are_dropped(discovery: Discovery) -> None:
    assert candidate("p", discovery, NoCleaning()) is None


def test_a_metadata_title_is_used_when_the_provider_gives_no_title() -> None:
    discovery = Discovery(
        original_rank=1, url="https://example.org/", title=" ", metadata=Metadata(title="From metadata")
    )
    found = candidate("p", discovery, NoCleaning())
    assert found is not None
    assert found.record["title"] == "From metadata"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-01-02", datetime.date(2026, 1, 2)),
        ("2026-01-02T10:00:00+02:00", datetime.date(2026, 1, 2)),
        ("2026-01-02 10:00", datetime.date(2026, 1, 2)),
        ("2026-13-02", None),
        ("2026-01-02x", None),
        ("Jan 2, 2026", None),
        ("2026", None),
        (None, None),
    ],
)
def test_publication_dates(value: str | None, expected: datetime.date | None) -> None:
    assert publication_date(value) == expected
