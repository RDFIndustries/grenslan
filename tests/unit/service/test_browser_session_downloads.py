"""Downloads listed in ``browser_navigate`` and ``browser_interact`` answers (TC-060, R-G10).

Each file an action downloads is published through the call's
``DownloadStaging`` as the original of a capture of its own, under the
effective ``max_download_bytes``, and listed in the answer as an
``{artifact, capture}`` pair. A download that is not kept is reported and makes
the answer partial; a call that does not finish keeps nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from artifact_support import ARTIFACT_SCHEMA, CAPTURE_SCHEMA, Harness, assert_valid, make_harness
from browser_session_support import (
    LIFETIME_MS,
    OBSERVED_AT,
    PAGE_STATE,
    PROFILE,
    PROVIDER,
    WALL,
    FakeBrowser,
    browser_config,
    browser_settings,
    registry,
    validated,
)
from jsonschema import Draft202012Validator, FormatChecker
from test_browser_capture import FETCHER

from grenslan.config.provider_config import ProviderConfig
from grenslan.contracts.envelope import IssueCode, Status
from grenslan.contracts.registry import PACKAGED_REGISTRY
from grenslan.network.backend import system_resolver
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.service.browser_sessions import (
    BrowserSessionStore,
    InteractAnswer,
    InteractRequest,
    NavigateAnswer,
    NavigationRequest,
    ScreenshotOrder,
    browser_limits,
)
from grenslan.service.browser_tools import BrowserInteractHandler, BrowserNavigateHandler
from grenslan.service.dispatch import Invocation, ToolOutcome

pytestmark = pytest.mark.gate("R-G10")

PAGE_URL = "https://example.test/start"
ATTACHMENT = "https://example.test/files/report.pdf"
SCROLL = {"type": "scroll", "direction": "down", "pixels": 10}
OPERATOR_DOWNLOAD_BYTES = 1000


def file_url(index: int) -> str:
    return f"https://example.test/files/{index}.pdf"


class DownloadingBrowser(FakeBrowser):
    """A fake browser whose next navigation or action downloads each of ``files``.

    Each file is streamed in two pieces through ``context.resources.stage_download``; one the staging refuses is
    left out of the page's ``downloads``, as the browser provider leaves it out. The file at ``hold_index`` is held
    after its first piece until ``hold_gate`` is released, and ``holding`` is set meanwhile. With ``attachment`` a
    navigation's target is served as a download: the answer is the session's unchanged page, or ``about:blank``
    under an empty page state when the session has no page yet. With ``unkept`` that navigation answers
    ``partial`` with those issues, as the browser provider reports downloads it did not keep itself (one that timed
    out or passed the browser's byte allowance), none of which reached the staging.
    """

    def __init__(self) -> None:
        super().__init__()
        self.files: list[bytes] = []
        self.attachment = False
        self.hold_index: int | None = None
        self.hold_gate = asyncio.Event()
        self.holding = asyncio.Event()
        self.refusals: list[Exception] = []
        self.unkept: tuple[pc.Issue, ...] = ()

    async def _download(self, context: pc.ProviderExecutionContext) -> tuple[pc.BrowserDownload, ...]:
        files, self.files = self.files, []
        resources = context.resources
        assert isinstance(resources, pc.DownloadAccess)
        kept: list[pc.BrowserDownload] = []
        for index, body in enumerate(files):
            url = file_url(index)
            try:
                resource = await resources.stage_download(
                    self._pieces(index, body),
                    media_type="application/pdf",
                    requested_url=url,
                    final_url=url,
                    generated_by_page=False,
                    filename=f"file-{index}.pdf",
                )
            except Exception as error:  # noqa: BLE001 - a refused download is left out, as the real provider does
                self.refusals.append(error)
                continue
            kept.append(pc.BrowserDownload(url, url, OBSERVED_AT, resource, True, filename=f"file-{index}.pdf"))
        return tuple(kept)

    async def _pieces(self, index: int, body: bytes) -> AsyncIterator[bytes]:
        half = len(body) // 2
        yield body[:half]
        if index == self.hold_index:
            self.holding.set()
            await self.hold_gate.wait()
        yield body[half:]

    async def navigate(
        self, request: pc.Navigation, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.BrowserPage]:
        if not self.attachment:
            result = await super().navigate(request, context)
            if result.value is None:
                return result
            return replace(result, value=replace(result.value, downloads=await self._download(context)))
        self.navigations.append((request, context))
        downloads = await self._download(context)
        current = self.page_urls.get(request.session)
        if current is None:
            page = pc.BrowserPage(request.session, "", "about:blank", OBSERVED_AT, True, downloads=downloads)
        else:
            page = pc.BrowserPage(request.session, PAGE_STATE, current, OBSERVED_AT, True, self.page_title, downloads)
        if self.unkept:
            return pc.ProviderResult("partial", page, self.unkept)
        return pc.ProviderResult("completed", page)

    async def interact(
        self, request: pc.InteractionRequest, context: pc.ProviderExecutionContext
    ) -> pc.ProviderResult[pc.InteractionResult]:
        downloads = await self._download(context)
        result = await super().interact(request, context)
        if result.value is None:
            return result
        page = replace(result.value.page, downloads=downloads, background_writes_refused=self.background_writes)
        return replace(result, value=replace(result.value, page=page))


@dataclass
class Rig:
    fake: DownloadingBrowser
    config: ProviderConfig
    sessions: BrowserSessionStore
    artifacts: Harness

    async def create(self) -> str:
        request = pc.BrowserSessionRequest(PROFILE, LIFETIME_MS, transient=False)
        created = await self.sessions.create(call("browser_session_create"), PROVIDER, request)
        assert created.session is not None, created.issues
        return created.session.session_id

    async def navigate(self, session_id: str, url: str = PAGE_URL, **execution: int) -> NavigateAnswer:
        invocation = call("browser_navigate", execution)
        return await self.sessions.navigate(invocation, session_id, NavigationRequest(url, "load", None))

    async def opened(self) -> tuple[str, str]:
        """A session that has navigated to ``PAGE_URL``: its ID and page state."""
        session_id = await self.create()
        answer = await self.navigate(session_id)
        assert answer.page is not None, answer.issues
        return session_id, answer.page.page_state_id

    async def act(self, session_id: str, page_state_id: str, **execution: int) -> InteractAnswer:
        invocation = call("browser_interact", execution)
        return await self.sessions.interact(invocation, session_id, InteractRequest(page_state_id, SCROLL))

    def assert_empty(self) -> None:
        """The store holds no live record, no reserved byte and no file."""
        assert self.artifacts.store._live == {}
        assert self.artifacts.budget.used == 0
        assert sorted(self.artifacts.directory.iterdir()) == []


def call(tool: str, execution: dict[str, int] | None = None) -> Invocation:
    arguments: dict[str, Any] = {} if not execution else {"execution": dict(execution)}
    return Invocation(
        request_id="req_" + secrets.token_hex(8),
        tool=tool,
        arguments=arguments,
        context=FETCHER,
        principal="principal-a",
    )


@contextlib.asynccontextmanager
async def rig(tmp_path: Path, *, operator_bytes: int = OPERATOR_DOWNLOAD_BYTES, **settings: Any) -> AsyncIterator[Rig]:
    fake = DownloadingBrowser()
    document = browser_config({PROVIDER: browser_settings(**settings)})
    document["providers"][PROVIDER]["limits"]["max_download_bytes"] = operator_bytes
    config = validated(document, fake)
    providers = await ProviderSet.start(config, registry(fake), resolver=system_resolver)
    artifacts = make_harness(tmp_path)
    sessions = BrowserSessionStore(providers, browser_limits(config), artifacts=artifacts.store, wall=lambda: WALL)
    try:
        yield Rig(fake, config, sessions, artifacts)
    finally:
        try:
            await sessions.shutdown()
            await artifacts.store.shutdown(drain_seconds=0)
        finally:
            await providers.shutdown()


def codes(answer: NavigateAnswer | InteractAnswer) -> list[IssueCode]:
    return [issue.code for issue in answer.issues]


def _schema(definition: str) -> Draft202012Validator:
    document = json.loads(PACKAGED_REGISTRY.read_text(encoding="utf-8"))
    schema = {"$schema": document["$schema"], "$defs": document["$defs"], **document["$defs"][definition]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


NAVIGATE_RESULT = _schema("browser_navigate_result")
INTERACT_RESULT = _schema("browser_interact_result")


async def test_an_interact_answer_lists_its_downloads(tmp_path: Path) -> None:
    first, second = b"%PDF-first file", b"%PDF-second file"
    async with rig(tmp_path) as r:
        session_id, page_state = await r.opened()
        r.fake.files = [first, second]
        answer = await r.act(session_id, page_state)
    assert answer.outcome == "completed", answer.issues
    assert answer.page is not None
    assert answer.page.page_state_id == page_state
    assert len(answer.downloads) == 2
    for index, (item, body) in enumerate(zip(answer.downloads, (first, second), strict=True)):
        artifact, capture = item["artifact"], item["capture"]
        assert_valid(ARTIFACT_SCHEMA, artifact)
        assert_valid(CAPTURE_SCHEMA, capture)
        assert artifact["representation"] == "original"
        assert artifact["sha256"] == hashlib.sha256(body).hexdigest()
        assert artifact["capture_id"] == capture["capture_id"]
        assert artifact["metadata"]["filename"] == f"file-{index}.pdf"
        assert session_id in artifact["metadata"]["description"]
        assert (capture["requested_url"], capture["final_url"]) == (file_url(index), file_url(index))
    assert answer.downloads[0]["capture"]["capture_id"] != answer.downloads[1]["capture"]["capture_id"]


async def test_an_interact_download_capture_records_background_writes(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state = await r.opened()
        r.fake.files = [b"%PDF-file"]
        r.fake.background_writes = 4
        answer = await r.act(session_id, page_state)
    assert answer.outcome == "completed", answer.issues
    (item,) = answer.downloads
    assert item["capture"]["retrieval_conditions"] == ["background_writes_refused:4"]


async def test_an_interact_answer_with_a_download_not_kept_is_partial(tmp_path: Path) -> None:
    async with rig(tmp_path, max_downloads_per_action=1) as r:
        session_id, page_state = await r.opened()
        r.fake.files = [b"%PDF-kept", b"%PDF-refused"]
        answer = await r.act(session_id, page_state)
    assert answer.outcome == "partial"
    assert answer.page is not None
    assert len(answer.downloads) == 1
    assert codes(answer) == [IssueCode.RESOURCE_LIMIT]
    assert "more than 1 downloads" in answer.issues[0].message


async def test_a_first_navigation_that_only_downloads_has_no_page(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.attachment = True
        r.fake.files = [b"%PDF-attachment"]
        session_id = await r.create()
        answer = await r.navigate(session_id, ATTACHMENT)
        refused = await r.act(session_id, "ps_none")
    assert answer.outcome == "completed", answer.issues
    assert answer.page is None
    assert answer.issues == ()
    assert len(answer.downloads) == 1
    assert answer.downloads[0]["capture"]["final_url"] == file_url(0)
    assert (refused.outcome, [issue.message for issue in refused.issues]) == ("failed", ["the session has no page"])


async def test_a_navigation_download_keeps_the_previous_document_url(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state = await r.opened()
        r.fake.attachment = True
        r.fake.files = [b"%PDF-attachment"]
        answer = await r.navigate(session_id, ATTACHMENT)
        assert answer.page is not None, answer.issues
        shot = await r.sessions.screenshot(
            call("browser_screenshot"), session_id, ScreenshotOrder(answer.page.page_state_id, "viewport")
        )
    assert answer.outcome == "completed", answer.issues
    assert answer.page.page_state_id != page_state
    assert answer.page.url == PAGE_URL
    assert len(answer.downloads) == 1
    assert shot.page is not None, shot.issues
    assert shot.page.capture is not None
    assert shot.page.capture["requested_url"] == PAGE_URL


async def test_a_first_navigation_whose_download_was_not_kept_fails(tmp_path: Path) -> None:
    async with rig(tmp_path, operator_bytes=4) as r:
        r.fake.attachment = True
        r.fake.files = [b"%PDF-too large"]
        session_id = await r.create()
        answer = await r.navigate(session_id, ATTACHMENT)
        refused = await r.act(session_id, "ps_none")
        r.assert_empty()
    assert answer.outcome == "failed"
    assert answer.page is None
    assert answer.downloads == ()
    assert codes(answer) == [IssueCode.RESOURCE_LIMIT]
    assert "4 bytes" in answer.issues[0].message
    assert refused.issues[0].message == "the session has no page"


UNKEPT_BY_THE_BROWSER = [
    pc.Issue("timeout", "a download did not finish before the deadline and was not kept"),
    pc.Issue(
        "resource_limit",
        "a download passed the download limit or the browser's byte allowance and was not kept",
    ),
]


@pytest.mark.parametrize("unkept", UNKEPT_BY_THE_BROWSER, ids=["timed-out", "over-limit"])
async def test_a_first_navigation_whose_download_the_browser_did_not_keep_fails(
    tmp_path: Path, unkept: pc.Issue
) -> None:
    async with rig(tmp_path) as r:
        r.fake.attachment = True
        r.fake.unkept = (unkept,)
        session_id = await r.create()
        answer = await r.navigate(session_id, ATTACHMENT)
        refused = await r.act(session_id, "ps_none")
        r.assert_empty()
    assert answer.outcome == "failed"
    assert answer.page is None
    assert answer.downloads == ()
    assert [(issue.code, issue.message) for issue in answer.issues] == [(unkept.code, unkept.message)]
    assert refused.issues[0].message == "the session has no page"


@pytest.mark.parametrize("unkept", UNKEPT_BY_THE_BROWSER, ids=["timed-out", "over-limit"])
async def test_a_navigation_download_the_browser_did_not_keep_leaves_the_document_url(
    tmp_path: Path, unkept: pc.Issue
) -> None:
    async with rig(tmp_path) as r:
        session_id, _ = await r.opened()
        r.fake.attachment = True
        r.fake.unkept = (unkept,)
        answer = await r.navigate(session_id, ATTACHMENT)
        assert answer.page is not None, answer.issues
        shot = await r.sessions.screenshot(
            call("browser_screenshot"), session_id, ScreenshotOrder(answer.page.page_state_id, "viewport")
        )
    assert answer.outcome == "partial"
    assert answer.page.url == PAGE_URL
    assert answer.downloads == ()
    assert [(issue.code, issue.message) for issue in answer.issues] == [(unkept.code, unkept.message)]
    assert shot.page is not None, shot.issues
    assert shot.page.capture is not None
    assert shot.page.capture["requested_url"] == PAGE_URL


async def test_closing_the_session_mid_download_releases_everything(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state = await r.opened()
        r.fake.files = [b"%PDF-finished", b"%PDF-held"]
        r.fake.hold_index = 1
        acting = asyncio.ensure_future(r.act(session_id, page_state))
        await asyncio.wait_for(r.fake.holding.wait(), 5)
        await r.sessions.close(call("browser_session_close"), session_id)
        answer = await asyncio.wait_for(acting, 5)
        r.assert_empty()
    assert answer.outcome == "interrupted"
    assert answer.downloads == ()


async def test_a_cancelled_call_releases_what_it_downloaded(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state = await r.opened()
        r.fake.files = [b"%PDF-finished", b"%PDF-held"]
        r.fake.hold_index = 1
        acting = asyncio.ensure_future(r.act(session_id, page_state))
        await asyncio.wait_for(r.fake.holding.wait(), 5)
        acting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await acting
        r.assert_empty()


@pytest.mark.parametrize(
    ("operator_bytes", "requested", "limit"),
    [(1000, 5, 5), (8, 10_000, 8), (6, None, 6)],
    ids=["request-lower", "operator-lower", "operator-only"],
)
async def test_the_effective_download_limit_is_the_lower_of_request_and_operator(
    tmp_path: Path, operator_bytes: int, requested: int | None, limit: int
) -> None:
    execution = {} if requested is None else {"max_download_bytes": requested}
    async with rig(tmp_path, operator_bytes=operator_bytes) as r:
        session_id, page_state = await r.opened()
        r.fake.files = [b"x" * limit]
        within = await r.act(session_id, page_state, **execution)
        assert within.page is not None
        r.fake.files = [b"x" * (limit + 1)]
        over = await r.act(session_id, within.page.page_state_id, **execution)
        (_, context), *_ = r.fake.interactions
    assert context.limits.max_download_bytes == limit
    assert within.outcome == "completed", within.issues
    assert len(within.downloads) == 1
    assert over.outcome == "partial"
    assert over.downloads == ()
    assert codes(over) == [IssueCode.RESOURCE_LIMIT]
    assert f"download limit of {limit} bytes" in over.issues[0].message


async def test_the_effective_limit_caps_the_call_total(tmp_path: Path) -> None:
    async with rig(tmp_path, operator_bytes=10) as r:
        session_id, page_state = await r.opened()
        r.fake.files = [b"x" * 6, b"y" * 6]
        answer = await r.act(session_id, page_state)
    assert answer.outcome == "partial"
    assert len(answer.downloads) == 1
    assert codes(answer) == [IssueCode.RESOURCE_LIMIT]


def _wire(outcome: ToolOutcome, schema: Draft202012Validator) -> dict[str, Any] | None:
    if outcome.result is not None:
        errors = sorted(schema.iter_errors(dict(outcome.result)), key=str)
        assert errors == [], errors
    return None if outcome.result is None else dict(outcome.result)


async def test_wire_results_validate_against_the_schemas(tmp_path: Path) -> None:
    async with rig(tmp_path, operator_bytes=8) as r:
        navigate = BrowserNavigateHandler(r.sessions, r.config)
        interact = BrowserInteractHandler(r.sessions, r.config)

        async def navigated(session_id: str, url: str) -> ToolOutcome:
            arguments = {"browser_session_id": session_id, "url": url}
            return await navigate(replace(call("browser_navigate"), arguments=arguments))

        async def acted(session_id: str, page_state_id: str) -> ToolOutcome:
            arguments = {"browser_session_id": session_id, "page_state_id": page_state_id, "action": SCROLL}
            return await interact(replace(call("browser_interact"), arguments=arguments))

        r.fake.attachment = True
        r.fake.files = [b"%PDF-big file"]
        failed = await navigated(await r.create(), ATTACHMENT)
        r.fake.files = [b"%PDF-1"]
        first = await navigated(await r.create(), ATTACHMENT)
        session_id = await r.create()
        r.fake.attachment = False
        plain = await navigated(session_id, PAGE_URL)
        r.fake.attachment = True
        r.fake.files = [b"%PDF-2"]
        kept = await navigated(session_id, ATTACHMENT)
        assert kept.result is not None
        page_state = kept.result["page"]["page_state_id"]
        r.fake.files = [b"%PDF-3", b"%PDF-too big"]
        partial = await acted(session_id, page_state)
        assert partial.result is not None
        r.fake.files = []
        none = await acted(session_id, partial.result["page"]["page_state_id"])

    assert failed.status is Status.FAILED
    assert _wire(failed, NAVIGATE_RESULT) is None
    first_result = _wire(first, NAVIGATE_RESULT)
    assert first.status is Status.COMPLETED
    assert first_result is not None
    assert set(first_result) == {"downloads"}
    assert set(first_result["downloads"][0]) == {"artifact", "capture"}
    plain_result = _wire(plain, NAVIGATE_RESULT)
    assert plain_result is not None
    assert set(plain_result) == {"page"}
    kept_result = _wire(kept, NAVIGATE_RESULT)
    assert kept_result is not None
    assert set(kept_result) == {"page", "downloads"}
    partial_result = _wire(partial, INTERACT_RESULT)
    assert partial.status is Status.PARTIAL
    assert partial_result is not None
    assert len(partial_result["downloads"]) == 1
    none_result = _wire(none, INTERACT_RESULT)
    assert none_result is not None
    assert "downloads" not in none_result


async def test_a_download_names_the_page_its_action_ran_on(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        session_id, page_state = await r.opened()
        r.fake.interact_navigates = True
        r.fake.files = [b"%PDF-from the click"]
        answer = await r.act(session_id, page_state)
        (item,) = answer.downloads
        stored = r.artifacts.store.capture_of(FETCHER, item["artifact"]["artifact_id"])
    assert answer.page is not None
    assert answer.page.page_state_id != page_state
    browser = {"browser_session_id": session_id, "page_state_id": page_state}
    assert item["capture"]["browser"] == browser
    assert stored is not None
    assert stored["browser"] == browser


async def test_a_first_navigation_download_names_only_the_session(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.fake.attachment = True
        r.fake.files = [b"%PDF-attachment"]
        session_id = await r.create()
        answer = await r.navigate(session_id, ATTACHMENT)
    (item,) = answer.downloads
    assert item["capture"]["browser"] == {"browser_session_id": session_id}
    assert_valid(CAPTURE_SCHEMA, item["capture"])
