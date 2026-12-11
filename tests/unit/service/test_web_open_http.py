"""The direct HTTP part of a ``web_open`` item: acquisition, inspection, publication and challenge handling."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import (
    APP_A,
    CAPTURE_SCHEMA,
    NO_FETCH,
    Harness,
    _validator,
    assert_valid,
    invocation,
    make_harness,
)
from boundary_fixtures import destination
from outbound_fixtures import StaticResolver, plain_fixture_server

from grenslan.config.provider_config import validate_provider_config
from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.network.backend import system_resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import (
    HoldAdmission,
    ProviderExecutionContext,
    ProviderResult,
    RetrievalRequest,
    RetrievalResult,
)
from grenslan.providers.contract import (
    Issue as ProviderIssue,
)
from grenslan.providers.registry import Implementation, ImplementationRegistry, InstanceSettings
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.holds import OriginHolds
from grenslan.retrieval.http import DirectHttpProvider
from grenslan.retrieval.staging import RequestStaging
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import LEDGER, InvocationBudget
from grenslan.service.profiles import profile_tools
from grenslan.service.retrieval_cache import build_retrieval_cache
from grenslan.service.web_open import (
    HttpItem,
    WebOpenHandler,
    challenge_failure_item,
    discard_http,
    keep_http,
    open_http,
)

from config_fixtures import connected_config
from fixture_providers import (
    FIXTURE_RETRIEVAL_IMPLEMENTATION,
    FIXTURE_RETRIEVAL_MANIFEST,
    FixtureRetrievalProvider,
    retrieval_providers,
)

ITEM_SCHEMA = _validator("RetrievalItem")
URL = "https://example.org/page"
HTML = b"<html><body><p>Hello there</p><script>1</script></body></html>"
CHALLENGE_HTML = b'<html><body><div id="cf-challenge-running"></div></body></html>'
MARKED = (("cf_mitigated", "challenge"),)


async def _body(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def _serve(
    body: bytes | None = HTML,
    *,
    media_type: str = "text/html",
    status: int = 200,
    final_url: str | None = None,
    metadata: tuple[tuple[str, Any], ...] = (),
    issues: tuple[ProviderIssue, ...] = (),
    outcome: str = "completed",
    calls: list[RetrievalRequest] | None = None,
    prefix: bytes | None = None,
    conditions: tuple[str, ...] = (),
    retry_after_ms: int | None = None,
) -> Any:
    async def behaviour(
        request: RetrievalRequest, context: ProviderExecutionContext
    ) -> ProviderResult[RetrievalResult]:
        if calls is not None:
            calls.append(request)
        original = None if body is None else await context.resources.stage(_body(body), media_type)
        value = RetrievalResult(
            requested_url=request.url,
            final_url=final_url or request.url,
            observed_at="2026-11-29T12:00:00.000Z",
            http_status=status,
            complete=outcome == "completed",
            original=original,
            safe_metadata=metadata,
            retrieval_conditions=conditions,
            inspection_prefix=prefix,
            retry_after_ms=retry_after_ms,
        )
        return ProviderResult(outcome=outcome, value=value, issues=issues)  # type: ignore[arg-type]

    return behaviour


async def _outage(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
    return ProviderResult(
        outcome="failed", value=None, issues=(ProviderIssue(code="network_error", message="no route", retryable=True),)
    )


class Opened:
    def __init__(self, tmp_path: Path, harness: Harness, staging: RequestStaging, budget: InvocationBudget) -> None:
        self.tmp_path = tmp_path
        self.harness = harness
        self.staging = staging
        self.budget = budget
        self.handle = LEDGER.open(budget)

    async def open(
        self,
        behaviour: Any,
        *,
        freshness: Any = "default",
        representation: str = "original",
        settings: RetrievalSettings | None = None,
        origin_gate: Any = None,
    ) -> HttpItem:
        providers = await retrieval_providers({"direct": behaviour})
        return await open_http(
            invocation(),
            providers,
            "direct",
            URL,
            freshness=freshness,
            representation=representation,
            budget=(self.handle, self.budget),
            staging=self.staging,
            settings=settings or RetrievalSettings(),
            origin_gate=origin_gate,
        )

    async def keep(self, http: HttpItem, **kwargs: Any) -> dict[str, Any]:
        item = await keep_http(http, artifacts=self.harness.store, invocation=invocation(), **kwargs)
        assert_valid(ITEM_SCHEMA, item)
        return item

    def fail(self, http: HttpItem, issue: Issue | None = None) -> dict[str, Any]:
        item = challenge_failure_item(http, artifacts=self.harness.store, invocation=invocation(), issue=issue)
        assert_valid(ITEM_SCHEMA, item)
        return item


def _harness(tmp_path: Path) -> Harness:
    (tmp_path / "artifacts").mkdir()
    return make_harness(tmp_path / "artifacts")


@pytest.fixture
async def opened(tmp_path: Path) -> AsyncIterator[Opened]:
    harness = _harness(tmp_path)
    budget = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=10_000_000, output_bytes=1000)
    async with RequestStaging(max_temp_bytes=1_000_000, root=tmp_path) as staging:
        yield Opened(tmp_path, harness, staging, budget)
    await harness.store.shutdown(drain_seconds=0)


def _capture(item: dict[str, Any]) -> dict[str, Any]:
    capture: dict[str, Any] = item["retrieval"]["capture"]
    assert_valid(CAPTURE_SCHEMA, capture)
    return capture


async def test_completed_item_publishes_original_with_http_capture(opened: Opened) -> None:
    http = await opened.open(_serve(final_url="https://example.org/final"))
    item = await opened.keep(http)
    assert item["status"] == "completed"
    assert item["issues"] == []
    capture = _capture(item)
    assert capture["method"] == "http"
    assert capture["cache_status"] == "live"
    assert capture["requested_url"] == URL
    assert capture["final_url"] == "https://example.org/final"
    assert capture["retrieval_conditions"] == ["redirected"]
    assert capture["captured_at"] == "2026-11-29T12:00:00Z"
    (artifact,) = item["retrieval"]["artifacts"]
    assert artifact["representation"] == "original"
    assert artifact["capture_id"] == capture["capture_id"]
    assert artifact["size_bytes"] == len(HTML)
    assert http.disposition == "kept"


async def test_unredirected_item_records_no_conditions(opened: Opened) -> None:
    item = await opened.keep(await opened.open(_serve()))
    assert "retrieval_conditions" not in _capture(item)


async def test_two_opens_of_identical_bytes_have_distinct_capture_ids(opened: Opened) -> None:
    first = await opened.keep(await opened.open(_serve()))
    second = await opened.keep(await opened.open(_serve()))
    assert _capture(first)["capture_id"] != _capture(second)["capture_id"]
    assert first["retrieval"]["artifacts"][0]["sha256"] == second["retrieval"]["artifacts"][0]["sha256"]


async def test_provider_issue_kinds_stay_distinct(opened: Opened) -> None:
    outage = await opened.keep(await opened.open(_outage))
    assert outage["status"] == "failed"
    assert [i["code"] for i in outage["issues"]] == ["network_error"]
    assert "retrieval" not in outage

    forbidden = ProviderIssue(code="access_restricted", message="refused")
    refused = await opened.keep(await opened.open(_serve(None, status=403, issues=(forbidden,), outcome="failed")))
    assert [i["code"] for i in refused["issues"]] == ["access_restricted"]

    limited = ProviderIssue(code="rate_limited", message="slow down", retryable=True, retry_after_ms=3000)
    throttled = await opened.keep(await opened.open(_serve(None, status=429, issues=(limited,), outcome="failed")))
    assert throttled["issues"][0]["code"] == "rate_limited"
    assert throttled["issues"][0]["retry_after_ms"] == 3000

    empty = await opened.keep(await opened.open(_serve(b"")))
    assert empty["status"] == "completed"
    assert empty["issues"] == []
    assert empty["retrieval"]["artifacts"][0]["size_bytes"] == 0


async def test_non_original_representation_adds_unsupported_issue(opened: Opened) -> None:
    item = await opened.keep(await opened.open(_serve(), representation="text"))
    assert item["status"] == "partial"
    assert [i["code"] for i in item["issues"]] == ["unsupported_capability"]
    assert item["retrieval"]["artifacts"][0]["representation"] == "original"
    assert "content" not in item["retrieval"]


async def test_metadata_representation_is_satisfied_by_the_original(opened: Opened) -> None:
    item = await opened.keep(await opened.open(_serve(), representation="metadata"))
    assert item["status"] == "completed"


async def test_cache_only_fails_without_network(opened: Opened) -> None:
    calls: list[RetrievalRequest] = []
    http = await opened.open(_serve(calls=calls), freshness="cache_only")
    assert calls == []
    item = await opened.keep(http)
    assert item["status"] == "failed"
    assert [i["code"] for i in item["issues"]] == ["unsupported_capability"]


@pytest.mark.parametrize("freshness", ["default", "fresh_independent", "revalidate"])
async def test_default_and_fresh_independent_fetch_live(opened: Opened, freshness: str) -> None:
    calls: list[RetrievalRequest] = []
    await opened.open(_serve(calls=calls), freshness=freshness)
    assert [call.freshness for call in calls] == [freshness]


async def test_discarded_original_is_not_published(opened: Opened) -> None:
    http = await opened.open(_serve())
    assert http.original is not None
    discard_http(http)
    assert http.disposition == "discarded"
    assert opened.harness.budget.used == 0
    with pytest.raises(Exception, match="not known"):
        opened.staging.open(http.original.handle)
    with pytest.raises(ValueError, match="already disposed"):
        await opened.keep(http)


async def test_kept_item_cannot_be_discarded_or_kept_twice(opened: Opened) -> None:
    http = await opened.open(_serve())
    await opened.keep(http)
    with pytest.raises(ValueError, match="kept"):
        discard_http(http)
    with pytest.raises(ValueError, match="already disposed"):
        await opened.keep(http)


async def test_challenge_original_is_never_published(opened: Opened) -> None:
    http = await opened.open(_serve(CHALLENGE_HTML))
    assert http.challenge == ("cloudflare.interstitial",)
    with pytest.raises(ValueError, match="never published"):
        await opened.keep(http)
    assert opened.harness.budget.used == 0
    issue = Issue(IssueCode.ACCESS_RESTRICTED, "The page presented an access challenge.")
    item = opened.fail(http, issue)
    assert item["status"] == "failed"
    assert [i["code"] for i in item["issues"]] == ["access_restricted"]
    capture = _capture(item)
    assert capture["method"] == "http"
    assert capture["cache_status"] == "live"
    assert capture["retrieval_conditions"] == ["challenge_encountered", "challenge_not_cleared"]
    assert item["retrieval"]["artifacts"] == []
    assert "content" not in item["retrieval"]
    assert opened.harness.budget.used == 0
    assert http.disposition == "discarded"


async def test_challenge_failure_requires_a_detected_challenge(opened: Opened) -> None:
    http = await opened.open(_serve())
    with pytest.raises(ValueError, match="no challenge"):
        opened.fail(http)


async def test_signals_only_over_inspect_bytes(opened: Opened) -> None:
    visible = b"<p>" + b"x" * 400 + b"</p>"
    body = b"<html><body>" + b"<script>1</script>" + b" " * 2000 + visible + b"</body></html>"
    http = await opened.open(_serve(body), settings=RetrievalSettings(auto_render_inspect_bytes=100))
    assert http.signals is not None
    assert http.signals.inspected_bytes == 100
    assert http.signals.cut
    assert http.signals.script_elements == 1
    assert http.signals.visible_text_chars == 0
    full = await opened.open(_serve(body))
    assert full.signals is not None
    assert not full.signals.cut
    assert full.signals.visible_text_chars >= 400


async def test_challenge_markers_beyond_inspect_bytes_are_not_seen(opened: Opened) -> None:
    body = b"<html><body>" + b" " * 500 + b'<div id="cf-challenge-running"></div></body></html>'
    http = await opened.open(_serve(body), settings=RetrievalSettings(auto_render_inspect_bytes=100))
    assert http.challenge == ()


async def test_signals_are_computed_only_for_html(opened: Opened) -> None:
    http = await opened.open(_serve(b"%PDF-1.7 <script>", media_type="application/pdf"))
    assert http.signals is None
    assert http.challenge == ()
    assert http.media_type == "application/pdf"


async def test_header_challenge_marker_on_a_pdf_is_detected(opened: Opened) -> None:
    http = await opened.open(_serve(b"%PDF-", media_type="application/pdf", metadata=MARKED))
    assert http.challenge == ("cloudflare.header",)


async def test_marked_403_detected_from_headers(opened: Opened) -> None:
    forbidden = ProviderIssue(code="access_restricted", message="refused")
    http = await opened.open(_serve(None, status=403, issues=(forbidden,), outcome="failed", metadata=MARKED))
    assert http.status == 403
    assert http.challenge == ("cloudflare.header",)
    assert [i.code for i in http.issues] == [IssueCode.ACCESS_RESTRICTED]
    assert http.original is None


async def test_px_marked_403_detected_from_headers(opened: Opened) -> None:
    forbidden = ProviderIssue(code="access_restricted", message="refused")
    marked = (("x_px_blocked", "1"),)
    http = await opened.open(_serve(None, status=403, issues=(forbidden,), outcome="failed", metadata=marked))
    assert http.challenge == ("perimeterx.header",)
    assert [i.code for i in http.issues] == [IssueCode.ACCESS_RESTRICTED]
    assert http.original is None


async def test_a_px_header_of_zero_is_not_a_challenge(opened: Opened) -> None:
    forbidden = ProviderIssue(code="access_restricted", message="refused")
    unmarked = (("x_px_blocked", "0"),)
    http = await opened.open(_serve(None, status=403, issues=(forbidden,), outcome="failed", metadata=unmarked))
    assert http.challenge == ()


async def test_marked_429_keeps_rate_limited_and_records_challenge(opened: Opened) -> None:
    limited = ProviderIssue(code="rate_limited", message="slow down", retryable=True, retry_after_ms=1500)
    http = await opened.open(_serve(None, status=429, issues=(limited,), outcome="failed", metadata=MARKED))
    assert http.challenge == ("cloudflare.header",)
    item = opened.fail(http)
    assert [i["code"] for i in item["issues"]] == ["rate_limited"]
    assert item["issues"][0]["retry_after_ms"] == 1500
    assert _capture(item)["retrieval_conditions"] == ["challenge_encountered", "challenge_not_cleared"]
    assert item["retrieval"]["artifacts"] == []


async def test_conditions_are_recorded_after_the_items_own(opened: Opened) -> None:
    http = await opened.open(_serve(final_url="https://example.org/final"))
    item = await opened.keep(http, conditions=("auto_escalated:script_shell",))
    assert _capture(item)["retrieval_conditions"] == ["redirected", "auto_escalated:script_shell"]


@pytest.mark.parametrize("condition", ["challenge_cleared", "challenge_encountered", ""])
async def test_invalid_conditions_are_refused(opened: Opened, condition: str) -> None:
    http = await opened.open(_serve())
    with pytest.raises(ValueError, match="condition"):
        await opened.keep(http, conditions=(condition,))


async def test_discarded_bytes_stay_charged_and_publication_charges_nothing(opened: Opened) -> None:
    async def charging(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
        LEDGER.charge(context.budget_handle, len(HTML))
        served: ProviderResult[RetrievalResult] = await _serve()(request, context)
        return served

    http = await opened.open(charging)
    after_fetch = opened.budget.remaining_download
    await opened.keep(http)
    assert opened.budget.remaining_download == after_fetch
    other = await opened.open(charging)
    drained = opened.budget.remaining_download
    discard_http(other)
    assert opened.budget.remaining_download == drained


async def test_unknown_representation_is_rejected(opened: Opened) -> None:
    with pytest.raises(ValueError, match="representation"):
        await opened.open(_serve(), representation="bogus")


async def test_a_refused_publication_fails_the_item(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    budget = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=10_000_000, output_bytes=1000)
    async with RequestStaging(max_temp_bytes=1_000_000, root=tmp_path) as staging:
        providers = await retrieval_providers({"direct": _serve()})
        http = await open_http(
            invocation(),
            providers,
            "direct",
            URL,
            freshness="default",
            representation="original",
            budget=(LEDGER.open(budget), budget),
            staging=staging,
            settings=RetrievalSettings(),
        )
        item = await keep_http(http, artifacts=harness.store, invocation=invocation(NO_FETCH))
    assert item["status"] == "failed"
    assert "retrieval" not in item
    assert http.disposition == "discarded"
    await harness.store.shutdown(drain_seconds=0)


async def test_challenge_failure_without_any_issue_is_refused(opened: Opened) -> None:
    http = await opened.open(_serve(b"held page", media_type="text/plain", metadata=MARKED))
    assert http.challenge == ("cloudflare.header",)
    assert http.issues == ()
    with pytest.raises(ValueError, match="needs an issue"):
        opened.fail(http)
    assert http.disposition == "held"
    issue = Issue(IssueCode.ACCESS_RESTRICTED, "The page presented an access challenge.")
    assert [i["code"] for i in opened.fail(http, issue)["issues"]] == ["access_restricted"]


async def test_failed_inspection_releases_the_staged_original(opened: Opened, monkeypatch: pytest.MonkeyPatch) -> None:
    staged: list[Any] = []

    async def behaviour(
        request: RetrievalRequest, context: ProviderExecutionContext
    ) -> ProviderResult[RetrievalResult]:
        served: ProviderResult[RetrievalResult] = await _serve()(request, context)
        assert served.value is not None
        staged.append(served.value.original)
        return served

    def broken(*args: Any) -> None:
        raise OSError("read failed")

    monkeypatch.setattr("grenslan.service.web_open._inspect", broken)
    with pytest.raises(OSError, match="read failed"):
        await opened.open(behaviour)
    with pytest.raises(Exception, match="not known"):
        opened.staging.open(staged[0].handle)


async def test_concurrent_keeps_of_one_item_publish_once(opened: Opened) -> None:
    http = await opened.open(_serve())
    outcomes = await asyncio.gather(opened.keep(http), opened.keep(http), return_exceptions=True)
    kept = [o for o in outcomes if isinstance(o, dict)]
    refused = [o for o in outcomes if isinstance(o, ValueError)]
    assert len(kept) == 1
    assert len(refused) == 1
    assert opened.harness.budget.used == len(HTML)


async def test_item_being_kept_cannot_be_discarded(opened: Opened) -> None:
    http = await opened.open(_serve())
    task = asyncio.ensure_future(opened.keep(http))
    await asyncio.sleep(0)
    assert http.disposition == "keeping"
    with pytest.raises(ValueError, match="kept"):
        discard_http(http)
    await task


async def test_bodyless_result_with_other_representation_adds_unsupported_issue(opened: Opened) -> None:
    item = await opened.keep(await opened.open(_serve(None, status=204), representation="text"))
    assert item["status"] == "partial"
    assert [i["code"] for i in item["issues"]] == ["unsupported_capability"]
    assert item["retrieval"]["artifacts"] == []


async def test_server_header_alone_is_not_a_challenge(opened: Opened) -> None:
    html = await opened.open(_serve(metadata=(("server", "cloudflare"),)))
    assert html.challenge == ()
    forbidden = ProviderIssue(code="access_restricted", message="refused")
    refused = await opened.open(
        _serve(None, status=403, issues=(forbidden,), outcome="failed", metadata=(("server", "cloudflare"),))
    )
    assert refused.challenge == ()


# Status issues and the refused-body inspection prefix

FORBIDDEN = ProviderIssue(code="access_restricted", message="the source refused access")
UNAUTHORIZED = ProviderIssue(code="unauthorized", message="the source requires authentication")
SENTINEL = b"PR3F1X-SENTINEL-7Q"
MARKED_PREFIX = b'<html><body><div id="cf-challenge-running">' + SENTINEL + b"</div></body></html>"
PLAIN_PREFIX = b"<html><body><p>" + SENTINEL + b"</p></body></html>"


async def test_404_page_is_published_and_partial(opened: Opened) -> None:
    item = await opened.keep(await opened.open(_serve(b"<html>gone</html>", status=404)))
    assert item["status"] == "partial"
    (issue,) = item["issues"]
    assert issue["code"] == "retrieval_failed"
    assert issue["message"] == "the page answered HTTP 404"
    assert issue["retryable"] is False
    assert issue["provider"] == "direct"
    (artifact,) = item["retrieval"]["artifacts"]
    assert artifact["representation"] == "original"
    assert _capture(item)["method"] == "http"
    assert opened.harness.budget.used == len(b"<html>gone</html>")


async def test_503_page_is_partial_retrieval_failed(opened: Opened) -> None:
    http = await opened.open(_serve(b"busy", media_type="text/plain", status=503, retry_after_ms=9000))
    item = await opened.keep(http)
    assert item["status"] == "partial"
    (issue,) = item["issues"]
    assert issue["code"] == "retrieval_failed"
    assert issue["message"] == "the page answered HTTP 503"
    assert issue["retryable"] is True
    assert issue["retry_after_ms"] == 9000
    assert len(item["retrieval"]["artifacts"]) == 1


async def test_status_below_400_adds_no_issue(opened: Opened) -> None:
    item = await opened.keep(await opened.open(_serve(status=203)))
    assert item["status"] == "completed"
    assert item["issues"] == []


async def test_last_attempt_still_retryable_publishes_partial_with_retried(opened: Opened) -> None:
    http = await opened.open(_serve(b"still busy", media_type="text/plain", status=502, conditions=("retried:2",)))
    item = await opened.keep(http)
    assert item["status"] == "partial"
    (issue,) = item["issues"]
    assert issue["code"] == "retrieval_failed"
    assert issue["retryable"] is True
    assert _capture(item)["retrieval_conditions"] == ["retried:2"]
    assert len(item["retrieval"]["artifacts"]) == 1


async def test_request_asks_for_the_inspection_prefix_of_a_refused_body(opened: Opened) -> None:
    calls: list[RetrievalRequest] = []
    await opened.open(_serve(calls=calls), settings=RetrievalSettings(auto_render_inspect_bytes=4096))
    (request,) = calls
    assert request.inspect_refused_bytes == 4096


@pytest.mark.parametrize(("status", "issue"), [(401, UNAUTHORIZED), (403, FORBIDDEN)])
async def test_marker_in_a_refused_body_prefix_is_detected(opened: Opened, status: int, issue: ProviderIssue) -> None:
    http = await opened.open(_serve(None, status=status, issues=(issue,), outcome="failed", prefix=MARKED_PREFIX))
    assert http.challenge == ("cloudflare.interstitial",)
    assert [i.code.value for i in http.issues] == [issue.code]


async def test_refused_body_prefix_without_a_marker_is_no_challenge(opened: Opened) -> None:
    http = await opened.open(_serve(None, status=403, issues=(FORBIDDEN,), outcome="failed", prefix=PLAIN_PREFIX))
    assert http.challenge == ()


async def test_inspection_prefix_is_dropped_after_the_check(opened: Opened) -> None:
    http = await opened.open(_serve(None, status=403, issues=(FORBIDDEN,), outcome="failed", prefix=MARKED_PREFIX))
    assert http.answer.result is not None
    assert http.answer.result.inspection_prefix is None
    assert SENTINEL not in repr(http).encode()
    item = opened.fail(http)
    assert SENTINEL not in json.dumps(item).encode()


async def test_a_refused_status_body_is_never_kept(opened: Opened) -> None:
    http = await opened.open(_serve(b"<p>" + SENTINEL + b"</p>", status=403))
    item = await opened.keep(http)
    assert item["status"] == "failed"
    (issue,) = item["issues"]
    assert issue["code"] == "access_restricted"
    assert issue["message"] == "the source refused access"
    assert "retrieval" not in item
    assert opened.harness.budget.used == 0
    assert not any(SENTINEL in path.read_bytes() for path in opened.tmp_path.rglob("*") if path.is_file())


# Against a local origin, through the direct HTTP provider


def _direct(port: int, hosts: tuple[str, ...] = ("origin.test",)) -> Any:
    scope = {
        "destinations": [destination(host, port, "http", private=True) for host in hosts],
        "public_web": False,
        "allow_outbound_http": True,
    }
    provider = DirectHttpProvider(
        NetworkPolicy.from_scope(scope, retrieval=True),
        resolver=StaticResolver({host: ["127.0.0.1"] for host in hosts}),
    )

    async def behaviour(
        request: RetrievalRequest, context: ProviderExecutionContext
    ) -> ProviderResult[RetrievalResult]:
        return await provider.retrieve(request, context)

    return behaviour


async def test_origin_body_marked_403_is_detected_and_never_kept(
    opened: Opened, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with plain_fixture_server() as origin:
        origin.routes.responses["/door"] = (403, [("Content-Type", "text/html")], MARKED_PREFIX)
        providers = await retrieval_providers({"direct": _direct(origin.port)})
        http = await open_http(
            invocation(),
            providers,
            "direct",
            f"http://origin.test:{origin.port}/door",
            freshness="default",
            representation="original",
            budget=(opened.handle, opened.budget),
            staging=opened.staging,
            settings=RetrievalSettings(),
        )
    assert http.status == 403
    assert http.challenge == ("cloudflare.interstitial",)
    assert http.original is None
    item = opened.fail(http)
    assert [i["code"] for i in item["issues"]] == ["access_restricted"]
    assert SENTINEL not in json.dumps(item).encode()
    assert SENTINEL.decode() not in caplog.text
    assert not any(SENTINEL in path.read_bytes() for path in opened.tmp_path.rglob("*") if path.is_file())


async def test_origin_503_on_every_attempt_is_published_partial_with_retried(opened: Opened) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/busy"] = (503, [("Content-Type", "text/plain")], b"busy")
        providers = await retrieval_providers({"direct": _direct(origin.port)})
        http = await open_http(
            invocation(),
            providers,
            "direct",
            f"http://origin.test:{origin.port}/busy",
            freshness="default",
            representation="original",
            budget=(opened.handle, opened.budget),
            staging=opened.staging,
            settings=RetrievalSettings(),
        )
        attempts = sum(1 for seen in origin.routes.seen if seen.path == "/busy")
    item = await opened.keep(http)
    assert attempts == 3
    assert item["status"] == "partial"
    (issue,) = item["issues"]
    assert issue["code"] == "retrieval_failed"
    assert issue["message"] == "the page answered HTTP 503"
    assert issue["retryable"] is True
    assert _capture(item)["retrieval_conditions"] == ["retried:2"]
    assert len(item["retrieval"]["artifacts"]) == 1


async def _open_origin(opened: Opened, port: int, path: str) -> HttpItem:
    providers = await retrieval_providers({"direct": _direct(port)})
    return await open_http(
        invocation(),
        providers,
        "direct",
        f"http://origin.test:{port}{path}",
        freshness="default",
        representation="original",
        budget=(opened.handle, opened.budget),
        staging=opened.staging,
        settings=RetrievalSettings(),
    )


QUOTED_MARKUP = b'To test it, serve:\n\n```html\n<div id="px-captcha"></div>\n```\n'


@pytest.mark.parametrize("media_type", ["text/markdown", "text/plain; charset=utf-8"])
async def test_origin_text_page_quoting_challenge_markup_is_published_without_a_challenge(
    opened: Opened, media_type: str
) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/notes"] = (200, [("Content-Type", media_type)], QUOTED_MARKUP)
        http = await _open_origin(opened, origin.port, "/notes")
    assert http.challenge == ()
    item = await opened.keep(http)
    assert item["status"] == "completed"
    assert item["issues"] == []
    assert len(item["retrieval"]["artifacts"]) == 1
    conditions = _capture(item).get("retrieval_conditions", [])
    assert not any(condition.startswith("challenge_") for condition in conditions)


async def test_origin_text_503_quoting_challenge_markup_is_retried_and_not_a_challenge(opened: Opened) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/busy"] = (503, [("Content-Type", "text/plain")], QUOTED_MARKUP)
        http = await _open_origin(opened, origin.port, "/busy")
        attempts = sum(1 for seen in origin.routes.seen if seen.path == "/busy")
    assert attempts == 3
    assert http.challenge == ()
    item = await opened.keep(http)
    assert item["status"] == "partial"
    assert _capture(item)["retrieval_conditions"] == ["retried:2"]


@pytest.mark.parametrize(
    "headers",
    [
        [("Content-Type", "text/html")],
        [("Content-Type", "application/xhtml+xml")],
        [("Content-Type", "application/unknown")],
        [],
        # A Content-Type with a control character is not reported, so the body counts as untyped.
        [("Content-Type", "text/plain;\tcharset=utf-8")],
    ],
)
async def test_origin_503_marked_in_a_markup_or_untyped_body_is_a_challenge_and_not_retried(
    opened: Opened, headers: list[tuple[str, str]]
) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/held"] = (503, headers, b'<html><body><div id="px-captcha"></div></body></html>')
        http = await _open_origin(opened, origin.port, "/held")
        attempts = sum(1 for seen in origin.routes.seen if seen.path == "/held")
    assert attempts == 1
    assert http.status == 503
    assert http.challenge == ("perimeterx.captcha",)
    discard_http(http)


async def test_origin_503_with_a_repeated_cf_mitigated_header_is_a_challenge_and_not_retried(
    opened: Opened,
) -> None:
    with plain_fixture_server() as origin:
        headers = [("Content-Type", "text/plain"), ("cf-mitigated", "other"), ("cf-mitigated", "challenge")]
        origin.routes.responses["/held"] = (503, headers, b"held")
        http = await _open_origin(opened, origin.port, "/held")
        attempts = sum(1 for seen in origin.routes.seen if seen.path == "/held")
    assert attempts == 1
    assert http.challenge == ("cloudflare.header",)
    discard_http(http)


# Origin holds: the core holds the origin of the response an item answers


class _Gate:
    """An ``OriginGate`` that admits everything and records the holds asked for."""

    def __init__(self) -> None:
        self.held: list[tuple[str, int]] = []

    async def admit(self, url: str, *, deadline_monotonic: float, reserve_s: float) -> HoldAdmission:
        return HoldAdmission(True)

    def hold(self, url: str, retry_after_ms: int) -> None:
        self.held.append((url, retry_after_ms))


LIMITED = ProviderIssue(code="rate_limited", message="slow down", retryable=True, retry_after_ms=1000)
FINAL = "https://example.org/final"


async def test_the_origin_gate_reaches_the_provider(opened: Opened) -> None:
    gate = _Gate()
    seen: list[Any] = []

    async def behaviour(
        request: RetrievalRequest, context: ProviderExecutionContext
    ) -> ProviderResult[RetrievalResult]:
        seen.append(context.origin_gate)
        served: ProviderResult[RetrievalResult] = await _serve()(request, context)
        return served

    discard_http(await opened.open(behaviour, origin_gate=gate))
    discard_http(await opened.open(behaviour))
    assert seen == [gate, None]


async def test_a_final_429_with_retry_after_creates_a_hold_for_the_final_url(opened: Opened) -> None:
    gate = _Gate()
    served = _serve(None, status=429, issues=(LIMITED,), outcome="failed", final_url=FINAL, retry_after_ms=1000)
    http = await opened.open(served, origin_gate=gate)
    assert gate.held == [(FINAL, 1000)]
    item = await opened.keep(http)
    assert [issue["code"] for issue in item["issues"]] == ["rate_limited"]


async def test_a_final_503_with_retry_after_creates_a_hold(opened: Opened) -> None:
    gate = _Gate()
    served = _serve(b"busy", media_type="text/plain", status=503, final_url=FINAL, retry_after_ms=2500)
    http = await opened.open(served, origin_gate=gate)
    assert gate.held == [(FINAL, 2500)]
    discard_http(http)


async def test_a_final_429_without_retry_after_creates_no_hold(opened: Opened) -> None:
    gate = _Gate()
    limited = ProviderIssue(code="rate_limited", message="slow down", retryable=True)
    discard_http(await opened.open(_serve(None, status=429, issues=(limited,), outcome="failed"), origin_gate=gate))
    assert gate.held == []


@pytest.mark.parametrize("status", [200, 404, 502])
async def test_another_status_with_retry_after_creates_no_hold(opened: Opened, status: int) -> None:
    gate = _Gate()
    discard_http(
        await opened.open(
            _serve(b"page", media_type="text/plain", status=status, retry_after_ms=1000), origin_gate=gate
        )
    )
    assert gate.held == []


async def test_a_header_marked_429_with_retry_after_creates_no_hold(opened: Opened) -> None:
    gate = _Gate()
    served = _serve(None, status=429, issues=(LIMITED,), outcome="failed", metadata=MARKED, retry_after_ms=1000)
    http = await opened.open(served, origin_gate=gate)
    assert http.challenge
    assert gate.held == []
    discard_http(http)


async def test_a_body_marked_503_with_retry_after_creates_no_hold(opened: Opened) -> None:
    gate = _Gate()
    http = await opened.open(_serve(CHALLENGE_HTML, status=503, retry_after_ms=1000), origin_gate=gate)
    assert http.challenge
    assert gate.held == []
    discard_http(http)


async def test_a_prefix_marked_429_with_retry_after_creates_no_hold(opened: Opened) -> None:
    gate = _Gate()
    served = _serve(None, status=429, issues=(LIMITED,), outcome="failed", prefix=CHALLENGE_HTML, retry_after_ms=1000)
    http = await opened.open(served, origin_gate=gate)
    assert http.challenge
    assert gate.held == []
    discard_http(http)


# Origin holds across web_open calls and items, against a local origin


class _Timed:
    """Answers a path from ``responses`` in turn, repeating the last, and records when each request arrived.

    The first answer comes ``first_delay`` seconds after its request.
    """

    def __init__(self, *responses: tuple[int, list[tuple[str, str]], bytes], first_delay: float = 0.0) -> None:
        self.responses = responses
        self.first_delay = first_delay
        self.arrivals: list[float] = []

    def __call__(self, full_path: str) -> Any:
        self.arrivals.append(time.monotonic())
        if len(self.arrivals) == 1 and self.first_delay:
            time.sleep(self.first_delay)
        status, headers, body = self.responses[min(len(self.arrivals), len(self.responses)) - 1]
        return status, headers, len(body), [body]


@contextlib.asynccontextmanager
async def _origin_handler(
    tmp_path: Path,
    port: int,
    holds: OriginHolds,
    *,
    max_retries: int,
    retrieval: dict[str, Any] | None = None,
    hosts: tuple[str, ...] = ("origin.test",),
    cached: bool = False,
) -> AsyncIterator[WebOpenHandler]:
    behaviour = _direct(port, hosts)

    def create(settings: InstanceSettings) -> FixtureRetrievalProvider:
        return FixtureRetrievalProvider(settings.provider_id, behaviour)

    registry = ImplementationRegistry(
        [
            Implementation(
                implementation_id=FIXTURE_RETRIEVAL_IMPLEMENTATION,
                family="retrieval",
                factory=create,
                manifest=FIXTURE_RETRIEVAL_MANIFEST,
            )
        ]
    )
    data = connected_config()
    data["providers"] = {
        "direct": {
            "family": "retrieval",
            "implementation": FIXTURE_RETRIEVAL_IMPLEMENTATION,
            "enabled": True,
            "network_scope": "public_web",
            "disclosure_scope": "search_queries",
            "limits": {"timeout_ms": 20_000, "max_retries": max_retries},
        }
    }
    data["routing"] = {family: [] for family in data["routing"]}
    data["routing"]["retrieval"] = ["direct"]
    if retrieval is not None:
        data["retrieval"] = retrieval
    config = validate_provider_config(data, registry.specs())
    providers = await ProviderSet.start(config, registry, resolver=system_resolver)
    harness = _harness(tmp_path)
    try:
        yield WebOpenHandler(
            providers=providers,
            sessions=None,  # type: ignore[arg-type]
            artifacts=harness.store,
            config=config,
            profile=profile_tools("full"),
            staging_root=tmp_path,
            holds=holds,
            cache=build_retrieval_cache(config, harness.store) if cached else None,
        )
    finally:
        try:
            await harness.store.shutdown(drain_seconds=0)
        finally:
            await providers.shutdown()


async def _call(handler: WebOpenHandler, **arguments: Any) -> list[dict[str, Any]]:
    outcome = await handler(
        Invocation(
            request_id="req_" + secrets.token_hex(8),
            tool="web_open",
            arguments={"route": "http", **arguments},
            context=APP_A,
            principal="principal-a",
        )
    )
    assert outcome.result is not None
    found: list[dict[str, Any]] = outcome.result["items"]
    for item in found:
        assert_valid(ITEM_SCHEMA, item)
    return found


def _holds() -> OriginHolds:
    return OriginHolds(max_hold_ms=600_000, max_entries=16)


def _item_conditions(item: dict[str, Any]) -> list[str]:
    return list(_capture(item).get("retrieval_conditions", []))


async def test_a_second_call_to_a_held_origin_waits_and_records_it(tmp_path: Path) -> None:
    holds = _holds()
    following = _Timed((200, [("Content-Type", "text/plain")], b"the page"))
    with plain_fixture_server() as origin:
        origin.routes.responses["/limited"] = (429, [("Retry-After", "1")], b"slow down")
        origin.routes.generated["/next"] = following
        base = f"http://origin.test:{origin.port}"
        async with _origin_handler(tmp_path, origin.port, holds, max_retries=0) as handler:
            (first,) = await _call(handler, url=f"{base}/limited")
            remaining = holds.remaining_s(f"{base}/other")
            hold_end = time.monotonic() + remaining
            (second,) = await _call(handler, url=f"{base}/next")
    assert first["status"] == "failed"
    assert [issue["code"] for issue in first["issues"]] == ["rate_limited"]
    assert 0.0 < remaining <= 1.0
    (arrival,) = following.arrivals
    assert arrival >= hold_end - 0.05
    assert second["status"] == "completed"
    assert _item_conditions(second) == ["origin_hold_waited"]


async def test_batch_items_share_a_hold(tmp_path: Path) -> None:
    holds = _holds()
    limited = _Timed((429, [("Retry-After", "3")], b"slow down"), (200, [("Content-Type", "text/plain")], b"a"))
    # /b answers late, so its retry starts while the hold /a's Retry-After created is in force.
    busy = _Timed((503, [], b"busy"), (200, [("Content-Type", "text/plain")], b"b"), first_delay=1.0)
    with plain_fixture_server() as origin:
        origin.routes.generated["/a"] = limited
        origin.routes.generated["/b"] = busy
        base = f"http://origin.test:{origin.port}"
        async with _origin_handler(
            tmp_path, origin.port, holds, max_retries=1, retrieval={"batch_concurrency": 2}
        ) as handler:
            first, second = await _call(handler, urls=[f"{base}/a", f"{base}/b"])
    assert first["status"] == second["status"] == "completed"
    # /a retried after its own pause, which the hold its response created does not lengthen.
    assert _item_conditions(first) == ["retried:1"]
    assert _item_conditions(second) == ["retried:1", "origin_hold_waited"]
    assert len(limited.arrivals) == len(busy.arrivals) == 2
    assert busy.arrivals[0] < limited.arrivals[0] + 3.0
    assert busy.arrivals[1] >= limited.arrivals[0] + 3.0 - 0.05


async def test_a_held_origin_with_a_short_deadline_answers_rate_limited_at_once(tmp_path: Path) -> None:
    holds = _holds()
    following = _Timed((200, [("Content-Type", "text/plain")], b"the page"))
    with plain_fixture_server() as origin:
        origin.routes.responses["/limited"] = (429, [("Retry-After", "30")], b"slow down")
        origin.routes.generated["/next"] = following
        base = f"http://origin.test:{origin.port}"
        async with _origin_handler(tmp_path, origin.port, holds, max_retries=0) as handler:
            await _call(handler, url=f"{base}/limited")
            started = time.monotonic()
            (item,) = await _call(handler, url=f"{base}/next", execution={"timeout_ms": 5000})
            elapsed = time.monotonic() - started
    assert elapsed < 2.0
    assert following.arrivals == []
    assert item["status"] == "failed"
    assert "retrieval" not in item
    (issue,) = item["issues"]
    assert issue["code"] == "rate_limited"
    assert issue["message"] == "the origin asked for a pause before further requests"
    assert issue["retryable"] is True
    assert 25_000 < issue["retry_after_ms"] <= 30_000


async def test_another_origin_is_not_held(tmp_path: Path) -> None:
    holds = _holds()
    with plain_fixture_server() as origin:
        origin.routes.responses["/limited"] = (429, [("Retry-After", "30")], b"slow down")
        origin.routes.responses["/next"] = (200, [("Content-Type", "text/plain")], b"the page")
        hosts = ("origin.test", "other.test")
        async with _origin_handler(tmp_path, origin.port, holds, max_retries=0, hosts=hosts) as handler:
            await _call(handler, url=f"http://origin.test:{origin.port}/limited")
            started = time.monotonic()
            (item,) = await _call(handler, url=f"http://other.test:{origin.port}/next")
            elapsed = time.monotonic() - started
    assert holds.remaining_s(f"http://origin.test:{origin.port}/") > 20
    assert elapsed < 2.0
    assert item["status"] == "completed"
    assert "origin_hold_waited" not in _item_conditions(item)


@pytest.mark.parametrize(("metadata", "expected"), [((("cache_control", "private, no-store"),), True), ((), False)])
async def test_an_item_carries_the_response_no_store_directive(
    opened: Opened, metadata: tuple[tuple[str, Any], ...], expected: bool
) -> None:
    http = await opened.open(_serve(metadata=metadata))
    assert http.no_store is expected
    await opened.keep(http)


async def test_a_revalidation_waits_out_its_origin_s_hold(tmp_path: Path) -> None:
    holds = _holds()
    page = _Timed(
        (200, [("Content-Type", "text/plain"), ("ETag", '"v1"')], b"the page"),
        (304, [("ETag", '"v1"')], b""),
    )
    with plain_fixture_server() as origin:
        origin.routes.responses["/limited"] = (429, [("Retry-After", "1")], b"slow down")
        origin.routes.generated["/page"] = page
        base = f"http://origin.test:{origin.port}"
        async with _origin_handler(tmp_path, origin.port, holds, max_retries=0, cached=True) as handler:
            (first,) = await _call(handler, url=f"{base}/page")
            await _call(handler, url=f"{base}/limited")
            hold_end = time.monotonic() + holds.remaining_s(f"{base}/page")
            (checked,) = await _call(handler, url=f"{base}/page", freshness="revalidate")
    assert _capture(checked)["cache_status"] == "revalidated"
    assert _capture(checked)["capture_id"] == _capture(first)["capture_id"]
    assert len(page.arrivals) == 2
    assert page.arrivals[1] >= hold_end - 0.05
