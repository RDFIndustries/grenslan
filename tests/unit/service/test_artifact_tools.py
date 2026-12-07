"""``artifact_get``: references, bounded inline bytes and download URLs from the owner-scoped artifact store."""

from __future__ import annotations

import asyncio
import base64
import math
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import pytest
from artifact_hold import hold_measure, until
from artifact_support import (
    APP_A,
    APP_B,
    LIFETIME_SECONDS,
    WALL,
    Harness,
    chunks,
    facts,
    invocation,
    make_harness,
    malformed_uri_cases,
)

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.contracts.registry import ToolRegistry
from grenslan.service import artifacts
from grenslan.service.artifact_tools import ArtifactGetHandler, ArtifactReleaseHandler, artifacts_note, release_note
from grenslan.service.artifacts import URI_PREFIX, ArtifactRefused, ArtifactSettings
from grenslan.service.budget import ByteBudget
from grenslan.service.capabilities import CapabilitiesHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import (
    ArgumentLimits,
    DispatchKind,
    DispatchResult,
    Invocation,
    ToolDispatcher,
)
from grenslan.service.execution import CancelReason, InvocationCancellation
from grenslan.service.profiles import profile_tools

REGISTRY = ToolRegistry.load()
MAX_OUTPUT_BYTES = 1000
LIMITS = {"max_output_bytes": MAX_OUTPUT_BYTES, "timeout_ms": 30_000}
HOST = "grenslan.test:8443"
GRACE_SECONDS = 5.0
NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no artifact with this URI is available to this context", retryable=False)
OVER_LIMIT = Issue(
    IssueCode.RESOURCE_LIMIT,
    "the artifact is larger than the inline output limit; fetch it with delivery download",
    retryable=False,
)
PROCESSING = {"method": "original_bytes", "kind": "deterministic"}


class GrantedPermissions:
    def permits(self, context: InvocationContext, tool: str) -> bool:
        return tool in context.permissions


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path, retain_after_delivery=GRACE_SECONDS)
    yield h
    await h.store.shutdown(drain_seconds=0)


def dispatcher(h: Harness, profile: frozenset[str] | None = None) -> ToolDispatcher:
    return ToolDispatcher(
        REGISTRY,
        handlers={
            "artifact_get": ArtifactGetHandler(h.store, LIMITS),
            "artifact_release": ArtifactReleaseHandler(h.store),
        },
        policy=GrantedPermissions(),
        profile=profile_tools("full") if profile is None else profile,
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
        cancel_grace_seconds=0.5,
        admission=None,
        max_wait_seconds=1.0,
    )


async def publish(
    h: Harness, data: bytes, *, media_type: str = "text/plain", context: InvocationContext = APP_A
) -> dict[str, Any]:
    capture = h.store.open_capture(context, facts())
    published = await h.store.publish(invocation(context), capture, chunks([data]), media_type=media_type)
    assert published.artifact is not None, published.issue
    return published.artifact


async def get(
    h: Harness,
    uri: str,
    *,
    context: InvocationContext = APP_A,
    host: str | None = HOST,
    **arguments: Any,
) -> DispatchResult:
    result = await dispatcher(h).invoke("artifact_get", {"artifact_uri": uri, **arguments}, context, host=host)
    assert result.envelope is not None
    return result


def completed(result: DispatchResult, status: str = "completed") -> dict[str, Any]:
    assert result.kind is DispatchKind.OUTCOME
    envelope = result.envelope
    assert envelope is not None
    assert envelope["status"] == status, envelope
    return dict(envelope["result"])


def failed_with(result: DispatchResult, issue: Issue) -> None:
    envelope = result.envelope
    assert envelope is not None
    assert envelope["status"] == "failed", envelope
    assert "result" not in envelope
    assert envelope["issues"] == [issue.to_wire()]


def assert_malformed_answer(result: DispatchResult, *, admitted: bool) -> None:
    """A malformed URI the schema admits answers the uniform not found; any other is an invalid request."""
    envelope = result.envelope
    assert envelope is not None
    if admitted:
        assert result.kind is DispatchKind.NOT_FOUND, envelope
        failed_with(result, NOT_FOUND)
    else:
        assert result.kind is DispatchKind.INVALID_REQUEST, envelope
        assert [issue["code"] for issue in envelope["issues"]] == ["invalid_request"], envelope


