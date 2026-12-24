"""The core's retrieval call: context, containment, deadlines and verification of what a provider staged.

A provider's result is accepted only if it is a retrieval result for the
requested URL, a completed retrieval is complete, an unsuccessful one carries
no original, and any original is one this request's staging holds with the
size and digest reported. Anything else is refused without exposing the
provider's own output.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from grenslan.providers.contract import (
    HoldAdmission,
    Issue,
    ProviderExecutionContext,
    ProviderResult,
    RetrievalRequest,
    RetrievalResult,
    StagedResource,
)
from grenslan.retrieval.invoke import RetrievalAnswer, retrieve
from grenslan.retrieval.staging import RequestStaging
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import LEDGER, InvocationBudget

from fixture_providers import retrieval_providers
from search_fixtures import CALLER

URL = "https://example.org/report.pdf"


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def _result(request: RetrievalRequest, **fields: Any) -> RetrievalResult:
    values: dict[str, Any] = {
        "requested_url": request.url,
        "final_url": request.url,
        "observed_at": "2026-11-29T12:00:00.000Z",
        "http_status": 200,
        "complete": True,
    }
    values.update(fields)
    return RetrievalResult(**values)


async def _staged(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
    original = await context.resources.stage(_chunks(b"%PDF-", b"fixture"), "application/pdf")
    return ProviderResult(outcome="completed", value=_result(request, original=original))


async def _run(
    behavior: Any,
    tmp_path: Path,
    *,
    timeout: float = 5.0,
    timeout_ms: int = 2000,
    download_bytes: int = 10_000_000,
    request: RetrievalRequest | None = None,
    **options: Any,
) -> tuple[RetrievalAnswer, InvocationBudget]:
    providers = await retrieval_providers({"direct": behavior}, timeout_ms=timeout_ms)
    budget = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=download_bytes, output_bytes=1000)
    handle = LEDGER.open(budget)
    invocation = Invocation(request_id="req_1", tool="web_open", arguments={}, context=CALLER)
    try:
        async with RequestStaging(max_temp_bytes=1_000_000, root=tmp_path) as staging:
            answer = await retrieve(
                providers,
                "direct",
                request or RetrievalRequest(url=URL, freshness="default"),
                invocation,
                timeout=timeout,
                budget=(handle, budget),
                staging=staging,
                **options,
            )
            if answer.result is not None and answer.result.original is not None:
                staging.verify(answer.result.original)
    finally:
        LEDGER.close(handle)
    return answer, budget


def _codes(answer: RetrievalAnswer) -> list[str]:
    return [str(issue.code) for issue in answer.issues]


async def test_successful_retrieval_is_verified(tmp_path: Path) -> None:
    answer, _ = await _run(_staged, tmp_path)
    assert answer.provider == "direct"
    assert answer.outcome == "completed"
    assert answer.result is not None
    assert answer.result.original is not None
    assert answer.result.original.size_bytes == len(b"%PDF-fixture")
    assert answer.issues == []


async def test_tampered_original_is_an_integrity_failure(tmp_path: Path) -> None:
    async def tampering(
        request: RetrievalRequest, context: ProviderExecutionContext
    ) -> ProviderResult[RetrievalResult]:
        result = await _staged(request, context)
        (file,) = [path for path in tmp_path.rglob("*") if path.is_file() and path.suffix != ".owner"]
        file.write_bytes(b"%PDF-forgery")
        return result

    answer, _ = await _run(tampering, tmp_path)
    assert answer.outcome == "failed"
    assert _codes(answer) == ["integrity_error"]
    assert answer.result is None


async def test_foreign_handle_is_rejected(tmp_path: Path) -> None:
    async def foreign(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
        async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as elsewhere:
            original = await elsewhere.stage(_chunks(b"elsewhere"), "text/plain")
        return ProviderResult(outcome="completed", value=_result(request, original=original))

    answer, _ = await _run(foreign, tmp_path)
    assert answer.outcome == "failed"
    assert _codes(answer) == ["integrity_error"]


async def test_reported_digest_must_match(tmp_path: Path) -> None:
    async def misreported(
        request: RetrievalRequest, context: ProviderExecutionContext
    ) -> ProviderResult[RetrievalResult]:
        staged = await context.resources.stage(_chunks(b"bytes"), "text/plain")
        wrong = StagedResource(staged.handle, staged.media_type, staged.size_bytes, "0" * 64)
        return ProviderResult(outcome="completed", value=_result(request, original=wrong))

    answer, _ = await _run(misreported, tmp_path)
    assert _codes(answer) == ["integrity_error"]


@pytest.mark.parametrize(
    "shape", ["completed_incomplete", "failed_complete", "wrong_url", "no_value", "attributed", "not_retrieval"]
)
async def test_completed_with_incomplete_body_is_rejected(tmp_path: Path, shape: str) -> None:
    async def invalid(request: RetrievalRequest, context: ProviderExecutionContext) -> Any:
        issue = (Issue(code="retrieval_failed", message="failed"),)
        if shape == "completed_incomplete":
            return ProviderResult(outcome="completed", value=_result(request, complete=False))
        if shape == "failed_complete":
            return ProviderResult(outcome="failed", value=_result(request), issues=issue)
        if shape == "wrong_url":
            return ProviderResult(outcome="completed", value=_result(request, requested_url="https://elsewhere.test/"))
        if shape == "no_value":
            return ProviderResult(outcome="completed", value=None)
        if shape == "attributed":
            attributed = (Issue(code="retrieval_failed", message="failed", outputs=("dom",)),)
            return ProviderResult(outcome="failed", value=None, issues=attributed)
        return {"outcome": "completed"}

    answer, _ = await _run(invalid, tmp_path)
    assert answer.outcome == "failed"
    assert _codes(answer) == ["internal_error"]
    assert answer.result is None


async def test_an_unsuccessful_retrieval_keeps_its_metadata(tmp_path: Path) -> None:
    async def refused(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
        issue = Issue(code="access_restricted", message="the source refused access")
        return ProviderResult(
            outcome="failed", value=_result(request, http_status=403, complete=False), issues=(issue,)
        )

    answer, _ = await _run(refused, tmp_path)
    assert answer.outcome == "failed"
    assert _codes(answer) == ["access_restricted"]
    assert answer.issues[0].provider == "direct"
    assert answer.result is not None
    assert answer.result.http_status == 403


async def test_provider_exception_is_contained(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    async def broken(request: RetrievalRequest, context: ProviderExecutionContext) -> Any:
        raise RuntimeError("internal detail token=T0KEN")

    answer, _ = await _run(broken, tmp_path)
    assert answer.outcome == "failed"
    assert _codes(answer) == ["internal_error"]
    assert "T0KEN" not in caplog.text
    assert all("T0KEN" not in issue.message for issue in answer.issues)


async def test_overrun_is_timed_out_and_provider_is_told(tmp_path: Path) -> None:
    contexts: list[ProviderExecutionContext] = []

    async def hanging(request: RetrievalRequest, context: ProviderExecutionContext) -> Any:
        contexts.append(context)
        await anyio.sleep(30)

    started = time.monotonic()
    answer, _ = await _run(hanging, tmp_path, timeout=0.3)
    assert time.monotonic() - started < 5
    assert answer.outcome == "timed_out"
    assert _codes(answer) == ["timeout"]
    assert contexts[0].cancellation.requested()


async def test_instance_timeout_bounds_the_call(tmp_path: Path) -> None:
    contexts: list[ProviderExecutionContext] = []

    async def hanging(request: RetrievalRequest, context: ProviderExecutionContext) -> Any:
        contexts.append(context)
        await anyio.sleep(30)

    answer, _ = await _run(hanging, tmp_path, timeout=30, timeout_ms=300)
    assert answer.outcome == "timed_out"
    assert contexts[0].deadline_monotonic - time.monotonic() < 1


async def test_budget_is_shared_with_the_invocation(tmp_path: Path) -> None:
    contexts: list[ProviderExecutionContext] = []

    async def charging(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
        contexts.append(context)
        LEDGER.charge(context.budget_handle, 100)
        return await _staged(request, context)

    answer, budget = await _run(charging, tmp_path, download_bytes=5000)
    assert answer.outcome == "completed"
    assert budget.remaining_download == 4900
    assert contexts[0].limits.max_download_bytes <= 5000
    assert contexts[0].request_id == "req_1"


async def test_unavailable_provider(tmp_path: Path) -> None:
    providers = await retrieval_providers({"direct": _staged})
    budget = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=1000, output_bytes=1000)
    invocation = Invocation(request_id="req_1", tool="web_open", arguments={}, context=CALLER)
    async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
        answer = await retrieve(
            providers,
            "missing",
            RetrievalRequest(url=URL, freshness="default"),
            invocation,
            timeout=1,
            budget=("bud_none", budget),
            staging=staging,
        )
    assert answer.outcome == "failed"
    assert _codes(answer) == ["provider_unavailable"]


async def test_an_exhausted_allowance_is_a_resource_limit(tmp_path: Path) -> None:
    calls: list[str] = []

    async def counted(request: RetrievalRequest, context: ProviderExecutionContext) -> Any:
        calls.append(request.url)
        return await _staged(request, context)

    providers = await retrieval_providers({"direct": counted})
    budget = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=100, output_bytes=1000)
    handle = LEDGER.open(budget)
    try:
        LEDGER.charge(handle, 100)
        invocation = Invocation(request_id="req_1", tool="web_open", arguments={}, context=CALLER)
        async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
            answer = await retrieve(
                providers,
                "direct",
                RetrievalRequest(url=URL, freshness="default"),
                invocation,
                timeout=1,
                budget=(handle, budget),
                staging=staging,
            )
    finally:
        LEDGER.close(handle)
    assert answer.outcome == "failed"
    assert _codes(answer) == ["resource_limit"]
    assert calls == []


async def test_a_refused_answer_releases_what_it_staged(tmp_path: Path) -> None:
    async def misaddressed(request: RetrievalRequest, context: ProviderExecutionContext) -> Any:
        original = await context.resources.stage(_chunks(b"x" * 600), "text/plain")
        return ProviderResult(
            outcome="completed", value=_result(request, requested_url="https://elsewhere.test/", original=original)
        )

    providers = await retrieval_providers({"direct": misaddressed})
    budget = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=10_000, output_bytes=1000)
    handle = LEDGER.open(budget)
    invocation = Invocation(request_id="req_1", tool="web_open", arguments={}, context=CALLER)
    try:
        async with RequestStaging(max_temp_bytes=1000, root=tmp_path) as staging:
            for _ in range(2):  # the second fits only if the first was released
                answer = await retrieve(
                    providers,
                    "direct",
                    RetrievalRequest(url=URL, freshness="default"),
                    invocation,
                    timeout=5,
                    budget=(handle, budget),
                    staging=staging,
                )
                assert _codes(answer) == ["internal_error"]
                assert [path for path in tmp_path.rglob("*") if path.is_file() and path.suffix != ".owner"] == []
    finally:
        LEDGER.close(handle)


@pytest.mark.parametrize(
    ("status", "asked", "prefix", "kept"),
    [
        (403, 8, b"abcd", True),
        (429, 4, b"abcd", True),
        (200, 8, b"abcd", False),
        (503, 8, b"abcd", False),
        (403, 2, b"abcd", False),
        (403, None, b"ab", False),
    ],
)
async def test_an_inspection_prefix_outside_the_contract_is_dropped(
    tmp_path: Path, status: int, asked: int | None, prefix: bytes, kept: bool
) -> None:
    async def refused(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
        value = _result(request, http_status=status, complete=False, inspection_prefix=prefix)
        issue = Issue(code="access_restricted", message="the source refused access")
        return ProviderResult(outcome="failed", value=value, issues=(issue,))

    request = RetrievalRequest(url=URL, freshness="default", inspect_refused_bytes=asked)
    answer, _ = await _run(refused, tmp_path, request=request)
    assert answer.outcome == "failed"
    assert _codes(answer) == ["access_restricted"]
    assert answer.result is not None
    assert answer.result.http_status == status
    assert answer.result.inspection_prefix == (prefix if kept else None)


class _Gate:
    async def admit(self, url: str, *, deadline_monotonic: float, reserve_s: float) -> HoldAdmission:
        return HoldAdmission(True)

    def hold(self, url: str, retry_after_ms: int) -> None:
        pass


async def test_the_origin_gate_reaches_the_provider_context(tmp_path: Path) -> None:
    seen: list[Any] = []

    async def behavior(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
        seen.append(context.origin_gate)
        return await _staged(request, context)

    gate = _Gate()
    await _run(behavior, tmp_path, origin_gate=gate)
    await _run(behavior, tmp_path)
    assert seen == [gate, None]


@pytest.mark.gate("I-G02")
async def test_an_instance_answers_at_most_max_concurrency_requests_at_once(tmp_path: Path) -> None:
    running = 0
    most = 0

    async def slow(request: RetrievalRequest, context: ProviderExecutionContext) -> ProviderResult[RetrievalResult]:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await anyio.sleep(0.05)
        running -= 1
        return ProviderResult(outcome="completed", value=_result(request))

    providers = await retrieval_providers({"direct": slow}, max_concurrency=2)
    invocation = Invocation(request_id="req_1", tool="web_open", arguments={}, context=CALLER)
    budget = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=10_000, output_bytes=1000)
    handle = LEDGER.open(budget)
    outcomes: list[str] = []

    async def one(staging: RequestStaging) -> None:
        answer = await retrieve(
            providers,
            "direct",
            RetrievalRequest(url=URL, freshness="default"),
            invocation,
            timeout=5.0,
            budget=(handle, budget),
            staging=staging,
        )
        outcomes.append(answer.outcome)

    try:
        async with (
            RequestStaging(max_temp_bytes=1_000_000, root=tmp_path) as staging,
            anyio.create_task_group() as group,
        ):
            for _ in range(5):
                group.start_soon(one, staging)
    finally:
        LEDGER.close(handle)
        await providers.shutdown()
    assert outcomes == ["completed"] * 5
    assert most == 2
