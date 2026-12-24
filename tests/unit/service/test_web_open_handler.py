"""The ``web_open`` tool: route resolution, batching, the shared budget and challenge handling (TC-016, TC-062, TC-063).

A batch runs at most ``retrieval.batch_concurrency`` items at once and answers
them in request order. One budget spans the call. An ``auto`` item that
escalates reports its browser capture only; a challenge page is never
published, and every item on which one was detected carries its record.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import dataclasses
import json
import secrets
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import pytest
from artifact_support import Harness, _validator, assert_valid, make_harness
from browser_session_support import (
    FIXTURE_BROWSER,
    FIXTURE_BROWSER_MANIFEST,
    PROVIDER,
    FakeBrowser,
    StagedOutput,
    browser_config,
    browser_settings,
    default_observation,
)
from png_fixtures import png_image

from grenslan.config.provider_config import ProviderConfig, validate_provider_config
from grenslan.config.service_config import ExecutionSettings
from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.contracts.registry import ToolRegistry
from grenslan.network.backend import system_resolver
from grenslan.providers import contract as pc
from grenslan.providers.registry import Implementation, ImplementationRegistry, InstanceSettings
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.holds import ORIGIN_HOLD_MESSAGE, OriginHolds
from grenslan.search.cursors import Owner
from grenslan.service import browser_sessions
from grenslan.service import web_open as web_open_module
from grenslan.service.admission import Admission
from grenslan.service.artifacts import ARTIFACT_TOOL
from grenslan.service.browser_sessions import BrowserLimits, BrowserSessionStore
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, DispatchKind, Invocation, ToolDispatcher, ToolOutcome
from grenslan.service.execution import LEDGER, BudgetExhausted, CancelReason
from grenslan.service.operation_tools import OperationCancelHandler, OperationResultsHandler, OperationStatusHandler
from grenslan.service.operations import OperationStore, Reach
from grenslan.service.profiles import CHALLENGE_PERMISSION, RENDER_PERMISSION, profile_tools
from grenslan.service.retrieval_cache import build_retrieval_cache
from grenslan.service.web_open import WebOpenHandler

from fixture_providers import (
    FIXTURE_RETRIEVAL_IMPLEMENTATION,
    FIXTURE_RETRIEVAL_MANIFEST,
    FixtureRetrievalProvider,
)
from service_fixtures import EXECUTION

REGISTRY = ToolRegistry.load()
OUTPUT_SCHEMA = _validator("web_open_output")
RESULTS_SCHEMA = _validator("operation_results_output")
ITEM_SCHEMA = _validator("RetrievalItem")
DIRECT = "direct"
STATIC_URL = "https://example.org/static"
SHELL_URL = "https://example.org/shell"
CHALLENGE_URL = "https://example.org/challenge"
STATIC = b"<html><body><p>" + b"A server-rendered article with plenty of visible text. " * 10 + b"</p></body></html>"
SHELL = b"<html><body><div id='app'></div><script src='/app.js'></script></body></html>"
CHALLENGE = b"<html><body><div id='cf-challenge-running'></div></body></html>"
RENDERED = b"<!DOCTYPE html><html><head><title>Rendered</title></head><body><p>Made by script</p></body></html>"
PNG = png_image(4, 3)
MARKED = (("cf_mitigated", "challenge"),)
BASE = frozenset({"web_open", ARTIFACT_TOOL, "capabilities_get"})
RENDERER = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=BASE | {RENDER_PERMISSION})
CHALLENGER = InvocationContext(
    "app-a", "user-1", "agent-1", "i-1", permissions=BASE | {RENDER_PERMISSION, CHALLENGE_PERMISSION}
)
PLAIN = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=BASE)


@pytest.fixture(autouse=True)
def quick_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_sessions, "CHALLENGE_POLL_SECONDS", 0.01)


async def _once(data: bytes) -> AsyncIterator[bytes]:
    yield data


class PageBrowser(FakeBrowser):
    """A fake browser whose every observation stages ``dom`` and, when asked, a screenshot.

    ``navigate_result``, when set, answers every navigation in place of the rendered page. ``text``, when set,
    is the rendered text of every observed page.
    """

    def __init__(self) -> None:
        super().__init__()
        self.dom = RENDERED
        self.text: str | None = None
        self.navigate_result: pc.ProviderResult[pc.BrowserPage] | None = None
        # Every observation's content frames, as (URL, DOM, text); each DOM is staged after the page's own.
        self.frames: list[tuple[str, bytes, str]] = []

    async def navigate(
        self, request: pc.Navigation, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.BrowserPage]:
        answer = await super().navigate(request, context)
        return answer if self.navigate_result is None else self.navigate_result

    async def observe(
        self, request: pc.ObservationRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.Observation]:
        outputs: list[StagedOutput] = []
        if "dom" in request.include:
            outputs.append(("text/html", _once(self.dom)))
            outputs.extend(("text/html", _once(dom), (url, False)) for url, dom, _ in self.frames)
        if "screenshot" in request.include:
            outputs.append(("image/png", _once(PNG)))
        self.stage_outputs = outputs
        if self.text is not None or self.frames:
            page = default_observation(self.page_urls.get(request.session, STATIC_URL))
            frames = tuple(pc.FrameContent(url, False, text) for url, _, text in self.frames)
            self.observation = dataclasses.replace(page, text=self.text or page.text, frames=frames)
        return await super().observe(request, context)


@dataclass
class Page:
    """One URL's direct HTTP answer. ``gate`` holds the answer until it is set; ``staged_gate`` holds it after its
    body was staged."""

    body: bytes | None = STATIC
    status: int = 200
    media_type: str = "text/html"
    metadata: tuple[tuple[str, Any], ...] = ()
    issues: tuple[pc.Issue, ...] = ()
    outcome: str = "completed"
    gate: asyncio.Event | None = None
    staged_gate: asyncio.Event | None = None
    delay: float = 0.0
    prefix: bytes | None = None
    conditions: tuple[str, ...] = ()
    retry_after_ms: int | None = None
    # Answer a conditional request 304 with no body, as an unchanged page.
    not_modified: bool = False
    # Report private_response false, as the built-in provider does for a page it may share, unless metadata already
    # reports it. False reports nothing, as a provider unaware of the fact would.
    reports_private: bool = True
    # The URL the answer came from after redirects; the requested URL when None.
    final_url: str | None = None

    @property
    def safe_metadata(self) -> tuple[tuple[str, Any], ...]:
        if not self.reports_private or any(name == "private_response" for name, _ in self.metadata):
            return self.metadata
        return (*self.metadata, ("private_response", False))


@dataclass
class Site:
    """The fixture retrieval provider's pages by URL; it charges the call's budget for every body it serves."""

    pages: dict[str, Page] = field(default_factory=dict)
    requested: list[str] = field(default_factory=list)
    # The (If-None-Match, If-Modified-Since) values of every request, None where absent.
    conditionals: list[tuple[str | None, str | None]] = field(default_factory=list)
    inspect_bytes: list[int | None] = field(default_factory=list)
    finished: list[str] = field(default_factory=list)
    running: int = 0
    most: int = 0
    # A real retrieval behavior every request is passed to instead of the fixture pages, when set.
    behind: Callable[..., Any] | None = None
    # Per instance: the failure it answers every request with, or the exception it raises.
    broken: dict[str, pc.ProviderResult[pc.RetrievalResult] | Exception] = field(default_factory=dict)
    # The instance each request was made to, in order.
    instances: list[str] = field(default_factory=list)

    async def __call__(
        self, request: pc.RetrievalRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.RetrievalResult]:
        self.requested.append(request.url)
        self.instances.append(context.provider_id)
        failure = self.broken.get(context.provider_id)
        if isinstance(failure, Exception):
            raise failure
        if failure is not None:
            return failure
        if self.behind is not None:
            answer: pc.ProviderResult[pc.RetrievalResult] = await self.behind(request, context)
            return answer
        self.conditionals.append((request.conditional_etag, request.conditional_modified_since))
        self.inspect_bytes.append(request.inspect_refused_bytes)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            page = self.pages.get(request.url, Page())
            if page.gate is not None:
                await page.gate.wait()
            if page.delay:
                await asyncio.sleep(page.delay)
            conditional = request.conditional_etag is not None or request.conditional_modified_since is not None
            if page.not_modified and conditional:
                unchanged = pc.RetrievalResult(
                    requested_url=request.url,
                    final_url=request.url,
                    observed_at="2026-12-07T12:30:00.000Z",
                    http_status=304,
                    complete=True,
                    original=None,
                    safe_metadata=page.safe_metadata,
                )
                return pc.ProviderResult("completed", unchanged)
            original = None
            if page.body is not None:
                try:
                    LEDGER.charge(context.budget_handle, len(page.body))
                except BudgetExhausted:
                    issue = pc.Issue("resource_limit", "the download allowance is exhausted")
                    return pc.ProviderResult("failed", None, (issue,))
                original = await context.resources.stage(_once(page.body), page.media_type)
                if page.staged_gate is not None:
                    await page.staged_gate.wait()
            value = pc.RetrievalResult(
                requested_url=request.url,
                final_url=page.final_url or request.url,
                observed_at="2026-12-07T12:00:00.000Z",
                http_status=page.status,
                complete=page.outcome == "completed",
                original=original,
                safe_metadata=page.safe_metadata,
                retrieval_conditions=page.conditions,
                inspection_prefix=page.prefix,
                retry_after_ms=page.retry_after_ms,
            )
            return pc.ProviderResult(page.outcome, value, page.issues)  # type: ignore[arg-type]
        finally:
            self.running -= 1
            self.finished.append(request.url)


def _registry(browser: FakeBrowser, site: Site) -> ImplementationRegistry:
    def browser_factory(settings: InstanceSettings) -> FakeBrowser:
        return browser

    def retrieval_factory(settings: InstanceSettings) -> FixtureRetrievalProvider:
        return FixtureRetrievalProvider(settings.provider_id, site)

    return ImplementationRegistry(
        [
            Implementation(
                implementation_id=FIXTURE_BROWSER,
                family="browser",
                factory=browser_factory,
                manifest=FIXTURE_BROWSER_MANIFEST,
            ),
            Implementation(
                implementation_id=FIXTURE_RETRIEVAL_IMPLEMENTATION,
                family="retrieval",
                factory=retrieval_factory,
                manifest=FIXTURE_RETRIEVAL_MANIFEST,
            ),
        ]
    )


def provider_config(
    browser: FakeBrowser,
    site: Site,
    *,
    retrieval: Mapping[str, Any] | None = None,
    with_browser: bool = True,
    cache: Mapping[str, Any] | None = None,
    more_direct: Mapping[str, str] | None = None,
    more_browsers: Mapping[str, str] | None = None,
) -> ProviderConfig:
    """``more_direct`` and ``more_browsers`` add instances after the first of each route, by ID and network scope."""
    browsers = {PROVIDER: browser_settings()} if with_browser else {}
    browsers.update({provider_id: browser_settings() for provider_id in more_browsers or {}})
    data = copy.deepcopy(browser_config(browsers))
    for provider_id, scope in (more_browsers or {}).items():
        data["providers"][provider_id]["network_scope"] = scope
    if cache is not None:
        data["cache"].update(cache)
    data["providers"][DIRECT] = {
        "family": "retrieval",
        "implementation": FIXTURE_RETRIEVAL_IMPLEMENTATION,
        "enabled": True,
        "network_scope": "public_web",
        "disclosure_scope": "search_queries",
        "limits": {"timeout_ms": 2000},
    }
    data["routing"]["retrieval"] = [DIRECT]
    for provider_id, scope in (more_direct or {}).items():
        data["providers"][provider_id] = {**data["providers"][DIRECT], "network_scope": scope}
        data["routing"]["retrieval"].append(provider_id)
    if retrieval is not None:
        data["retrieval"] = dict(retrieval)
    return validate_provider_config(data, _registry(browser, site).specs())


@dataclass
class Rig:
    browser: PageBrowser
    site: Site
    sessions: BrowserSessionStore
    artifacts: Harness
    handler: WebOpenHandler
    providers: ProviderSet

    async def open(
        self, context: InvocationContext = RENDERER, invocation: Invocation | None = None, **arguments: Any
    ) -> ToolOutcome:
        call = invocation or Invocation(
            request_id="req_" + secrets.token_hex(8),
            tool="web_open",
            arguments=arguments,
            context=context,
            principal="principal-a",
        )
        outcome = await self.handler(call)
        for item in (outcome.result or {}).get("items", ()):
            assert_valid(ITEM_SCHEMA, item)
        return outcome

    def nothing_open(self) -> None:
        assert sorted(self.browser.closed) == sorted(self.browser.handles)
        assert self.sessions._live == {}

    def published(self) -> int:
        return len(self.artifacts.store._live)


@contextlib.asynccontextmanager
async def rig(
    tmp_path: Path,
    *,
    retrieval: Mapping[str, Any] | None = None,
    profile: str = "full",
    tools: frozenset[str] | None = None,
    with_browser: bool = True,
    reach: Reach | None = None,
    holds: OriginHolds | None = None,
    cached: bool = False,
    cache_clock: Callable[[], float] = time.monotonic,
    cache_settings: Mapping[str, Any] | None = None,
    artifact_share: int | None = None,
    retain_after_delivery: float | None = None,
    more_direct: Mapping[str, str] | None = None,
    more_browsers: Mapping[str, str] | None = None,
) -> AsyncIterator[Rig]:
    """A ``web_open`` handler over fixture providers; with ``cached``, it keeps a retrieval cache on ``cache_clock``."""
    browser = PageBrowser()
    site = Site()
    config = provider_config(
        browser,
        site,
        retrieval=retrieval,
        with_browser=with_browser,
        cache=cache_settings,
        more_direct=more_direct,
        more_browsers=more_browsers,
    )
    providers = await ProviderSet.start(config, _registry(browser, site), resolver=system_resolver)
    (tmp_path / "artifacts").mkdir()
    artifacts = make_harness(
        tmp_path / "artifacts",
        authority=reach,
        per_application=artifact_share,
        retain_after_delivery=retain_after_delivery,
    )
    limits = {
        provider_id: BrowserLimits(8, None, None, 300_000, default_profile=browser_settings_profile())
        for provider_id in (PROVIDER, *(more_browsers or {}))
    }
    sessions = BrowserSessionStore(providers, limits if with_browser else {}, artifacts=artifacts.store, reach=reach)
    handler = WebOpenHandler(
        providers=providers,
        sessions=sessions,
        artifacts=artifacts.store,
        config=config,
        profile=profile_tools(profile, custom=tools),
        staging_root=tmp_path,
        holds=holds,
        cache=build_retrieval_cache(config, artifacts.store, clock=cache_clock) if cached else None,
    )
    try:
        yield Rig(browser, site, sessions, artifacts, handler, providers)
    finally:
        try:
            await sessions.shutdown()
            await artifacts.store.shutdown(drain_seconds=0)
        finally:
            await providers.shutdown()


def browser_settings_profile() -> pc.BrowserProfile:
    return pc.BrowserProfile("desktop", "chromium", (1280, 800))


def items(outcome: ToolOutcome) -> list[dict[str, Any]]:
    assert outcome.result is not None
    return list(outcome.result["items"])


def codes(item: Mapping[str, Any]) -> list[str]:
    return [issue["code"] for issue in item["issues"]]


def conditions(item: Mapping[str, Any]) -> list[str]:
    return list(item["retrieval"]["capture"].get("retrieval_conditions", ()))


def until(condition: Any, seconds: float = 2.0) -> Any:
    async def wait() -> None:
        deadline = time.monotonic() + seconds
        while not condition():
            assert time.monotonic() < deadline, "the condition did not hold in time"
            await asyncio.sleep(0.005)

    return wait()


# Requests


def test_semantic_issues_reject_http_render_and_oversized_batches() -> None:
    browser, site = PageBrowser(), Site()
    config = provider_config(browser, site, retrieval={"max_batch_urls": 2})
    handler = WebOpenHandler(
        providers=None,  # type: ignore[arg-type]
        sessions=None,  # type: ignore[arg-type]
        artifacts=None,  # type: ignore[arg-type]
        config=config,
        profile=profile_tools("full"),
    )
    (issue,) = handler.semantic_issues({"url": STATIC_URL, "route": "http", "render": True})
    assert issue.code.value == "invalid_request"
    assert "render" in issue.message
    (issue,) = handler.semantic_issues({"urls": [STATIC_URL] * 3})
    assert issue.code.value == "invalid_request"
    assert "2" in issue.message
    assert handler.semantic_issues({"urls": [STATIC_URL] * 2, "challenges": "pass"}) == []
    assert handler.semantic_issues({"url": STATIC_URL, "route": "auto", "render": True}) == []
    (issue,) = handler.semantic_issues({"url": STATIC_URL, "route": "browser", "render": False})
    assert issue.code.value == "invalid_request"
    assert issue.message.endswith("render: false contradicts route: browser")
    assert handler.semantic_issues({"url": STATIC_URL, "route": "auto", "render": False}) == []
    assert handler.semantic_issues({"url": STATIC_URL, "route": "browser", "render": True}) == []


# Batching


async def test_items_in_request_order_under_out_of_order_completion(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"batch_concurrency": 3}) as r:
        first = asyncio.Event()
        urls = ["https://example.org/a", "https://example.org/b", "https://example.org/c"]
        r.site.pages[urls[0]] = Page(gate=first)
        task = asyncio.ensure_future(r.open(urls=urls))
        await until(lambda: len(r.site.finished) == 2)
        first.set()
        outcome = await task
        assert r.site.finished == [urls[1], urls[2], urls[0]]
        assert [item["requested_url"] for item in items(outcome)] == urls
        assert outcome.status is Status.COMPLETED


async def test_concurrency_never_exceeds_batch_concurrency(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"batch_concurrency": 2}) as r:
        urls = [f"https://example.org/{index}" for index in range(5)]
        for url in urls:
            r.site.pages[url] = Page(delay=0.02)
        outcome = await r.open(urls=urls)
        assert r.site.most == 2
        assert r.site.requested == urls
        assert [item["status"] for item in items(outcome)] == ["completed"] * 5


async def test_status_completed_partial_failed(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        down = "https://example.org/down"
        r.site.pages[down] = Page(None, outcome="failed", issues=(pc.Issue("network_error", "no route"),))
        done = await r.open(urls=[STATIC_URL, STATIC_URL])
        assert done.status is Status.COMPLETED
        assert done.issues == []

        some = await r.open(urls=[STATIC_URL, down])
        assert some.status is Status.PARTIAL
        assert [item["status"] for item in items(some)] == ["completed", "failed"]
        (issue,) = some.issues
        assert issue.code.value == "network_error"
        assert issue.item_index == 1

        none = await r.open(urls=[down, down])
        assert none.status is Status.FAILED
        assert [issue.item_index for issue in none.issues] == [0, 1]


@pytest.mark.gate("R-G19")
async def test_budget_shared_across_items_and_escalations(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"batch_concurrency": 1}) as r:
        r.site.pages[SHELL_URL] = Page(SHELL)
        allowance = len(SHELL) + len(RENDERED) + 2 * len(STATIC)
        outcome = await r.open(
            urls=[SHELL_URL, STATIC_URL, STATIC_URL, STATIC_URL], execution={"max_download_bytes": allowance}
        )
        escalated, first, second, starved = items(outcome)
        assert escalated["status"] == "completed", escalated
        assert escalated["retrieval"]["capture"]["method"] == "browser"
        assert first["status"] == second["status"] == "completed"
        assert first["retrieval"]["capture"]["capture_id"] != second["retrieval"]["capture"]["capture_id"]
        assert starved["status"] == "failed"
        assert codes(starved) == ["resource_limit"]
        assert "retrieval" not in starved
        assert r.site.requested == [SHELL_URL, STATIC_URL, STATIC_URL]
        assert outcome.status is Status.PARTIAL


async def test_deadline_reports_unstarted_items_timed_out(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"batch_concurrency": 1}) as r:
        hung = "https://example.org/hung"
        r.site.pages[hung] = Page(gate=asyncio.Event())
        outcome = await r.open(urls=[hung, STATIC_URL], execution={"timeout_ms": 200})
        slow, unstarted = items(outcome)
        assert slow["status"] == "timed_out"
        assert unstarted["status"] == "timed_out"
        assert codes(unstarted) == ["timeout"]
        assert "not started" in unstarted["issues"][0]["message"]
        assert r.site.requested == [hung]
        assert outcome.status is Status.FAILED


@pytest.mark.gate("R-G21")
@pytest.mark.parametrize("reason", [CancelReason.CANCELED, CancelReason.DISCONNECTED])
async def test_cancel_mid_batch_closes_transient_sessions(tmp_path: Path, reason: CancelReason) -> None:
    """A cancel, or the caller's disconnect from a synchronous call, stops every item and closes its sessions."""
    async with rig(tmp_path, retrieval={"batch_concurrency": 2}) as r:
        r.browser.navigate_gate = asyncio.Event()
        r.browser.honor_cancellation = True
        call = Invocation(
            request_id="req_cancel",
            tool="web_open",
            arguments={"urls": [STATIC_URL, SHELL_URL, CHALLENGE_URL], "route": "browser"},
            context=RENDERER,
            principal="principal-a",
        )
        task = asyncio.ensure_future(r.open(invocation=call))
        await until(lambda: len(r.browser.navigations) == 2)
        assert len(r.sessions._live) == 2
        call.cancellation.cancel(reason)
        outcome = await task
        assert outcome.status is Status.CANCELED
        assert [item["status"] for item in items(outcome)] == ["cancelled"] * 3
        assert any(issue.code.value == "cancelled" for issue in outcome.issues)
        r.nothing_open()
        assert len(r.browser.handles) == 2
        assert r.published() == 0