def expiry(h: Harness, artifact_id: str) -> str:
    described = h.store.describe(APP_A, artifact_id)
    assert described.artifact is not None
    return str(described.artifact["expires_at"])


# Reference


@pytest.mark.gate("R-G19")
async def test_reference_returns_the_descriptor(harness: Harness) -> None:
    descriptor = await publish(harness, b"retained bytes")
    assert completed(await get(harness, descriptor["uri"])) == {
        "artifact": descriptor,
        "capture": capture_of(descriptor),
    }
    assert completed(await get(harness, descriptor["uri"], delivery="reference")) == {
        "artifact": descriptor,
        "capture": capture_of(descriptor),
    }
    # A reference returns no bytes, so the artifact keeps its full life.
    assert expiry(harness, descriptor["artifact_id"]) == descriptor["expires_at"]


# Inline


@pytest.mark.parametrize(
    "media_type",
    ["text/plain", "text/html", "application/json", "application/xml", "application/ld+json", "image/svg+xml"],
)
@pytest.mark.gate("R-G19")
async def test_inline_text_within_limit_returns_text_and_marks_delivery(harness: Harness, media_type: str) -> None:
    text = "héllo wörld ✓"
    descriptor = await publish(harness, text.encode(), media_type=media_type)
    result = completed(await get(harness, descriptor["uri"], delivery="inline"))
    assert result["content"] == [
        {"text": text, "media_type": media_type, "locator": {"type": "whole"}, "processing": PROCESSING}
    ]
    assert result["artifact"]["artifact_id"] == descriptor["artifact_id"]
    # The whole artifact was delivered, so its remaining life is cut to the delivery grace.
    harness.clock.advance(GRACE_SECONDS)
    harness.store.expire()
    described = harness.store.describe(APP_A, descriptor["artifact_id"])
    assert described.artifact is not None
    assert described.artifact["availability"] == "expired"
    assert result["artifact"]["expires_at"] == described.artifact["expires_at"]


@pytest.mark.gate("R-G19")
async def test_inline_delivery_with_no_grace_reports_available(tmp_path: Path) -> None:
    h = make_harness(tmp_path, retain_after_delivery=0)
    try:
        descriptor = await publish(h, b"delivered once")
        result = completed(await get(h, descriptor["uri"], delivery="inline"))
        assert result["content"][0]["text"] == "delivered once"
        # The answer reports the artifact as it stood when the answer was made.
        assert result["artifact"]["availability"] == "available"
        assert result["artifact"]["expires_at"] == result["artifact"]["created_at"]
        expired = artifacts.refusal_issue("expired")
        assert expired is not None
        failed_with(await get(h, descriptor["uri"], delivery="inline"), expired)
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_inline_text_that_is_not_utf8_returns_base64(harness: Harness) -> None:
    data = b"caf\xe9"
    descriptor = await publish(harness, data, media_type="text/plain")
    result = completed(await get(harness, descriptor["uri"], delivery="inline"))
    assert result["content"] == [
        {
            "inline_base64": base64.b64encode(data).decode("ascii"),
            "media_type": "text/plain",
            "locator": {"type": "whole"},
            "processing": PROCESSING,
        }
    ]


@pytest.mark.gate("R-G19")
async def test_inline_image_returns_base64_counting_encoded_size(harness: Harness) -> None:
    data = b"\x89PNG\r\n\x1a\n" + secrets.token_bytes(301)
    encoded = 4 * math.ceil(len(data) / 3)
    descriptor = await publish(harness, data, media_type="image/png")
    fits = await get(harness, descriptor["uri"], delivery="inline", execution={"max_output_bytes": encoded})
    (content,) = completed(fits)["content"]
    assert content == {
        "inline_base64": base64.b64encode(data).decode("ascii"),
        "media_type": "image/png",
        "locator": {"type": "whole"},
        "processing": PROCESSING,
    }
    assert base64.b64decode(content["inline_base64"]) == data

    other = await publish(harness, data, media_type="image/png")
    short = await get(harness, other["uri"], delivery="inline", execution={"max_output_bytes": encoded - 1})
    assert completed(short, "partial") == {"artifact": other, "omitted": True, "capture": capture_of(other)}


