"""Observed DOMs and screenshots published as originals of one browser capture (R-G06, R-G18, R-G19, R-G22).

The core hands the browser provider a per-call ``CaptureStaging``; what the
provider stages goes straight into the artifact store, and the core keeps only
what the provider listed for a page at the capture's address.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from artifact_support import (
    ARTIFACT_SCHEMA,
    CAPTURE_SCHEMA,
    Harness,
    assert_valid,
    make_harness,
)
from browser_session_support import (
    LIFETIME_MS,
    PROFILE,
    PROVIDER,
    WALL,
    FakeBrowser,
    StagedOutput,
    browser_config,
    browser_settings,
    default_observation,
    registry,
    validated,
)
from png_fixtures import png_image

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.network.backend import system_resolver
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.service.artifacts import ARTIFACT_TOOL, ArtifactRefused
from grenslan.service.browser_capture import (
    DOM_METADATA,
    FRAME_DOM_METADATA,
    MAX_FRAME_DOMS,
    OUTPUT_MEDIA_TYPES,
    SCREENSHOT_METADATA,
    CaptureStaging,
    StagingRefused,
    png_size,
)
from grenslan.service.browser_sessions import (
    BrowserLimits,
    BrowserSessionStore,
    NavigationRequest,
    ObserveAnswer,
    ObserveRequest,
)
from grenslan.service.browser_tools import BrowserObserveHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

NAVIGATED = "https://example.test/start"
MOVED = "https://example.test/moved"
FETCHER = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
NOT_FETCHING = InvocationContext("app-a", "user-1", "agent-1", "i-1")
"""The same owner as ``FETCHER``, but not permitted to fetch artifacts."""
STRANGER = InvocationContext("app-b", "user-1", "agent-1", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
PRINCIPAL = "principal-a"
EVERYTHING = ("text", "headings", "links", "elements", "dom", "screenshot")
DOM = b"<!DOCTYPE html><html><head><title>Fixture page</title></head><body><p>Fixture text</p></body></html>"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256))


def stream(*pieces: bytes, read: list[bytes] | None = None) -> AsyncIterator[bytes]:
    """``pieces`` as a provider's byte stream; ``read`` collects each piece as it is taken."""

    async def generate() -> AsyncIterator[bytes]:
        for piece in pieces:
            if read is not None:
                read.append(piece)
            yield piece

    return generate()


def call(context: InvocationContext = FETCHER, tool: str = "browser_observe") -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8), tool=tool, arguments={}, context=context, principal=PRINCIPAL
    )


@dataclass
class Rig:
    fake: FakeBrowser
    sessions: BrowserSessionStore
    artifacts: Harness

    async def open(self, context: InvocationContext = FETCHER) -> str:
        """A session that has navigated to ``NAVIGATED``."""
        request = pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, transient=False)
        created = await self.sessions.create(call(context, "browser_session_create"), PROVIDER, request)
        assert created.session is not None, created.issues
        session_id = created.session.session_id
        navigated = await self.sessions.navigate(
            call(context, "browser_navigate"), session_id, NavigationRequest(NAVIGATED, "load", None)
        )
        assert navigated.outcome == "completed", navigated.issues
        return session_id

    async def observe(
        self, session_id: str, include: tuple[str, ...] = EVERYTHING, context: InvocationContext = FETCHER
    ) -> ObserveAnswer:
        return await self.sessions.observe(call(context), session_id, ObserveRequest(include, 16_000))

    def stage(self, *outputs: StagedOutput) -> None:
        self.fake.stage_outputs = list(outputs)
        self.fake.stage_results = []

    def files(self) -> list[Path]:
        return sorted(self.artifacts.directory.iterdir())

    def assert_empty(self) -> None:
        """The store holds no record, no reserved byte and no file."""
        store = self.artifacts.store
        assert (store._live, store._expired, store._retiring) == ({}, {}, set())
        assert self.artifacts.budget.used == 0
        assert self.files() == []


@contextlib.asynccontextmanager
async def rig(tmp_path: Path, *, total_bytes: int = 1_000_000, max_sessions: int = 8) -> AsyncIterator[Rig]:
    fake = FakeBrowser()
    config = validated(browser_config({PROVIDER: browser_settings(max_sessions=max_sessions)}), fake)
    providers = await ProviderSet.start(config, registry(fake), resolver=system_resolver)
    artifacts = make_harness(tmp_path, total_bytes=total_bytes)
    limits = {PROVIDER: BrowserLimits(max_sessions, None, None, LIFETIME_MS)}
    sessions = BrowserSessionStore(providers, limits, artifacts=artifacts.store, wall=lambda: WALL)
    try:
        yield Rig(fake, sessions, artifacts)
    finally:
        try:
            await sessions.shutdown()
            await artifacts.store.shutdown(drain_seconds=0)
        finally:
            await providers.shutdown()


def codes(answer: ObserveAnswer) -> list[str]:
    return [issue.code.value for issue in answer.issues]


# Through the session store


