"""``web_open`` text and structured representations of a direct HTTP page, made by the content layer (PRP-003 §6)."""

from __future__ import annotations

import contextlib
import secrets
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, OTHER_USER, _validator, assert_valid, make_harness
from inspect_support import DOCUMENT, Worker

from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import provider as native_text
from grenslan.extraction.replies import Block, Document, HostFailure
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_implementations
from grenslan.providers.contract import ProviderExecutionContext, ProviderResult, RetrievalRequest, RetrievalResult
from grenslan.providers.registry import Implementation, ImplementationRegistry, InstanceSettings
from grenslan.providers.runtime import ProviderSet
from grenslan.service.dispatch import Invocation
from grenslan.service.profiles import profile_tools
from grenslan.service.representations import Derivations
from grenslan.service.retrieval_cache import build_retrieval_cache
from grenslan.service.web_open import WebOpenHandler

from config_fixtures import connected_config
from fixture_providers import FIXTURE_RETRIEVAL_IMPLEMENTATION, FIXTURE_RETRIEVAL_MANIFEST, FixtureRetrievalProvider

ITEM_SCHEMA = _validator("RetrievalItem")
URL = "https://example.org/page"
HTML = b"<html><body><h1>Flow</h1><p>Water runs downhill.</p></body></html>"
NOT_PRODUCED = "representation is not produced"


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Worker:
    fake = Worker()

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(native_text, "confinement_problem", confined)
    monkeypatch.setattr(native_text, "run_extraction", fake)
    return fake