@pytest.mark.gate("R-G19")
async def test_inline_over_limit_is_partial_with_omitted_and_no_delivery(harness: Harness) -> None:
    descriptor = await publish(harness, b"x" * (MAX_OUTPUT_BYTES + 1))
    result = await get(harness, descriptor["uri"], delivery="inline")
    assert completed(result, "partial") == {"artifact": descriptor, "omitted": True, "capture": capture_of(descriptor)}
    assert result.envelope is not None
    assert result.envelope["issues"] == [OVER_LIMIT.to_wire()]
    # The request's own limit applies when it is lower than the operator's.
    small = await publish(harness, b"y" * 10)
    lowered = await get(harness, small["uri"], delivery="inline", execution={"max_output_bytes": 9})
    assert completed(lowered, "partial") == {"artifact": small, "omitted": True, "capture": capture_of(small)}
    # It never raises the operator's limit.
    raised = await get(harness, descriptor["uri"], delivery="inline", execution={"max_output_bytes": 10**6})
    assert completed(raised, "partial") == {"artifact": descriptor, "omitted": True, "capture": capture_of(descriptor)}
    # Nothing was delivered, so neither artifact's life was cut.
    assert expiry(harness, descriptor["artifact_id"]) == descriptor["expires_at"]
    assert expiry(harness, small["artifact_id"]) == small["expires_at"]


@pytest.mark.gate("R-G19")
async def test_inline_over_limit_is_answered_from_the_recorded_size_without_hashing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = await publish(harness, b"x" * (MAX_OUTPUT_BYTES + 1))
    # Fits the limit raw, but not once base64 encoded.
    binary = await publish(harness, b"\x00" * (MAX_OUTPUT_BYTES - 1), media_type="image/png")
    measured: list[int] = []
    measure = artifacts._measure

    def spy(descriptor: int) -> tuple[int, str]:
        measured.append(descriptor)
        return measure(descriptor)

    monkeypatch.setattr(artifacts, "_measure", spy)
    for descriptor in (text, binary):
        result = await get(harness, descriptor["uri"], delivery="inline")
        assert completed(result, "partial") == {
            "artifact": descriptor,
            "omitted": True,
            "capture": capture_of(descriptor),
        }
        assert result.envelope is not None
        assert result.envelope["issues"] == [OVER_LIMIT.to_wire()]
    assert measured == []
    fitting = await publish(harness, b"z" * 10)
    completed(await get(harness, fitting["uri"], delivery="inline"))
    assert len(measured) == 1


async def test_inline_at_exactly_the_limit_is_returned(harness: Harness) -> None:
    descriptor = await publish(harness, b"z" * MAX_OUTPUT_BYTES)
    (content,) = completed(await get(harness, descriptor["uri"], delivery="inline"))["content"]
    assert content["text"] == "z" * MAX_OUTPUT_BYTES


async def test_inline_continuation_is_unsupported(harness: Harness) -> None:
    descriptor = await publish(harness, b"paged")
    result = await get(harness, descriptor["uri"], delivery="inline", continuation="next")
    envelope = result.envelope
    assert envelope is not None
    assert envelope["status"] == "failed"
    assert "result" not in envelope
    (issue,) = envelope["issues"]
    assert issue["code"] == IssueCode.UNSUPPORTED_CAPABILITY.value
    assert issue["retryable"] is False
    assert expiry(harness, descriptor["artifact_id"]) == descriptor["expires_at"]


# Download


@pytest.mark.gate("R-G19")
async def test_download_returns_an_https_url_on_the_request_host_without_secrets(harness: Harness) -> None:
    descriptor = await publish(harness, b"to download", media_type="application/octet-stream")
    result = completed(await get(harness, descriptor["uri"], delivery="download"))
    url = result.pop("download_url")
    assert result == {"artifact": descriptor, "capture": capture_of(descriptor)}
    assert url == f"https://{HOST}/api/v1/artifacts/{descriptor['artifact_id']}"
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", HOST, f"/api/v1/artifacts/{descriptor['artifact_id']}")
    assert (parts.query, parts.fragment, parts.username, parts.password) == ("", "", None, None)
    # A download reference returns no bytes, so the artifact keeps its full life.
    assert expiry(harness, descriptor["artifact_id"]) == descriptor["expires_at"]


async def test_download_without_a_request_host_is_unsupported(harness: Harness) -> None:
    descriptor = await publish(harness, b"to download")
    result = await get(harness, descriptor["uri"], delivery="download", host=None)
    failed_with(
        result,
        Issue(IssueCode.UNSUPPORTED_CAPABILITY, "a download URL is not available for this request", retryable=False),
    )