@pytest.mark.gate("R-G06")
async def test_dom_and_screenshot_are_originals_of_one_capture(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(DOM[:40], DOM[40:])), ("image/png", stream(PNG)))
        answer = await r.observe(session_id)
    assert answer.outcome == "completed", answer.issues
    assert answer.issues == ()
    assert answer.page is not None
    assert answer.page.complete is True
    assert answer.content is not None
    assert answer.content.text == "Fixture text"
    capture = answer.page.capture
    assert capture is not None
    assert_valid(CAPTURE_SCHEMA, capture)
    assert capture == {
        "source_id": capture["source_id"],
        "capture_id": capture["capture_id"],
        "origin": "web",
        "requested_url": NAVIGATED,
        "final_url": NAVIGATED,
        "captured_at": datetime.fromtimestamp(WALL, UTC).isoformat().replace("+00:00", "Z"),
        "method": "browser",
        "cache_status": "live",
        "provider": PROVIDER,
        "browser": {"browser_session_id": session_id, "page_state_id": answer.page.page_state_id},
    }
    dom, screenshot = answer.artifacts
    for artifact in (dom, screenshot):
        assert_valid(ARTIFACT_SCHEMA, artifact)
        assert artifact["representation"] == "original"
        assert (artifact["capture_id"], artifact["source_id"]) == (capture["capture_id"], capture["source_id"])
        assert artifact["availability"] == "available"
    assert (dom["media_type"], dom["size_bytes"], dom["sha256"]) == (
        "text/html",
        len(DOM),
        hashlib.sha256(DOM).hexdigest(),
    )
    assert dom["metadata"] == dict(DOM_METADATA)
    assert (screenshot["media_type"], screenshot["sha256"]) == ("image/png", hashlib.sha256(PNG).hexdigest())
    assert screenshot["metadata"] == {"description": "a full-page screenshot of the rendered page"}


@pytest.mark.gate("R-G18")
async def test_two_observations_of_identical_bytes_get_distinct_capture_ids(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        answers = []
        for _ in range(2):
            r.stage(("text/html", stream(DOM)))
            answers.append(await r.observe(session_id, ("text", "dom")))
    first, second = answers
    assert first.page is not None
    assert second.page is not None
    assert first.page.capture is not None
    assert second.page.capture is not None
    assert first.page.capture["capture_id"] != second.page.capture["capture_id"]
    assert first.page.capture["source_id"] == second.page.capture["source_id"]
    (one,), (two,) = first.artifacts, second.artifacts
    assert one["artifact_id"] != two["artifact_id"]
    assert one["sha256"] == two["sha256"]
    assert (one["capture_id"], two["capture_id"]) == (
        first.page.capture["capture_id"],
        second.page.capture["capture_id"],
    )


@pytest.mark.gate("R-G19")
async def test_artifact_get_returns_the_exact_staged_bytes(tmp_path: Path) -> None:
    pieces = (DOM[:7], DOM[7:50], DOM[50:])
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(*pieces)))
        answer = await r.observe(session_id, ("dom",))
        (artifact,) = answer.artifacts
        store = r.artifacts.store
        async with store.deliver(FETCHER, artifact["artifact_id"]) as delivery:
            data = await delivery.read_all()
        with pytest.raises(ArtifactRefused) as refused:
            async with store.deliver(STRANGER, artifact["artifact_id"]):
                pass
    assert data == DOM
    assert hashlib.sha256(data).hexdigest() == artifact["sha256"]
    assert refused.value.issue.code is IssueCode.NOT_FOUND


@pytest.mark.gate("R-G22")
async def test_an_artifact_outlives_the_session_s_close(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(DOM)), ("image/png", stream(PNG)))
        answer = await r.observe(session_id)
        closed = await r.sessions.close(call(tool="browser_session_close"), session_id)
        assert closed.outcome == "completed"
        store = r.artifacts.store
        described = [store.describe(FETCHER, artifact["artifact_id"]) for artifact in answer.artifacts]
        async with store.deliver(FETCHER, answer.artifacts[0]["artifact_id"]) as delivery:
            data = await delivery.read_all()
    assert [found.artifact["availability"] for found in described if found.artifact is not None] == [
        "available",
        "available",
    ]
    assert data == DOM


@pytest.mark.gate("R-G19")
async def test_a_context_that_cannot_fetch_artifacts_gets_artifact_unavailable_without_reading(
    tmp_path: Path,
) -> None:
    read: list[bytes] = []
    async with rig(tmp_path) as r:
        session_id = await r.open(NOT_FETCHING)
        r.stage(("text/html", stream(DOM, read=read)))
        answer = await r.observe(session_id, ("text", "headings", "links", "elements", "dom"), NOT_FETCHING)
        r.assert_empty()
    assert read == []
    assert answer.outcome == "partial"
    assert answer.page is not None
    assert answer.page.complete is False
    assert answer.page.capture is None
    assert answer.artifacts == ()
    assert answer.content is not None
    assert answer.content.text == "Fixture text"
    assert answer.content.headings
    assert answer.content.links
    assert answer.content.elements
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "artifact_unavailable",
            "message": "the dom was not published: the result could not be delivered as an artifact because this "
            "context may not fetch artifacts",
            "retryable": False,
        }
    ]


@pytest.mark.gate("R-G22")
async def test_a_dom_over_the_artifact_budget_is_refused_and_the_screenshot_kept(tmp_path: Path) -> None:
    large = b"<p>" + b"x" * 1400 + b"</p>"
    async with rig(tmp_path, total_bytes=1000) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(large[:500], large[500:1000], large[1000:])), ("image/png", stream(PNG)))
        answer = await r.observe(session_id)
        store = r.artifacts.store
        files = r.files()
        live = list(store._live.values())
        used = r.artifacts.budget.used
    assert answer.outcome == "partial"
    assert answer.omitted is True
    assert answer.page is not None
    assert answer.page.complete is False
    assert answer.content is not None
    assert answer.content.text == "Fixture text"
    (screenshot,) = answer.artifacts
    assert screenshot["media_type"] == "image/png"
    assert answer.page.capture is not None
    assert screenshot["capture_id"] == answer.page.capture["capture_id"]
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "resource_limit",
            "message": "the dom was not published: the artifact storage limit is reached; retry later",
            "retryable": True,
        }
    ]
    assert str(tmp_path) not in answer.issues[0].message
    assert [record.artifact_id for record in live] == [screenshot["artifact_id"]]
    assert files == [live[0].blob.path]
    assert used == len(PNG)


