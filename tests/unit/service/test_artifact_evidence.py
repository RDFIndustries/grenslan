"""The store's lookups for evidence: own records in any state, captures by ID, sources by ID, re-hashing retained
bytes, and hearing when a remembered record is forgotten (TC-038, TC-040, TC-055, AD-392)."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, APP_B, LIFETIME_SECONDS, NO_FETCH, Harness, chunks, facts, invocation, make_harness

from grenslan.service import artifacts as artifacts_module
from grenslan.service.artifacts import ArtifactRefused
from grenslan.service.context import InvocationContext

pytestmark = pytest.mark.gate("A-G04")

PROCESSING = {"method": "native", "kind": "deterministic"}


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return make_harness(tmp_path)


async def original(
    h: Harness,
    data: bytes = b"<p>hello</p>",
    context: InvocationContext = APP_A,
    url: str = "https://example.test/page",
) -> dict[str, Any]:
    capture = h.store.open_capture(context, facts(url))
    published = await h.store.publish(invocation(context), capture, chunks([data]), media_type="text/html")
    assert published.artifact is not None
    return published.artifact


def path_of(h: Harness, artifact_id: str) -> Path:
    return h.store._live[artifact_id].blob.path


def tamper(path: Path, data: bytes) -> None:
    path.chmod(0o600)
    path.write_bytes(data)
    path.chmod(0o400)


async def test_record_of_answers_released_and_expired_own_records(h: Harness) -> None:
    released = await original(h)
    h.store.release(APP_A, released["artifact_id"])
    record = h.store.record_of(APP_A, released["artifact_id"])
    assert record is not None
    assert record["availability"] == "released"
    expiring = await original(h)
    h.clock.advance(LIFETIME_SECONDS + 1)
    record = h.store.record_of(APP_A, expiring["artifact_id"])
    assert record is not None
    assert record["availability"] == "expired"


async def test_record_of_refuses_other_owners_and_unfetchable(h: Harness) -> None:
    artifact = await original(h)
    assert h.store.record_of(APP_A, artifact["artifact_id"]) is not None
    assert h.store.record_of(APP_B, artifact["artifact_id"]) is None
    assert h.store.record_of(NO_FETCH, artifact["artifact_id"]) is None
    assert h.store.record_of(APP_A, "art_unknown") is None


async def test_capture_record_finds_own_capture_only(h: Harness) -> None:
    artifact = await original(h)
    derived = await h.store.publish_derived(
        invocation(),
        artifact["artifact_id"],
        b"hello",
        representation="text",
        media_type="text/plain",
        processing=PROCESSING,
    )
    assert derived.artifact is not None
    found = h.store.capture_record(APP_A, artifact["capture_id"])
    assert found is not None
    capture, (descriptor,) = found
    assert capture["capture_id"] == artifact["capture_id"]
    assert descriptor["artifact_id"] == artifact["artifact_id"]
    assert descriptor["representation"] == "original"
    assert h.store.capture_record(APP_B, artifact["capture_id"]) is None
    assert h.store.capture_record(APP_A, "cap_unknown") is None


async def test_capture_record_survives_expiry_while_remembered(h: Harness) -> None:
    artifact = await original(h)
    h.clock.advance(LIFETIME_SECONDS + 1)
    found = h.store.capture_record(APP_A, artifact["capture_id"])
    assert found is not None
    assert found[1][0]["availability"] == "expired"
    assert found[1][0]["sha256"] == artifact["sha256"]


async def test_source_url_is_owner_scoped(h: Harness) -> None:
    mine = await original(h, url="https://example.test/shared")
    theirs = await original(h, context=APP_B, url="https://example.test/shared")
    assert h.store.source_url(APP_A, mine["source_id"]) == "https://example.test/shared"
    assert h.store.source_url(APP_B, theirs["source_id"]) == "https://example.test/shared"
    assert h.store.source_url(APP_B, mine["source_id"]) is None
    assert h.store.source_url(APP_A, "src_unknown") is None


async def test_rehash_matches_recorded_digest(h: Harness) -> None:
    artifact = await original(h)
    rehashed = await h.store.rehash(APP_A, artifact["artifact_id"])
    assert rehashed.issue is None
    assert rehashed.actual_sha256 == artifact["sha256"]
    assert rehashed.descriptor is not None
    assert rehashed.descriptor["availability"] == "available"


async def test_rehash_of_changed_bytes_marks_corrupt(h: Harness) -> None:
    artifact = await original(h)
    tamper(path_of(h, artifact["artifact_id"]), b"<p>changed</p>")
    rehashed = await h.store.rehash(APP_A, artifact["artifact_id"])
    assert rehashed.issue is None
    assert rehashed.actual_sha256 is not None
    assert rehashed.actual_sha256 != artifact["sha256"]
    record = h.store.record_of(APP_A, artifact["artifact_id"])
    assert record is not None
    assert record["availability"] == "corrupt"


async def test_rehash_of_missing_file_answers_issue(h: Harness, tmp_path: Path) -> None:
    artifact = await original(h)
    path_of(h, artifact["artifact_id"]).unlink()
    # The issue a delivery is refused with in the same state, taken from a second store in that state.
    (tmp_path / "other").mkdir()
    other = make_harness(tmp_path / "other")
    twin = await original(other)
    path_of(other, twin["artifact_id"]).unlink()
    with pytest.raises(ArtifactRefused) as refused:
        async with other.store.deliver(APP_A, twin["artifact_id"]):
            pass
    rehashed = await h.store.rehash(APP_A, artifact["artifact_id"])
    assert rehashed.actual_sha256 is None
    assert rehashed.issue == refused.value.issue


async def test_rehash_of_other_owner_or_released_answers_issue(h: Harness) -> None:
    artifact = await original(h)
    foreign = await h.store.rehash(APP_B, artifact["artifact_id"])
    unknown = await h.store.rehash(APP_B, "art_unknown")
    assert foreign.issue == unknown.issue
    assert foreign.descriptor is None
    h.store.release(APP_A, artifact["artifact_id"])
    released = await h.store.rehash(APP_A, artifact["artifact_id"])
    assert released.issue is not None
    assert released.actual_sha256 is None


async def test_rehash_holds_the_file_against_cleanup(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    artifact = await original(h)
    path = path_of(h, artifact["artifact_id"])
    entered, go_on = threading.Event(), threading.Event()
    measure = artifacts_module._measure

    def paused(fd: int) -> tuple[int, str]:
        entered.set()
        go_on.wait(10)
        return measure(fd)

    monkeypatch.setattr(artifacts_module, "_measure", paused)
    task = asyncio.create_task(h.store.rehash(APP_A, artifact["artifact_id"]))
    while not entered.is_set():
        await asyncio.sleep(0.01)
    h.store.release(APP_A, artifact["artifact_id"])
    assert path.exists()
    go_on.set()
    rehashed = await task
    assert rehashed.actual_sha256 == artifact["sha256"]
    assert not path.exists()


async def test_forget_listener_hears_every_forgetting(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    heard: list[str] = []
    h.store.add_forget_listener(heard.append)
    expired = await original(h)
    h.clock.advance(LIFETIME_SECONDS + 1)
    h.store.expire()
    assert heard == []
    h.clock.advance(LIFETIME_SECONDS + 1)
    h.store.expire()
    assert heard == [expired["artifact_id"]]

    monkeypatch.setattr(artifacts_module, "EXPIRED_KEPT", 1)
    first, second = await original(h), await original(h)
    h.store.release(APP_A, first["artifact_id"])
    h.store.release(APP_A, second["artifact_id"])
    assert heard[-1] == first["artifact_id"]

    revoked = await original(h, context=APP_B)
    h.reach.replace()
    assert revoked["artifact_id"] in heard
    assert second["artifact_id"] in heard
