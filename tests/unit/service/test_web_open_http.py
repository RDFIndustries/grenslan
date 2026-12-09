"""The direct HTTP part of a ``web_open`` item: acquisition, inspection, publication and challenge handling."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import CAPTURE_SCHEMA, NO_FETCH, Harness, _validator, assert_valid, invocation, make_harness
from boundary_fixtures import destination
from outbound_fixtures import StaticResolver, plain_fixture_server

from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import (
    Issue as ProviderIssue,
)
from grenslan.providers.contract import (
    ProviderExecutionContext,
    ProviderResult,
    RetrievalRequest,
    RetrievalResult,
)
from grenslan.retrieval.http import DirectHttpProvider
from grenslan.retrieval.staging import RequestStaging
from grenslan.service.execution import LEDGER, InvocationBudget
from grenslan.service.web_open import HttpItem, challenge_failure_item, discard_http, keep_http, open_http

from fixture_providers import retrieval_providers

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


@pytest.mark.parametrize("freshness", ["cache_only", "revalidate"])
async def test_cache_only_and_revalidate_fail_without_network(opened: Opened, freshness: str) -> None:
    calls: list[RetrievalRequest] = []
    http = await opened.open(_serve(calls=calls), freshness=freshness)
    assert calls == []
    item = await opened.keep(http)
    assert item["status"] == "failed"
    assert [i["code"] for i in item["issues"]] == ["unsupported_capability"]


@pytest.mark.parametrize("freshness", ["default", "fresh_independent"])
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


def _direct(port: int) -> Any:
    scope = {
        "destinations": [destination("origin.test", port, "http", private=True)],
        "public_web": False,
        "allow_outbound_http": True,
    }
    provider = DirectHttpProvider(
        NetworkPolicy.from_scope(scope, retrieval=True), resolver=StaticResolver({"origin.test": ["127.0.0.1"]})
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
