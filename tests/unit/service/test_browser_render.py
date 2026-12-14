"""One-shot browser renders for ``web_open`` in the core's session store (TC-061, TC-062, TC-063).

A render opens a transient session that counts against the browser session
limits but that no browser tool can address, navigates it, captures the
rendered DOM (and a screenshot when asked) as originals of one browser
capture, and closes the session before it answers, whatever ends the render.
A page that presents a bot-detection challenge is never published: the render
either waits for the check to clear itself or refuses the page, and the
capture records which.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import secrets
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from artifact_support import CAPTURE_SCHEMA, Harness, assert_valid, make_harness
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

from grenslan.contracts.envelope import IssueCode
from grenslan.network.backend import system_resolver
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval import status
from grenslan.retrieval.holds import ORIGIN_HOLD_MESSAGE, OriginHolds
from grenslan.search.cursors import Owner
from grenslan.service import browser_sessions
from grenslan.service.artifacts import ARTIFACT_TOOL
from grenslan.service.browser_capture import DOM_METADATA, FRAME_DOM_METADATA
from grenslan.service.browser_observation import FrameView
from grenslan.service.browser_sessions import (
    BrowserLimits,
    BrowserSessionStore,
    NavigationRequest,
    ObserveRequest,
    RenderAnswer,
    RenderWants,
)
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import CancelReason, InvocationBudget
from grenslan.service.profiles import RENDER_PERMISSION

URL = "https://example.test/start"
CALLER = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
SAME_APPLICATION = InvocationContext("app-a", "user-2", "agent-1", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
PRINCIPAL = "principal-a"
PAGE = b"<!DOCTYPE html><html><head><title>Rendered</title></head><body><p id='made'>Made by script</p></body></html>"
CHALLENGE = (
    b"<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
    b"<body><div id='cf-challenge-running'>Checking your browser</div></body></html>"
)
PNG = png_image(4, 3)
ALLOWANCE = 1_000_000


class RenderingBrowser(FakeBrowser):
    """A fake browser whose successive observations show ``pages`` in turn, the last one repeated.

    Each page is a (DOM, text) pair; an observation stages the DOM when it asks for ``dom`` and ``PNG`` when it
    asks for ``screenshot``, unless ``stage_dom`` is off. ``navigate_result`` replaces every navigation's answer.
    With ``download`` set, a navigation's target is served as that file: it is staged as a download and the answer
    has no page. ``after_observe`` runs after each observation has staged its outputs. ``navigate_issues`` are
    added to every navigation's answer, which is then partial. ``undetermined`` sets every observation's
    ``shadow_roots_undetermined``. ``statuses``, while it lasts, gives each navigation in turn its ``http_status``.
    ``navigated_at`` records when each navigation started.
    """

    def __init__(self) -> None:
        super().__init__()
        self.pages: list[tuple[bytes, str]] = [(PAGE, "Made by script")]
        self.navigate_result: pc.ProviderResult[pc.BrowserPage] | None = None
        self.stage_dom = True
        self.download: bytes | None = None
        self.after_observe: Callable[[], None] | None = None
        self.navigate_issues: tuple[pc.Issue, ...] = ()
        self.undetermined = False
        self.statuses: list[int | None] = []
        self.navigated_at: list[float] = []
        # Each observation in turn reports this many refused background writes (TC-059); none once it runs out.
        self.background: list[int] = []
        # Every observation's content frames, as (URL, inline, DOM, text): each frame's DOM is staged after the
        # page's own when the DOM is staged.
        self.frames: list[tuple[str, bool, bytes, str]] = []
        # Each observation in turn reports this many content frames that did not load; none once it runs out.
        self.not_loaded: list[int] = []

    async def navigate(
        self, request: pc.Navigation, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.BrowserPage]:
        self.navigated_at.append(time.monotonic())
        if self.download is not None:
            self.navigations.append((request, context))
            resources = context.resources
            assert isinstance(resources, pc.DownloadAccess)
            staged = await resources.stage_download(
                _stream(self.download),
                media_type="application/pdf",
                requested_url=request.url,
                final_url=request.url,
                generated_by_page=False,
                filename="report.pdf",
            )
            download = pc.BrowserDownload(request.url, request.url, "2026-12-02T10:00:00Z", staged, True)
            page = pc.BrowserPage(
                request.session, "", "about:blank", "2026-12-02T10:00:00Z", True, downloads=(download,)
            )
            return pc.ProviderResult("completed", page)
        if self.statuses:
            self.http_status = self.statuses.pop(0)
        answer = await super().navigate(request, context)
        if self.navigate_result is not None:
            return self.navigate_result
        if self.navigate_issues:
            return pc.ProviderResult("partial", answer.value, (*answer.issues, *self.navigate_issues))
        return answer

    async def observe(
        self, request: pc.ObservationRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.Observation]:
        dom, text = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
        outputs: list[StagedOutput] = []
        if "dom" in request.include and self.stage_dom:
            outputs.append(("text/html", _stream(dom)))
            outputs.extend(
                ("text/html", _stream(frame_dom), (frame_url, inline))
                for frame_url, inline, frame_dom, _ in self.frames
            )
        if "screenshot" in request.include:
            outputs.append(("image/png", _stream(PNG)))
        self.stage_outputs = outputs
        url = self.page_urls.get(request.session, URL)
        base = default_observation(url, self.page_title)
        page = replace(base.page, background_writes_refused=self.background.pop(0) if self.background else 0)
        self.observation = pc.Observation(
            page=page,
            text=text,
            shadow_roots_undetermined=self.undetermined,
            frames=tuple(
                pc.FrameContent(frame_url, inline, frame_text) for frame_url, inline, _, frame_text in self.frames
            ),
            frames_not_loaded=self.not_loaded.pop(0) if self.not_loaded else 0,
        )
        answer = await super().observe(request, context)
        if self.after_observe is not None:
            self.after_observe()
        return answer


async def _stream(data: bytes) -> AsyncIterator[bytes]:
    yield data[: len(data) // 2]
    yield data[len(data) // 2 :]


@dataclass
class Rig:
    fake: RenderingBrowser
    sessions: BrowserSessionStore
    artifacts: Harness

    async def render(
        self,
        *,
        wants: RenderWants | None = None,
        challenge_wait_ms: int | None = None,
        budget: InvocationBudget | None = None,
        invocation: Invocation | None = None,
        url: str = URL,
        conditions: tuple[str, ...] = (),
        challenge_seen: bool = False,
        origin_gate: pc.OriginGate | None = None,
    ) -> RenderAnswer:
        return await self.sessions.render(
            invocation or call(),
            PROVIDER,
            url,
            wants=wants or RenderWants(),
            challenge_wait_ms=challenge_wait_ms,
            budget=budget or allowance(),
            conditions=conditions,
            challenge_seen=challenge_seen,
            origin_gate=origin_gate,
        )

    def nothing_published(self) -> None:
        store = self.artifacts.store
        assert store._live == {}
        assert self.artifacts.budget.used == 0

    def nothing_open(self) -> None:
        """Every session the provider opened was closed, and the store holds no session, open or ended."""
        assert sorted(self.fake.closed) == sorted(self.fake.handles)
        assert self.sessions._live == {}
        assert self.sessions._ended == {}


def call(context: InvocationContext = CALLER, tool: str = "web_open") -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8), tool=tool, arguments={}, context=context, principal=PRINCIPAL
    )


def allowance(download_bytes: int = ALLOWANCE, seconds: float = 30.0) -> InvocationBudget:
    return InvocationBudget(deadline=time.monotonic() + seconds, download_bytes=download_bytes, output_bytes=1)


def codes(answer: RenderAnswer) -> list[str]:
    return [issue.code.value for issue in answer.issues]


@dataclass
class Grants:
    """A ``Reach`` granting every context the tools and permissions in ``granted``."""

    granted: set[str] = field(default_factory=lambda: {"web_open", RENDER_PERMISSION})
    callbacks: list[Callable[[], None]] = field(default_factory=list)

    def still_reaches(self, principal: object, owner: Owner, tool: str) -> bool:
        return tool in self.granted

    def on_replace(self, callback: Callable[[], None]) -> None:
        self.callbacks.append(callback)

    def revoke(self, tool: str) -> None:
        self.granted.discard(tool)
        for callback in self.callbacks:
            callback()


@contextlib.asynccontextmanager
async def rig(
    tmp_path: Path, *, per_application: int | None = None, reach: Grants | None = None, max_retries: int | None = None
) -> AsyncIterator[Rig]:
    fake = RenderingBrowser()
    data = browser_config({PROVIDER: browser_settings()})
    if max_retries is not None:
        data["providers"][PROVIDER]["limits"]["max_retries"] = max_retries
    config = validated(data, fake)
    providers = await ProviderSet.start(config, registry(fake), resolver=system_resolver)
    artifacts = make_harness(tmp_path)
    limits = {PROVIDER: BrowserLimits(8, per_application, None, LIFETIME_MS, default_profile=PROFILE)}
    sessions = BrowserSessionStore(providers, limits, reach=reach, artifacts=artifacts.store, wall=lambda: WALL)
    try:
        yield Rig(fake, sessions, artifacts)
    finally:
        try:
            await sessions.shutdown()
            await artifacts.store.shutdown(drain_seconds=0)
        finally:
            await providers.shutdown()


@pytest.fixture(autouse=True)
def quick_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_sessions, "CHALLENGE_POLL_SECONDS", 0.01)


async def until(condition: Any, seconds: float = 2.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition did not hold in time"
        await asyncio.sleep(0.005)


async def test_render_closes_session_on_success_failure_and_cancel(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        done = await r.render()
        assert done.outcome == "completed", done.issues
        assert len(r.fake.handles) == 1
        r.nothing_open()

        r.fake.navigate_result = pc.ProviderResult(
            "failed", None, (pc.Issue("retrieval_failed", "the fake page did not load"),)
        )
        failed = await r.render()
        assert failed.outcome == "failed"
        assert codes(failed) == ["retrieval_failed"]
        assert failed.capture is None
        assert len(r.fake.handles) == 2
        r.nothing_open()
        r.fake.navigate_result = None

        # The invocation is canceled while the provider navigates: the render answers canceled.
        r.fake.navigate_gate = asyncio.Event()
        r.fake.honor_cancellation = True
        invocation = call()
        task = asyncio.ensure_future(r.render(invocation=invocation))
        await until(lambda: len(r.fake.navigations) == 3)
        invocation.cancellation.cancel(CancelReason.CANCELED)
        stopped = await task
        assert stopped.outcome == "cancelled"
        assert codes(stopped) == ["cancelled"]
        r.nothing_open()

        # The task itself is canceled while the provider navigates: the session is still closed.
        task = asyncio.ensure_future(r.render())
        await until(lambda: len(r.fake.navigations) == 4)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        r.nothing_open()
        # Only the completed render's DOM is kept.
        assert len(r.artifacts.store._live) == 1


async def test_render_task_canceled_while_closing_still_closes(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.close_gate = asyncio.Event()
        task = asyncio.ensure_future(r.render())
        await until(lambda: len(r.fake.closed) == 1)
        task.cancel()
        await asyncio.sleep(0.01)
        assert not task.done()
        r.fake.close_gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        r.nothing_open()
        # The answer was never delivered, so nothing it published is kept.
        r.nothing_published()


async def test_render_session_not_addressable_by_browser_tools(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.navigate_gate = asyncio.Event()
        task = asyncio.ensure_future(r.render())
        await until(lambda: len(r.fake.navigations) == 1)
        (session_id,) = r.sessions._live
        tool = call(tool="browser_observe")
        observed = await r.sessions.observe(tool, session_id, ObserveRequest(("text",), 100))
        assert [issue.code for issue in observed.issues] == [IssueCode.NOT_FOUND]
        navigated = await r.sessions.navigate(tool, session_id, NavigationRequest(URL, "load", None))
        assert [issue.code for issue in navigated.issues] == [IssueCode.NOT_FOUND]
        assert r.sessions.provider_of(tool, session_id) is None
        closed = await r.sessions.close(tool, session_id)
        assert [issue.code for issue in closed.issues] == [IssueCode.NOT_FOUND]
        r.fake.navigate_gate.set()
        answer = await task
        assert answer.outcome == "completed", answer.issues
        assert answer.capture is not None
        assert answer.capture["browser"]["browser_session_id"] == session_id
        after = await r.sessions.observe(tool, session_id, ObserveRequest(("text",), 100))
        assert [issue.code for issue in after.issues] == [IssueCode.NOT_FOUND]
        r.nothing_open()


async def test_render_counts_against_session_limit(tmp_path: Path) -> None:
    async with rig(tmp_path, per_application=1) as r:
        created = await r.sessions.create(
            call(SAME_APPLICATION, "browser_session_create"),
            PROVIDER,
            pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, transient=False),
        )
        assert created.session is not None
        refused = await r.render()
        assert refused.outcome == "failed"
        assert codes(refused) == ["resource_limit"]
        assert r.fake.navigations == []
        await r.sessions.close(call(SAME_APPLICATION, "browser_session_close"), created.session.session_id)

        # A render in progress holds the application's one slot.
        r.fake.navigate_gate = asyncio.Event()
        task = asyncio.ensure_future(r.render())
        await until(lambda: len(r.fake.navigations) == 1)
        blocked = await r.sessions.create(
            call(SAME_APPLICATION, "browser_session_create"),
            PROVIDER,
            pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, transient=False),
        )
        assert [issue.code for issue in blocked.issues] == [IssueCode.RESOURCE_LIMIT]
        r.fake.navigate_gate.set()
        assert (await task).outcome == "completed"
        assert r.fake.created[-1][0].transient is True
        assert r.fake.created[-1][0].profile == PROFILE


async def test_render_capture_carries_transient_session_and_page_state(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        answer = await r.render(wants=RenderWants(screenshot=True), conditions=("auto_escalated:script_shell",))
        assert answer.outcome == "completed", answer.issues
        capture = answer.capture
        assert capture is not None
        assert_valid(CAPTURE_SCHEMA, capture)
        assert capture["method"] == "browser"
        assert capture["cache_status"] == "live"
        assert capture["requested_url"] == URL
        assert capture["final_url"] == URL
        assert capture["captured_at"]
        assert capture["browser"]["browser_session_id"].startswith("bs_")
        assert capture["browser"]["page_state_id"].startswith("ps_")
        assert capture["retrieval_conditions"] == ["auto_escalated:script_shell"]
        assert answer.conditions == ("auto_escalated:script_shell",)
        assert [artifact["media_type"] for artifact in answer.artifacts] == ["text/html", "image/png"]
        for artifact in answer.artifacts:
            assert artifact["capture_id"] == capture["capture_id"]
            assert artifact["representation"] == "original"
            stored = r.artifacts.store.capture_of(CALLER, artifact["artifact_id"])
            assert stored == {**capture, "media_type": artifact["media_type"]}
        assert answer.artifacts[0]["sha256"] == hashlib.sha256(PAGE).hexdigest()
        assert answer.artifacts[1]["sha256"] == hashlib.sha256(PNG).hexdigest()
        assert answer.text is None


async def test_render_records_a_redirect(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        moved = "https://example.test/moved"
        navigate = r.fake.navigate

        async def redirected(
            request: pc.Navigation, context: pc.ProviderExecutionContext
        ) -> pc.ProviderResult[pc.BrowserPage]:
            await navigate(request, context)
            r.fake.page_urls[request.session] = moved
            page = pc.BrowserPage(request.session, "provider.page.1", moved, "2026-12-02T10:00:00Z", True)
            return pc.ProviderResult("completed", page)

        r.fake.navigate = redirected  # type: ignore[method-assign]
        answer = await r.render()
        assert answer.capture is not None
        assert answer.capture["requested_url"] == URL
        assert answer.capture["final_url"] == moved
        assert answer.conditions == ("redirected",)
        assert answer.capture["retrieval_conditions"] == ["redirected"]


async def test_render_text_bounded_by_text_chars(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        answer = await r.render(wants=RenderWants(text_chars=4))
        assert answer.text == "Made"
        assert answer.text_cut is True
        assert answer.outcome == "partial"
        assert codes(answer) == ["resource_limit"]
        request, _ = r.fake.observations[-1]
        assert "text" in request.include
        # The provider is asked for one character more, so a cut is seen.
        assert request.max_chars == 5

        whole = await r.render(wants=RenderWants(text_chars=100))
        assert whole.text == "Made by script"
        assert whole.text_cut is False
        assert whole.outcome == "completed", whole.issues


async def test_render_charges_captured_bytes_to_budget(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        budget = allowance()
        answer = await r.render(wants=RenderWants(screenshot=True), budget=budget)
        assert answer.outcome == "completed", answer.issues
        assert budget.remaining_download == ALLOWANCE - len(PAGE) - len(PNG)

    (tmp_path / "short").mkdir()
    async with rig(tmp_path / "short") as r:
        short = allowance(len(PAGE) + len(PNG) - 1)
        answer = await r.render(wants=RenderWants(screenshot=True), budget=short)
        assert answer.outcome == "failed"
        assert codes(answer) == ["resource_limit"]
        assert answer.artifacts == ()
        assert short.remaining_download == len(PAGE) + len(PNG) - 1
        r.nothing_published()
        r.nothing_open()

    (tmp_path / "spent").mkdir()
    async with rig(tmp_path / "spent") as r:
        spent = allowance(0)
        answer = await r.render(budget=spent)
        assert codes(answer) == ["resource_limit"]
        assert r.fake.created == []


async def test_render_challenge_refused_publishes_nothing(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.pages = [(CHALLENGE, "Checking your browser")]
        budget = allowance()
        answer = await r.render(wants=RenderWants(text_chars=100, screenshot=True), budget=budget)
        assert answer.outcome == "failed"
        assert codes(answer) == ["access_restricted"]
        assert answer.conditions == ("challenge_encountered", "challenge_not_cleared")
        assert answer.artifacts == ()
        assert answer.text is None
        capture = answer.capture
        assert capture is not None
        assert_valid(CAPTURE_SCHEMA, capture)
        assert capture["method"] == "browser"
        assert capture["cache_status"] == "live"
        assert capture["requested_url"] == URL
        assert capture["final_url"] == URL
        assert capture["retrieval_conditions"] == ["challenge_encountered", "challenge_not_cleared"]
        assert capture["browser"]["browser_session_id"].startswith("bs_")
        assert capture["browser"]["page_state_id"].startswith("ps_")
        assert budget.remaining_download == ALLOWANCE
        # Refused at once: the page was observed only once.
        assert len(r.fake.observations) == 1
        r.nothing_published()
        r.nothing_open()


async def test_full_challenge_wait_is_access_restricted(tmp_path: Path) -> None:
    """A challenge still shown when the whole wait has run, well before the deadline, is refused."""
    async with rig(tmp_path) as r:
        r.fake.pages = [(CHALLENGE, "Checking your browser")]
        started = time.monotonic()
        answer = await r.render(challenge_wait_ms=100)
        assert time.monotonic() - started >= 0.1
        assert answer.outcome == "failed"
        assert [(issue.code.value, issue.message, issue.retryable) for issue in answer.issues] == [
            ("access_restricted", "the page presented an access challenge that did not clear within the wait", False)
        ]
        assert answer.conditions == ("challenge_encountered", "challenge_not_cleared")
        assert answer.capture is not None
        assert answer.artifacts == ()
        assert len(r.fake.observations) > 1
        r.nothing_published()
        r.nothing_open()


async def test_deadline_cut_challenge_wait_is_timeout(tmp_path: Path) -> None:
    """The call's deadline ends the wait before the challenge wait has run: the item times out, retryably (TC-063)."""
    async with rig(tmp_path) as r:
        r.fake.pages = [(CHALLENGE, "Checking your browser")]
        started = time.monotonic()
        answer = await r.render(challenge_wait_ms=60_000, budget=allowance(seconds=0.3))
        assert time.monotonic() - started < 5
        assert answer.outcome == "failed"
        assert [(issue.code.value, issue.message, issue.retryable) for issue in answer.issues] == [
            ("timeout", "the call's deadline ended the wait for the access challenge to clear", True)
        ]
        assert answer.conditions == ("challenge_encountered", "challenge_not_cleared")
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == ["challenge_encountered", "challenge_not_cleared"]
        assert answer.artifacts == ()
        r.nothing_published()
        r.nothing_open()