# Refusals


def _tamper(path: Path) -> None:
    path.chmod(0o600)
    path.write_bytes(b"TAMPERED BYTES")
    path.chmod(0o400)


@pytest.mark.parametrize("delivery", ["reference", "inline", "download"])
@pytest.mark.gate("R-G19")
async def test_expired_and_corrupt_and_unknown_answer_with_their_issue(harness: Harness, delivery: str) -> None:
    expired = await publish(harness, b"expires")
    harness.clock.advance(LIFETIME_SECONDS)
    harness.store.expire()
    corrupt = await publish(harness, b"will be damaged")
    (file,) = harness.directory.iterdir()
    _tamper(file)
    # Delivery is what discovers damage; afterwards every mode answers with it.
    with pytest.raises(ArtifactRefused):
        async with harness.store.deliver(APP_A, corrupt["artifact_id"]):
            pass

    result = await get(harness, expired["uri"], delivery=delivery)
    assert result.kind is DispatchKind.OUTCOME
    failed_with(result, Issue(IssueCode.ARTIFACT_EXPIRED, "the artifact has expired", retryable=False))

    result = await get(harness, corrupt["uri"], delivery=delivery)
    assert result.kind is DispatchKind.OUTCOME
    failed_with(
        result,
        Issue(IssueCode.INTEGRITY_ERROR, "the retained bytes no longer match their recorded digest", retryable=False),
    )

    unknown = URI_PREFIX + "art_" + secrets.token_urlsafe(32)
    result = await get(harness, unknown, delivery=delivery)
    assert result.kind is DispatchKind.NOT_FOUND
    failed_with(result, NOT_FOUND)

    owned = await publish(harness, b"another owner's", context=APP_B)
    result = await get(harness, owned["uri"], delivery=delivery)
    assert result.kind is DispatchKind.NOT_FOUND
    failed_with(result, NOT_FOUND)


@pytest.mark.gate("R-G19")
async def test_inline_discovers_corruption_and_sends_nothing(harness: Harness) -> None:
    descriptor = await publish(harness, b"original bytes")
    (file,) = harness.directory.iterdir()
    _tamper(file)
    result = await get(harness, descriptor["uri"], delivery="inline")
    failed_with(
        result,
        Issue(IssueCode.INTEGRITY_ERROR, "the retained bytes no longer match their recorded digest", retryable=False),
    )


async def _inline_while(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, ending: str, data: bytes = b"verified before the ending"
) -> DispatchResult:
    """An inline get of ``data`` whose verification is held while ``ending`` happens to its artifact."""
    descriptor = await publish(harness, data)
    held = hold_measure(monkeypatch)
    getting = asyncio.create_task(get(harness, descriptor["uri"], delivery="inline"))
    await until(held.measuring.is_set)
    if ending == "released":
        completed(await release(harness, descriptor["uri"]))
    elif ending == "expired":
        harness.clock.advance(LIFETIME_SECONDS)
    elif ending == "revoked":
        # No credential reaches the publishing principal's owner any more, so its artifacts are deleted.
        harness.reach.replace()
    held.resume.set()
    result = await asyncio.wait_for(getting, 10)
    assert result.envelope is not None
    assert REGISTRY.output_errors("artifact_get", result.envelope) == []
    return result


@pytest.mark.gate("R-G11")
@pytest.mark.gate("R-G19")
async def test_inline_get_released_during_hashing_still_returns_the_verified_bytes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = completed(await _inline_while(harness, monkeypatch, "released"))
    assert result["content"][0]["text"] == "verified before the ending"
    # The answer carries the verified bytes and says the artifact is released, with what it was found to be.
    found = result["artifact"]
    assert found["availability"] == "released"
    assert found["size_bytes"] == len(b"verified before the ending")
    failed_with(await get(harness, result["artifact"]["uri"], delivery="inline"), NOT_FOUND)


@pytest.mark.gate("R-G19")
@pytest.mark.parametrize(
    ("ending", "issue"),
    [
        ("expired", Issue(IssueCode.ARTIFACT_EXPIRED, "the artifact has expired", retryable=False)),
        ("revoked", NOT_FOUND),
    ],
)
async def test_inline_get_ended_during_hashing_is_refused_without_bytes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, ending: str, issue: Issue
) -> None:
    result = await _inline_while(harness, monkeypatch, ending)
    failed_with(result, issue)