@pytest.mark.gate("R-G22")
async def test_close_while_staging_publishes_nothing(tmp_path: Path) -> None:
    async with rig(tmp_path, max_sessions=1) as r:
        session_id = await r.open()
        r.fake.stage_gate = asyncio.Event()
        r.stage(("text/html", stream(DOM[:40], DOM[40:])))
        observing = asyncio.ensure_future(r.observe(session_id, ("text", "dom")))
        await r.fake.stage_held.wait()
        closed = await r.sessions.close(call(tool="browser_session_close"), session_id)
        answer = await observing
        r.assert_empty()
        again = await r.open()
    assert closed.outcome == "completed"
    assert answer.outcome == "interrupted"
    assert (answer.page, answer.content, answer.artifacts) == (None, None, ())
    assert codes(answer) == ["interrupted"]
    assert again != session_id


@pytest.mark.gate("R-G22")
async def test_a_browser_lost_mid_stream_publishes_nothing(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        handle = r.fake.handles[0]

        async def crashing() -> AsyncIterator[bytes]:
            yield PNG[:40]
            r.fake.lost.add(handle)
            raise ConnectionResetError("the browser went away")

        # The DOM is published whole before the screenshot's stream breaks off with the browser.
        r.stage(("text/html", stream(DOM)), ("image/png", crashing()))
        answer = await r.observe(session_id, ("text", "dom", "screenshot"))
        released = [record.availability for record in r.artifacts.store._expired.values()]
        assert r.artifacts.store._live == {}
        assert r.files() == []
        assert r.artifacts.budget.used == 0
    assert answer.outcome == "interrupted"
    assert codes(answer) == ["interrupted"]
    assert answer.artifacts == ()
    published, failed = r.fake.stage_results
    assert isinstance(published, pc.StagedResource)
    assert isinstance(failed, ConnectionResetError)
    assert released == ["released"]
    assert r.fake.closed == [handle]


@pytest.mark.gate("R-G22")
async def test_a_page_whose_address_changed_keeps_no_artifacts_until_observed_again(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.observation = default_observation(MOVED)
        r.stage(("text/html", stream(DOM)), ("image/png", stream(PNG)))
        moved = await r.observe(session_id)
        assert len(r.fake.stage_results) == 2
        assert all(isinstance(result, pc.StagedResource) for result in r.fake.stage_results)
        assert r.artifacts.store._live == {}
        assert r.files() == []
        assert r.artifacts.budget.used == 0
        r.stage(("text/html", stream(DOM)), ("image/png", stream(PNG)))
        again = await r.observe(session_id)
    assert moved.outcome == "partial"
    assert moved.page is not None
    assert (moved.page.url, moved.page.complete, moved.page.capture) == (MOVED, False, None)
    assert moved.artifacts == ()
    assert moved.content is not None
    assert moved.content.text == "Fixture text"
    assert [issue.to_wire() for issue in moved.issues] == [
        {
            "code": "retrieval_failed",
            "message": "the page's address changed since it was last reported; its dom and screenshot were not "
            "kept, observe again to capture them",
            "retryable": True,
        }
    ]
    assert again.outcome == "completed", again.issues
    assert again.page is not None
    assert again.page.capture is not None
    assert (again.page.capture["requested_url"], again.page.capture["final_url"]) == (NAVIGATED, MOVED)
    assert [artifact["media_type"] for artifact in again.artifacts] == ["text/html", "image/png"]


async def test_an_unlisted_or_unrequested_staging_is_not_kept(tmp_path: Path) -> None:
    unrequested: list[bytes] = []
    unknown: list[bytes] = []
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.list_staged = False
        r.stage(
            ("text/html", stream(DOM)),
            ("image/png", stream(PNG, read=unrequested)),
            ("application/pdf", stream(b"%PDF-", read=unknown)),
        )
        answer = await r.observe(session_id, ("text", "dom"))
        assert r.artifacts.store._live == {}
        assert r.files() == []
        assert r.artifacts.budget.used == 0
    staged, refused_png, refused_pdf = r.fake.stage_results
    assert isinstance(staged, pc.StagedResource)
    assert isinstance(refused_png, StagingRefused)
    assert isinstance(refused_pdf, StagingRefused)
    assert (unrequested, unknown) == ([], [])
    assert answer.outcome == "partial"
    assert answer.artifacts == ()
    assert answer.page is not None
    assert answer.page.capture is None
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "extraction_failed",
            "message": "the dom was requested but the browser did not produce it",
            "provider": PROVIDER,
        }
    ]


async def test_a_stopping_store_refuses_with_provider_unavailable(tmp_path: Path) -> None:
    read: list[bytes] = []
    async with rig(tmp_path) as r:
        session_id = await r.open()
        await r.artifacts.store.shutdown(drain_seconds=0)
        r.stage(("text/html", stream(DOM, read=read)))
        answer = await r.observe(session_id, ("text", "dom"))
    assert read == []
    assert answer.outcome == "partial"
    assert answer.content is not None
    assert answer.content.text == "Fixture text"
    assert answer.artifacts == ()
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "provider_unavailable",
            "message": "the dom was not published: the service is stopping and accepts no new artifacts",
            "retryable": True,
        }
    ]