async def _serve(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
    async def body() -> AsyncIterator[bytes]:
        yield HTML

    original = await context.resources.stage(body(), "text/html")
    value = RetrievalResult(
        requested_url=request.url,
        final_url=request.url,
        observed_at="2026-11-29T12:00:00.000Z",
        http_status=200,
        complete=True,
        original=original,
        safe_metadata=(("private_response", False),),
    )
    return ProviderResult(outcome="completed", value=value)


@contextlib.asynccontextmanager
async def opener(tmp_path: Path, *, cached: bool = False) -> AsyncIterator[WebOpenHandler]:
    def create(settings: InstanceSettings) -> FixtureRetrievalProvider:
        return FixtureRetrievalProvider(settings.provider_id, _serve)

    text = next(item for item in builtin_implementations() if item.implementation_id == "native-text")
    registry = ImplementationRegistry(
        [
            Implementation(
                implementation_id=FIXTURE_RETRIEVAL_IMPLEMENTATION,
                family="retrieval",
                factory=create,
                manifest=FIXTURE_RETRIEVAL_MANIFEST,
            ),
            text,
        ]
    )
    data = connected_config()
    data["providers"] = {
        "direct": {
            "family": "retrieval",
            "implementation": FIXTURE_RETRIEVAL_IMPLEMENTATION,
            "enabled": True,
            "network_scope": "public_web",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": 20_000},
        },
        "text": {"family": "content", "implementation": "native-text", "enabled": True, "limits": {}},
    }
    data["routing"] = {family: [] for family in data["routing"]}
    data["routing"]["retrieval"] = ["direct"]
    data["routing"]["content"] = ["text"]
    if cached:
        data.setdefault("retrieval", {}).update({"reuse_ms": 60_000, "cache_sharing": "application"})
    config = validate_provider_config(data, registry.specs())
    providers = await ProviderSet.start(config, registry, resolver=system_resolver)
    (tmp_path / "artifacts").mkdir()
    harness = make_harness(tmp_path / "artifacts")
    try:
        yield WebOpenHandler(
            providers=providers,
            sessions=None,  # type: ignore[arg-type]
            artifacts=harness.store,
            config=config,
            profile=profile_tools("full"),
            staging_root=tmp_path,
            cache=build_retrieval_cache(config, harness.store) if cached else None,
            derivations=Derivations(harness.store, providers),
        )
    finally:
        try:
            await harness.store.shutdown(drain_seconds=0)
        finally:
            await providers.shutdown()


async def opened(handler: WebOpenHandler, context: Any = APP_A, **arguments: Any) -> dict[str, Any]:
    outcome = await handler(
        Invocation(
            request_id="req_" + secrets.token_hex(8),
            tool="web_open",
            arguments={"url": URL, "route": "http", **arguments},
            context=context,
            principal="principal-a",
        )
    )
    assert outcome.result is not None
    (item,) = outcome.result["items"]
    assert_valid(ITEM_SCHEMA, item)
    return dict(item)


def representations(item: Mapping[str, Any]) -> list[str]:
    return [artifact.get("representation", "original") for artifact in item["retrieval"]["artifacts"]]


async def test_text_comes_from_the_content_layer(tmp_path: Path, worker: Worker) -> None:
    async with opener(tmp_path) as handler:
        item = await opened(handler, representation="text")
    assert item["status"] == "completed"
    assert item["issues"] == []
    assert representations(item) == ["original", "text"]
    (content,) = item["retrieval"]["content"]
    assert content["text"] == "Intro\n\nWater runs downhill. Rivers carry it to the sea.\n\nDetails\n\n" + (
        "Evaporation lifts water again; the cycle repeats."
    )
    assert content["locator"] == {"type": "whole"}
    assert content["processing"]["provider"] == "text"
    assert worker.calls[0]["body"] == HTML


async def test_a_long_text_is_cut_and_says_so(tmp_path: Path, worker: Worker) -> None:
    worker.document = Document("html", {}, (Block("paragraph", "w" * 5000),), (), (), (), False)
    async with opener(tmp_path) as handler:
        item = await opened(handler, representation="text", execution={"max_output_bytes": 3000})
    (content,) = item["retrieval"]["content"]
    assert content["locator"]["type"] == "offset"
    assert item["retrieval"]["omitted"] is True
    assert len(content["text"]) < 5000


async def test_structured_returns_the_structured_artifact(tmp_path: Path, worker: Worker) -> None:
    async with opener(tmp_path) as handler:
        item = await opened(handler, representation="structured")
    assert item["status"] == "completed"
    assert representations(item) == ["original", "structured"]
    assert "content" not in item["retrieval"]


async def test_content_the_layer_cannot_process_keeps_the_original(tmp_path: Path, worker: Worker) -> None:
    worker.document = HostFailure("unsupported", "not a text format")
    async with opener(tmp_path) as handler:
        item = await opened(handler, representation="text")
    assert representations(item) == ["original"]
    assert item["status"] == "partial"
    assert any(NOT_PRODUCED in issue["message"] for issue in item["issues"])
    assert len(item["issues"]) == 2


async def test_the_original_representation_is_untouched(tmp_path: Path, worker: Worker) -> None:
    async with opener(tmp_path) as handler:
        item = await opened(handler)
    assert representations(item) == ["original"]
    assert worker.calls == []


@pytest.mark.gate("A-G03")
async def test_a_cache_hit_derives_for_its_caller_and_keeps_only_the_original(tmp_path: Path, worker: Worker) -> None:
    async with opener(tmp_path, cached=True) as handler:
        first = await opened(handler, representation="text")
        second = await opened(handler, OTHER_USER, representation="text")
        assert handler._cache is not None
        kept = [entry.item for entry in handler._cache._entries.values()]
    assert second["retrieval"]["capture"]["cache_status"] == "hit"
    assert representations(second) == ["original", "text"]
    assert second["retrieval"]["content"] == first["retrieval"]["content"]
    assert [representations(item) for item in kept] == [["original"]]
    assert all("content" not in item["retrieval"] for item in kept)


async def test_a_reader_of_its_own_text_gets_no_derivation(tmp_path: Path, worker: Worker) -> None:
    async with opener(tmp_path) as handler:
        invocation = Invocation(
            request_id="req_" + secrets.token_hex(8),
            tool="web_traverse",
            arguments={"route": "http", "representation": "text"},
            context=APP_A,
            principal="principal-a",
        )
        async with handler.open_pages(invocation, text_by_caller=True) as pages:
            item = await pages.open(0, URL)
            pages.settle([item])
    assert representations(item) == ["original"]
    assert worker.calls == []


def test_the_stand_in_document_is_the_shared_one() -> None:
    assert DOCUMENT.blocks[0].text == "Intro"


@pytest.mark.gate("A-G03")
async def test_a_cache_hit_answers_text_the_caller_derived_from_its_own_original(
    tmp_path: Path, worker: Worker
) -> None:
    async with opener(tmp_path, cached=True) as handler:
        first = await opened(handler, representation="text")
        second = await opened(handler, OTHER_USER, representation="text")
    mine = {artifact.get("representation", "original"): artifact for artifact in first["retrieval"]["artifacts"]}
    theirs = {artifact.get("representation", "original"): artifact for artifact in second["retrieval"]["artifacts"]}
    assert theirs["text"]["artifact_id"] != mine["text"]["artifact_id"]
    assert theirs["text"]["parent_artifact_ids"] == [theirs["original"]["artifact_id"]]
    assert theirs["original"]["artifact_id"] != mine["original"]["artifact_id"]
    assert len(worker.calls) == 2