@pytest.mark.gate("R-G19")
@pytest.mark.parametrize(
    ("ending", "issue"),
    [
        ("expired", Issue(IssueCode.ARTIFACT_EXPIRED, "the artifact has expired", retryable=False)),
        ("revoked", NOT_FOUND),
    ],
)
async def test_an_over_limit_inline_get_ended_during_hashing_returns_no_descriptor(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, ending: str, issue: Issue
) -> None:
    # Text that is not UTF-8: within the limit by its recorded size, so it is verified, but its base64 is not.
    over_limit = b"\xff" * (MAX_OUTPUT_BYTES - 100)
    failed_with(await _inline_while(harness, monkeypatch, ending, over_limit), issue)


@pytest.mark.gate("R-G19")
async def test_an_over_limit_inline_get_released_during_hashing_reports_released(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    over_limit = b"\xff" * (MAX_OUTPUT_BYTES - 100)
    result = await _inline_while(harness, monkeypatch, "released", over_limit)
    assert result.envelope is not None
    assert result.envelope["status"] == "partial", result.envelope
    assert result.envelope["result"]["omitted"] is True
    assert result.envelope["result"]["artifact"]["availability"] == "released"


@pytest.mark.gate("R-G19")
async def test_an_over_limit_inline_get_released_while_its_bytes_are_read_reports_released(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Released after verification, while the bytes are read: the answer is taken after that, not when hashed.
    reading = asyncio.Event()
    resume = asyncio.Event()
    read_all = artifacts.Delivery.read_all

    async def held_read_all(delivery: artifacts.Delivery) -> bytes:
        reading.set()
        await resume.wait()
        return await read_all(delivery)

    monkeypatch.setattr(artifacts.Delivery, "read_all", held_read_all)
    descriptor = await publish(harness, b"\xff" * (MAX_OUTPUT_BYTES - 100))
    getting = asyncio.create_task(get(harness, descriptor["uri"], delivery="inline"))
    await asyncio.wait_for(reading.wait(), 10)
    completed(await release(harness, descriptor["uri"]))
    resume.set()
    result = await asyncio.wait_for(getting, 10)
    assert result.envelope is not None
    assert REGISTRY.output_errors("artifact_get", result.envelope) == []
    assert result.envelope["status"] == "partial", result.envelope
    assert result.envelope["result"]["artifact"]["availability"] == "released"


@pytest.mark.gate("R-G19")
async def test_an_inline_get_whose_caller_disconnects_during_hashing_is_not_a_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With no grace, a counted delivery would end the artifact at once.
    h = make_harness(tmp_path, retain_after_delivery=0)
    try:
        descriptor = await publish(h, b"never received")
        held = hold_measure(monkeypatch)
        cancellation = InvocationCancellation()
        arguments = {"artifact_uri": descriptor["uri"], "delivery": "inline"}
        getting = asyncio.create_task(
            dispatcher(h).invoke("artifact_get", arguments, APP_A, cancellation=cancellation, host=HOST)
        )
        await until(held.measuring.is_set)
        # What the ingress signals when the client goes away.
        cancellation.cancel(CancelReason.DISCONNECTED)
        held.resume.set()
        result = await asyncio.wait_for(getting, 10)
        assert result.envelope is not None
        assert result.envelope["status"] != "completed", result.envelope
        described = h.store.describe(APP_A, descriptor["artifact_id"]).artifact
        assert described is not None
        assert described["availability"] == "available"
    finally:
        await h.store.shutdown(drain_seconds=0)


async def test_malformed_uris_are_not_found(harness: Harness) -> None:
    descriptor = await publish(harness, b"well formed")
    handler = ArtifactGetHandler(harness.store, LIMITS)
    for uri, admitted in malformed_uri_cases(descriptor["uri"]):
        for delivery in ("reference", "inline", "download"):
            arguments = {"artifact_uri": uri, "delivery": delivery}
            called = Invocation(
                request_id="req_test", tool="artifact_get", arguments=arguments, context=APP_A, host=HOST
            )
            outcome = await handler(called)
            assert outcome.status is Status.FAILED, uri
            assert outcome.result is None
            assert list(outcome.issues) == [NOT_FOUND], uri
            # Through the dispatcher, a URI the schema admits answers not found; the others are invalid.
            assert_malformed_answer(await get(harness, uri, delivery=delivery), admitted=admitted)


# Capabilities


def test_capabilities_reports_artifact_get_with_lifetime_grace_and_limits_note() -> None:
    budget = ByteBudget(1_000_000)
    note = artifacts_note(ArtifactSettings(600.0, 5.0, 1_000_000, 400_000), budget)
    assert note() == (
        "artifacts are kept for 600000 ms after they are published, and for at most 5000 ms after a delivery "
        "that sends all of their bytes (an inline answer, an HTTPS download or an MCP read); "
        "retained artifacts may use at most 1000000 bytes in total, with at most 400000 bytes per application"
    )
    bare = artifacts_note(ArtifactSettings(1.5, None, 1_000_000, None), budget)
    assert bare() == (
        "artifacts are kept for 1500 ms after they are published; retained artifacts may use at most "
        "1000000 bytes in total"
    )


def test_artifacts_note_does_not_mention_search_results() -> None:
    for settings in (ArtifactSettings(600.0, 5.0, 1_000_000, 400_000), ArtifactSettings(1.5, None, 1_000_000, None)):
        text = artifacts_note(settings, ByteBudget(settings.max_bytes))()
        assert "search" not in text


async def test_capabilities_get_lists_artifact_get_with_its_note() -> None:
    budget = ByteBudget(1_000_000)
    note = artifacts_note(ArtifactSettings(600.0, 5.0, 1_000_000, 400_000), budget)
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        # artifact_get needs no provider capability, so no provider is consulted.
        providers=cast(Any, None),
        requirements={"capabilities_get": (), "artifact_get": ()},
        profile_name="full",
        profile=profile_tools("full"),
        limits={},
        notes={"artifact_get": note},
    )
    caller = InvocationContext("app-a", None, None, None, permissions=frozenset({"capabilities_get", "artifact_get"}))
    outcome = await handler(Invocation("req_test", "capabilities_get", {}, caller))
    assert outcome.result is not None
    entries = {entry["name"]: entry for entry in outcome.result["capabilities"]}
    assert entries["artifact_get"] == {"name": "artifact_get", "status": "enabled", "limitations": [note()]}
    assert handler.advertised("artifact_get")


# Release

RELEASE_ONLY = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"artifact_release"}))
"""The owner of ``APP_A``'s artifacts, permitted to release them but not to fetch them."""
GET_ONLY = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"artifact_get"}))
OWNER = InvocationContext(
    "app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"artifact_get", "artifact_release"})
)
OTHERS = [
    InvocationContext(*names, permissions=frozenset({"artifact_get", "artifact_release"}))
    for names in (
        ("app-b", "user-1", "agent-1", "i-1"),
        ("app-a", "user-2", "agent-1", "i-1"),
        ("app-a", "user-1", "agent-2", "i-1"),
        ("app-a", "user-1", "agent-1", "i-2"),
    )
]