async def test_a_session_store_without_artifacts_refuses_without_reading(tmp_path: Path) -> None:
    read: list[bytes] = []
    async with rig(tmp_path) as r:
        r.sessions._artifacts = None
        session_id = await r.open()
        r.stage(("text/html", stream(DOM, read=read)))
        answer = await r.observe(session_id, ("text", "dom"))
        r.assert_empty()
    assert read == []
    assert answer.outcome == "partial"
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "artifact_unavailable",
            "message": "this deployment does not publish browser artifacts",
            "retryable": False,
        }
    ]


async def test_a_failed_observe_after_staging_keeps_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()

        async def stage_then_fail(request: pc.ObservationRequest, context: pc.ProviderExecutionContext) -> Any:
            await context.resources.stage(stream(DOM), "text/html")
            return pc.ProviderResult("failed", None, (pc.Issue("extraction_failed", "the page could not be read"),))

        monkeypatch.setattr(r.fake, "observe", stage_then_fail)
        answer = await r.observe(session_id, ("text", "dom"))
        assert r.artifacts.store._live == {}
        assert r.files() == []
        assert r.artifacts.budget.used == 0
    assert answer.outcome == "failed"
    assert answer.artifacts == ()


async def test_a_canceled_observe_after_staging_keeps_nothing(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.observe_gate = gate = asyncio.Event()

        async def staged_then_held(request: pc.ObservationRequest, context: pc.ProviderExecutionContext) -> Any:
            resource = await context.resources.stage(stream(DOM), "text/html")
            r.fake.stage_held.set()
            await gate.wait()
            listed = replace(default_observation(NAVIGATED), staged=(representation(resource),))
            return pc.ProviderResult("completed", listed)

        r.fake.observe = staged_then_held  # type: ignore[method-assign]
        observing = asyncio.ensure_future(r.observe(session_id, ("dom",)))
        await r.fake.stage_held.wait()
        observing.cancel()
        # The provider ignores the cancellation and answers once released; the observe still keeps nothing.
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await observing
        assert r.artifacts.store._live == {}
        assert r.files() == []
        assert r.artifacts.budget.used == 0


async def test_a_dom_refused_by_the_provider_also_sets_omitted(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.observation = default_observation(NAVIGATED, complete=False)
        r.fake.observation_issues = (pc.Issue("resource_limit", "the rendered DOM is larger than the DOM limit"),)
        answer = await r.observe(session_id, ("text", "dom"))
    assert answer.outcome == "partial"
    assert answer.omitted is True
    assert answer.page is not None
    assert answer.page.complete is False
    assert codes(answer) == ["resource_limit", "extraction_failed"]


async def test_a_moved_page_names_only_the_outputs_it_released(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.observation = default_observation(MOVED)
        r.stage(("text/html", stream(DOM)))
        answer = await r.observe(session_id, ("text", "dom"))
        assert r.artifacts.store._live == {}
        assert r.files() == []
    assert answer.outcome == "partial"
    assert answer.artifacts == ()
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "retrieval_failed",
            "message": "the page's address changed since it was last reported; its dom was not kept, "
            "observe again to capture them",
            "retryable": True,
        }
    ]


async def test_a_moved_page_keeps_the_recorded_refusal_of_an_output_never_published(tmp_path: Path) -> None:
    large = b"<p>" + b"x" * 1400 + b"</p>"
    async with rig(tmp_path, total_bytes=1000) as r:
        session_id = await r.open()
        r.fake.observation = default_observation(MOVED)
        r.stage(("text/html", stream(large)), ("image/png", stream(PNG)))
        answer = await r.observe(session_id)
        assert r.artifacts.store._live == {}
        assert r.files() == []
        assert r.artifacts.budget.used == 0
    assert answer.outcome == "partial"
    assert answer.omitted is True
    assert answer.artifacts == ()
    assert answer.page is not None
    assert answer.page.capture is None
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "resource_limit",
            "message": "the dom was not published: the artifact storage limit is reached; retry later",
            "retryable": True,
        },
        {
            "code": "retrieval_failed",
            "message": "the page's address changed since it was last reported; its screenshot was not kept, "
            "observe again to capture them",
            "retryable": True,
        },
    ]


async def test_an_observation_the_output_limit_refuses_keeps_no_artifacts(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(DOM)), ("image/png", stream(PNG)))
        handler = BrowserObserveHandler(r.sessions, {"max_output_bytes": 1_000_000})
        arguments = {
            "browser_session_id": session_id,
            "include": ["text", "dom", "screenshot"],
            "execution": {"max_output_bytes": 64},
        }
        invocation = Invocation(
            request_id="req_" + secrets.token_hex(8),
            tool="browser_observe",
            arguments=arguments,
            context=FETCHER,
            principal=PRINCIPAL,
        )
        outcome = await handler(invocation)
        assert len(r.fake.stage_results) == 2
        assert all(isinstance(result, pc.StagedResource) for result in r.fake.stage_results)
        assert r.artifacts.store._live == {}
        assert r.files() == []
        assert r.artifacts.budget.used == 0
    assert [(issue.code.value, issue.message) for issue in outcome.issues] == [
        ("resource_limit", "the observation does not fit the output limit even with every part removed")
    ]


