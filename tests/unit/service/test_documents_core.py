"""The shared document core: an artifact URI under either argument name opens the original's representations."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from artifact_support import APP_A, Harness, make_harness
from inspect_support import Worker, inspection, invocation_for, original

from grenslan.extraction import provider as native_text
from grenslan.service.documents import Opened


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Worker:
    fake = Worker()

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(native_text, "confinement_problem", confined)
    monkeypatch.setattr(native_text, "run_extraction", fake)
    return fake


async def test_open_reads_the_named_argument(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    core = await inspection(harness)
    by_resource = await core.open(invocation_for(APP_A, "web_read", resource_uri=uri))
    by_artifact = await core.open(invocation_for(APP_A, "document_read", artifact_uri=uri), uri_argument="artifact_uri")
    assert isinstance(by_resource, Opened)
    assert isinstance(by_artifact, Opened)
    assert by_artifact.original_id == by_resource.original_id == uri.rsplit("/", 1)[1]


async def test_a_derived_uri_opens_its_original(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    core = await inspection(harness)
    first = await core.open(invocation_for(APP_A, "document_read", artifact_uri=uri), uri_argument="artifact_uri")
    assert isinstance(first, Opened)
    derived_uri = str(first.derived.text["uri"])
    again = await core.open(
        invocation_for(APP_A, "document_read", artifact_uri=derived_uri), uri_argument="artifact_uri"
    )
    assert isinstance(again, Opened)
    assert again.original_id == first.original_id