# Routes and escalation


async def test_escalated_item_reports_browser_capture_and_condition(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[SHELL_URL] = Page(SHELL)
        outcome = await r.open(url=SHELL_URL)
        (item,) = items(outcome)
        assert item["status"] == "completed", item
        capture = item["retrieval"]["capture"]
        assert capture["method"] == "browser"
        assert capture["cache_status"] == "live"
        assert capture["browser"]["browser_session_id"].startswith("bs_")
        assert conditions(item) == ["auto_escalated:script_shell"]
        (artifact,) = item["retrieval"]["artifacts"]
        assert artifact["media_type"].startswith("text/html")
        assert artifact["size_bytes"] == len(RENDERED)
        assert r.published() == 1
        assert list(tmp_path.glob("grenslan-staging-*")) == []
        r.nothing_open()


async def test_failed_render_after_escalation_does_not_return_http_bytes(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[SHELL_URL] = Page(SHELL)
        r.browser.navigate_result = pc.ProviderResult(
            "failed", None, (pc.Issue("retrieval_failed", "the fake page did not load"),)
        )
        outcome = await r.open(url=SHELL_URL)
        (item,) = items(outcome)
        assert item["status"] == "failed"
        assert codes(item) == ["retrieval_failed"]
        assert "retrieval" not in item
        assert r.published() == 0
        assert outcome.status is Status.FAILED


async def test_failed_render_after_challenge_escalation_keeps_the_challenge_record(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        r.site.pages[CHALLENGE_URL] = Page(CHALLENGE)
        r.browser.navigate_result = pc.ProviderResult(
            "failed", None, (pc.Issue("retrieval_failed", "the fake page did not load"),)
        )
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "failed"
        assert codes(item) == ["retrieval_failed"]
        assert item["retrieval"]["capture"]["method"] == "http"
        assert item["retrieval"]["artifacts"] == []
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]
        assert r.published() == 0


async def test_render_false_keeps_auto_on_http(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[SHELL_URL] = Page(SHELL)
        outcome = await r.open(url=SHELL_URL, render=False)
        (item,) = items(outcome)
        assert item["status"] == "partial"
        assert item["retrieval"]["capture"]["method"] == "http"
        (issue,) = item["issues"]
        assert issue["code"] == "unsupported_capability"
        assert "render: false" in issue["message"]

        image = await r.open(url=STATIC_URL, render=False, representation="image")
        (item,) = items(image)
        assert item["retrieval"]["capture"]["method"] == "http"
        (issue,) = item["issues"]
        assert issue["code"] == "unsupported_capability"
        assert "render: false" in issue["message"]
        assert r.browser.navigations == []


async def test_auto_image_without_permission_reports_one_issue(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        outcome = await r.open(PLAIN, url=STATIC_URL, representation="image")
        (item,) = items(outcome)
        assert item["status"] == "partial"
        (issue,) = item["issues"]
        assert issue["code"] == "unsupported_capability"
        assert "browser_render" in issue["message"]
        (artifact,) = item["retrieval"]["artifacts"]
        assert artifact["representation"] == "original"
        assert r.browser.navigations == []


async def test_auto_image_renders_a_screenshot(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        outcome = await r.open(url=STATIC_URL, representation="image")
        (item,) = items(outcome)
        assert item["status"] == "completed", item
        assert conditions(item) == ["auto_escalated:image_representation"]
        media = sorted(artifact["media_type"].split(";")[0] for artifact in item["retrieval"]["artifacts"])
        assert media == ["image/png", "text/html"]
        assert r.site.requested == []


async def test_browser_route_text_returns_rendered_text_inline(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        outcome = await r.open(url=STATIC_URL, route="browser", representation="text")
        (item,) = items(outcome)
        assert item["status"] == "completed", item
        (content,) = item["retrieval"]["content"]
        assert content["text"] == "Fixture text"
        assert r.site.requested == []


@pytest.mark.gate("R-G04")
async def test_web_open_refuses_a_caller_that_cannot_fetch_artifacts(tmp_path: Path) -> None:
    caller = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"web_open"}))
    async with rig(tmp_path) as r:
        outcome = await r.open(caller, urls=[STATIC_URL, SHELL_URL])
        assert [codes(item) for item in items(outcome)] == [["access_restricted"], ["access_restricted"]]
        assert [item["status"] for item in items(outcome)] == ["failed", "failed"]
        assert outcome.status.value == "failed"
        assert "artifacts" in items(outcome)[0]["issues"][0]["message"]
        assert r.site.requested == []


@pytest.mark.gate("R-G04")
async def test_artifact_get_outside_the_profile_is_refused_before_any_fetch(tmp_path: Path) -> None:
    tools = profile_tools("full") - {ARTIFACT_TOOL}
    async with rig(tmp_path, profile="custom", tools=tools) as r:
        outcome = await r.open(url=STATIC_URL)
        assert [codes(item) for item in items(outcome)] == [["access_restricted"]]
        assert r.site.requested == []


@pytest.mark.gate("R-G04")
async def test_no_artifact_access_refuses_cache_hits_too(tmp_path: Path) -> None:
    caller = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"web_open"}))
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page(body=STATIC)
        first = await r.open(url=STATIC_URL, route="http")
        assert items(first)[0]["status"] == "completed"
        outcome = await r.open(caller, url=STATIC_URL, route="http", freshness="cache_only")
        (item,) = items(outcome)
        assert codes(item) == ["access_restricted"]
        assert "retrieval" not in item or not item["retrieval"].get("artifacts")
        assert r.site.requested == [STATIC_URL]