async def test_render_challenge_cleared_within_wait(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.pages = [
            (CHALLENGE, "Checking your browser"),
            (CHALLENGE, "Checking your browser"),
            (PAGE, "Made by script"),
        ]
        budget = allowance()
        answer = await r.render(wants=RenderWants(text_chars=100), challenge_wait_ms=5_000, budget=budget)
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ("challenge_encountered", "challenge_cleared")
        assert answer.text == "Made by script"
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == ["challenge_encountered", "challenge_cleared"]
        (dom,) = answer.artifacts
        assert dom["sha256"] == hashlib.sha256(PAGE).hexdigest()
        # Only the page shown after clearing is charged and published.
        assert budget.remaining_download == ALLOWANCE - len(PAGE)
        assert len(r.artifacts.store._live) == 1
        # Observed in full, then for the DOM only while the challenge lasts, then in full once it cleared.
        includes = [request.include for request, _ in r.fake.observations]
        assert includes == [("dom", "text"), ("dom",), ("dom",), ("dom", "text")]
        r.nothing_open()


async def test_render_refuses_a_url_that_is_not_http(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        answer = await r.render(url="file:///etc/passwd")
        assert codes(answer) == ["invalid_request"]
        assert r.fake.created == []


async def test_render_without_a_dom_delivers_nothing(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.stage_dom = False
        answer = await r.render(wants=RenderWants(text_chars=100, screenshot=True))
        assert answer.outcome == "failed"
        assert codes(answer) == ["extraction_failed"]
        assert answer.text is None
        assert answer.capture is None
        r.nothing_published()
        r.nothing_open()


async def test_render_rechecks_the_full_observation_after_a_challenge_clears(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.pages = [
            (CHALLENGE, "Checking your browser"),
            (PAGE, "Made by script"),
            (CHALLENGE, "Checking your browser"),
            (PAGE, "Made by script"),
            (PAGE, "Made by script"),
        ]
        answer = await r.render(wants=RenderWants(screenshot=True), challenge_wait_ms=5_000)
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ("challenge_encountered", "challenge_cleared")
        includes = [request.include for request, _ in r.fake.observations]
        assert includes == [
            ("dom", "screenshot"),
            ("dom",),
            ("dom", "screenshot"),
            ("dom",),
            ("dom", "screenshot"),
        ]
        assert answer.artifacts[0]["sha256"] == hashlib.sha256(PAGE).hexdigest()
        r.nothing_open()


async def test_challenge_detection_does_not_block_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DOM detection waits, in its own thread, for a task on the event loop; on the loop itself it would never see
    it. The document response's few headers are checked without a DOM and need no thread."""
    started, released = threading.Event(), threading.Event()

    def detect(headers: object, body: bytes | None, *, limit: int) -> tuple[str, ...]:
        if body is None:
            return ()
        started.set()
        return () if released.wait(timeout=2) else ("blocked",)

    async def release() -> None:
        while not started.is_set():
            await asyncio.sleep(0.001)
        released.set()

    monkeypatch.setattr(browser_sessions, "detect_challenge", detect)
    async with rig(tmp_path) as r:
        releasing = asyncio.ensure_future(release())
        answer = await r.render()
        await releasing
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ()


async def test_render_records_a_challenge_seen_before_the_render(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        cleared = await r.render(challenge_seen=True, conditions=("auto_escalated:challenge",))
        assert cleared.outcome == "completed", cleared.issues
        assert cleared.conditions == ("auto_escalated:challenge", "challenge_encountered", "challenge_cleared")
        assert cleared.capture is not None
        assert cleared.capture["retrieval_conditions"] == list(cleared.conditions)

        # Seen before and again in the browser: recorded once.
        r.fake.pages = [(CHALLENGE, "Checking your browser"), (PAGE, "Made by script")]
        again = await r.render(challenge_seen=True, challenge_wait_ms=5_000)
        assert again.conditions == ("challenge_encountered", "challenge_cleared")

        r.fake.pages = [(CHALLENGE, "Checking your browser")]
        refused = await r.render(challenge_seen=True)
        assert codes(refused) == ["access_restricted"]
        assert refused.conditions == ("challenge_encountered", "challenge_not_cleared")
        assert refused.capture is not None
        assert refused.capture["retrieval_conditions"] == ["challenge_encountered", "challenge_not_cleared"]

        # A render that fails before observing anything still records the challenge seen before it.
        r.fake.navigate_result = pc.ProviderResult(
            "failed", None, (pc.Issue("retrieval_failed", "the fake page did not load"),)
        )
        failed = await r.render(challenge_seen=True)
        assert failed.capture is None
        assert failed.conditions == ("challenge_encountered", "challenge_not_cleared")
        r.nothing_open()


@pytest.mark.parametrize("condition", ["challenge_encountered", "challenge_cleared", "challenge_not_cleared"])
async def test_render_refuses_challenge_conditions_from_the_caller(tmp_path: Path, condition: str) -> None:
    async with rig(tmp_path) as r:
        with pytest.raises(ValueError, match="challenge"):
            await r.render(conditions=("auto_escalated:challenge", condition))
        assert r.fake.created == []


async def test_render_download_charges_the_shared_budget(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.download = b"%PDF-" + bytes(1000)
        budget = allowance()
        answer = await r.render(budget=budget)
        assert codes(answer) == ["retrieval_failed"]
        assert budget.remaining_download == ALLOWANCE - len(r.fake.download)
        _, context = r.fake.navigations[-1]
        assert context.limits.max_download_bytes <= ALLOWANCE
        r.nothing_published()
        r.nothing_open()

        # A download larger than what remains of the call's allowance is not kept, and nothing more is charged.
        short = allowance(500)
        refused = await r.render(budget=short)
        assert refused.outcome == "failed"
        assert short.remaining_download == 500
        _, context = r.fake.navigations[-1]
        assert context.limits.max_download_bytes == 500
        r.nothing_published()


async def test_render_ends_when_browser_render_is_revoked(tmp_path: Path) -> None:
    grants = Grants()
    async with rig(tmp_path, reach=grants) as r:
        r.fake.navigate_gate = asyncio.Event()
        task = asyncio.ensure_future(r.render())
        await until(lambda: len(r.fake.navigations) == 1)
        grants.revoke(RENDER_PERMISSION)
        r.fake.navigate_gate.set()
        answer = await task
        assert answer.outcome == "failed"
        assert codes(answer) == ["unauthorized"]
        r.nothing_published()
        assert r.fake.closed == r.fake.handles
        assert r.sessions._live == {}


async def test_render_screenshot_only_charges_only_the_screenshot(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        budget = allowance(len(PNG))
        answer = await r.render(wants=RenderWants(dom=False, screenshot=True), budget=budget)
        assert answer.outcome == "completed", answer.issues
        assert [artifact["media_type"] for artifact in answer.artifacts] == ["image/png"]
        assert budget.remaining_download == 0


async def test_render_canceled_during_challenge_wait_closes_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(browser_sessions, "CHALLENGE_POLL_SECONDS", 30.0)
    async with rig(tmp_path, per_application=1) as r:
        r.fake.pages = [(CHALLENGE, "Checking your browser")]
        invocation = call()
        task = asyncio.ensure_future(r.render(invocation=invocation, challenge_wait_ms=60_000))
        await until(lambda: len(r.fake.observations) == 1)
        await asyncio.sleep(0.05)
        invocation.cancellation.cancel(CancelReason.CANCELED)
        answer = await asyncio.wait_for(task, 5)
        assert answer.outcome == "cancelled"
        assert codes(answer) == ["cancelled"]
        assert answer.conditions == ("challenge_encountered", "challenge_not_cleared")
        r.nothing_published()
        r.nothing_open()

        # The task itself canceled while it waits: the session is closed as well.
        task = asyncio.ensure_future(r.render(challenge_wait_ms=60_000))
        await until(lambda: len(r.fake.observations) == 2)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        r.nothing_open()

        # The application's one slot is free again.
        r.fake.pages = [(PAGE, "Made by script")]
        assert (await r.render()).outcome == "completed"


async def test_render_allowance_drained_before_publishing_publishes_nothing(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        budget = allowance()
        r.fake.after_observe = lambda: budget.charge_download(budget.remaining_download - 1)
        answer = await r.render(budget=budget)
        assert answer.outcome == "failed"
        assert codes(answer) == ["resource_limit"]
        assert answer.artifacts == ()
        assert budget.remaining_download == 1
        r.nothing_published()
        r.nothing_open()


SLOW_READINESS = pc.Issue("timeout", "the page did not become ready before the deadline")


@pytest.mark.parametrize("status", [403, 503])
async def test_cleared_challenge_drops_the_status_issue_by_identity(tmp_path: Path, status: int) -> None:
    """The navigation's status was the challenge page's, so once the challenge clears the issue the core built for
    it is not the captured page's; the navigation's other issues stay."""
    async with rig(tmp_path) as r:
        r.fake.http_status = status
        r.fake.navigate_issues = (SLOW_READINESS,)
        r.fake.pages = [(CHALLENGE, "Checking your browser"), (PAGE, "Made by script")]
        answer = await r.render(challenge_wait_ms=5_000)
        assert answer.conditions == ("challenge_encountered", "challenge_cleared")
        assert [(issue.code.value, issue.message) for issue in answer.issues] == [
            (SLOW_READINESS.code, SLOW_READINESS.message)
        ]
        assert answer.outcome == "partial"
        r.nothing_open()


async def test_unrelated_issue_with_status_like_words_is_kept(tmp_path: Path) -> None:
    """Only the issue the core built from the status is dropped: a provider issue worded like a status issue is not
    the status's, so it stays when a challenge clears."""
    worded = pc.Issue("retrieval_failed", "the page answered HTTP 503")
    async with rig(tmp_path) as r:
        r.fake.http_status = 403
        r.fake.navigate_issues = (worded,)
        r.fake.pages = [(CHALLENGE, "Checking your browser"), (PAGE, "Made by script")]
        answer = await r.render(challenge_wait_ms=5_000)
        assert answer.conditions == ("challenge_encountered", "challenge_cleared")
        assert [(issue.code.value, issue.message) for issue in answer.issues] == [(worded.code, worded.message)]
        assert answer.outcome == "partial"
        r.nothing_open()


async def test_a_provider_issue_equal_to_the_status_issue_is_kept_when_a_challenge_clears(tmp_path: Path) -> None:
    """The core drops its own status issue by identity, not by equality: a provider issue equal to it in every field
    is the provider's, so exactly one copy remains once the challenge clears."""
    same = pc.Issue("access_restricted", "the page answered HTTP 403, which restricts access")
    async with rig(tmp_path) as r:
        r.fake.http_status = 403
        r.fake.navigate_issues = (same,)
        r.fake.pages = [(CHALLENGE, "Checking your browser"), (PAGE, "Made by script")]
        answer = await r.render(challenge_wait_ms=5_000)
        assert answer.conditions == ("challenge_encountered", "challenge_cleared")
        assert [issue.to_wire() for issue in answer.issues] == [
            {
                "code": "access_restricted",
                "message": "the page answered HTTP 403, which restricts access",
                "retryable": False,
                "provider": PROVIDER,
            }
        ]
        assert answer.outcome == "partial"
        r.nothing_open()


@pytest.mark.parametrize("status", [403, 503])
async def test_a_challenge_that_does_not_clear_is_answered_by_the_challenge_alone(tmp_path: Path, status: int) -> None:
    """A challenge that does not clear is the item's only issue, whatever status served it."""
    async with rig(tmp_path) as r:
        r.fake.http_status = status
        r.fake.pages = [(CHALLENGE, "Checking your browser")]
        answer = await r.render(challenge_wait_ms=50)
        assert answer.outcome == "failed"
        assert answer.conditions == ("challenge_encountered", "challenge_not_cleared")
        assert [(issue.code.value, issue.message) for issue in answer.issues] == [
            ("access_restricted", "the page presented an access challenge that did not clear within the wait")
        ]
        r.nothing_published()
        r.nothing_open()


async def test_a_status_issue_stays_when_the_browser_saw_no_challenge(tmp_path: Path) -> None:
    """A challenge seen only in the HTTP response does not make the browser's own page a challenge: the page the
    browser captured answered with the status, so its issue stays."""
    async with rig(tmp_path) as r:
        r.fake.http_status = 403
        answer = await r.render(challenge_seen=True)
        assert answer.conditions == ("challenge_encountered", "challenge_cleared")
        assert [(issue.code.value, issue.message) for issue in answer.issues] == [
            ("access_restricted", "the page answered HTTP 403, which restricts access")
        ]
        r.nothing_open()


@pytest.mark.parametrize(
    ("status", "retry_after_ms", "expected"),
    [
        (404, None, ("retrieval_failed", "the page answered HTTP 404", False, None)),
        (401, None, ("unauthorized", "the page answered HTTP 401, which restricts access", False, None)),
        (429, 60_000, ("rate_limited", "the source is limiting the rate of requests", True, 60_000)),
    ],
)
async def test_a_render_carries_the_status_issue_the_core_builds(
    tmp_path: Path, status: int, retry_after_ms: int | None, expected: tuple[str, str, bool, int | None]
) -> None:
    """The rendered page is kept and the item is partial with the issue its status maps to (TC-062). A 429 whose
    Retry-After is longer than the remaining deadline is not reloaded, and its issue carries the Retry-After."""
    async with rig(tmp_path) as r:
        r.fake.http_status = status
        r.fake.retry_after_ms = retry_after_ms
        answer = await r.render()
        assert answer.outcome == "partial"
        assert answer.artifacts
        assert len(r.fake.navigations) == 1
        assert answer.conditions == ()
        assert [
            (issue.code.value, issue.message, issue.retryable, issue.retry_after_ms) for issue in answer.issues
        ] == [expected]
        r.nothing_open()


UNREAD_FRAMES = pc.Issue("unsupported_capability", "content in frames was not observed: https://consent.example")
ERROR_PAGE = b"<!DOCTYPE html><html><head><title>Unavailable</title></head><body><p>Try later</p></body></html>"


async def test_clean_render_is_completed_with_shadow_condition(tmp_path: Path) -> None:
    """Undetermined closed shadow roots are a capture condition of a render, not an issue (TC-062, PC-067)."""
    async with rig(tmp_path) as r:
        r.fake.undetermined = True
        answer = await r.render(conditions=("auto_escalated:script_shell",))
        assert answer.outcome == "completed", answer.issues
        assert answer.issues == ()
        assert answer.conditions == ("auto_escalated:script_shell", "shadow_roots_undetermined")
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == ["auto_escalated:script_shell", "shadow_roots_undetermined"]
        assert answer.artifacts
        r.nothing_open()

        r.fake.undetermined = False
        determined = await r.render()
        assert determined.outcome == "completed", determined.issues
        assert determined.conditions == ()


async def test_render_with_only_background_writes_is_completed_with_the_condition(tmp_path: Path) -> None:
    """Refused background writes are a capture condition of a render, not an issue (TC-059, TC-062)."""
    async with rig(tmp_path) as r:
        r.fake.background = [3]
        answer = await r.render()
        assert answer.outcome == "completed", answer.issues
        assert answer.issues == ()
        assert answer.conditions == ("background_writes_refused:3",)
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == ["background_writes_refused:3"]


async def test_render_counts_background_writes_across_reloads(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.statuses = [503, 200]
        r.fake.pages = [(ERROR_PAGE, "Try later"), (PAGE, "Made by script")]
        r.fake.background = [2, 1]
        answer = await r.render()
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ("retried:1", "background_writes_refused:3")


async def test_render_without_background_writes_records_no_condition(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        answer = await r.render()
        assert answer.conditions == ()


async def test_a_render_with_unread_frames_is_partial(tmp_path: Path) -> None:
    """Content frames that could not be read stay an issue beside the conditions."""
    async with rig(tmp_path) as r:
        r.fake.undetermined = True
        r.fake.observation_issues = (UNREAD_FRAMES,)
        answer = await r.render()
        assert answer.outcome == "partial"
        assert [(issue.code.value, issue.message) for issue in answer.issues] == [
            ("unsupported_capability", "content in frames was not observed: https://consent.example")
        ]
        assert answer.conditions == ("shadow_roots_undetermined",)
        r.nothing_open()


CONSENT = "https://consent.example/c"
FRAME_DOM = b"<!DOCTYPE html><html><body><p>We use cookies</p></body></html>"


async def test_render_publishes_frame_doms_and_frames_text(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.frames = [(CONSENT, False, FRAME_DOM, "We use cookies"), (URL, True, FRAME_DOM, "Inline words")]
        answer = await r.render(wants=RenderWants(text_chars=1000))
        assert answer.outcome == "completed", answer.issues
        page, consent, inline = answer.artifacts
        assert page["metadata"] == dict(DOM_METADATA)
        assert consent["metadata"] == {**FRAME_DOM_METADATA, "frame_url": CONSENT, "frame_inline": False}
        assert inline["metadata"] == {**FRAME_DOM_METADATA, "frame_url": URL, "frame_inline": True}
        assert answer.text == "Made by script"
        assert answer.frames == (
            FrameView(CONSENT, False, "We use cookies", None, None),
            FrameView(URL, True, "Inline words", None, None),
        )
        r.nothing_open()


async def test_a_render_without_text_publishes_frame_doms_and_returns_no_frames(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.frames = [(CONSENT, False, FRAME_DOM, "We use cookies")]
        answer = await r.render()
        assert answer.outcome == "completed", answer.issues
        assert len(answer.artifacts) == 2
        assert answer.frames == ()


async def test_a_frame_dom_over_the_download_allowance_is_left_out_and_reported(tmp_path: Path) -> None:
    """A frame's DOM counts against the allowance; one that does not fit is not published, and the page still is."""
    async with rig(tmp_path) as r:
        r.fake.frames = [(CONSENT, False, FRAME_DOM, "We use cookies"), (URL, True, b"<p>x</p>", "x")]
        budget = allowance(len(PAGE) + len(FRAME_DOM) - 1)
        answer = await r.render(budget=budget)
        assert answer.outcome == "partial"
        page, inline = answer.artifacts
        assert "frame_url" not in page["metadata"]
        assert inline["metadata"]["frame_url"] == URL
        assert [(issue.code.value, issue.message) for issue in answer.issues] == [
            ("resource_limit", "the DOM of 1 frame was larger than the call's remaining download allowance")
        ]
        assert budget.remaining_download == len(FRAME_DOM) - 1 - len(b"<p>x</p>")


async def test_render_frame_text_shares_text_chars(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.frames = [(CONSENT, False, FRAME_DOM, "Consent text here"), (URL, True, FRAME_DOM, "More")]
        answer = await r.render(wants=RenderWants(text_chars=20))
        assert answer.text == "Made by script"
        assert answer.text_cut is False
        assert [frame.text for frame in answer.frames] == ["Consen", ""]
        assert answer.outcome == "partial"
        assert [(issue.code.value, issue.message) for issue in answer.issues] == [
            ("resource_limit", "the rendered text was cut at 20 characters")
        ]


async def test_render_records_frames_not_loaded_across_reloads(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.statuses = [503, 200]
        r.fake.pages = [(ERROR_PAGE, "Try later"), (PAGE, "Made by script")]
        r.fake.background = [1]
        r.fake.not_loaded = [2, 1]
        answer = await r.render()
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ("retried:1", "background_writes_refused:1", "frames_not_loaded:3")
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == [
            "retried:1",
            "background_writes_refused:1",
            "frames_not_loaded:3",
        ]


async def test_render_reloads_a_503_and_records_retried(tmp_path: Path) -> None:
    """A page answered 503 is reloaded in the same transient session; the page held from before the reload is
    neither published nor charged, and the capture records the retry (TC-062)."""
    async with rig(tmp_path) as r:
        r.fake.statuses = [503, 200]
        r.fake.pages = [(ERROR_PAGE, "Try later"), (PAGE, "Made by script")]
        budget = allowance()
        answer = await r.render(budget=budget)
        assert answer.outcome == "completed", answer.issues
        assert answer.issues == ()
        assert answer.conditions == ("retried:1",)
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == ["retried:1"]
        (dom,) = answer.artifacts
        assert dom["sha256"] == hashlib.sha256(PAGE).hexdigest()
        assert budget.remaining_download == ALLOWANCE - len(PAGE)
        assert [request.url for request, _ in r.fake.navigations] == [URL, URL]
        assert len({request.session for request, _ in r.fake.navigations}) == 1
        assert len(r.fake.handles) == 1
        assert len(r.artifacts.store._live) == 1
        r.nothing_open()


async def test_render_answers_the_last_page_when_reloads_run_out(tmp_path: Path) -> None:
    """When the provider's retries are used up, the last page is published and the item is partial with its
    status issue."""
    async with rig(tmp_path, max_retries=2) as r:
        r.fake.http_status = 503
        budget = allowance()
        answer = await r.render(budget=budget)
        assert len(r.fake.navigations) == 3
        assert answer.outcome == "partial"
        assert [(issue.code.value, issue.message, issue.retryable) for issue in answer.issues] == [
            ("retrieval_failed", "the page answered HTTP 503", True)
        ]
        assert answer.conditions == ("retried:2",)
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == ["retried:2"]
        assert answer.artifacts
        assert budget.remaining_download == ALLOWANCE - len(PAGE)
        r.nothing_open()


async def test_render_max_retries_zero(tmp_path: Path) -> None:
    async with rig(tmp_path, max_retries=0) as r:
        r.fake.http_status = 503
        answer = await r.render()
        assert len(r.fake.navigations) == 1
        assert answer.outcome == "partial"
        assert [(issue.code.value, issue.message) for issue in answer.issues] == [
            ("retrieval_failed", "the page answered HTTP 503")
        ]
        assert answer.conditions == ()
        assert answer.artifacts
        r.nothing_open()


async def test_render_does_not_reload_a_404(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.http_status = 404
        answer = await r.render()
        assert len(r.fake.navigations) == 1
        assert answer.outcome == "partial"
        assert [(issue.code.value, issue.message, issue.retryable) for issue in answer.issues] == [
            ("retrieval_failed", "the page answered HTTP 404", False)
        ]
        assert answer.conditions == ()
        r.nothing_open()


async def test_render_does_not_reload_a_challenged_page(tmp_path: Path) -> None:
    """A rendered page with a challenge marker goes to the challenge refusal or wait, never to a reload (TC-063)."""
    async with rig(tmp_path) as r:
        r.fake.http_status = 503
        r.fake.pages = [(CHALLENGE, "Checking your browser")]
        refused = await r.render()
        assert len(r.fake.navigations) == 1
        assert codes(refused) == ["access_restricted"]
        assert refused.conditions == ("challenge_encountered", "challenge_not_cleared")

        waited = await r.render(challenge_wait_ms=100)
        assert len(r.fake.navigations) == 2
        assert codes(waited) == ["access_restricted"]
        assert waited.conditions == ("challenge_encountered", "challenge_not_cleared")

        r.fake.pages = [(CHALLENGE, "Checking your browser"), (PAGE, "Made by script")]
        cleared = await r.render(challenge_wait_ms=5_000)
        assert len(r.fake.navigations) == 3
        assert cleared.outcome == "completed", cleared.issues
        assert cleared.conditions == ("challenge_encountered", "challenge_cleared")
        r.nothing_open()


async def test_render_does_not_reload_when_the_retry_after_outlasts_the_deadline(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.http_status = 503
        r.fake.retry_after_ms = 10_000
        answer = await r.render(budget=allowance(seconds=2.0))
        assert len(r.fake.navigations) == 1
        assert answer.outcome == "partial"
        assert [(issue.code.value, issue.retry_after_ms) for issue in answer.issues] == [("retrieval_failed", 10_000)]
        assert answer.conditions == ()
        r.nothing_open()


async def test_cancel_during_reload_backoff_closes_the_session(tmp_path: Path) -> None:
    """A render stopped while it waits to reload answers the stop, publishes nothing and closes its session."""
    async with rig(tmp_path, per_application=1) as r:
        r.fake.http_status = 503
        r.fake.retry_after_ms = 20_000
        invocation = call()
        budget = allowance()
        task = asyncio.ensure_future(r.render(invocation=invocation, budget=budget))
        await until(lambda: len(r.fake.observations) == 1)
        await asyncio.sleep(0.05)
        invocation.cancellation.cancel(CancelReason.CANCELED)
        answer = await asyncio.wait_for(task, 5)
        assert answer.outcome == "cancelled"
        assert codes(answer) == ["cancelled"]
        assert answer.artifacts == ()
        assert len(r.fake.navigations) == 1
        assert budget.remaining_download == ALLOWANCE
        r.nothing_published()
        r.nothing_open()

        # The task itself canceled while it waits to reload: the session is closed as well.
        task = asyncio.ensure_future(r.render())
        await until(lambda: len(r.fake.observations) == 2)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        r.nothing_open()

        # The application's one slot is free again.
        r.fake.http_status = 200
        assert (await r.render()).outcome == "completed"


async def test_deadline_during_a_slow_reobservation_is_timeout(tmp_path: Path) -> None:
    """The call's deadline ends the challenge wait while the page is being observed again: the item still answers
    the deadline's end of the wait, not the provider's lateness (TC-063)."""
    async with rig(tmp_path) as r:
        r.fake.pages = [(CHALLENGE, "Checking your browser")]
        observe = r.fake.observe

        async def slow(
            request: pc.ObservationRequest, context: pc.ProviderExecutionContext
        ) -> pc.ProviderResult[pc.Observation]:
            if r.fake.observations:
                await asyncio.sleep(1.0)
            return await observe(request, context)

        r.fake.observe = slow  # type: ignore[method-assign]
        started = time.monotonic()
        answer = await r.render(challenge_wait_ms=60_000, budget=allowance(seconds=0.3))
        assert time.monotonic() - started < 5
        assert answer.outcome == "failed"
        assert [(issue.code.value, issue.message, issue.retryable) for issue in answer.issues] == [
            ("timeout", "the call's deadline ended the wait for the access challenge to clear", True)
        ]
        assert answer.conditions == ("challenge_encountered", "challenge_not_cleared")
        assert answer.capture is not None
        assert answer.artifacts == ()
        r.nothing_published()
        r.nothing_open()


async def test_render_reloads_a_429_after_its_retry_after(tmp_path: Path) -> None:
    """A 429 whose Retry-After fits the deadline is reloaded once the time asked for has passed, never sooner."""
    async with rig(tmp_path) as r:
        r.fake.statuses = [429, 200]
        r.fake.retry_after_ms = 300
        started = time.monotonic()
        answer = await r.render()
        assert time.monotonic() - started >= 0.3
        assert len(r.fake.navigations) == 2
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ("retried:1",)
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == ["retried:1"]
        r.nothing_open()


async def test_render_answers_at_once_when_the_pause_would_reach_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Retry-After that fits the deadline only without its spread gives a pause that ends at the deadline, after
    which no reload could start: the page already observed is answered at once, with the Retry-After."""
    delay = status.retry_delay_s

    def widest(attempt: int, *, retry_after_ms: int | None, remaining_s: float, reserve_s: float) -> float | None:
        return delay(
            attempt, retry_after_ms=retry_after_ms, remaining_s=remaining_s, reserve_s=reserve_s, rng=lambda: 1.0
        )

    monkeypatch.setattr(browser_sessions, "retry_delay_s", widest)
    async with rig(tmp_path) as r:
        r.fake.http_status = 503
        r.fake.retry_after_ms = 1_900
        started = time.monotonic()
        answer = await r.render(budget=allowance(seconds=2.0))
        assert time.monotonic() - started < 1.0
        assert len(r.fake.navigations) == 1
        assert answer.outcome == "partial"
        assert [(issue.code.value, issue.retry_after_ms) for issue in answer.issues] == [("retrieval_failed", 1_900)]
        assert answer.conditions == ()
        assert answer.artifacts
        r.nothing_open()


async def test_render_reloads_only_with_room_for_a_navigation_as_long_as_the_last(tmp_path: Path) -> None:
    """Each navigation takes 1 s and the call has 3 s, with two reloads allowed. After the first navigation about
    2 s is left, so a reload fits with room for a navigation as long as the last; after the second, at most 1 s is
    left, which leaves no room after any pause, so no reload starts that the deadline would cut: the last page is
    answered, ``partial`` with its status issue and ``retried:1``, before the deadline."""
    async with rig(tmp_path) as r:
        r.fake.http_status = 503
        r.fake.navigate_seconds = 1.0
        started = time.monotonic()
        answer = await r.render(budget=allowance(seconds=3.0))
        elapsed = time.monotonic() - started
        assert len(r.fake.navigations) == 2
        assert answer.outcome == "partial", answer.issues
        assert codes(answer) == ["retrieval_failed"]
        assert answer.conditions == ("retried:1",)
        assert answer.artifacts
        assert elapsed < 3.0
        r.nothing_open()


async def test_an_escalated_render_reloads_a_clean_503(tmp_path: Path) -> None:
    """A challenge seen only in the HTTP response does not stop the browser's clean page from being reloaded for its
    retried status; only a marker on the rendered page does."""
    async with rig(tmp_path) as r:
        r.fake.statuses = [503, 200]
        answer = await r.render(challenge_seen=True, conditions=("auto_escalated:challenge",))
        assert len(r.fake.navigations) == 2
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == (
            "auto_escalated:challenge",
            "retried:1",
            "challenge_encountered",
            "challenge_cleared",
        )
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == list(answer.conditions)
        r.nothing_open()


CHALLENGE_HEADER = (("cf-mitigated", "challenge"),)


async def test_render_with_a_challenge_header_and_a_marked_dom_waits_as_a_challenge(tmp_path: Path) -> None:
    """A page whose document response and DOM both carry a marker waits for the DOM to clear (TC-063)."""
    async with rig(tmp_path) as r:
        r.fake.signal_headers = CHALLENGE_HEADER
        r.fake.pages = [(CHALLENGE, "Checking your browser"), (PAGE, "Made by script")]
        answer = await r.render(wants=RenderWants(text_chars=100), challenge_wait_ms=5_000)
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ("challenge_encountered", "challenge_cleared")
        assert answer.text == "Made by script"
        (dom,) = answer.artifacts
        assert dom["sha256"] == hashlib.sha256(PAGE).hexdigest()
        assert len(r.fake.navigations) == 1
        r.nothing_open()


@pytest.mark.parametrize("headers", [CHALLENGE_HEADER, (("x-px-blocked", "1"),)], ids=["cloudflare", "perimeterx"])
async def test_render_with_a_challenge_header_only_is_refused_not_cleared(
    tmp_path: Path, headers: tuple[tuple[str, str], ...]
) -> None:
    """A marker only in the document response's headers cannot be seen to clear: the render answers at once as a
    challenge that did not clear, publishes nothing and does not reload (TC-063, PC-067)."""
    async with rig(tmp_path) as r:
        r.fake.http_status = 503
        r.fake.signal_headers = headers
        budget = allowance()
        answer = await r.render(wants=RenderWants(text_chars=100), challenge_wait_ms=5_000, budget=budget)
        assert answer.outcome == "failed"
        assert [(issue.code.value, issue.message, issue.retryable) for issue in answer.issues] == [
            ("access_restricted", "the page presented an access challenge that did not clear within the wait", False)
        ]
        assert answer.conditions == ("challenge_encountered", "challenge_not_cleared")
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == ["challenge_encountered", "challenge_not_cleared"]
        assert answer.artifacts == ()
        assert answer.text is None
        assert budget.remaining_download == ALLOWANCE
        assert len(r.fake.navigations) == 1
        assert len(r.fake.observations) == 1
        r.nothing_published()
        r.nothing_open()


async def test_render_with_a_challenge_header_is_never_reloaded(tmp_path: Path) -> None:
    async with rig(tmp_path, max_retries=2) as r:
        r.fake.http_status = 429
        r.fake.retry_after_ms = 0
        r.fake.signal_headers = CHALLENGE_HEADER
        answer = await r.render(challenge_wait_ms=5_000)
        assert len(r.fake.navigations) == 1
        assert answer.outcome == "failed"
        assert codes(answer) == ["access_restricted"]
        assert answer.conditions == ("challenge_encountered", "challenge_not_cleared")
        r.nothing_published()
        r.nothing_open()


async def test_render_with_a_challenge_header_under_refuse_is_refused(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.signal_headers = CHALLENGE_HEADER
        answer = await r.render(challenge_wait_ms=None)
        assert answer.outcome == "failed"
        assert [(issue.code.value, issue.message) for issue in answer.issues] == [
            (
                "access_restricted",
                "the page presented an access challenge, and this request does not wait for one to clear",
            )
        ]
        assert answer.conditions == ("challenge_encountered", "challenge_not_cleared")
        assert len(r.fake.navigations) == 1
        assert len(r.fake.observations) == 1
        r.nothing_published()
        r.nothing_open()


# Origin holds: a render checks the origin before each navigation and holds it for a clean 429 or 503 with a
# Retry-After (TC-062, PC-067)


def _holds() -> OriginHolds:
    return OriginHolds(max_hold_ms=600_000, max_entries=16)


async def test_render_to_a_held_origin_without_room_is_rate_limited_without_navigating(tmp_path: Path) -> None:
    holds = _holds()
    holds.hold(URL, 30_000)
    async with rig(tmp_path) as r:
        started = time.monotonic()
        answer = await r.render(budget=allowance(seconds=5.0), origin_gate=holds)
        assert time.monotonic() - started < 2.0
        # No browser session is started for a render the hold refuses, so it takes no session slot.
        assert r.fake.created == []
        assert r.fake.navigations == []
        assert answer.outcome == "failed"
        (issue,) = answer.issues
        assert (issue.code.value, issue.message, issue.retryable) == ("rate_limited", ORIGIN_HOLD_MESSAGE, True)
        assert issue.retry_after_ms is not None
        assert 25_000 < issue.retry_after_ms <= 30_000
        assert answer.capture is None
        assert answer.artifacts == ()
        assert answer.conditions == ()
        r.nothing_published()
        r.nothing_open()


async def test_render_waits_for_a_hold_and_records_it(tmp_path: Path) -> None:
    """The render waits before it starts a browser session, so the wait takes no session slot."""
    holds = _holds()
    holds.hold("https://EXAMPLE.test/elsewhere", 1_000)
    hold_end = time.monotonic() + holds.remaining_s(URL)
    async with rig(tmp_path) as r:
        task = asyncio.ensure_future(r.render(origin_gate=holds, conditions=("auto_escalated:script_shell",)))
        await asyncio.sleep(0.3)
        assert r.fake.created == []
        assert r.sessions._live == {}
        answer = await asyncio.wait_for(task, 5)
        assert len(r.fake.created) == 1
        (navigated_at,) = r.fake.navigated_at
        assert navigated_at >= hold_end - 0.05
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ("auto_escalated:script_shell", "origin_hold_waited")
        assert answer.capture is not None
        assert answer.capture["retrieval_conditions"] == ["auto_escalated:script_shell", "origin_hold_waited"]
        r.nothing_open()


async def test_another_origin_does_not_wait(tmp_path: Path) -> None:
    holds = _holds()
    holds.hold("https://example.test:8443/", 30_000)
    holds.hold("http://example.test/", 30_000)
    async with rig(tmp_path) as r:
        started = time.monotonic()
        answer = await r.render(origin_gate=holds)
        assert time.monotonic() - started < 2.0
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ()


@pytest.mark.parametrize("status_code", [429, 503])
async def test_render_429_with_retry_after_creates_a_hold(tmp_path: Path, status_code: int) -> None:
    """The page's own answer keeps its status issue; the next render to the origin waits for the hold."""
    holds = _holds()
    async with rig(tmp_path, max_retries=0) as r:
        r.fake.http_status = status_code
        r.fake.retry_after_ms = 800
        first = await r.render(origin_gate=holds)
        remaining = holds.remaining_s("https://example.test/other")
        hold_end = time.monotonic() + remaining
        assert first.outcome == "partial"
        assert first.conditions == ()
        assert 0.0 < remaining <= 0.8
        r.fake.http_status = 200
        r.fake.retry_after_ms = None
        second = await r.render(origin_gate=holds, url="https://example.test/other")
        assert r.fake.navigated_at[1] >= hold_end - 0.05
        assert second.outcome == "completed", second.issues
        assert second.conditions == ("origin_hold_waited",)
        r.nothing_open()


@pytest.mark.parametrize(("status_code", "retry_after_ms"), [(429, None), (429, 0), (404, 30_000), (200, 30_000)])
async def test_render_without_a_hold_status_and_retry_after_creates_no_hold(
    tmp_path: Path, status_code: int, retry_after_ms: int | None
) -> None:
    holds = _holds()
    async with rig(tmp_path, max_retries=0) as r:
        r.fake.http_status = status_code
        r.fake.retry_after_ms = retry_after_ms
        await r.render(origin_gate=holds)
        assert holds.remaining_s(URL) == 0.0


async def test_render_challenge_page_creates_no_hold(tmp_path: Path) -> None:
    """A 503 with a Retry-After whose page is a challenge, in its DOM or its document response's headers, holds
    nothing, whether the challenge is refused, does not clear, or clears (TC-063)."""
    holds = _holds()
    async with rig(tmp_path, max_retries=2) as r:
        r.fake.http_status = 503
        r.fake.retry_after_ms = 30_000
        r.fake.pages = [(CHALLENGE, "Checking your browser")]
        refused = await r.render(origin_gate=holds)
        assert codes(refused) == ["access_restricted"]
        assert holds.remaining_s(URL) == 0.0

        r.fake.pages = [(CHALLENGE, "Checking your browser"), (PAGE, "Made by script")]
        cleared = await r.render(origin_gate=holds, challenge_wait_ms=5_000)
        assert cleared.outcome == "completed", cleared.issues
        assert cleared.conditions == ("challenge_encountered", "challenge_cleared")
        assert holds.remaining_s(URL) == 0.0

        r.fake.pages = [(PAGE, "Made by script")]
        r.fake.signal_headers = CHALLENGE_HEADER
        header_only = await r.render(origin_gate=holds, challenge_wait_ms=5_000)
        assert header_only.conditions == ("challenge_encountered", "challenge_not_cleared")
        assert holds.remaining_s(URL) == 0.0
        assert len(r.fake.navigations) == 3
        r.nothing_open()


async def test_render_reload_after_its_own_retry_after_waits_no_more(tmp_path: Path) -> None:
    """The pause before a reload already waits the Retry-After, so the hold the page created adds no wait."""
    holds = _holds()
    async with rig(tmp_path) as r:
        r.fake.statuses = [429, 200]
        r.fake.retry_after_ms = 300
        answer = await r.render(origin_gate=holds)
        assert len(r.fake.navigations) == 2
        assert r.fake.navigated_at[1] - r.fake.navigated_at[0] >= 0.3
        assert answer.outcome == "completed", answer.issues
        assert answer.conditions == ("retried:1",)
        r.nothing_open()


async def test_render_reload_to_an_origin_held_meanwhile_is_rate_limited(tmp_path: Path) -> None:
    """A hold placed while the render waits to reload stops the reload: the page held from before is not used."""
    holds = _holds()
    async with rig(tmp_path) as r:
        r.fake.statuses = [503, 200]
        r.fake.after_observe = lambda: holds.hold("https://example.test/", 30_000)
        budget = allowance(seconds=5.0)
        answer = await r.render(origin_gate=holds, budget=budget)
        assert len(r.fake.navigations) == 1
        assert answer.outcome == "failed"
        assert [(issue.code.value, issue.message, issue.retryable) for issue in answer.issues] == [
            ("rate_limited", ORIGIN_HOLD_MESSAGE, True)
        ]
        assert answer.capture is None
        assert answer.artifacts == ()
        assert budget.remaining_download == ALLOWANCE
        r.nothing_published()
        r.nothing_open()


async def test_cancel_during_a_hold_wait_starts_no_session(tmp_path: Path) -> None:
    holds = _holds()
    holds.hold(URL, 20_000)
    async with rig(tmp_path) as r:
        invocation = call()
        task = asyncio.ensure_future(r.render(invocation=invocation, origin_gate=holds))
        await asyncio.sleep(0.1)
        invocation.cancellation.cancel(CancelReason.CANCELED)
        answer = await asyncio.wait_for(task, 5)
        assert answer.outcome == "cancelled"
        assert codes(answer) == ["cancelled"]
        assert answer.capture is None
        assert r.fake.created == []
        assert r.fake.navigations == []
        r.nothing_published()
        r.nothing_open()

        # The task itself canceled while it waits: no session was started either.
        task = asyncio.ensure_future(r.render(origin_gate=holds))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert r.fake.created == []
        assert r.fake.navigations == []
        r.nothing_open()


async def test_browser_session_tools_take_no_origin_gate(tmp_path: Path) -> None:
    """The browser session tools are outside origin holds (TC-062). This guards that only a render takes the
    service's origin gate: no session tool method accepts one, so a session navigates a held origin at once and a
    429 with a Retry-After answered to it holds nothing."""
    assert "origin_gate" in inspect.signature(BrowserSessionStore.render).parameters
    for method in (
        BrowserSessionStore.create,
        BrowserSessionStore.navigate,
        BrowserSessionStore.observe,
        BrowserSessionStore.interact,
        BrowserSessionStore.screenshot,
        BrowserSessionStore.close,
    ):
        assert "origin_gate" not in inspect.signature(method).parameters, method.__name__
    holds = _holds()
    holds.hold(URL, 30_000)
    async with rig(tmp_path) as r:
        tool = call(tool="browser_session_create")
        created = await r.sessions.create(
            tool, PROVIDER, pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, transient=False)
        )
        assert created.session is not None
        session_id = created.session.session_id
        started = time.monotonic()
        held = await r.sessions.navigate(
            call(tool="browser_navigate"), session_id, NavigationRequest(URL, "load", None)
        )
        assert time.monotonic() - started < 2.0
        assert held.page is not None
        r.fake.http_status = 429
        r.fake.retry_after_ms = 30_000
        other = "https://other.test/page"
        limited = await r.sessions.navigate(
            call(tool="browser_navigate"), session_id, NavigationRequest(other, "load", None)
        )
        assert limited.page is not None
        assert [issue.code.value for issue in limited.issues] == ["rate_limited"]
        assert holds.remaining_s(other) == 0.0
        assert len(r.fake.navigations) == 2
        await r.sessions.close(call(tool="browser_session_close"), session_id)


async def test_a_render_carries_the_page_no_store_directive(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.no_store = True
        answer = await r.render(wants=RenderWants(text_chars=100))
        assert answer.no_store is True
        r.fake.no_store = False
        answer = await r.render(wants=RenderWants(text_chars=100))
        assert answer.no_store is False


@pytest.mark.gate("R-G20")
async def test_a_render_does_not_reload_once_its_calls_retries_are_spent(tmp_path: Path) -> None:
    """A reload is one of the retries every request of the call shares (AD-412): with none left, the 503 page is
    the answer, though the provider's own max_retries would allow a reload."""
    async with rig(tmp_path) as r:
        r.fake.statuses = [503, 200]
        r.fake.pages = [(ERROR_PAGE, "Try later"), (PAGE, "Made by script")]
        budget = InvocationBudget(deadline=time.monotonic() + 30, download_bytes=ALLOWANCE, output_bytes=1, retries=0)
        answer = await r.render(budget=budget)
        assert [request.url for request, _ in r.fake.navigations] == [URL]
        assert answer.conditions == ()
        r.nothing_open()
