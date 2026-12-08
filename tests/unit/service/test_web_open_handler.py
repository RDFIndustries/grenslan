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
import json
import secrets
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from artifact_support import Harness, _validator, assert_valid, make_harness
from browser_session_support import (
    FIXTURE_BROWSER,
    FIXTURE_BROWSER_MANIFEST,
    PROVIDER,
    FakeBrowser,
    browser_config,
    browser_settings,
)
from png_fixtures import png_image

from grenslan.config.provider_config import ProviderConfig, validate_provider_config
from grenslan.contracts.envelope import Status
from grenslan.contracts.registry import ToolRegistry
from grenslan.network.backend import system_resolver
from grenslan.providers import contract as pc
from grenslan.providers.registry import Implementation, ImplementationRegistry, InstanceSettings
from grenslan.providers.runtime import ProviderSet
from grenslan.service import browser_sessions
from grenslan.service.artifacts import ARTIFACT_TOOL
from grenslan.service.browser_sessions import BrowserLimits, BrowserSessionStore
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, DispatchKind, Invocation, ToolDispatcher, ToolOutcome
from grenslan.service.execution import LEDGER, BudgetExhausted, CancelReason
from grenslan.service.profiles import CHALLENGE_PERMISSION, RENDER_PERMISSION, profile_tools
from grenslan.service.web_open import WebOpenHandler

from fixture_providers import (
    FIXTURE_RETRIEVAL_IMPLEMENTATION,
    FIXTURE_RETRIEVAL_MANIFEST,
    FixtureRetrievalProvider,
)

REGISTRY = ToolRegistry.load()
OUTPUT_SCHEMA = _validator("web_open_output")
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

    ``navigate_result``, when set, answers every navigation in place of the rendered page.
    """

    def __init__(self) -> None:
        super().__init__()
        self.dom = RENDERED
        self.navigate_result: pc.ProviderResult[pc.BrowserPage] | None = None

    async def navigate(
        self, request: pc.Navigation, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.BrowserPage]:
        answer = await super().navigate(request, context)
        return answer if self.navigate_result is None else self.navigate_result

    async def observe(
        self, request: pc.ObservationRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.Observation]:
        outputs: list[tuple[str, AsyncIterator[bytes]]] = []
        if "dom" in request.include:
            outputs.append(("text/html", _once(self.dom)))
        if "screenshot" in request.include:
            outputs.append(("image/png", _once(PNG)))
        self.stage_outputs = outputs
        return await super().observe(request, context)


@dataclass
class Page:
    """One URL's direct HTTP answer. ``gate`` holds the answer until it is set."""

    body: bytes | None = STATIC
    status: int = 200
    media_type: str = "text/html"
    metadata: tuple[tuple[str, Any], ...] = ()
    issues: tuple[pc.Issue, ...] = ()
    outcome: str = "completed"
    gate: asyncio.Event | None = None
    delay: float = 0.0


@dataclass
class Site:
    """The fixture retrieval provider's pages by URL; it charges the call's budget for every body it serves."""

    pages: dict[str, Page] = field(default_factory=dict)
    requested: list[str] = field(default_factory=list)
    finished: list[str] = field(default_factory=list)
    running: int = 0
    most: int = 0

    async def __call__(
        self, request: pc.RetrievalRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.RetrievalResult]:
        self.requested.append(request.url)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            page = self.pages.get(request.url, Page())
            if page.gate is not None:
                await page.gate.wait()
            if page.delay:
                await asyncio.sleep(page.delay)
            original = None
            if page.body is not None:
                try:
                    LEDGER.charge(context.budget_handle, len(page.body))
                except BudgetExhausted:
                    issue = pc.Issue("resource_limit", "the download allowance is exhausted")
                    return pc.ProviderResult("failed", None, (issue,))
                original = await context.resources.stage(_once(page.body), page.media_type)
            value = pc.RetrievalResult(
                requested_url=request.url,
                final_url=request.url,
                observed_at="2026-12-07T12:00:00.000Z",
                http_status=page.status,
                complete=page.outcome == "completed",
                original=original,
                safe_metadata=page.metadata,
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
    browser: FakeBrowser, site: Site, *, retrieval: Mapping[str, Any] | None = None, with_browser: bool = True
) -> ProviderConfig:
    data = copy.deepcopy(browser_config({PROVIDER: browser_settings()} if with_browser else {}))
    data["providers"][DIRECT] = {
        "family": "retrieval",
        "implementation": FIXTURE_RETRIEVAL_IMPLEMENTATION,
        "enabled": True,
        "network_scope": "public_web",
        "disclosure_scope": "search_queries",
        "limits": {"timeout_ms": 2000},
    }
    data["routing"]["retrieval"] = [DIRECT]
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
    with_browser: bool = True,
) -> AsyncIterator[Rig]:
    browser = PageBrowser()
    site = Site()
    config = provider_config(browser, site, retrieval=retrieval, with_browser=with_browser)
    providers = await ProviderSet.start(config, _registry(browser, site), resolver=system_resolver)
    (tmp_path / "artifacts").mkdir()
    artifacts = make_harness(tmp_path / "artifacts")
    limits = {PROVIDER: BrowserLimits(8, None, None, 300_000, default_profile=browser_settings_profile())}
    sessions = BrowserSessionStore(providers, limits if with_browser else {}, artifacts=artifacts.store)
    handler = WebOpenHandler(
        providers=providers,
        sessions=sessions,
        artifacts=artifacts.store,
        config=config,
        profile=profile_tools(profile),
        staging_root=tmp_path,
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


async def test_cancel_mid_batch_closes_transient_sessions(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"batch_concurrency": 2}) as r:
        r.browser.navigate_gate = asyncio.Event()
        r.browser.honour_cancellation = True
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
        call.cancellation.cancel(CancelReason.CANCELLED)
        outcome = await task
        assert outcome.status is Status.CANCELLED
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


async def test_marked_403_escalates_with_pass_honored(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"challenges": "allow_passive"}) as r:
        forbidden = pc.Issue("access_restricted", "the server refused the request")
        r.site.pages[CHALLENGE_URL] = Page(None, status=403, metadata=MARKED, issues=(forbidden,), outcome="failed")
        outcome = await r.open(CHALLENGER, url=CHALLENGE_URL, challenges="pass")
        (item,) = items(outcome)
        assert item["status"] == "completed", item
        assert item["retrieval"]["capture"]["method"] == "browser"
        assert conditions(item) == ["auto_escalated:challenge", "challenge_encountered", "challenge_cleared"]
        assert len(r.browser.navigations) == 1
        r.nothing_open()


async def test_marked_407_without_issue_fails_access_restricted(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[CHALLENGE_URL] = Page(b"", status=407, metadata=MARKED)
        outcome = await r.open(url=CHALLENGE_URL)
        (item,) = items(outcome)
        assert item["status"] == "failed"
        (issue,) = item["issues"]
        assert issue["code"] == "access_restricted"
        assert "access challenge" in issue["message"]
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
