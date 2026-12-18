"""Derived representations of captured originals: made once through the content provider, then reused."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import logging
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import (
    APP_A,
    APP_B,
    LIFETIME_SECONDS,
    OTHER_USER,
    Harness,
    chunks,
    facts,
    invocation,
    make_harness,
)

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.contracts.envelope import IssueCode
from grenslan.extraction import provider as native_text
from grenslan.extraction import replies
from grenslan.extraction.replies import Block, Document, HostFailure, document_bytes
from grenslan.extraction.representation import Representation
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import InputResource, Locator
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.staging import RequestStaging
from grenslan.service import representations
from grenslan.service.artifacts import ArtifactRefused
from grenslan.service.representations import Derivations, Derived

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
PAGE = b"<html><body><h1>Flow</h1><p>Water runs downhill.</p></body></html>"
DOCUMENT = Document(
    "html",
    {"title": "Flow"},
    (Block("heading", "Flow", level=1), Block("paragraph", "Water runs downhill.")),
    (),
    (),
    (),
    False,
)


class Worker:
    """A stand-in for the confined worker: one document, every call recorded, an optional pause or side effect."""

    def __init__(self, document: Document | HostFailure = DOCUMENT) -> None:
        self.document = document
        self.calls: list[dict[str, Any]] = []
        self.pause = 0.0
        self.during: Any = None

    async def __call__(self, media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Document | HostFailure:
        self.calls.append({"media_type": media_type, "body": body, **kwargs})
        if self.pause:
            await asyncio.sleep(self.pause)
        if self.during is not None:
            self.during()
        return self.document


def with_native_text(**overrides: Any) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    provider: dict[str, Any] = {"family": "content", "implementation": "native-text", "enabled": True, "limits": {}}
    provider.update(overrides)
    data["providers"]["text"] = provider
    data["routing"]["content"] = ["text"]
    return data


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


async def providers(**limits: int) -> ProviderSet:
    registry = builtin_registry()
    config = validate_provider_config(with_native_text(limits=limits), registry.specs())
    return await ProviderSet.start(config, registry, resolver=system_resolver)


async def derivations(h: Harness, **limits: int) -> Derivations:
    return Derivations(h.store, await providers(**limits))


async def original(h: Harness, data: bytes = PAGE, context: Any = APP_A) -> dict[str, Any]:
    capture = h.store.open_capture(context, facts())
    published = await h.store.publish(invocation(context), capture, chunks([data]), media_type="text/html")
    assert published.artifact is not None
    return published.artifact


async def derived(service: Derivations, artifact_id: str, context: Any = APP_A) -> Derived:
    answer = await service.representation(invocation(context), artifact_id, timeout=30)
    assert isinstance(answer, Derived), answer
    return answer


async def content_of(h: Harness, artifact_id: str) -> bytes:
    async with h.store.deliver(APP_A, artifact_id) as delivery:
        return await delivery.read_all()


async def test_first_use_publishes_structured_and_text(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    answer = await derived(service, page["artifact_id"])
    assert answer.document == DOCUMENT
    for descriptor, representation, media_type in (
        (answer.structured, "structured", "application/json"),
        (answer.text, "text", "text/plain"),
    ):
        assert descriptor["representation"] == representation
        assert descriptor["media_type"] == media_type
        assert descriptor["parent_artifact_ids"] == [page["artifact_id"]]
        assert descriptor["capture_id"] == page["capture_id"]
        assert descriptor["processing"]["provider"] == "text"
        assert descriptor["processing"]["kind"] == "deterministic"
    assert answer.text["processing"] == answer.structured["processing"]
    assert await content_of(harness, answer.text["artifact_id"]) == Representation.of(DOCUMENT).text.encode()
    assert answer.representation.text == "Flow\n\nWater runs downhill."
    assert answer.capture == harness.store.capture_of(APP_A, page["artifact_id"])
    assert worker.calls[0]["body"] == PAGE


@pytest.mark.gate("A-G03")
async def test_later_use_reuses_without_calling_the_provider(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    first = await derived(service, page["artifact_id"])
    second = await derived(service, page["artifact_id"])
    assert len(worker.calls) == 1
    assert (second.structured["artifact_id"], second.text["artifact_id"]) == (
        first.structured["artifact_id"],
        first.text["artifact_id"],
    )
    assert second.document == first.document


async def test_a_released_text_artifact_is_published_again_from_the_stored_document(
    harness: Harness, worker: Worker
) -> None:
    service = await derivations(harness)
    page = await original(harness)
    first = await derived(service, page["artifact_id"])
    harness.store.release(APP_A, first.text["artifact_id"])
    second = await derived(service, page["artifact_id"])
    assert len(worker.calls) == 1
    assert second.structured["artifact_id"] == first.structured["artifact_id"]
    assert second.text["artifact_id"] != first.text["artifact_id"]
    assert second.text["sha256"] == first.text["sha256"]


async def test_a_derived_id_resolves_to_its_original(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    first = await derived(service, page["artifact_id"])
    via_text = await derived(service, first.text["artifact_id"])
    assert via_text.structured["artifact_id"] == first.structured["artifact_id"]
    assert len(worker.calls) == 1


@pytest.mark.gate("A-G03")
async def test_concurrent_first_uses_publish_once(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.pause = 0.05
    one, two = await asyncio.gather(derived(service, page["artifact_id"]), derived(service, page["artifact_id"]))
    assert len(worker.calls) == 1
    assert one.structured["artifact_id"] == two.structured["artifact_id"]
    assert one.text["artifact_id"] == two.text["artifact_id"]
    assert service._locks == {}


async def test_a_reuse_does_not_validate_the_stored_document_again(
    harness: Harness, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    validated: list[int] = []
    parse = replies.parse_reply

    def counted(raw: bytes, **kwargs: Any) -> Any:
        validated.append(len(raw))
        return parse(raw, **kwargs)

    monkeypatch.setattr(representations, "parse_reply", counted)
    service = await derivations(harness)
    page = await original(harness)
    first = await derived(service, page["artifact_id"])
    for _ in range(3):
        again = await derived(service, page["artifact_id"])
        assert again.document == first.document
        assert again.representation is first.representation
    assert len(validated) == 1


@pytest.mark.gate("E-G07")
async def test_a_reuse_after_the_stored_bytes_changed_is_still_an_integrity_error(
    harness: Harness, worker: Worker
) -> None:
    service = await derivations(harness)
    page = await original(harness)
    first = await derived(service, page["artifact_id"])
    await derived(service, page["artifact_id"])
    path = harness.store._live[first.structured["artifact_id"]].blob.path
    path.chmod(0o600)
    path.write_bytes(b"{}")
    answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.INTEGRITY_ERROR


@pytest.mark.gate("E-G07")
async def test_changed_stored_bytes_are_an_integrity_error_not_a_reparse(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    first = await derived(service, page["artifact_id"])
    path = harness.store._live[first.structured["artifact_id"]].blob.path
    path.chmod(0o600)
    path.write_bytes(b"{}")
    answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.INTEGRITY_ERROR
    assert len(worker.calls) == 1


async def test_a_provider_failure_is_answered_and_nothing_is_published(harness: Harness, worker: Worker) -> None:
    worker.document = HostFailure("malformed", "the content is not valid HTML")
    service = await derivations(harness)
    page = await original(harness)
    live = len(harness.store._live)
    answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.EXTRACTION_FAILED
    assert answer.provider == "text"
    assert len(harness.store._live) == live


async def test_a_full_store_is_a_retryable_resource_limit_and_the_original_stays(
    tmp_path: Path, worker: Worker
) -> None:
    h = make_harness(tmp_path, total_bytes=len(PAGE) + 40)
    try:
        service = await derivations(h)
        page = await original(h)
        answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
        assert not isinstance(answer, Derived)
        assert (answer.code, answer.retryable) == (IssueCode.RESOURCE_LIMIT, True)
        assert [record.representation for record in h.store._live.values()] == ["original"]
        assert h.store.describe(APP_A, page["artifact_id"]).artifact["availability"] == "available"  # type: ignore[index]
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_a_text_publish_refused_releases_the_structured_one(tmp_path: Path, worker: Worker) -> None:
    structured_size = len(document_bytes(DOCUMENT))
    h = make_harness(tmp_path, total_bytes=len(PAGE) + structured_size + 5)
    try:
        service = await derivations(h)
        page = await original(h)
        answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
        assert not isinstance(answer, Derived)
        assert answer.code is IssueCode.RESOURCE_LIMIT
        assert [record.representation for record in h.store._live.values()] == ["original"]
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_staged_bytes_that_fail_validation_are_refused(
    harness: Harness, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_text, "document_bytes", lambda document: b'{"protocol":3}')
    service = await derivations(harness)
    page = await original(harness)
    answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.INTERNAL_ERROR
    assert [record.representation for record in harness.store._live.values()] == ["original"]


async def test_a_parent_released_during_derivation_publishes_nothing(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.during = lambda: harness.store.release(APP_A, page["artifact_id"])
    answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.NOT_FOUND
    assert harness.store._live == {}


@pytest.mark.gate("A-G03")
async def test_another_owner_is_not_found(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    answer = await service.representation(invocation(OTHER_USER), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.NOT_FOUND
    assert worker.calls == []


async def test_the_provider_gets_the_operators_limits(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness, max_items=7, max_output_bytes=300_000)
    page = await original(harness)
    await derived(service, page["artifact_id"])
    limits = worker.calls[0]["limits"]
    assert (limits.items, limits.output_bytes) == (7, 300_000)


async def test_the_provider_cannot_read_any_other_resource(harness: Harness, tmp_path: Path) -> None:
    page = await original(harness)
    own = InputResource("original", "text/html", len(PAGE), hashlib.sha256(PAGE).hexdigest())
    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        resources = representations._Resources(harness.store, APP_A, page["artifact_id"], own, staging)
        assert b"".join([chunk async for chunk in resources.read(own)]) == PAGE
        other = InputResource("other", "text/html", len(PAGE), hashlib.sha256(PAGE).hexdigest())
        with pytest.raises(PermissionError):
            async for _ in resources.read(other):
                pass


async def test_no_content_provider_is_provider_unavailable(harness: Harness) -> None:
    registry = builtin_registry()
    data = with_native_text(enabled=False)
    config = validate_provider_config(data, registry.specs())
    service = Derivations(harness.store, await ProviderSet.start(config, registry, resolver=system_resolver))
    page = await original(harness)
    answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.PROVIDER_UNAVAILABLE


@pytest.mark.parametrize(
    ("ending", "code"), [("expired", IssueCode.ARTIFACT_EXPIRED), ("corrupt", IssueCode.INTEGRITY_ERROR)]
)
async def test_an_original_that_ended_is_answered_as_it_ended(
    harness: Harness, worker: Worker, ending: str, code: IssueCode
) -> None:
    service = await derivations(harness)
    page = await original(harness)
    if ending == "expired":
        harness.clock.advance(LIFETIME_SECONDS)
    else:
        path = harness.store._live[page["artifact_id"]].blob.path
        path.chmod(0o600)
        path.write_bytes(b"TAMPERED")
        with pytest.raises(ArtifactRefused):
            async with harness.store.deliver(APP_A, page["artifact_id"]):
                pass
    answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is code
    assert worker.calls == []


async def test_stored_representations_are_reused_while_the_provider_is_unavailable(
    harness: Harness, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await derivations(harness)
    page = await original(harness)
    first = await derived(service, page["artifact_id"])
    monkeypatch.setattr(service._providers, "eligible", lambda family, capability: ())
    second = await derived(service, page["artifact_id"])
    assert second.structured["artifact_id"] == first.structured["artifact_id"]
    assert len(worker.calls) == 1


@pytest.mark.gate("E-G07")
async def test_an_unavailable_provider_with_nothing_stored_is_provider_unavailable(
    harness: Harness, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await derivations(harness)
    page = await original(harness)
    monkeypatch.setattr(service._providers, "eligible", lambda family, capability: ())
    answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.PROVIDER_UNAVAILABLE
    assert worker.calls == []


async def test_a_structured_read_not_of_the_whole_document_is_refused(
    harness: Harness, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await derivations(harness)
    real = service._providers.provider("text")

    class Partial:
        async def read(self, request: Any, execution: Any) -> Any:
            result = await real.read(request, execution)
            (passage,) = result.value.passages
            moved = dataclasses.replace(passage, locator=Locator(type="section", section="s1"))
            return dataclasses.replace(result, value=dataclasses.replace(result.value, passages=(moved,)))

    monkeypatch.setattr(service._providers, "provider", lambda provider_id: Partial())
    page = await original(harness)
    answer = await service.representation(invocation(), page["artifact_id"], timeout=30)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.INTERNAL_ERROR
    assert [record.representation for record in harness.store._live.values()] == ["original"]


async def test_the_kept_documents_are_bounded_by_their_estimated_memory(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    parsed = (DOCUMENT, Representation.of(DOCUMENT))
    # About six bytes of objects per stored byte: 30 MiB stored is beyond the bound.
    service._keep(("text", "a" * 64), parsed, 30 << 20, "bytes")
    assert service._parsed == {}
    for number in range(8):
        service._keep(("text", str(number)), parsed, 6 << 20, f"bytes-{number}")
    assert len(service._parsed) < 8
    assert sum(item[2] for item in service._parsed.values()) * representations._RESIDENT_PER_BYTE <= (
        representations._PARSED_MEMORY
    )


@pytest.mark.gate("A-G02")
async def test_a_released_original_leaves_no_parsed_document_behind(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    await derived(service, page["artifact_id"])
    assert len(service._parsed) == 1
    harness.store.release(APP_A, page["artifact_id"])
    assert service._parsed == {}


@pytest.mark.gate("A-G02")
async def test_an_expired_original_leaves_no_parsed_document_behind(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    await derived(service, page["artifact_id"])
    harness.clock.advance(LIFETIME_SECONDS)
    harness.store.expire()
    assert service._parsed == {}


@pytest.mark.gate("A-G02")
async def test_a_parsed_document_stays_while_other_bytes_of_its_digest_live(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    first = await original(harness)
    # Another application's identical structured representation is stored as bytes of its own.
    second = await original(harness, context=APP_B)
    await derived(service, first["artifact_id"])
    await derived(service, second["artifact_id"], APP_B)
    (handles,) = service._parsed_from.values()
    assert len(handles) == 2
    harness.store.release(APP_A, first["artifact_id"])
    assert len(service._parsed) == 1
    assert len(handles) == 1
    harness.store.release(APP_B, second["artifact_id"])
    assert service._parsed == {}


def only_the_original_remains(h: Harness, page: dict[str, Any]) -> None:
    assert [record.artifact_id for record in h.store._live.values()] == [page["artifact_id"]]
    assert h.budget.used == page["size_bytes"]
    assert [path for path in h.directory.iterdir() if path.is_file()] == [h.store._live[page["artifact_id"]].blob.path]


@pytest.mark.gate("A-G02")
async def test_a_derivation_canceled_while_its_worker_runs_publishes_nothing(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.pause = 5
    task = asyncio.create_task(service.representation(invocation(), page["artifact_id"], timeout=30))
    for _ in range(200):
        if worker.calls:
            break
        await asyncio.sleep(0.01)
    assert worker.calls
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    only_the_original_remains(harness, page)


@pytest.mark.gate("A-G02")
async def test_a_derivation_past_its_timeout_publishes_nothing(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.pause = 2
    answer = await service.representation(invocation(), page["artifact_id"], timeout=0.1)
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.TIMEOUT
    only_the_original_remains(harness, page)


@pytest.mark.gate("A-G03")
async def test_concurrent_first_uses_attribute_one_derivation(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.pause = 0.05
    answers = await asyncio.gather(*(derived(service, page["artifact_id"]) for _ in range(3)))
    assert len(worker.calls) == 1
    assert {answer.structured["artifact_id"] for answer in answers} == {answers[0].structured["artifact_id"]}
    assert all(answer.structured["processing"]["provider"] == "text" for answer in answers)
    assert await content_of(harness, answers[0].text["artifact_id"]) == Representation.of(DOCUMENT).text.encode()


@pytest.mark.gate("A-G03")
async def test_canceling_the_deriving_caller_lets_the_next_derive(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.pause = 0.2
    holder = asyncio.create_task(derived(service, page["artifact_id"]))
    await asyncio.sleep(0.05)
    waiters = [asyncio.create_task(derived(service, page["artifact_id"])) for _ in range(2)]
    await asyncio.sleep(0.01)
    holder.cancel()
    one, two = await asyncio.gather(*waiters)
    assert holder.cancelled()
    assert len(worker.calls) == 2
    assert one.structured["artifact_id"] == two.structured["artifact_id"]


@pytest.mark.gate("A-G03")
async def test_canceling_a_waiter_leaves_the_derivation(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.pause = 0.1
    holder = asyncio.create_task(derived(service, page["artifact_id"]))
    await asyncio.sleep(0.02)
    waiter = asyncio.create_task(derived(service, page["artifact_id"]))
    await asyncio.sleep(0.01)
    waiter.cancel()
    answer = await holder
    assert waiter.cancelled()
    assert len(worker.calls) == 1
    assert answer.document == DOCUMENT


@pytest.mark.gate("A-G03")
async def test_a_failed_derivation_is_not_given_to_a_waiter(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.pause = 0.05
    worker.document = HostFailure("malformed", "the content is not valid HTML")

    def recover() -> None:
        # Only the first call fails: the next answers the document.
        worker.during = lambda: setattr(worker, "document", DOCUMENT)

    worker.during = recover
    first = asyncio.create_task(service.representation(invocation(), page["artifact_id"], timeout=30))
    await asyncio.sleep(0.01)
    second = asyncio.create_task(derived(service, page["artifact_id"]))
    failed_answer = await first
    assert not isinstance(failed_answer, Derived)
    assert (await second).document == DOCUMENT
    assert len(worker.calls) == 2


@pytest.mark.gate("A-G03")
async def test_a_waiters_deadline_bounds_its_wait_for_the_lock(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.pause = 2.0
    holder = asyncio.create_task(derived(service, page["artifact_id"]))
    await asyncio.sleep(0.05)
    started = time.monotonic()
    answer = await service.representation(invocation(), page["artifact_id"], timeout=0.2)
    assert time.monotonic() - started < 1.0
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.TIMEOUT
    assert answer.retryable
    holder.cancel()


@pytest.mark.gate("A-G03")
async def test_a_waiter_derives_only_in_the_time_its_wait_left(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    page = await original(harness)
    worker.pause = 0.6
    holder = asyncio.create_task(derived(service, page["artifact_id"]))
    await asyncio.sleep(0.05)
    waiter = asyncio.create_task(service.representation(invocation(), page["artifact_id"], timeout=0.9))
    await asyncio.sleep(0.35)
    holder.cancel()
    answer = await waiter
    assert not isinstance(answer, Derived)
    assert answer.code is IssueCode.TIMEOUT


@pytest.mark.gate("A-G03")
async def test_another_owner_does_not_wait_on_the_derivation(harness: Harness, worker: Worker) -> None:
    service = await derivations(harness)
    mine = await original(harness)
    theirs = await original(harness, context=OTHER_USER)
    worker.pause = 0.5
    holder = asyncio.create_task(derived(service, mine["artifact_id"]))
    await asyncio.sleep(0.05)
    started = time.monotonic()
    worker.pause = 0.0
    answer = await derived(service, theirs["artifact_id"], OTHER_USER)
    assert time.monotonic() - started < 0.4
    assert answer.structured["parent_artifact_ids"] == [theirs["artifact_id"]]
    await holder


@pytest.mark.gate("A-G03")
async def test_derivation_logs_name_no_owner_or_artifact(
    harness: Harness, worker: Worker, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await derivations(harness)
    mine = await original(harness)
    theirs = await original(harness, context=OTHER_USER)
    caplog.set_level(logging.DEBUG)
    worker.pause = 0.02
    answers = await asyncio.gather(
        derived(service, mine["artifact_id"]),
        derived(service, mine["artifact_id"]),
        derived(service, theirs["artifact_id"], OTHER_USER),
    )
    # A reply that does not validate is logged: the log line names the provider, never the caller or content.
    monkeypatch.setattr(native_text, "document_bytes", lambda document: b'{"protocol":3}')
    third = await original(harness, b"<p>other</p>")
    await service.representation(invocation(), third["artifact_id"], timeout=30)
    logged = caplog.text
    assert logged, "the derivations logged nothing to check"
    for context in (APP_A, OTHER_USER):
        assert str(context.user_id) not in logged
        assert str(context.agent_id) not in logged
    for answer in answers:
        assert answer.structured["artifact_id"] not in logged
    for page in (mine, theirs, third):
        assert page["artifact_id"] not in logged
        assert page["source_id"] not in logged