@pytest.mark.gate("R-G22")
async def test_an_observation_whose_result_cannot_be_built_keeps_no_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(answer: ObserveAnswer) -> dict[str, Any]:
        raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")

    monkeypatch.setattr("grenslan.service.browser_tools.observation_result", broken)
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(DOM)), ("image/png", stream(PNG)))
        handler = BrowserObserveHandler(r.sessions, {"max_output_bytes": 1_000_000})
        invocation = Invocation(
            request_id="req_" + secrets.token_hex(8),
            tool="browser_observe",
            arguments={"browser_session_id": session_id, "include": ["text", "dom", "screenshot"]},
            context=FETCHER,
            principal=PRINCIPAL,
        )
        with pytest.raises(UnicodeEncodeError):
            await handler(invocation)
        assert all(isinstance(result, pc.StagedResource) for result in r.fake.stage_results)
        assert len(r.fake.stage_results) == 2
        assert r.artifacts.store._live == {}
        assert r.files() == []
        assert r.artifacts.budget.used == 0
        assert [record.availability for record in r.artifacts.store._expired.values()] == ["released", "released"]


# The staging itself


@dataclass
class Direct:
    artifacts: Harness
    staging: CaptureStaging


def direct(
    tmp_path: Path,
    outputs: frozenset[str] = frozenset({"dom", "screenshot"}),
    descriptions: dict[str, str] | None = None,
) -> Direct:
    artifacts = make_harness(tmp_path)
    staging = CaptureStaging(
        artifacts.store,
        call(),
        requested_url=NAVIGATED,
        final_url=NAVIGATED,
        browser_session_id="bs_direct",
        outputs=outputs,
        wall=lambda: WALL,
        descriptions=descriptions,
    )
    return Direct(artifacts, staging)


def representation(resource: pc.StagedResource) -> pc.BrowserRepresentation:
    return pc.BrowserRepresentation("html" if resource.media_type == "text/html" else "image", resource)


def test_the_output_media_types_and_metadata_are_pinned() -> None:
    assert dict(OUTPUT_MEDIA_TYPES) == {"text/html": "dom", "image/png": "screenshot"}
    assert dict(DOM_METADATA) == {
        "description": "the browser's serialization of the rendered DOM, with the open shadow roots it found as "
        "declarative shadow DOM, not the server's response body"
    }
    assert dict(SCREENSHOT_METADATA) == {"description": "a full-page screenshot of the rendered page"}


async def test_a_staged_resource_reports_the_published_size_and_digest(tmp_path: Path) -> None:
    d = direct(tmp_path)
    resource = await d.staging.stage(stream(DOM), "text/html")
    assert resource.handle.startswith("stg_")
    assert (resource.media_type, resource.size_bytes, resource.sha256) == (
        "text/html",
        len(DOM),
        hashlib.sha256(DOM).hexdigest(),
    )
    assert d.staging.capture_wire("ps_direct") is None
    artifacts, issues = d.staging.reconcile((representation(resource),))
    assert issues == (
        Issue(
            IssueCode.EXTRACTION_FAILED, "the screenshot was requested but the browser did not produce it", None, None
        ),
    )
    (artifact,) = artifacts
    assert artifact["artifact_id"] not in resource.handle
    assert d.staging.capture_wire("ps_direct") is not None


async def test_a_second_screenshot_is_refused_unread(tmp_path: Path) -> None:
    """A second ``text/html`` is a frame's DOM; a second screenshot is never accepted."""
    d = direct(tmp_path)
    await d.staging.stage(stream(PNG), "image/png")
    read: list[bytes] = []
    with pytest.raises(StagingRefused):
        await d.staging.stage(stream(PNG, read=read), "image/png")
    assert read == []
    assert len(d.artifacts.store._live) == 1


async def test_chunks_that_fail_are_reported_as_a_stopped_transfer_and_re_raised(tmp_path: Path) -> None:
    d = direct(tmp_path, frozenset({"dom"}))

    async def failing() -> AsyncIterator[bytes]:
        yield DOM[:10]
        raise OSError("the transfer broke")

    with pytest.raises(OSError, match="the transfer broke"):
        await d.staging.stage(failing(), "text/html")
    _, issues = d.staging.reconcile(())
    assert [issue.to_wire() for issue in issues] == [
        {
            "code": "extraction_failed",
            "message": "the dom was not kept: its transfer from the browser stopped",
            "retryable": False,
        }
    ]
    assert d.artifacts.store._live == {}
    assert d.artifacts.budget.used == 0


async def test_reconcile_lists_dom_before_screenshot_and_ignores_unknown_handles(tmp_path: Path) -> None:
    d = direct(tmp_path)
    screenshot = await d.staging.stage(stream(PNG), "image/png")
    dom = await d.staging.stage(stream(DOM), "text/html")
    forged = pc.StagedResource("stg_forged", "text/html", 1)
    artifacts, issues = d.staging.reconcile(
        (representation(screenshot), representation(forged), representation(dom)), provider_id=PROVIDER
    )
    assert issues == ()
    assert [artifact["media_type"] for artifact in artifacts] == ["text/html", "image/png"]
    wire = d.staging.capture_wire("ps_direct")
    assert wire is not None
    assert {artifact["capture_id"] for artifact in artifacts} == {wire["capture_id"]}


async def test_release_all_releases_every_published_artifact(tmp_path: Path) -> None:
    d = direct(tmp_path)
    await d.staging.stage(stream(DOM), "text/html")
    await d.staging.stage(stream(PNG), "image/png")
    assert len(d.artifacts.store._live) == 2
    d.staging.release_all()
    d.staging.release_all()
    assert d.artifacts.store._live == {}
    assert d.artifacts.budget.used == 0
    assert list(d.artifacts.directory.iterdir()) == []
    assert d.staging.capture_wire("ps_direct") is None