async def release(
    h: Harness, uri: str, *, context: InvocationContext = OWNER, profile: frozenset[str] | None = None
) -> DispatchResult:
    result = await dispatcher(h, profile).invoke("artifact_release", {"artifact_uri": uri}, context)
    assert result.envelope is not None
    assert REGISTRY.output_errors("artifact_release", result.envelope) == []
    return result


def without_request_id(result: DispatchResult) -> dict[str, Any]:
    assert result.envelope is not None
    return {key: value for key, value in result.envelope.items() if key != "request_id"}


@pytest.mark.gate("R-G11")
@pytest.mark.gate("R-G19")
async def test_only_the_owner_releases_and_others_see_not_found(harness: Harness) -> None:
    descriptor = await publish(harness, b"owned")
    unknown = URI_PREFIX + "art_" + secrets.token_urlsafe(32)

    answers = [await release(harness, descriptor["uri"], context=other) for other in OTHERS]
    answers.append(await release(harness, unknown))
    for answer in answers:
        assert answer.kind is DispatchKind.NOT_FOUND
        failed_with(answer, NOT_FOUND)
    assert len({repr(without_request_id(answer)) for answer in answers}) == 1
    assert (await get(harness, descriptor["uri"], context=OWNER)).kind is DispatchKind.OUTCOME

    own = await release(harness, descriptor["uri"])
    assert completed(own) == {"artifact_uri": descriptor["uri"], "state": "released"}
    for other in OTHERS:
        assert without_request_id(await release(harness, descriptor["uri"], context=other)) == without_request_id(
            answers[0]
        )


