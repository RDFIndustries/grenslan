"""image_search (TC-011, TC-014, TC-015): F-G07 image metadata, no invented originals or artifacts."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.config.provider_config import validate_provider_config
from grenslan.contracts.registry import ToolRegistry
from grenslan.network.backend import system_resolver
from grenslan.providers.contract import Category, ConstraintDisposition, Discovery, Metadata
from grenslan.providers.registry import ImplementationRegistry
from grenslan.providers.runtime import ProviderSet
from grenslan.search.urls import source_id
from grenslan.service.capabilities import CapabilitiesHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.profiles import profile_tools

from fixture_providers import FixtureBehavior, FixtureSet, fixture_config
from search_fixtures import searcher

pytestmark = pytest.mark.gate("F-G07")

IMAGES: tuple[Category, ...] = ("general", "images")


def img(rank: int, name: str, **fields: Any) -> Discovery:
    values: dict[str, Any] = {
        "original_rank": rank,
        "image_url": f"https://cdn.test/{name}.jpg",
        "source_page_url": f"https://site.test/{name}",
    }
    values.update(fields)
    return Discovery(**values)


async def images(behaviors: dict[str, FixtureBehavior], **kwargs: Any) -> Any:
    return await searcher(behaviors, tool="image_search", **kwargs)


def image_urls(envelope: dict[str, Any]) -> list[str | None]:
    return [item.get("image_url") for item in envelope["result"]["results"]]


def local(envelope: dict[str, Any], name: str) -> dict[str, Any]:
    (found,) = [c for c in envelope["result"]["constraints"] if c["name"] == name and "provider" not in c]
    return dict(found)


@pytest.mark.gate("D-G04")
async def test_image_records_carry_discovery_properties_only() -> None:
    item = img(
        1,
        "a",
        title="A photo",
        caption="Caption text",
        width=1600,
        height=900,
        media_type="image/jpeg",
        license="CC-BY-SA-4.0",
        thumbnail_url="https://cdn.test/a-thumb.jpg",
        upstream_engine="wikimedia",
        metadata=Metadata(description="Longer description"),
    )
    search = await images({"alpha": FixtureBehavior(results=(item,), categories=IMAGES)})
    envelope = await search()
    assert envelope["status"] == "completed"
    assert set(envelope["result"]) == {"results", "constraints", "freshness"}  # no ranking field for images
    assert envelope["result"]["results"] == [
        {
            "source_id": source_id("https://cdn.test/a.jpg"),
            "image_url": "https://cdn.test/a.jpg",
            "source_page_url": "https://site.test/a",
            "title": "A photo",
            "caption": "Caption text",
            "description": "Longer description",
            "width": 1600,
            "height": 900,
            "media_type": "image/jpeg",
            "license": "CC-BY-SA-4.0",
            "thumbnail_url": "https://cdn.test/a-thumb.jpg",
            "attribution": [{"provider": "alpha", "provider_rank": 1, "upstream_engine": "wikimedia"}],
        }
    ]
    assert search.calls["alpha"].requests[0].category == "images"


@pytest.mark.gate("D-G04")
async def test_no_thumbnail_artifact_is_claimed_and_nothing_is_fetched() -> None:
    search = await images(
        {"alpha": FixtureBehavior(results=(img(1, "a", thumbnail_url="https://cdn.test/t.jpg"),), categories=IMAGES)}
    )
    result = (await search())["result"]["results"][0]
    assert "thumbnail" not in result
    assert result["thumbnail_url"] == "https://cdn.test/t.jpg"
    assert len(search.calls["alpha"].requests) == 1  # one search, no further acquisition


async def test_the_provider_snippet_serves_as_the_description_when_there_is_none() -> None:
    search = await images(
        {"alpha": FixtureBehavior(results=(img(1, "a", snippet="from the engine"),), categories=IMAGES)}
    )
    assert (await search())["result"]["results"][0]["description"] == "from the engine"


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        pytest.param({"image_url": None}, {"source_page_url": "https://site.test/a"}, id="page-only"),
        pytest.param({"source_page_url": None}, {"image_url": "https://cdn.test/a.jpg"}, id="image-only"),
        pytest.param(
            {"source_page_url": None, "url": "https://site.test/page"},
            {"image_url": "https://cdn.test/a.jpg", "source_page_url": "https://site.test/page"},
            id="url-as-page",
        ),
        pytest.param({"width": 0, "height": -3}, {"image_url": "https://cdn.test/a.jpg"}, id="invalid-dimensions"),
    ],
)
async def test_records_keep_whatever_valid_location_and_dimensions_exist(
    fields: dict[str, Any], expected: dict[str, Any]
) -> None:
    item = img(1, "a", **fields)
    search = await images({"alpha": FixtureBehavior(results=(item,), categories=IMAGES)})
    record = (await search())["result"]["results"][0]
    for name, value in expected.items():
        assert record[name] == value
    assert "width" not in record
    assert "height" not in record


async def test_results_without_any_usable_url_are_dropped() -> None:
    unusable = (
        img(1, "a", image_url="ftp://cdn.test/a.jpg", source_page_url=None),
        img(2, "b", image_url=None, source_page_url="https://user:pw@site.test/b"),
        img(3, "c"),
    )
    search = await images({"alpha": FixtureBehavior(results=unusable, categories=IMAGES)})
    assert image_urls(await search()) == ["https://cdn.test/c.jpg"]


@pytest.mark.gate("F-G08")
@pytest.mark.gate("D-G04")
async def test_the_same_image_from_two_providers_is_merged_by_image_url() -> None:
    alpha = FixtureBehavior(results=(img(1, "a"), img(2, "b")), categories=IMAGES)
    beta = FixtureBehavior(results=(img(1, "a", source_page_url="https://elsewhere.test/a"),), categories=IMAGES)
    envelope = await (await images({"alpha": alpha, "beta": beta}))()
    first = envelope["result"]["results"][0]
    assert first["image_url"] == "https://cdn.test/a.jpg"
    assert first["source_page_url"] == "https://site.test/a"  # the first provider's page is kept
    assert first["attribution"] == [{"provider": "alpha", "provider_rank": 1}, {"provider": "beta", "provider_rank": 1}]
    assert "aggregated_rank" not in first
    assert len(envelope["result"]["results"]) == 2


async def test_only_providers_declaring_images_are_searched() -> None:
    search = await images(
        {"alpha": FixtureBehavior(results=(img(1, "a"),)), "beta": FixtureBehavior(categories=IMAGES)}
    )
    envelope = await search()
    assert envelope["status"] == "completed"
    assert search.calls["alpha"].requests == []
    general_only = await images({"alpha": FixtureBehavior(results=(img(1, "a"),))})
    failed = await general_only()
    assert failed["status"] == "failed"
    assert failed["issues"] == [
        {"code": "unsupported_capability", "message": "no configured provider serves the category 'images'"}
    ]


async def test_domains_match_the_image_or_its_source_page_host() -> None:
    items = (
        img(1, "a", image_url="https://upload.wikimedia.test/a.jpg", source_page_url="https://en.wikipedia.test/a"),
        img(2, "b"),
        img(3, "c", image_url="https://cdn.test/c.jpg", source_page_url="https://blocked.test/c"),
    )
    search = await images({"alpha": FixtureBehavior(results=items, categories=IMAGES)})
    included = await search(include_domains=["wikipedia.test", "cdn.test"])
    assert image_urls(included) == [
        "https://upload.wikimedia.test/a.jpg",
        "https://cdn.test/b.jpg",
        "https://cdn.test/c.jpg",
    ]
    assert "image or its source page host" in local(included, "include_domains")["detail"]
    excluded = await search(exclude_domains=["blocked.test"])
    assert image_urls(excluded) == ["https://upload.wikimedia.test/a.jpg", "https://cdn.test/b.jpg"]


async def test_minimum_sizes_are_applied_locally_and_unknown_sizes_are_kept() -> None:
    items = (
        img(1, "big", width=2000, height=1500),
        img(2, "narrow", width=400, height=1500),
        img(3, "unknown"),
        img(4, "short", width=2000, height=100),
    )
    search = await images({"alpha": FixtureBehavior(results=items, categories=IMAGES)})
    envelope = await search(min_width=1000, min_height=1000)
    assert image_urls(envelope) == ["https://cdn.test/big.jpg", "https://cdn.test/unknown.jpg"]
    for name in ("min_width", "min_height"):
        found = local(envelope, name)
        assert found["status"] == "partially_applied"
        assert "1 result(s) without known dimensions were kept" in found["detail"]
    assert search.calls["alpha"].requests[0].min_width == 1000


async def test_a_minimum_size_over_known_sizes_is_locally_applied() -> None:
    search = await images({"alpha": FixtureBehavior(results=(img(1, "a", width=500, height=10),), categories=IMAGES)})
    envelope = await search(min_width=100)
    assert local(envelope, "min_width")["status"] == "locally_applied"
    assert [c["name"] for c in envelope["result"]["constraints"] if "provider" not in c] == ["min_width"]


async def test_unreported_image_constraints_are_unsupported_for_the_provider() -> None:
    behavior = FixtureBehavior(
        results=(img(1, "a"),),
        categories=IMAGES,
        constraints=(ConstraintDisposition("safe_search", "provider_applied"),),
    )
    envelope = await (await images({"alpha": behavior}))(safe_search="off", min_height=10, region="fr")
    reported = {c["name"]: c["status"] for c in envelope["result"]["constraints"] if c.get("provider") == "alpha"}
    assert reported == {
        "safe_search": "provider_applied",
        "min_height": "unsupported",
        "region": "unsupported",
        "freshness": "provider_applied",
    }


async def test_image_search_pages_and_retains_like_web_search() -> None:
    pages = ((img(1, "a"), img(2, "b")), (img(3, "c"),))
    search = await images({"alpha": FixtureBehavior(pages=pages, categories=IMAGES)})
    first = await search(max_results=2)
    second = await search(cursor=first["result"]["continuation"], max_results=2)
    assert image_urls(second) == ["https://cdn.test/c.jpg"]
    retained = await search(max_results=2, freshness="cache_only")
    assert image_urls(retained) == image_urls(first)


async def test_web_search_cursors_are_not_image_search_cursors() -> None:
    web = await searcher({"alpha": FixtureBehavior(pages=((Discovery(original_rank=1, url="https://a.test/"),), ()))})
    cursor = (await web())["result"]["continuation"]
    image = await images({"alpha": FixtureBehavior(categories=IMAGES)})
    assert (await image(cursor=cursor))["issues"][0]["code"] == "cursor_expired"


async def test_asynchronous_image_search_without_an_operation_store_is_refused() -> None:
    envelope = await (await images({"alpha": FixtureBehavior(categories=IMAGES)}))(execution={"mode": "async"})
    assert envelope["issues"][0]["message"] == "asynchronous execution is not available in this deployment"


# Capability discovery


async def capability_status(behaviors: dict[str, FixtureBehavior]) -> str:
    fixtures = FixtureSet(behaviors=dict(behaviors))
    registry = ImplementationRegistry([fixtures.implementation()])
    config = validate_provider_config(fixture_config(*behaviors), registry.specs())
    providers = await ProviderSet.start(config, registry, resolver=system_resolver)
    handler = CapabilitiesHandler(
        registry=ToolRegistry.load(),
        providers=providers,
        requirements={"capabilities_get": (), "image_search": ("search.query#images",)},
        profile_name="full",
        profile=profile_tools("full"),
        limits={},
    )
    context = InvocationContext("app-a", None, None, None, permissions=frozenset({"image_search"}))
    outcome = await handler(Invocation("r", "capabilities_get", {"tools": ["image_search"]}, context))
    assert outcome.result is not None
    return str(outcome.result["capabilities"][0]["status"])


async def test_image_search_is_enabled_only_with_a_serving_images_provider() -> None:
    assert await capability_status({"alpha": FixtureBehavior(categories=IMAGES)}) == "enabled"
    assert await capability_status({"alpha": FixtureBehavior()}) == "disabled"
    down = FixtureBehavior(initialize="fail", categories=IMAGES)
    assert await capability_status({"alpha": FixtureBehavior(), "beta": down}) == "unavailable"