def test_staging_has_no_input_resources(tmp_path: Path) -> None:
    d = direct(tmp_path)
    with pytest.raises(PermissionError):
        d.staging.read(pc.InputResource("res_1", "text/plain", 1, "0" * 64))


async def test_a_stage_after_reconcile_is_refused_unread(tmp_path: Path) -> None:
    d = direct(tmp_path)
    d.staging.reconcile(())
    read: list[bytes] = []
    with pytest.raises(StagingRefused):
        await d.staging.stage(stream(DOM, read=read), "text/html")
    assert read == []
    assert d.artifacts.store._live == {}


@pytest.mark.gate("R-G22")
async def test_an_output_published_after_the_call_was_settled_is_released_and_refused(tmp_path: Path) -> None:
    """The call can be settled while the store publishes an output, by a close or the provider's answer; the
    output is then released, never left behind, and the stage is refused."""
    d = direct(tmp_path, frozenset({"dom"}))
    publish = d.artifacts.store.publish

    async def settled_meanwhile(*args: Any, **kwargs: Any) -> Any:
        published = await publish(*args, **kwargs)
        d.staging.release_all()
        return published

    d.artifacts.store.publish = settled_meanwhile  # type: ignore[method-assign]
    with pytest.raises(StagingRefused):
        await d.staging.stage(stream(DOM), "text/html")
    assert d.artifacts.store._live == {}
    assert d.artifacts.budget.used == 0
    assert list(d.artifacts.directory.iterdir()) == []
    _, issues = d.staging.reconcile(())
    assert [issue.code for issue in issues] == [IssueCode.EXTRACTION_FAILED]


async def test_a_stage_after_release_all_is_refused_unread(tmp_path: Path) -> None:
    d = direct(tmp_path)
    await d.staging.stage(stream(DOM), "text/html")
    d.staging.release_all()
    read: list[bytes] = []
    with pytest.raises(StagingRefused):
        await d.staging.stage(stream(PNG, read=read), "image/png")
    assert read == []
    assert d.artifacts.store._live == {}
    assert d.artifacts.budget.used == 0


@pytest.mark.gate("R-G06")
async def test_the_core_s_refusal_replaces_the_provider_s_issue_for_the_same_output(tmp_path: Path) -> None:
    large = b"<p>" + b"x" * 1400 + b"</p>"
    async with rig(tmp_path, total_bytes=1000) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(large)), ("image/png", stream(PNG)))
        r.fake.observation_issues = (pc.Issue("resource_limit", "the DOM could not be staged", outputs=("dom",)),)
        answer = await r.observe(session_id)
    assert answer.outcome == "partial"
    assert answer.omitted is True
    assert answer.page is not None
    assert answer.page.complete is False
    assert [artifact["media_type"] for artifact in answer.artifacts] == ["image/png"]
    assert [issue.to_wire() for issue in answer.issues] == [
        {
            "code": "resource_limit",
            "message": "the dom was not published: the artifact storage limit is reached; retry later",
            "retryable": True,
        }
    ]


@pytest.mark.gate("R-G06")
async def test_a_provider_issue_still_explaining_an_output_is_kept(tmp_path: Path) -> None:
    large = b"<p>" + b"x" * 1400 + b"</p>"
    async with rig(tmp_path, total_bytes=1000) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(large)))
        r.fake.observation = replace(default_observation(NAVIGATED), text=None)
        r.fake.observation_issues = (
            pc.Issue("extraction_failed", "the page could not be read", outputs=("dom", "text")),
        )
        answer = await r.observe(session_id, ("text", "dom"))
    assert [(issue.code.value, issue.message) for issue in answer.issues] == [
        ("extraction_failed", "the page could not be read"),
        ("resource_limit", "the dom was not published: the artifact storage limit is reached; retry later"),
    ]