@pytest.mark.gate("R-G11")
async def test_release_without_permission_or_profile_gets_the_tool_level_answer(harness: Harness) -> None:
    descriptor = await publish(harness, b"kept")
    unknown = URI_PREFIX + "art_" + secrets.token_urlsafe(32)

    forbidden = [await release(harness, uri, context=GET_ONLY) for uri in (descriptor["uri"], unknown)]
    for answer in forbidden:
        assert answer.kind is DispatchKind.FORBIDDEN
        assert [issue["code"] for issue in answer.envelope["issues"]] == ["unauthorized"]  # type: ignore[index]
    assert without_request_id(forbidden[0]) == without_request_id(forbidden[1])

    without = profile_tools("custom", custom=["artifact_get"])
    hidden = [await release(harness, uri, profile=without) for uri in (descriptor["uri"], unknown)]
    for answer in hidden:
        assert answer.kind is DispatchKind.OUTCOME
        assert [issue["code"] for issue in answer.envelope["issues"]] == ["unsupported_capability"]  # type: ignore[index]
    assert without_request_id(hidden[0]) == without_request_id(hidden[1])
    assert (await get(harness, descriptor["uri"], context=OWNER)).kind is DispatchKind.OUTCOME


@pytest.mark.parametrize("delivery", ["reference", "inline", "download"])
@pytest.mark.gate("R-G19")
async def test_released_artifact_is_not_found_on_every_path(harness: Harness, delivery: str) -> None:
    descriptor = await publish(harness, b"released")
    expired = await publish(harness, b"expires first")
    harness.clock.advance(LIFETIME_SECONDS - 1)
    assert completed(await release(harness, descriptor["uri"]))["state"] == "released"
    harness.clock.advance(1)
    assert completed(await release(harness, expired["uri"]))["state"] == "released"

    unknown = await get(harness, URI_PREFIX + "art_" + secrets.token_urlsafe(32), delivery=delivery)
    for uri in (descriptor["uri"], expired["uri"]):
        result = await get(harness, uri, context=OWNER, delivery=delivery)
        assert result.kind is DispatchKind.NOT_FOUND
        assert without_request_id(result) == without_request_id(unknown)


@pytest.mark.gate("R-G19")
async def test_repeated_release_is_idempotent_until_forgotten(harness: Harness) -> None:
    descriptor = await publish(harness, b"twice")
    first = await release(harness, descriptor["uri"])
    again = await release(harness, descriptor["uri"])
    assert without_request_id(first) == without_request_id(again)
    assert completed(again) == {"artifact_uri": descriptor["uri"], "state": "released"}

    harness.clock.advance(LIFETIME_SECONDS)
    forgotten = await release(harness, descriptor["uri"])
    assert forgotten.kind is DispatchKind.NOT_FOUND
    failed_with(forgotten, NOT_FOUND)


@pytest.mark.gate("R-G22")
async def test_released_bytes_return_to_the_artifact_budget(harness: Harness) -> None:
    descriptor = await publish(harness, b"x" * 1000)
    assert harness.budget.used == 1000
    completed(await release(harness, descriptor["uri"]))
    assert harness.budget.used == 0
    assert list(harness.directory.iterdir()) == []


@pytest.mark.gate("R-G11")
async def test_release_without_artifact_get_permission_still_releases_own_artifact(harness: Harness) -> None:
    descriptor = await publish(harness, b"own bytes")
    forbidden = await get(harness, descriptor["uri"], context=RELEASE_ONLY)
    assert forbidden.kind is DispatchKind.FORBIDDEN

    answer = await release(harness, descriptor["uri"], context=RELEASE_ONLY)
    assert completed(answer) == {"artifact_uri": descriptor["uri"], "state": "released"}
    assert harness.budget.used == 0
    assert (await get(harness, descriptor["uri"], context=OWNER)).kind is DispatchKind.NOT_FOUND