async def test_browser_route_without_permission_fetches_nothing(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        outcome = await r.open(PLAIN, url=STATIC_URL, route="browser")
        (item,) = items(outcome)
        assert codes(item) == ["unauthorized"]
        assert r.site.requested == []
        assert r.browser.created == []


async def test_scope_denied_url_never_reaches_the_browser(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        outcome = await r.open(url="https://127.0.0.1/admin", route="browser")
        (item,) = items(outcome)
        assert item["status"] == "failed"
        assert codes(item) == ["access_restricted"]
        assert r.browser.created == []
        assert r.browser.navigations == []


# Challenges


async def test_challenge_pass_without_permission_is_refused_with_issue(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        r.site.pages[CHALLENGE_URL] = Page(CHALLENGE)
        outcome = await r.open(RENDERER, url=CHALLENGE_URL, challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "failed"
        (issue,) = item["issues"]
        assert issue["code"] == "access_restricted"
        assert "browser_challenge" in issue["message"]
        assert item["retrieval"]["capture"]["method"] == "http"
        assert item["retrieval"]["artifacts"] == []
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]
        assert r.browser.created == []
        assert r.published() == 0


async def test_challenge_refused_by_the_operator_setting_names_it(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[CHALLENGE_URL] = Page(CHALLENGE)
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, challenges="pass")
        (item,) = items(outcome)
        (issue,) = item["issues"]
        assert issue["code"] == "access_restricted"
        assert "retrieval.challenges" in issue["message"]
        assert r.browser.created == []


async def test_route_http_challenge_fails_access_restricted(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        r.site.pages[CHALLENGE_URL] = Page(CHALLENGE)
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, route="http", challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "failed"
        assert codes(item) == ["access_restricted"]
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]
        assert item["retrieval"]["artifacts"] == []
        assert r.browser.created == []
        assert r.published() == 0


@pytest.mark.parametrize("marked", [MARKED, (("x_px_blocked", "1"),)], ids=["cloudflare", "perimeterx"])
async def test_marked_403_escalates_with_pass_honored(tmp_path: Path, marked: tuple[tuple[str, str], ...]) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        forbidden = pc.Issue("access_restricted", "the server refused the request")
        r.site.pages[CHALLENGE_URL] = Page(None, status=403, metadata=marked, issues=(forbidden,), outcome="failed")
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "completed", item
        assert item["retrieval"]["capture"]["method"] == "browser"
        assert conditions(item) == ["auto_escalated:challenge", "challenge_encountered", "challenge_cleared"]
        assert len(r.browser.navigations) == 1
        r.nothing_open()


async def test_a_header_marked_407_keeps_its_status_issue_and_records_the_challenge(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[CHALLENGE_URL] = Page(b"", status=407, metadata=MARKED)
        outcome = await r.open(url=CHALLENGE_URL)
        (item,) = items(outcome)
        assert item["status"] == "failed"
        (issue,) = item["issues"]
        assert issue["code"] == "access_restricted"
        assert issue["message"] == "the source requires proxy authentication"
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]
        assert r.published() == 0


async def test_marked_429_keeps_its_own_issue(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        limited = pc.Issue("rate_limited", "slow down", retryable=True, retry_after_ms=1000)
        r.site.pages[CHALLENGE_URL] = Page(None, status=429, metadata=MARKED, issues=(limited,), outcome="failed")
        outcome = await r.open(url=CHALLENGE_URL)
        (item,) = items(outcome)
        assert codes(item) == ["rate_limited"]
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]


async def test_an_escalated_render_obeys_the_hold_an_http_429_created(tmp_path: Path) -> None:
    """A 429 with a Retry-After answered over HTTP holds its origin; a later ``auto`` item there escalated to a
    render waits the hold out before navigating, or answers ``rate_limited`` without navigating when the hold
    outlasts its deadline (TC-062)."""
    holds = OriginHolds(max_hold_ms=600_000, max_entries=16)
    limited = "https://example.org/limited"
    async with rig(tmp_path, holds=holds) as r:
        r.site.pages[limited] = Page(b"slow down", status=429, media_type="text/plain", retry_after_ms=800)
        r.site.pages[SHELL_URL] = Page(SHELL)
        (first,) = items(await r.open(url=limited))
        assert codes(first) == ["rate_limited"]
        remaining = holds.remaining_s(SHELL_URL)
        assert 0.0 < remaining <= 0.8
        started = time.monotonic()
        (waited,) = items(await r.open(url=SHELL_URL))
        assert time.monotonic() - started >= remaining - 0.05
        assert waited["status"] == "completed", waited
        assert waited["retrieval"]["capture"]["method"] == "browser"
        assert conditions(waited) == ["auto_escalated:script_shell", "origin_hold_waited"]
        assert len(r.browser.navigations) == 1

        r.site.pages[limited] = Page(b"slow down", status=429, media_type="text/plain", retry_after_ms=30_000)
        await r.open(url=limited)
        published = r.published()
        started = time.monotonic()
        (refused,) = items(await r.open(url=SHELL_URL, execution={"timeout_ms": 5000}))
        assert time.monotonic() - started < 2.0
        assert len(r.browser.navigations) == 1
        assert refused["status"] == "failed"
        assert "retrieval" not in refused
        (issue,) = refused["issues"]
        assert (issue["code"], issue["message"], issue["retryable"]) == ("rate_limited", ORIGIN_HOLD_MESSAGE, True)
        assert 25_000 < issue["retry_after_ms"] <= 30_000
        assert r.published() == published
        r.nothing_open()


async def test_404_page_is_published_and_partial(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        missing = "https://example.org/missing"
        r.site.pages[missing] = Page(b"<html><body><p>Not found</p></body></html>", status=404)
        for route in ("auto", "http"):
            outcome = await r.open(url=missing, route=route)
            (item,) = items(outcome)
            assert item["status"] == "partial", item
            (issue,) = item["issues"]
            assert issue["code"] == "retrieval_failed"
            assert issue["message"] == "the page answered HTTP 404"
            assert issue["retryable"] is False
            assert item["retrieval"]["capture"]["method"] == "http"
            (artifact,) = item["retrieval"]["artifacts"]
            assert artifact["representation"] == "original"
            assert outcome.status is Status.PARTIAL
        assert r.browser.created == []


async def test_503_page_is_partial_retrieval_failed(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        busy = "https://example.org/busy"
        r.site.pages[busy] = Page(SHELL, status=503)
        outcome = await r.open(CHALLENGER, url=busy, challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "partial", item
        (issue,) = item["issues"]
        assert issue["code"] == "retrieval_failed"
        assert issue["message"] == "the page answered HTTP 503"
        assert issue["retryable"] is True
        assert item["retrieval"]["capture"]["method"] == "http"
        assert len(item["retrieval"]["artifacts"]) == 1
        assert r.browser.created == []


async def test_last_attempt_still_retryable_publishes_partial_with_retried(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        busy = "https://example.org/busy"
        r.site.pages[busy] = Page(STATIC, status=503, conditions=("retried:2",))
        outcome = await r.open(url=busy)
        (item,) = items(outcome)
        assert item["status"] == "partial", item
        (issue,) = item["issues"]
        assert issue["code"] == "retrieval_failed"
        assert issue["retryable"] is True
        assert conditions(item) == ["retried:2"]
        assert len(item["retrieval"]["artifacts"]) == 1


async def test_marked_503_still_escalates_when_pass_is_honored(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        r.site.pages[CHALLENGE_URL] = Page(CHALLENGE, status=503)
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "completed", item
        assert item["retrieval"]["capture"]["method"] == "browser"
        assert conditions(item) == ["auto_escalated:challenge", "challenge_encountered", "challenge_cleared"]
        assert len(r.browser.navigations) == 1
        r.nothing_open()


async def test_refused_marked_503_carries_only_the_challenge_refusal(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[CHALLENGE_URL] = Page(CHALLENGE, status=503)
        outcome = await r.open(url=CHALLENGE_URL)
        (item,) = items(outcome)
        assert item["status"] == "failed"
        (issue,) = item["issues"]
        assert issue["code"] == "access_restricted"
        assert "access challenge" in issue["message"]
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]
        assert item["retrieval"]["artifacts"] == []
        assert r.published() == 0


async def test_marked_404_keeps_its_status_issue_and_publishes_nothing(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        r.site.pages[CHALLENGE_URL] = Page(CHALLENGE, status=404)
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "failed"
        (issue,) = item["issues"]
        assert issue["code"] == "retrieval_failed"
        assert issue["message"] == "the page answered HTTP 404"
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]
        assert item["retrieval"]["artifacts"] == []
        assert r.published() == 0
        assert r.browser.created == []


SENTINEL = b"PR3F1X-SENTINEL-7Q"
MARKED_PREFIX = b"<html><body><div id='cf-challenge-running'>" + SENTINEL + b"</div></body></html>"
FORBIDDEN = pc.Issue("access_restricted", "the source refused access")
UNAUTHORIZED = pc.Issue("unauthorized", "the source requires authentication")


async def test_body_marked_403_escalates_when_pass_is_honored(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive", "auto_render_inspect_bytes": 4096}) as r:
        r.site.pages[CHALLENGE_URL] = Page(
            None, status=403, issues=(FORBIDDEN,), outcome="failed", prefix=MARKED_PREFIX
        )
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "completed", item
        assert item["retrieval"]["capture"]["method"] == "browser"
        assert conditions(item) == ["auto_escalated:challenge", "challenge_encountered", "challenge_cleared"]
        assert r.site.inspect_bytes == [4096]
        assert len(r.browser.navigations) == 1
        r.nothing_open()


async def test_body_marked_403_is_refused_without_pass(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[CHALLENGE_URL] = Page(
            None, status=403, issues=(FORBIDDEN,), outcome="failed", prefix=MARKED_PREFIX
        )
        outcome = await r.open(url=CHALLENGE_URL)
        (item,) = items(outcome)
        assert item["status"] == "failed"
        (issue,) = item["issues"]
        assert issue["code"] == "access_restricted"
        assert "access challenge" in issue["message"]
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]
        assert r.browser.created == []


@pytest.mark.parametrize(
    ("status", "issue"),
    [
        (401, UNAUTHORIZED),
        (407, pc.Issue("access_restricted", "the source requires proxy authentication")),
        (429, pc.Issue("rate_limited", "the source is limiting the rate of requests", retryable=True)),
    ],
)
async def test_a_body_marked_401_407_or_429_keeps_its_status_issue_and_records_the_challenge(
    tmp_path: Path, status: int, issue: pc.Issue
) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        r.site.pages[CHALLENGE_URL] = Page(None, status=status, issues=(issue,), outcome="failed", prefix=MARKED_PREFIX)
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "failed"
        assert [(wire["code"], wire["message"]) for wire in item["issues"]] == [(issue.code, issue.message)]
        assert item["retrieval"]["capture"]["method"] == "http"
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]
        assert item["retrieval"]["artifacts"] == []
        assert r.browser.created == []
        assert r.browser.navigations == []
        assert r.published() == 0


async def test_inspection_prefix_never_reaches_an_artifact_or_the_wire(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    plain = b"<html><body><p>" + SENTINEL + b"</p></body></html>"
    urls = {
        "https://example.org/escalated": Page(
            None, status=403, issues=(FORBIDDEN,), outcome="failed", prefix=MARKED_PREFIX
        ),
        "https://example.org/unauthorized": Page(
            None, status=401, issues=(UNAUTHORIZED,), outcome="failed", prefix=MARKED_PREFIX
        ),
        "https://example.org/plain": Page(None, status=403, issues=(FORBIDDEN,), outcome="failed", prefix=plain),
    }
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        r.site.pages.update(urls)
        outcome = await r.open(CHALLENGER, urls=list(urls), challenges="pass")
        escalated, unauthorized, refused = items(outcome)
        assert escalated["retrieval"]["capture"]["method"] == "browser"
        assert codes(unauthorized) == ["unauthorized"]
        assert codes(refused) == ["access_restricted"]
        assert "retrieval" not in refused
        wire = json.dumps({"result": outcome.result, "issues": [issue.to_wire() for issue in outcome.issues]})
        assert SENTINEL.decode() not in wire
        assert SENTINEL.decode() not in caplog.text
        assert r.published() == 1
        stored = [path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()]
        assert stored
        assert not any(SENTINEL in data for data in stored)


async def test_route_browser_with_render_false_is_invalid(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        dispatcher = ToolDispatcher(
            REGISTRY,
            handlers={"web_open": r.handler},
            policy=_Granted(),
            profile=profile_tools("full"),
            max_request_bytes=65536,
            argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
            cancel_grace_seconds=0.5,
            admission=None,
            max_wait_seconds=1.0,
        )
        body = json.dumps({"url": STATIC_URL, "route": "browser", "render": False}).encode()
        for context in (PLAIN, RENDERER):
            rejected = await dispatcher.invoke_body("web_open", body, context, principal="principal-a")
            assert rejected.kind is DispatchKind.INVALID_REQUEST
            assert rejected.envelope is not None
            (issue,) = rejected.envelope["issues"]
            assert issue["code"] == "invalid_request"
            assert "render: false contradicts route: browser" in issue["message"]
        assert r.site.requested == []
        assert r.browser.created == []
        assert r.browser.navigations == []
        assert r.sessions._live == {}
        assert r.published() == 0


async def test_browser_route_challenge_refusal_names_the_missing_layer(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        r.browser.dom = CHALLENGE
        outcome = await r.open(RENDERER, url=CHALLENGE_URL, route="browser", challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "failed"
        (issue,) = item["issues"]
        assert issue["code"] == "access_restricted"
        assert "browser_challenge" in issue["message"]
        assert item["retrieval"]["capture"]["method"] == "browser"
        assert conditions(item) == ["challenge_encountered", "challenge_not_cleared"]
        assert r.published() == 0
        r.nothing_open()


# The envelope


async def test_output_validates_against_web_open_output(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        r.site.pages[SHELL_URL] = Page(SHELL)
        r.site.pages[CHALLENGE_URL] = Page(CHALLENGE)
        dispatcher = ToolDispatcher(
            REGISTRY,
            handlers={"web_open": r.handler},
            policy=_Granted(),
            profile=profile_tools("full"),
            max_request_bytes=65536,
            argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
            cancel_grace_seconds=0.5,
            admission=None,
            max_wait_seconds=1.0,
        )
        arguments = {"urls": [STATIC_URL, SHELL_URL, CHALLENGE_URL, "https://127.0.0.1/"], "representation": "text"}
        for context in (CHALLENGER, PLAIN):
            result = await dispatcher.invoke_body(
                "web_open", json.dumps(arguments).encode(), context, principal="principal-a"
            )
            assert result.kind is DispatchKind.OUTCOME
            envelope = result.envelope
            assert envelope is not None
            assert_valid(OUTPUT_SCHEMA, envelope)
            assert envelope["status"] == "partial", envelope
            assert len(envelope["result"]["items"]) == 4
        rejected = await dispatcher.invoke_body(
            "web_open", json.dumps({"url": STATIC_URL, "route": "http", "render": True}).encode(), CHALLENGER
        )
        assert rejected.kind is DispatchKind.INVALID_REQUEST


class _Granted:
    def permits(self, context: InvocationContext, tool: str) -> bool:
        return tool in context.permissions


# Freshness, cancellation over HTTP, output bounds and asynchronous calls


@pytest.mark.parametrize("freshness", ["cache_only", "revalidate"])
@pytest.mark.parametrize(
    "arguments",
    [
        {"route": "browser"},
        {"render": True},
        {"representation": "image"},
        {"route": "http"},
        {},
    ],
)
async def test_unavailable_freshness_fails_every_route_without_activity(
    tmp_path: Path, freshness: str, arguments: dict[str, Any]
) -> None:
    async with rig(tmp_path) as r:
        outcome = await r.open(url=STATIC_URL, freshness=freshness, **arguments)
        (item,) = items(outcome)
        assert item["status"] == "failed"
        (issue,) = item["issues"]
        assert issue["code"] == "unsupported_capability"
        assert freshness in issue["message"]
        assert r.site.requested == []
        assert r.browser.created == []
        assert outcome.status is Status.FAILED


@pytest.mark.gate("R-G19")
async def test_cancel_mid_fetch_and_mid_escalation_leaves_nothing_behind(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"batch_concurrency": 2}) as r:
        held = "https://example.org/held"
        r.site.pages[held] = Page(staged_gate=asyncio.Event())
        r.site.pages[SHELL_URL] = Page(SHELL)
        r.browser.navigate_gate = asyncio.Event()
        r.browser.honor_cancellation = True
        call = Invocation(
            request_id="req_cancel_http",
            tool="web_open",
            arguments={"urls": [held, SHELL_URL, STATIC_URL]},
            context=RENDERER,
            principal="principal-a",
        )
        task = asyncio.ensure_future(r.open(invocation=call))
        await until(lambda: len(r.browser.navigations) == 1 and len(list(tmp_path.glob("grenslan-staging-*/*"))) == 1)
        call.cancellation.cancel(CancelReason.CANCELED)
        outcome = await task
        assert outcome.status is Status.CANCELED
        assert [item["status"] for item in items(outcome)] == ["cancelled"] * 3
        assert list(tmp_path.glob("grenslan-staging-*")) == []
        assert r.published() == 0
        r.nothing_open()


MULTIBYTE = "Grüße, 漢字 und Ölgemälde. " * 300


@pytest.mark.parametrize("mode", ["sync", "async"])
async def test_text_batch_is_trimmed_to_the_output_limit(tmp_path: Path, mode: str) -> None:
    limit = 40_000
    async with rig(tmp_path) as r:
        r.browser.text = MULTIBYTE
        arguments: dict[str, Any] = {
            "urls": [STATIC_URL] * 10,
            "route": "browser",
            "representation": "text",
            "execution": {"max_output_bytes": limit},
        }
        if mode == "sync":
            outcome = await r.open(**arguments)
            assert outcome.status is Status.PARTIAL
            result: dict[str, Any] = dict(outcome.result or {})
            issues = [issue.to_wire() for issue in outcome.issues]
        else:
            arguments["execution"] = {**arguments["execution"], "mode": "async"}
            async with operations(r) as dispatch:
                output = await dispatch.finished(arguments, OPERATOR)
            assert output["status"] == "partial"
            result, issues = output["result"], output["issues"]
        assert len(json.dumps(result, ensure_ascii=False).encode("utf-8")) <= limit
        listed = result["items"]
        assert len(listed) == 10
        for item in listed:
            assert item["retrieval"]["capture"]["method"] == "browser"
            assert len(item["retrieval"]["artifacts"]) == 1
        texts = [item["retrieval"].get("content", [{}])[0].get("text") for item in listed]
        assert texts[0] == MULTIBYTE
        assert texts[-1] is None
        trimmed = sorted(issue["item_index"] for issue in issues if issue["code"] == "resource_limit")
        assert trimmed
        assert trimmed[-1] == 9
        assert all(text is None or (text and MULTIBYTE.startswith(text)) for text in texts)
        for index, item in enumerate(listed):
            if index in trimmed:
                assert item["status"] == "partial"
                assert item["retrieval"]["omitted"] is True
                assert "resource_limit" in codes(item)
                for entry in item["retrieval"].get("content", ()):
                    assert entry["locator"] == {
                        "type": "offset",
                        "character_range": {"start": 0, "end": len(entry["text"])},
                    }
            else:
                assert item["status"] == "completed"
                assert "omitted" not in item["retrieval"]
                assert item["retrieval"]["content"][0]["locator"] == {"type": "whole"}


@pytest.mark.parametrize("mode", ["sync", "async"])
async def test_items_over_the_limit_without_inline_content_fail_and_release_everything(
    tmp_path: Path, mode: str
) -> None:
    limit = 2000
    async with rig(tmp_path) as r:
        arguments: dict[str, Any] = {"urls": [STATIC_URL] * 5, "execution": {"max_output_bytes": limit}}
        if mode == "sync":
            outcome = await r.open(**arguments)
            assert outcome.status is Status.FAILED
            assert outcome.result is None
            issues = [issue.to_wire() for issue in outcome.issues]
        else:
            arguments["execution"] = {**arguments["execution"], "mode": "async"}
            async with operations(r) as dispatch:
                output = await dispatch.finished(arguments, OPERATOR)
            assert output["status"] == "failed"
            assert output["result"] is None
            issues = output["issues"]
        (issue,) = issues
        assert issue["code"] == "resource_limit"
        assert f"output limit of {limit} bytes" in issue["message"]
        assert "max_output_bytes" in issue["message"]
        assert len(r.site.requested) == 5
        assert r.published() == 0


async def test_render_text_cut_at_its_cap_is_located_as_an_offset(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.browser.text = "word " * 5000
        outcome = await r.open(url=STATIC_URL, route="browser", representation="text")
        (item,) = items(outcome)
        assert item["status"] == "partial"
        assert "resource_limit" in codes(item)
        assert item["retrieval"]["omitted"] is True
        (content,) = item["retrieval"]["content"]
        assert content["locator"] == {"type": "offset", "character_range": {"start": 0, "end": len(content["text"])}}
        assert len(content["text"]) <= 16_000
        assert outcome.status is Status.PARTIAL


async def test_an_unrelated_resource_limit_issue_leaves_rendered_text_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path) as r:
        render = r.sessions.render
        # A download refused during the navigation is reported without a provider, like a text cut.
        refused_download = Issue(
            IssueCode.RESOURCE_LIMIT, "a download the page started was over the allowance", retryable=False
        )

        async def with_refused_download(*args: Any, **kwargs: Any) -> Any:
            answer = await render(*args, **kwargs)
            return dataclasses.replace(answer, outcome="partial", issues=(*answer.issues, refused_download))

        monkeypatch.setattr(r.sessions, "render", with_refused_download)
        outcome = await r.open(url=STATIC_URL, route="browser", representation="text")
        (item,) = items(outcome)
        assert item["status"] == "partial"
        assert codes(item) == ["resource_limit"]
        assert "omitted" not in item["retrieval"]
        (content,) = item["retrieval"]["content"]
        assert content["text"] == "Fixture text"
        assert content["locator"] == {"type": "whole"}


async def test_a_result_that_cannot_be_built_releases_what_the_items_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unbuildable(result: dict[str, Any], limit: int) -> bool:
        raise RuntimeError("the result could not be bounded")

    async with rig(tmp_path) as r:
        monkeypatch.setattr(web_open_module, "_bound_output", unbuildable)
        with pytest.raises(RuntimeError, match="could not be bounded"):
            await r.open(urls=[STATIC_URL, SHELL_URL], route="http")
        assert sorted(r.site.requested) == sorted([STATIC_URL, SHELL_URL])
        assert r.published() == 0


async def test_unexplained_failures_and_partials_carry_an_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path) as r:
        # The provider contract refuses a failed result without an issue; the core answers it as internal_error.
        silent = "https://example.org/silent"
        r.site.pages[silent] = Page(None, outcome="failed")
        failed = await r.open(url=silent)
        (item,) = items(failed)
        assert item["status"] == "failed"
        assert codes(item) == ["internal_error"]
        assert [issue.item_index for issue in failed.issues] == [0]

        render = r.sessions.render

        async def quiet(*args: Any, **kwargs: Any) -> Any:
            return dataclasses.replace(await render(*args, **kwargs), outcome="partial", issues=())

        monkeypatch.setattr(r.sessions, "render", quiet)
        partial = await r.open(url=STATIC_URL, route="browser")
        (item,) = items(partial)
        assert item["status"] == "partial"
        assert codes(item) == ["internal_error"]
        assert partial.status is Status.PARTIAL
        assert partial.issues


async def test_route_http_challenge_names_the_layer_that_refused_pass(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[CHALLENGE_URL] = Page(CHALLENGE)
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, route="http", challenges="pass")
        (issue,) = items(outcome)[0]["issues"]
        assert "route: http" in issue["message"]
        assert "retrieval.challenges" in issue["message"]


OPERATION_TOOLS = ("operation_status", "operation_results", "operation_cancel")
OPERATOR = InvocationContext(
    "app-a", "user-1", "agent-1", "i-1", permissions=BASE | {RENDER_PERMISSION, *OPERATION_TOOLS}
)


@dataclass
class Operations:
    dispatcher: ToolDispatcher
    admission: Admission
    store: OperationStore

    async def finished(
        self, arguments: Mapping[str, Any], context: InvocationContext, tool: str = "web_open"
    ) -> dict[str, Any]:
        """Start ``arguments`` as an operation, wait for it to end and return its final state, result and issues."""
        return await self.ended(await self.start(arguments, context, tool), context, tool)

    async def start(self, arguments: Mapping[str, Any], context: InvocationContext, tool: str = "web_open") -> str:
        """Start ``arguments`` as an operation of ``principal-a``; its operation ID."""
        accepted = await self.dispatcher.invoke(tool, dict(arguments), context, principal="principal-a")
        assert accepted.envelope is not None
        assert accepted.envelope["status"] == "accepted", accepted.envelope
        operation_id = accepted.envelope["operation"]["operation_id"]
        assert isinstance(operation_id, str)
        return operation_id

    async def state(self, operation_id: str, context: InvocationContext) -> dict[str, Any]:
        """The ``operation_status`` envelope for ``operation_id``."""
        status = await self.dispatcher.invoke("operation_status", {"operation_id": operation_id}, context)
        assert status.envelope is not None
        return status.envelope

    async def idle(self) -> None:
        """Wait until no admitted work is running, including work whose operation was discarded."""
        await until(lambda: self.admission.running() == 0)

    async def ended(self, operation_id: str, context: InvocationContext, tool: str = "web_open") -> dict[str, Any]:
        """Wait for ``operation_id`` to end and return its final state, result and issues."""
        with anyio.fail_after(10):
            while True:
                status = await self.dispatcher.invoke("operation_status", {"operation_id": operation_id}, context)
                assert status.envelope is not None
                if status.envelope["result"]["operation"]["state"] not in ("queued", "running"):
                    break
                await anyio.sleep(0.01)
        results = await self.dispatcher.invoke("operation_results", {"operation_id": operation_id}, context)
        assert results.envelope is not None
        assert_valid(RESULTS_SCHEMA, results.envelope)
        found = results.envelope["result"]
        output = found.get("output")
        if output is not None:
            assert output["tool_name"] == tool
        return {
            "status": found["operation"]["state"],
            "result": None if output is None else output["result"],
            "issues": found["operation_issues"],
        }


@contextlib.asynccontextmanager
async def operations(
    r: Rig, *, reach: Reach | None = None, handlers: Mapping[str, Any] | None = None
) -> AsyncIterator[Operations]:
    settings = ExecutionSettings(**EXECUTION)
    admission = Admission(max_concurrent=4, max_per_application=4, max_waiting=8)
    store = OperationStore(
        settings, admission, policy=_Granted(), work_timeout_seconds=10, max_output_bytes=1_048_576, reach=reach
    )
    dispatcher = ToolDispatcher(
        REGISTRY,
        handlers={
            "web_open": r.handler,
            "operation_status": OperationStatusHandler(store),
            "operation_results": OperationResultsHandler(store),
            "operation_cancel": OperationCancelHandler(store),
            **(handlers or {}),
        },
        policy=_Granted(),
        profile=profile_tools("full"),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
        cancel_grace_seconds=0.5,
        admission=admission,
        max_wait_seconds=1.0,
        operations=store,
    )
    async with anyio.create_task_group() as group:
        await group.start(store.run)
        yield Operations(dispatcher, admission, store)
        group.cancel_scope.cancel()


async def test_async_open_publishes_an_artifact_its_caller_can_read(tmp_path: Path) -> None:
    async with rig(tmp_path) as r, operations(r) as dispatch:
        output = await dispatch.finished({"url": STATIC_URL, "execution": {"mode": "async"}}, OPERATOR)
        assert output["status"] == "completed", output
        (item,) = output["result"]["items"]
        (artifact,) = item["retrieval"]["artifacts"]
        async with r.artifacts.store.deliver(OPERATOR, artifact["artifact_id"]) as delivery:
            assert await delivery.read_all() == STATIC


@dataclass
class Credentials:
    """The ingress authority: each principal reaches, for any owner, the tools and permissions it holds."""

    held: dict[object, set[str]] = field(
        default_factory=lambda: {principal: set(OPERATOR.permissions) for principal in ("principal-a", "principal-b")}
    )
    callbacks: list[Callable[[], None]] = field(default_factory=list)

    def still_reaches(self, principal: object, owner: Owner, tool: str) -> bool:
        return tool in self.held.get(principal, set())

    def on_replace(self, callback: Callable[[], None]) -> None:
        self.callbacks.append(callback)

    def revoke(self, principal: object, *tools: str) -> None:
        """Withdraw ``tools`` from ``principal``, or its whole credential when none are named, and re-check."""
        if tools:
            self.held[principal] -= set(tools)
        else:
            del self.held[principal]
        for callback in list(self.callbacks):
            callback()


@pytest.mark.gate("R-G21")
@pytest.mark.parametrize("revoked", [(RENDER_PERMISSION,), ()], ids=["browser_render", "credential"])
async def test_revoking_an_async_open_mid_render_ends_its_transient_session(
    tmp_path: Path, revoked: tuple[str, ...]
) -> None:
    reach = Credentials()
    async with rig(tmp_path, reach=reach) as r, operations(r, reach=reach) as dispatch:
        r.browser.navigate_gate = asyncio.Event()
        arguments = {"url": STATIC_URL, "route": "browser", "execution": {"mode": "async"}}
        operation_id = await dispatch.start(arguments, OPERATOR)
        await until(lambda: len(r.browser.navigations) == 1)
        # Revoking another credential leaves the work of the one that started the operation running.
        reach.revoke("principal-b")
        (session,) = r.sessions._live.values()
        assert not session.discarded
        reach.revoke("principal-a", *revoked)
        r.browser.navigate_gate.set()
        await dispatch.idle()
        r.nothing_open()
        assert r.published() == 0
        if revoked:
            output = await dispatch.ended(operation_id, OPERATOR)
            assert output["status"] == "failed"
            (item,) = output["result"]["items"]
            assert codes(item) == ["unauthorized"]
            assert "retrieval" not in item
        else:
            # The operation is discarded with the credential, so it reads as unknown.
            envelope = await dispatch.state(operation_id, OPERATOR)
            assert envelope["status"] == "failed"
            assert [issue["code"] for issue in envelope["issues"]] == ["not_found"]


@pytest.mark.gate("R-G21")
@pytest.mark.parametrize("revoked", [(ARTIFACT_TOOL,), ()], ids=["artifact_get", "credential"])
async def test_revoking_takes_back_what_a_finished_async_open_published(
    tmp_path: Path, revoked: tuple[str, ...]
) -> None:
    reach = Credentials()
    async with rig(tmp_path, reach=reach) as r, operations(r, reach=reach) as dispatch:
        # The static page is published over direct HTTP; the script-only page escalates to a render.
        r.site.pages[SHELL_URL] = Page(SHELL)
        arguments = {"urls": [STATIC_URL, SHELL_URL], "execution": {"mode": "async"}}
        output = await dispatch.finished(arguments, OPERATOR)
        assert output["status"] == "completed", output
        published = [
            artifact["artifact_id"] for item in output["result"]["items"] for artifact in item["retrieval"]["artifacts"]
        ]
        assert len(published) == 2
        assert [item["retrieval"]["capture"]["method"] for item in output["result"]["items"]] == ["http", "browser"]
        r.nothing_open()

        reach.revoke("principal-b")
        assert r.published() == 2
        reach.revoke("principal-a", *revoked)
        assert r.published() == 0
        for artifact_id in published:
            assert r.artifacts.store.describe(OPERATOR, artifact_id).artifact is None


async def test_a_rendered_item_lists_its_frames_text_and_frame_doms(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.browser.frames = [("https://consent.example/c", b"<p>We use cookies</p>", "We use cookies")]
        outcome = await r.open(url=STATIC_URL, route="browser", representation="text")
        (item,) = items(outcome)
        assert item["status"] == "completed", item.get("issues")
        retrieval = item["retrieval"]
        assert retrieval["frames"] == [{"url": "https://consent.example/c", "inline": False, "text": "We use cookies"}]
        page_dom, frame_dom = retrieval["artifacts"]
        assert "frame_url" not in page_dom["metadata"]
        assert (frame_dom["metadata"]["frame_url"], frame_dom["metadata"]["frame_inline"]) == (
            "https://consent.example/c",
            False,
        )


async def test_a_rendered_item_without_text_has_no_frames_part(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.browser.frames = [("https://consent.example/c", b"<p>We use cookies</p>", "We use cookies")]
        outcome = await r.open(url=STATIC_URL, route="browser")
        (item,) = items(outcome)
        assert "frames" not in item["retrieval"]
        assert len(item["retrieval"]["artifacts"]) == 2


def test_an_output_over_the_limit_drops_frames_before_shortening_the_page_s_text() -> None:
    item: dict[str, Any] = {
        "requested_url": STATIC_URL,
        "status": "completed",
        "issues": [],
        "retrieval": {
            "capture": {},
            "artifacts": [],
            "issues": [],
            "content": [{"text": "page words", "locator": {"type": "whole"}}],
            "frames": [
                {"url": "https://a.example/1", "inline": False, "text": "a" * 400},
                {"url": "https://b.example/2", "inline": False, "text": "b" * 400},
            ],
        },
    }
    result = {"items": [item]}
    limit = len(json.dumps(result, ensure_ascii=False).encode()) - 100
    assert web_open_module._bound_output(result, limit)
    assert item["retrieval"]["frames"] == [{"url": "https://a.example/1", "inline": False, "text": "a" * 400}]
    assert item["retrieval"]["content"][0]["text"] == "page words"
    assert (item["status"], item["retrieval"]["omitted"]) == ("partial", True)
