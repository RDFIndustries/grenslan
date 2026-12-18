"""``source_verify``: integrity of retained bytes against their digests (TC-040, AD-392, T-413), and fresh and
compare observations of a source (TC-039, TC-055, T-416)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, APP_B, Harness, make_harness
from inspect_support import call, inspection, original

from grenslan.server.runner import TOOL_NOTES
from grenslan.service.evidence_tools import INTEGRITY_LIMITATION, SourceVerifyHandler

pytestmark = pytest.mark.gate("A-G04")

OTHER_DIGEST = "0" * 64


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


async def integrity_setup(h: Harness) -> tuple[SourceVerifyHandler, str]:
    core = await inspection(h)
    return SourceVerifyHandler(core, None, core._derivations), await original(h)


async def integrity(handler: SourceVerifyHandler, context: Any = APP_A, **arguments: Any) -> Any:
    return await call(handler, "source_verify", context, mode="integrity", **arguments)


def tamper(h: Harness, uri: str) -> None:
    path = h.store._live[uri.rsplit("/", 1)[1]].blob.path
    path.chmod(0o600)
    path.write_bytes(b"<p>changed</p>")
    path.chmod(0o400)


async def test_integrity_match_against_recorded_digest(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    answer = await integrity(handler, artifact_uri=uri)
    assert answer.status.value == "completed", answer.issues
    result = answer.result
    assert result["finding"] == "match"
    assert result["expected_sha256"] == result["actual_sha256"] == result["artifact"]["sha256"]


async def test_integrity_mismatch_against_caller_digest_leaves_artifact_available(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    answer = await integrity(handler, artifact_uri=uri, expected_sha256=OTHER_DIGEST)
    result = answer.result
    assert result["finding"] == "mismatch"
    assert result["expected_sha256"] == OTHER_DIGEST
    assert result["actual_sha256"] == result["artifact"]["sha256"]
    assert result["artifact"]["availability"] == "available"


async def test_integrity_of_corrupted_bytes_marks_corrupt(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    recorded = harness.store.record_of(APP_A, uri.rsplit("/", 1)[1])
    assert recorded is not None
    tamper(harness, uri)
    answer = await integrity(handler, artifact_uri=uri)
    result = answer.result
    assert result["finding"] == "mismatch"
    assert result["expected_sha256"] == recorded["sha256"] != result["actual_sha256"]
    assert result["artifact"]["availability"] == "corrupt"


async def test_integrity_of_missing_or_released_is_unavailable(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    harness.store._live[uri.rsplit("/", 1)[1]].blob.path.unlink()
    missing = await integrity(handler, artifact_uri=uri)
    assert missing.result["finding"] == "unavailable"
    assert [issue.code.value for issue in missing.issues] == ["artifact_unavailable"]
    _, released_uri = await integrity_setup(harness)
    harness.store.release(APP_A, released_uri.rsplit("/", 1)[1])
    released = await integrity(handler, artifact_uri=released_uri)
    assert released.result["finding"] == "unavailable"
    assert released.issues


async def test_integrity_wrong_context(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    foreign = await integrity(handler, APP_B, artifact_uri=uri)
    unknown = await integrity(handler, APP_B, artifact_uri="grenslan://artifacts/art_neverissued")
    assert foreign.result == unknown.result == {"mode": "integrity", "finding": "unavailable"}
    assert foreign.issues == unknown.issues
    assert [issue.code.value for issue in foreign.issues] == ["not_found"]


async def test_integrity_never_claims_truth(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    answer = await integrity(handler, artifact_uri=uri)
    assert set(answer.result) == {"mode", "finding", "artifact", "expected_sha256", "actual_sha256"}
    assert INTEGRITY_LIMITATION in TOOL_NOTES["source_verify"]()