@pytest.mark.gate("R-G11")
async def test_release_of_malformed_uris_is_not_found(harness: Harness) -> None:
    descriptor = await publish(harness, b"well formed")
    handler = ArtifactReleaseHandler(harness.store)
    for uri, admitted in malformed_uri_cases(descriptor["uri"]):
        called = Invocation(
            request_id="req_test", tool="artifact_release", arguments={"artifact_uri": uri}, context=OWNER
        )
        outcome = await handler(called)
        assert outcome.status is Status.FAILED, uri
        assert outcome.result is None
        assert list(outcome.issues) == [NOT_FOUND], uri
        assert_malformed_answer(await release(harness, uri), admitted=admitted)
    # None of them touched the artifact.
    assert (await get(harness, descriptor["uri"], context=OWNER)).kind is DispatchKind.OUTCOME


def test_artifact_release_is_in_the_basic_profile() -> None:
    for name in ("basic", "technical", "advanced", "full"):
        assert "artifact_release" in profile_tools(name), name
    assert "artifact_release" in profile_tools("custom", custom=["artifact_release"])
    assert "artifact_release" not in profile_tools("custom", custom=["artifact_get"])


async def test_capabilities_get_lists_artifact_release_with_its_note() -> None:
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=cast(Any, None),
        requirements={"capabilities_get": (), "artifact_release": ()},
        profile_name="basic",
        profile=profile_tools("basic"),
        limits={},
        notes={"artifact_release": release_note},
    )
    caller = InvocationContext(
        "app-a", None, None, None, permissions=frozenset({"capabilities_get", "artifact_release"})
    )
    outcome = await handler(Invocation("req_test", "capabilities_get", {}, caller))
    assert outcome.result is not None
    entries = {entry["name"]: entry for entry in outcome.result["capabilities"]}
    assert entries["artifact_release"] == {
        "name": "artifact_release",
        "status": "enabled",
        "limitations": [
            "a release takes effect at once: the artifact stops resolving on every path and its bytes are freed;"
            " a download or read already in progress completes first, and the bytes it holds are freed when it ends"
        ],
    }


# The capture an artifact was published from (TC-061)


def capture_of(descriptor: dict[str, Any]) -> dict[str, Any]:
    """The ``Capture`` the test's ``publish`` made, as ``artifact_get`` reports it with ``descriptor``."""
    return {
        "source_id": descriptor["source_id"],
        "capture_id": descriptor["capture_id"],
        "origin": "web",
        "requested_url": "https://example.test/",
        "final_url": "https://example.test/page",
        "captured_at": datetime.fromtimestamp(WALL, UTC).isoformat().replace("+00:00", "Z"),
        "method": "http",
        "cache_status": "live",
        "media_type": descriptor["media_type"],
    }


async def test_artifact_get_returns_the_capture_with_the_descriptor(harness: Harness) -> None:
    descriptor = await publish(harness, b"retained bytes")
    result = await get(harness, descriptor["uri"])
    assert completed(result) == {"artifact": descriptor, "capture": capture_of(descriptor)}
    assert result.envelope is not None
    assert REGISTRY.output_errors("artifact_get", result.envelope) == []
    downloaded = completed(await get(harness, descriptor["uri"], delivery="download"))
    assert downloaded["capture"] == capture_of(descriptor)


async def test_artifact_get_returns_the_capture_with_inline_content(harness: Harness) -> None:
    descriptor = await publish(harness, b"inline bytes")
    result = completed(await get(harness, descriptor["uri"], delivery="inline"))
    assert result["capture"] == capture_of(descriptor)
    assert result["content"][0]["text"] == "inline bytes"


async def test_artifact_get_returns_the_capture_when_omitted(harness: Harness) -> None:
    descriptor = await publish(harness, b"x" * (MAX_OUTPUT_BYTES + 1))
    result = completed(await get(harness, descriptor["uri"], delivery="inline"), "partial")
    assert result == {"artifact": descriptor, "omitted": True, "capture": capture_of(descriptor)}


async def test_artifact_get_returns_the_capture_for_a_released_inline_answer(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = completed(await _inline_while(harness, monkeypatch, "released"))
    assert result["artifact"]["availability"] == "released"
    assert result["capture"]["capture_id"] == result["artifact"]["capture_id"]


async def test_artifact_get_for_another_owner_has_no_capture(harness: Harness) -> None:
    descriptor = await publish(harness, b"owned bytes")
    result = await get(harness, descriptor["uri"], context=APP_B)
    failed_with(result, NOT_FOUND)