@pytest.mark.gate("R-G06")
async def test_a_moved_page_drops_provider_issues_for_released_outputs(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.observation = default_observation(MOVED)
        r.stage(("text/html", stream(DOM)))
        r.fake.observation_issues = (pc.Issue("resource_limit", "the DOM was cut", outputs=("dom",)),)
        answer = await r.observe(session_id, ("text", "dom"))
    assert answer.artifacts == ()
    assert codes(answer) == ["retrieval_failed"]


@pytest.mark.gate("R-G06")
async def test_a_dropped_provider_issue_does_not_mark_the_answer_omitted(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.observation = default_observation(MOVED)
        r.stage(("image/png", stream(PNG)))
        clipped = "the screenshot was clipped to 100 by 100 pixels"
        r.fake.observation_issues = (pc.Issue("resource_limit", clipped, outputs=("screenshot",)),)
        answer = await r.observe(session_id, ("text", "screenshot"))
    assert codes(answer) == ["retrieval_failed"]
    assert answer.omitted is False
    assert answer.page is not None
    assert answer.page.complete is False


@pytest.mark.gate("R-G06")
async def test_a_moved_page_leaves_no_fallback_for_an_output_the_provider_explained(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.observation = default_observation(MOVED)
        r.fake.observation_issues = (pc.Issue("extraction_failed", "no screenshot", outputs=("screenshot",)),)
        answer = await r.observe(session_id, ("text", "screenshot"))
    assert [(issue.code.value, issue.message) for issue in answer.issues] == [("extraction_failed", "no screenshot")]
    assert answer.page is not None
    assert answer.page.complete is False


@pytest.mark.gate("R-G06")
async def test_a_clipped_screenshot_keeps_its_provider_issue(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("image/png", stream(PNG)))
        clipped = "the screenshot was clipped to 100 by 100 pixels"
        r.fake.observation_issues = (pc.Issue("resource_limit", clipped, outputs=("screenshot",)),)
        answer = await r.observe(session_id, ("text", "screenshot"))
    assert [artifact["media_type"] for artifact in answer.artifacts] == ["image/png"]
    assert [(issue.code.value, issue.message) for issue in answer.issues] == [("resource_limit", clipped)]


@pytest.mark.gate("R-G06")
async def test_a_provider_s_reason_for_a_stopped_transfer_replaces_the_core_s_neutral_one(tmp_path: Path) -> None:
    async def failing() -> AsyncIterator[bytes]:
        yield DOM[:10]
        raise RuntimeError("the DOM grew past the staging limit")

    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", failing()))
        reason = "the rendered DOM is larger than the DOM limit"
        r.fake.observation_issues = (pc.Issue("resource_limit", reason, outputs=("dom",)),)
        answer = await r.observe(session_id, ("text", "dom"))
        assert r.artifacts.store._live == {}
    assert answer.omitted is True
    assert answer.page is not None
    assert answer.page.complete is False
    assert [(issue.code.value, issue.message) for issue in answer.issues] == [("resource_limit", reason)]


@pytest.mark.gate("R-G06")
async def test_a_stopped_transfer_the_provider_does_not_explain_keeps_the_core_s_neutral_issue(
    tmp_path: Path,
) -> None:
    async def failing() -> AsyncIterator[bytes]:
        yield DOM[:10]
        raise RuntimeError("the transfer broke")

    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", failing()))
        answer = await r.observe(session_id, ("text", "dom"))
    assert [(issue.code.value, issue.message) for issue in answer.issues] == [
        ("extraction_failed", "the dom was not kept: its transfer from the browser stopped")
    ]


def test_png_size_reads_the_ihdr() -> None:
    assert png_size(png_image(3, 2)[:24]) == (3, 2)


def test_png_size_without_an_ihdr_is_none() -> None:
    assert png_size(PNG[:24]) is None
    assert png_size(png_image(3, 2)[:20]) is None


async def test_a_screenshot_that_is_not_a_png_is_refused_and_reported(tmp_path: Path) -> None:
    d = direct(tmp_path, frozenset({"screenshot"}))
    with pytest.raises(StagingRefused):
        await d.staging.stage(stream(b"GIF89a", b"\x00" * 64), "image/png")
    artifacts, issues = d.staging.reconcile(())
    assert artifacts == ()
    assert [issue.message for issue in issues] == [
        "the screenshot was not kept: the browser did not produce a PNG image"
    ]
    assert d.artifacts.store._live == {}
    assert d.artifacts.budget.used == 0


class _Waiting:
    """Chunks that hand out the start of a PNG and then wait forever, noting whether they were closed."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.closed = False
        self._sent = False

    def __aiter__(self) -> _Waiting:
        return self

    async def __anext__(self) -> bytes:
        if not self._sent:
            self._sent = True
            return PNG[:4]
        self.started.set()
        await asyncio.Event().wait()
        raise StopAsyncIteration

    async def aclose(self) -> None:
        self.closed = True


async def test_a_screenshot_canceled_while_its_head_is_read_closes_its_chunks(tmp_path: Path) -> None:
    d = direct(tmp_path, frozenset({"screenshot"}))
    chunks = _Waiting()
    staging = asyncio.ensure_future(d.staging.stage(chunks, "image/png"))
    await chunks.started.wait()
    staging.cancel()
    with pytest.raises(asyncio.CancelledError):
        await staging
    assert chunks.closed
    assert d.artifacts.store._live == {}


async def test_a_png_screenshot_records_its_pixel_size_in_its_description(tmp_path: Path) -> None:
    d = direct(tmp_path, frozenset({"screenshot"}))
    image = png_image(3, 2)
    resource = await d.staging.stage(stream(image[:5], image[5:30], image[30:]), "image/png")
    assert resource.sha256 == hashlib.sha256(image).hexdigest()
    (artifact,), _ = d.staging.reconcile((representation(resource),))
    assert artifact["metadata"]["description"] == "a full-page screenshot of the rendered page, 3x2 pixels"
    assert artifact["size_bytes"] == len(image)


async def test_a_given_description_replaces_the_default(tmp_path: Path) -> None:
    d = direct(tmp_path, frozenset({"screenshot"}), descriptions={"screenshot": "a viewport screenshot"})
    resource = await d.staging.stage(stream(png_image(4, 4)), "image/png")
    (artifact,), _ = d.staging.reconcile((representation(resource),))
    assert artifact["metadata"]["description"] == "a viewport screenshot, 4x4 pixels"


async def test_an_observations_dom_and_screenshot_share_one_capture(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(DOM)), ("image/png", stream(PNG)))
        answer = await r.observe(session_id)
        stored = [r.artifacts.store.capture_of(FETCHER, artifact["artifact_id"]) for artifact in answer.artifacts]
    assert answer.page is not None
    assert answer.page.capture is not None
    browser = {"browser_session_id": session_id, "page_state_id": answer.page.page_state_id}
    assert answer.page.capture["browser"] == browser
    assert len(stored) == 2
    for capture in stored:
        assert capture is not None
        assert capture["capture_id"] == answer.page.capture["capture_id"]
        assert capture["browser"] == browser


async def test_observe_capture_records_background_writes(tmp_path: Path) -> None:
    """Refused background writes are a condition of the capture the answer publishes, not an issue (TC-059)."""
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.background_writes = 2
        r.stage(("text/html", stream(DOM)))
        answer = await r.observe(session_id, ("dom",))
    assert answer.issues == ()
    assert answer.page is not None
    assert answer.page.capture is not None
    assert answer.page.capture["retrieval_conditions"] == ["background_writes_refused:2"]


async def test_an_answer_without_a_capture_drops_the_background_count(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.background_writes = 2
        answer = await r.observe(session_id, ("text",))
    assert answer.issues == ()
    assert answer.page is not None
    assert answer.page.capture is None


async def test_record_conditions_appends_each_condition_once(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(DOM)))
        answer = await r.observe(session_id, ("dom",))
        assert answer.page is not None
        assert answer.page.capture is not None
        record = r.artifacts.store._live[answer.artifacts[0]["artifact_id"]].capture
        record.record_conditions(("background_writes_refused:1",))
        record.record_conditions(("background_writes_refused:1", "redirected"))
        assert record.facts.retrieval_conditions == ("background_writes_refused:1", "redirected")


FRAME_DOM = b"<!DOCTYPE html><html><body><p>We use cookies</p></body></html>"
CONSENT = "https://consent.test/c"


async def test_observe_publishes_frame_dom_with_frame_url_metadata(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(
            ("text/html", stream(DOM)),
            ("text/html", stream(FRAME_DOM), (CONSENT, False)),
            ("text/html", stream(FRAME_DOM), (NAVIGATED, True)),
            ("image/png", stream(PNG)),
        )
        answer = await r.observe(session_id)
        files = len(r.files())
    assert answer.outcome == "completed", answer.issues
    assert answer.page is not None
    assert answer.page.capture is not None
    dom, consent, inline, screenshot = answer.artifacts
    for artifact in answer.artifacts:
        assert_valid(ARTIFACT_SCHEMA, artifact)
        assert artifact["capture_id"] == answer.page.capture["capture_id"]
    assert dom["metadata"] == dict(DOM_METADATA)
    assert consent["metadata"] == {**FRAME_DOM_METADATA, "frame_url": CONSENT, "frame_inline": False}
    assert inline["metadata"] == {**FRAME_DOM_METADATA, "frame_url": NAVIGATED, "frame_inline": True}
    assert consent["sha256"] == hashlib.sha256(FRAME_DOM).hexdigest()
    assert screenshot["media_type"] == "image/png"
    assert files == 4


def test_the_frame_dom_description_is_pinned() -> None:
    assert FRAME_DOM_METADATA == {
        "description": "the browser's serialization of a frame's rendered DOM, not the server's response body"
    }
    assert MAX_FRAME_DOMS == 16


@pytest.mark.parametrize("frame_url", ["javascript:alert(1)", "https://consent.test/" + "x" * 2048, ""])
async def test_a_frame_dom_without_a_usable_address_is_not_kept(tmp_path: Path, frame_url: str) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(DOM)), ("text/html", stream(FRAME_DOM), (frame_url, False)))
        answer = await r.observe(session_id, ("text", "dom"))
        files = len(r.files())
    assert [artifact["metadata"] for artifact in answer.artifacts] == [dict(DOM_METADATA)]
    assert files == 1


async def test_a_frame_dom_the_provider_does_not_list_as_a_frame_is_not_kept(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.list_staged = False
        r.stage(("text/html", stream(DOM)), ("text/html", stream(FRAME_DOM), (CONSENT, False)))
        answer = await r.observe(session_id, ("text", "dom"))
        files = len(r.files())
    assert answer.artifacts == ()
    assert files == 0


async def test_frame_doms_beyond_the_limit_are_refused_unread(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        read: list[bytes] = []
        r.stage(
            ("text/html", stream(DOM)),
            *[("text/html", stream(FRAME_DOM), (f"{CONSENT}{index}", False)) for index in range(MAX_FRAME_DOMS)],
            ("text/html", stream(b"<p>one too many</p>", read=read), (CONSENT, False)),
        )
        answer = await r.observe(session_id, ("text", "dom"))
    assert len(answer.artifacts) == 1 + MAX_FRAME_DOMS
    assert isinstance(r.fake.stage_results[-1], StagingRefused)
    assert read == []


async def test_a_frame_dom_without_the_page_s_dom_is_not_taken_for_it(tmp_path: Path) -> None:
    """A frame's DOM is only ever staged after the page's own; one staged alone is listed as a frame, so the
    page's DOM is reported missing and the frame's is not kept as the page's."""
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.stage(("text/html", stream(FRAME_DOM), (CONSENT, False)))
        answer = await r.observe(session_id, ("text", "dom"))
        files = len(r.files())
    assert answer.artifacts == ()
    assert files == 0
    assert codes(answer) == ["extraction_failed"]


async def test_observe_capture_records_frames_not_loaded(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id = await r.open()
        r.fake.observation = replace(default_observation(NAVIGATED), frames_not_loaded=2)
        r.stage(("text/html", stream(DOM)))
        answer = await r.observe(session_id, ("text", "dom"))
    assert answer.outcome == "completed", answer.issues
    assert answer.page is not None
    assert answer.page.capture is not None
    assert answer.page.capture["retrieval_conditions"] == ["frames_not_loaded:2"]
