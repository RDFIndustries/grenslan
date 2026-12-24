"""The common authorized invocation boundary shared by MCP and REST."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.contracts.registry import PACKAGED_REGISTRY, ToolRegistry
from grenslan.service.admission import Admission
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import (
    _OBJECT_TOOLS,
    ArgumentLimits,
    DispatchKind,
    Invocation,
    ToolDispatcher,
    ToolOutcome,
    TransferRefused,
)
from grenslan.service.execution import CancelReason, InvocationCancellation
from grenslan.service.profiles import profile_tools

from minimal_requests import MINIMAL_REQUESTS

SEARCH_RESULT = {"results": [], "constraints": [], "ranking": "provider_order", "freshness": "default"}
CONTEXT = InvocationContext(application_id="app-a", user_id="user-1", agent_id="agent-1", instance_id=None)


@pytest.fixture(scope="module")
def registry() -> ToolRegistry:
    return ToolRegistry.load()


@dataclass
class RecordingHandler:
    """Test-only handler returning a configured outcome and recording invocations."""

    outcome: ToolOutcome | None = None
    error: BaseException | None = None
    semantic: Sequence[Issue] = ()
    calls: list[Invocation] = field(default_factory=list)

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return self.semantic

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        self.calls.append(invocation)
        if self.error is not None:
            raise self.error
        assert self.outcome is not None
        return self.outcome


class AllowAll:
    def permits(self, context: InvocationContext, tool: str) -> bool:
        return True


@dataclass
class AllowOnly:
    tools: frozenset[str]

    def permits(self, context: InvocationContext, tool: str) -> bool:
        return tool in self.tools


def completed_search() -> RecordingHandler:
    return RecordingHandler(outcome=ToolOutcome(status=Status.COMPLETED, result=SEARCH_RESULT))


def make(
    registry: ToolRegistry,
    handlers: Mapping[str, RecordingHandler],
    *,
    policy: Any = None,
    profile: frozenset[str] | None = None,
    argument_limits: ArgumentLimits | None = None,
) -> ToolDispatcher:
    return ToolDispatcher(
        registry,
        handlers=handlers,
        policy=policy or AllowAll(),
        profile=profile if profile is not None else profile_tools("full"),
        max_request_bytes=64 * 1024,
        argument_limits=argument_limits or ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
        cancel_grace_seconds=0.5,
        admission=None,
        max_wait_seconds=1.0,
    )


async def test_unknown_tool_has_no_envelope(registry: ToolRegistry) -> None:
    outcome = await make(registry, {}).invoke("shell_exec", {}, CONTEXT)
    assert outcome.kind is DispatchKind.UNKNOWN_TOOL
    assert outcome.envelope is None


@pytest.mark.gate("F-G04", "F-G16")
async def test_unpermitted_tool_is_forbidden_and_not_executed(registry: ToolRegistry) -> None:
    handler = completed_search()
    dispatcher = make(registry, {"web_search": handler}, policy=AllowOnly(frozenset()))
    outcome = await dispatcher.invoke("web_search", {"query": "x"}, CONTEXT)
    assert outcome.kind is DispatchKind.FORBIDDEN
    assert outcome.envelope is not None
    assert outcome.envelope["issues"][0]["code"] == IssueCode.UNAUTHORIZED.value
    assert registry.output_errors("web_search", outcome.envelope) == []
    assert handler.calls == []


@pytest.mark.gate("F-G16")
async def test_tool_outside_profile_is_not_executed(registry: ToolRegistry) -> None:
    handler = completed_search()
    dispatcher = make(registry, {"web_search": handler}, profile=profile_tools("custom", custom={"web_open"}))
    outcome = await dispatcher.invoke("web_search", {"query": "x"}, CONTEXT)
    assert outcome.kind is DispatchKind.OUTCOME
    assert outcome.envelope is not None
    assert outcome.envelope["status"] == "failed"
    assert outcome.envelope["issues"][0]["code"] == IssueCode.UNSUPPORTED_CAPABILITY.value
    assert handler.calls == []


@pytest.mark.parametrize("tool", sorted(MINIMAL_REQUESTS))
@pytest.mark.gate("F-G16")
async def test_unimplemented_tool_reports_unsupported_capability(registry: ToolRegistry, tool: str) -> None:
    outcome = await make(registry, {}).invoke(tool, MINIMAL_REQUESTS[tool], CONTEXT)
    assert outcome.kind is DispatchKind.OUTCOME
    assert outcome.envelope is not None
    assert outcome.envelope["status"] == "failed"
    assert outcome.envelope["issues"][0]["code"] == IssueCode.UNSUPPORTED_CAPABILITY.value
    assert registry.output_errors(tool, outcome.envelope) == []


async def test_schema_invalid_input_is_rejected_before_execution(registry: ToolRegistry) -> None:
    handler = completed_search()
    outcome = await make(registry, {"web_search": handler}).invoke("web_search", {"max_results": 5}, CONTEXT)
    assert outcome.kind is DispatchKind.INVALID_REQUEST
    assert outcome.envelope is not None
    assert outcome.envelope["issues"][0]["code"] == IssueCode.INVALID_REQUEST.value
    assert registry.output_errors("web_search", outcome.envelope) == []
    assert handler.calls == []


@pytest.mark.gate("F-G04")
async def test_forged_identity_argument_is_rejected(registry: ToolRegistry) -> None:
    handler = completed_search()
    outcome = await make(registry, {"web_search": handler}).invoke(
        "web_search", {"query": "x", "application_id": "app-b"}, CONTEXT
    )
    assert outcome.kind is DispatchKind.INVALID_REQUEST
    assert handler.calls == []


async def test_semantic_issues_reject_before_execution(registry: ToolRegistry) -> None:
    handler = completed_search()
    handler.semantic = [Issue(IssueCode.INVALID_REQUEST, "date_from is after date_to")]
    outcome = await make(registry, {"web_search": handler}).invoke("web_search", {"query": "x"}, CONTEXT)
    assert outcome.kind is DispatchKind.INVALID_REQUEST
    assert outcome.envelope is not None
    assert outcome.envelope["issues"][0]["message"] == "date_from is after date_to"
    assert handler.calls == []


@pytest.mark.gate("F-G04")
async def test_successful_invocation_passes_trusted_context_and_arguments(registry: ToolRegistry) -> None:
    handler = completed_search()
    outcome = await make(registry, {"web_search": handler}).invoke("web_search", {"query": "x"}, CONTEXT)
    assert outcome.kind is DispatchKind.OUTCOME
    assert outcome.envelope is not None
    assert outcome.envelope["status"] == "completed"
    assert outcome.envelope["result"] == SEARCH_RESULT
    assert registry.output_errors("web_search", outcome.envelope) == []
    (call,) = handler.calls
    assert call.context is CONTEXT
    assert call.arguments == {"query": "x"}
    assert call.request_id == outcome.envelope["request_id"]


async def test_request_ids_are_server_assigned_and_unique(registry: ToolRegistry) -> None:
    dispatcher = make(registry, {"web_search": completed_search()})
    ids = {(await dispatcher.invoke("web_search", {"query": "x"}, CONTEXT)).request_id for _ in range(50)}
    assert len(ids) == 50
    assert all(len(request_id) >= 16 for request_id in ids)


async def test_handler_cannot_mutate_caller_arguments(registry: ToolRegistry) -> None:
    arguments = {"query": "x", "include_domains": ["example.org"]}
    handler = completed_search()
    await make(registry, {"web_search": handler}).invoke("web_search", arguments, CONTEXT)
    with pytest.raises(TypeError):
        handler.calls[0].arguments["query"] = "changed"  # type: ignore[index]


async def test_handler_exception_is_contained_without_leaking_detail(registry: ToolRegistry) -> None:
    handler = RecordingHandler(error=RuntimeError("connect to 10.0.0.5 with token sk-secret failed"))
    outcome = await make(registry, {"web_search": handler}).invoke("web_search", {"query": "x"}, CONTEXT)
    assert outcome.kind is DispatchKind.OUTCOME
    assert outcome.envelope is not None
    assert outcome.envelope["status"] == "failed"
    assert outcome.envelope["issues"][0]["code"] == IssueCode.INTERNAL_ERROR.value
    text = json.dumps(outcome.envelope)
    assert "sk-secret" not in text
    assert "10.0.0.5" not in text


async def test_schema_invalid_handler_result_becomes_internal_error(registry: ToolRegistry) -> None:
    handler = RecordingHandler(outcome=ToolOutcome(status=Status.COMPLETED, result={"results": "not-a-list"}))
    outcome = await make(registry, {"web_search": handler}).invoke("web_search", {"query": "x"}, CONTEXT)
    assert outcome.envelope is not None
    assert outcome.envelope["status"] == "failed"
    assert outcome.envelope["issues"][0]["code"] == IssueCode.INTERNAL_ERROR.value
    assert registry.output_errors("web_search", outcome.envelope) == []


async def test_partial_without_issue_becomes_internal_error(registry: ToolRegistry) -> None:
    handler = RecordingHandler(outcome=ToolOutcome(status=Status.PARTIAL, result=SEARCH_RESULT))
    outcome = await make(registry, {"web_search": handler}).invoke("web_search", {"query": "x"}, CONTEXT)
    assert outcome.envelope is not None
    assert outcome.envelope["issues"][0]["code"] == IssueCode.INTERNAL_ERROR.value


@pytest.mark.gate("F-G10")
async def test_genuine_empty_result_is_completed_not_failure(registry: ToolRegistry) -> None:
    outcome = await make(registry, {"web_search": completed_search()}).invoke("web_search", {"query": "x"}, CONTEXT)
    assert outcome.envelope is not None
    assert outcome.envelope["status"] == "completed"
    assert outcome.envelope["result"]["results"] == []
    assert outcome.envelope["issues"] == []


async def test_cancellation_propagates(registry: ToolRegistry) -> None:
    handler = RecordingHandler(error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await make(registry, {"web_search": handler}).invoke("web_search", {"query": "x"}, CONTEXT)


async def test_body_dispatch_decodes_strictly(registry: ToolRegistry) -> None:
    handler = completed_search()
    outcome = await make(registry, {"web_search": handler}).invoke_body(
        "web_search", b'{"query": "a", "query": "b"}', CONTEXT
    )
    assert outcome.kind is DispatchKind.INVALID_REQUEST
    assert outcome.envelope is not None
    assert registry.output_errors("web_search", outcome.envelope) == []
    assert handler.calls == []


async def test_body_dispatch_rejects_oversized_body(registry: ToolRegistry) -> None:
    body = json.dumps({"query": "x" * (70 * 1024)}).encode()
    outcome = await make(registry, {"web_search": completed_search()}).invoke_body("web_search", body, CONTEXT)
    assert outcome.kind is DispatchKind.TOO_LARGE


async def test_body_dispatch_for_unknown_tool_does_not_parse(registry: ToolRegistry) -> None:
    outcome = await make(registry, {}).invoke_body("shell_exec", b"not json", CONTEXT)
    assert outcome.kind is DispatchKind.UNKNOWN_TOOL


@pytest.mark.gate("F-G16")
async def test_exposed_tools_are_implemented_profiled_and_permitted(registry: ToolRegistry) -> None:
    handlers = {"web_search": completed_search(), "web_open": completed_search(), "document_read": completed_search()}
    dispatcher = make(
        registry,
        handlers,
        policy=AllowOnly(frozenset({"web_search", "document_read"})),
        profile=profile_tools("basic"),
    )
    assert dispatcher.exposed_tools(CONTEXT) == ("web_search",)


@pytest.mark.gate("F-G16", "R-G24")
async def test_exposed_tools_leave_out_tools_the_served_predicate_rejects(registry: ToolRegistry) -> None:
    handlers = {"web_search": completed_search(), "image_search": completed_search()}
    dispatcher = ToolDispatcher(
        registry,
        handlers=handlers,
        policy=AllowAll(),
        profile=profile_tools("full"),
        max_request_bytes=64 * 1024,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
        cancel_grace_seconds=0.5,
        admission=None,
        max_wait_seconds=1.0,
        served=lambda tool: tool != "image_search",
    )
    assert dispatcher.exposed_tools(CONTEXT) == ("web_search",)


def test_handler_for_unknown_tool_is_rejected_at_construction(registry: ToolRegistry) -> None:
    with pytest.raises(ValueError, match="unknown tool"):
        make(registry, {"shell_exec": completed_search()})


SMALL = ArgumentLimits(max_string_chars=16, max_array_items=2, max_depth=3)


@pytest.mark.parametrize(
    ("arguments", "location"),
    [
        ({"query": "x" * 17}, "/query"),
        ({"query": "x", "include_domains": ["a", "b", "c"]}, "/include_domains"),
        ({"query": "x", "include_domains": ["a", "y" * 17]}, "/include_domains/1"),
        ({"query": "x", "cursor": "c" * 17}, "/cursor"),
    ],
)
async def test_configured_argument_bounds_reject_before_execution(
    registry: ToolRegistry, arguments: dict[str, Any], location: str
) -> None:
    handler = completed_search()
    outcome = await make(registry, {"web_search": handler}, argument_limits=SMALL).invoke(
        "web_search", arguments, CONTEXT
    )
    assert outcome.kind is DispatchKind.INVALID_REQUEST
    assert outcome.envelope is not None
    assert outcome.envelope["issues"][0]["message"].startswith(location + ":")
    assert handler.calls == []


async def test_object_keys_count_toward_string_bound(registry: ToolRegistry) -> None:
    outcome = await make(registry, {"web_search": completed_search()}, argument_limits=SMALL).invoke(
        "web_search", {"query": "x", "k" * 17: 1}, CONTEXT
    )
    assert outcome.kind is DispatchKind.INVALID_REQUEST


async def test_decoded_arguments_depth_is_bounded_without_recursion(registry: ToolRegistry) -> None:
    nested: Any = 1
    for _ in range(100_000):
        nested = [nested]
    limits = ArgumentLimits(max_string_chars=16, max_array_items=2, max_depth=16)
    outcome = await make(registry, {"web_search": completed_search()}, argument_limits=limits).invoke(
        "web_search", {"query": "x", "include_domains": nested}, CONTEXT
    )
    assert outcome.kind is DispatchKind.INVALID_REQUEST
    assert outcome.envelope is not None
    assert "depth" in outcome.envelope["issues"][0]["message"]


async def test_arguments_within_bounds_are_accepted(registry: ToolRegistry) -> None:
    outcome = await make(registry, {"web_search": completed_search()}, argument_limits=SMALL).invoke(
        "web_search", {"query": "x" * 16, "include_domains": ["a", "b"]}, CONTEXT
    )
    assert outcome.kind is DispatchKind.OUTCOME


def test_argument_limits_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        ArgumentLimits(max_string_chars=0, max_array_items=1, max_depth=1)


async def test_a_work_tool_failing_with_not_found_issues_is_an_ordinary_outcome(registry: ToolRegistry) -> None:
    """Only the operation tools' unknown-object answer maps to 404; a search's cache miss is a normal failure."""
    missing = Issue(IssueCode.NOT_FOUND, "no retained results are available for this search")
    handler = RecordingHandler(outcome=ToolOutcome(status=Status.FAILED, issues=[missing]))
    outcome = await make(registry, {"web_search": handler}).invoke("web_search", {"query": "q"}, CONTEXT)
    assert outcome.kind is DispatchKind.OUTCOME
    assert outcome.envelope is not None
    assert outcome.envelope["status"] == "failed"


SESSION_RESULT = {"session": {"browser_session_id": "bs_1", "state": "open", "expires_at": "2026-12-01T00:10:00Z"}}


def completed_session() -> RecordingHandler:
    return RecordingHandler(outcome=ToolOutcome(status=Status.COMPLETED, result=SESSION_RESULT))


async def test_sync_invocation_carries_the_principal(registry: ToolRegistry) -> None:
    principal = object()
    handler = completed_session()
    outcome = await make(registry, {"browser_session_create": handler}).invoke(
        "browser_session_create", {}, CONTEXT, principal=principal
    )
    assert outcome.kind is DispatchKind.OUTCOME
    (call,) = handler.calls
    assert call.principal is principal


@pytest.mark.parametrize("tool", ["browser_session_close", "browser_observe"])
async def test_not_found_session_tools_map_to_not_found_dispatch_kind(registry: ToolRegistry, tool: str) -> None:
    missing = Issue(IssueCode.NOT_FOUND, "no such browser session")
    handler = RecordingHandler(outcome=ToolOutcome(status=Status.FAILED, issues=[missing]))
    outcome = await make(registry, {tool: handler}).invoke(tool, {"browser_session_id": "bs_1"}, CONTEXT)
    assert outcome.kind is DispatchKind.NOT_FOUND
    assert outcome.envelope is not None
    assert outcome.envelope["status"] == "failed"
    assert registry.output_errors(tool, outcome.envelope) == []


ARTIFACT = "grenslan://artifacts/art_1"
# The packaged copy is byte-identical to docs/contracts/TOOL_SCHEMAS.json and is present in the browser test image,
# where the repository's docs are not mounted.
TOOL_SCHEMAS: dict[str, Any] = json.loads(PACKAGED_REGISTRY.read_text(encoding="utf-8"))
PROTECTED_OBJECT_FIELDS = {"artifact_uri", "resource_uri", "citation_id", "browser_session_id", "operation_id"}
OBJECT_CALLS = {
    "browser_interact": {
        "browser_session_id": "bs_1",
        "page_state_id": "ps_1",
        "action": {"type": "scroll", "direction": "down", "pixels": 100},
    },
    "browser_screenshot": {"browser_session_id": "bs_1", "page_state_id": "ps_1"},
    "web_read": {"resource_uri": ARTIFACT},
    "web_find": {"resource_uri": ARTIFACT, "query": "x"},
    "web_links": {"resource_uri": ARTIFACT},
    "document_open": {"artifact_uri": ARTIFACT},
    "document_inspect": {"artifact_uri": ARTIFACT},
    "document_read": {"artifact_uri": ARTIFACT},
    "document_find": {"artifact_uri": ARTIFACT, "query": "x"},
    "document_tables": {"artifact_uri": ARTIFACT},
    "document_render": {"artifact_uri": ARTIFACT, "selection": {"pages": [1]}},
    "document_media": {"artifact_uri": ARTIFACT},
    "image_open": {"artifact_uri": ARTIFACT},
    "image_inspect": {"artifact_uri": ARTIFACT},
    "image_transform": {"artifact_uri": ARTIFACT, "operation": "rotate", "degrees": 90},
    "image_ocr": {"artifact_uri": ARTIFACT},
    "citation_get": {"citation_id": "cit_1"},
    "quotation_verify": {"artifact_uri": ARTIFACT, "quotation": "x"},
    "source_verify": {"mode": "integrity", "artifact_uri": ARTIFACT},
}


def _input_properties(schema: Mapping[str, Any]) -> set[str]:
    names = set(schema.get("properties", {}))
    if "$ref" in schema:
        names |= _input_properties(TOOL_SCHEMAS["$defs"][schema["$ref"].rsplit("/", 1)[-1]])
    for key in ("allOf", "oneOf", "anyOf"):
        for part in schema.get(key, []):
            names |= _input_properties(part)
    return names


def test_every_tool_naming_a_protected_object_maps_not_found_to_404() -> None:
    """The tools whose input names an artifact, citation, browser session or operation are exactly those mapped."""
    naming = {
        tool
        for tool, entry in TOOL_SCHEMAS["tools"].items()
        if _input_properties(entry["inputSchema"]) & PROTECTED_OBJECT_FIELDS
    }
    assert naming == _OBJECT_TOOLS


@pytest.mark.parametrize("tool", sorted(OBJECT_CALLS))
async def test_an_unknown_object_named_by_any_tool_is_not_found(registry: ToolRegistry, tool: str) -> None:
    """A wholly not_found failure of a tool naming an artifact, citation or session maps to REST 404 (TC-050)."""
    assert registry.input_errors(tool, OBJECT_CALLS[tool]) == []
    missing = Issue(IssueCode.NOT_FOUND, "not found")
    handler = RecordingHandler(outcome=ToolOutcome(status=Status.FAILED, issues=[missing]))
    outcome = await make(registry, {tool: handler}).invoke(tool, OBJECT_CALLS[tool], CONTEXT)
    assert outcome.kind is DispatchKind.NOT_FOUND
    assert outcome.envelope is not None
    assert registry.output_errors(tool, outcome.envelope) == []


async def test_a_page_never_kept_is_an_ordinary_outcome(registry: ToolRegistry) -> None:
    """``web_open``'s ``cache_only`` miss names no protected object, so it is not answered as REST 404."""
    missing = Issue(IssueCode.NOT_FOUND, "no kept copy of this page")
    handler = RecordingHandler(outcome=ToolOutcome(status=Status.FAILED, issues=[missing]))
    arguments = {"url": "https://example.com/", "freshness": "cache_only"}
    outcome = await make(registry, {"web_open": handler}).invoke("web_open", arguments, CONTEXT)
    assert outcome.kind is DispatchKind.OUTCOME


NAVIGATION = {"browser_session_id": "bs_1", "url": "https://example.com/"}
BUSY = Issue(IssueCode.CONFLICT, "another action is in progress on this browser session", retryable=True)
STALE = Issue(IssueCode.STALE_HANDLE, "the page has changed")


@pytest.mark.parametrize(
    ("issues", "kind"),
    [
        ([BUSY], DispatchKind.CONFLICT),
        ([STALE], DispatchKind.CONFLICT),
        ([BUSY, STALE], DispatchKind.CONFLICT),
        ([BUSY, Issue(IssueCode.PROVIDER_UNAVAILABLE, "the browser provider is not available")], DispatchKind.OUTCOME),
        ([Issue(IssueCode.NOT_FOUND, "no such browser session")], DispatchKind.NOT_FOUND),
    ],
)
async def test_conflict_outcomes_dispatch_as_conflict(
    registry: ToolRegistry, issues: list[Issue], kind: DispatchKind
) -> None:
    handler = RecordingHandler(outcome=ToolOutcome(status=Status.FAILED, issues=issues))
    outcome = await make(registry, {"browser_navigate": handler}).invoke("browser_navigate", NAVIGATION, CONTEXT)
    assert outcome.kind is kind
    assert outcome.envelope is not None
    assert outcome.envelope["status"] == "failed"
    assert registry.output_errors("browser_navigate", outcome.envelope) == []


async def test_a_conflict_that_did_not_fail_is_an_ordinary_outcome(registry: ToolRegistry) -> None:
    handler = RecordingHandler(outcome=ToolOutcome(status=Status.INTERRUPTED, issues=[BUSY]))
    outcome = await make(registry, {"browser_navigate": handler}).invoke("browser_navigate", NAVIGATION, CONTEXT)
    assert outcome.kind is DispatchKind.OUTCOME


def test_admitted_sync_tool_without_a_handler_is_rejected_at_construction(registry: ToolRegistry) -> None:
    with pytest.raises(ValueError, match="admitted"):
        ToolDispatcher(
            registry,
            handlers={"web_search": completed_search()},
            policy=AllowAll(),
            profile=profile_tools("full"),
            max_request_bytes=64 * 1024,
            argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
            cancel_grace_seconds=0.5,
            admission=None,
            max_wait_seconds=1.0,
            admitted_sync=frozenset({"browser_session_create"}),
        )


def admitted(
    registry: ToolRegistry, admission: Admission, *, policy: Any = None, profile: frozenset[str] | None = None
) -> ToolDispatcher:
    return ToolDispatcher(
        registry,
        handlers={"artifact_get": RecordingHandler()},
        policy=policy or AllowAll(),
        profile=profile if profile is not None else profile_tools("full"),
        max_request_bytes=64 * 1024,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
        cancel_grace_seconds=0.5,
        admission=admission,
        max_wait_seconds=0.05,
        admitted_sync=frozenset({"artifact_get"}),
    )


async def test_transfer_takes_an_admission_slot_and_is_tracked_for_drain(registry: ToolRegistry) -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=1)
    dispatcher = admitted(registry, admission)
    cancellation = InvocationCancellation()
    async with dispatcher.transfer("artifact_get", CONTEXT, cancellation):
        assert admission.running(CONTEXT.application_id) == 1
        assert await dispatcher.drained(0.05) is False

        with pytest.raises(TransferRefused) as refused:
            async with dispatcher.transfer("artifact_get", CONTEXT, InvocationCancellation()):
                pytest.fail("a second transfer ran without a slot")
        assert refused.value.kind is DispatchKind.RATE_LIMITED
        assert refused.value.issue.code is IssueCode.RATE_LIMITED
        assert refused.value.retry_after_ms is not None

        dispatcher.interrupt_running()
        assert cancellation.reason is CancelReason.SHUTDOWN
    assert admission.running() == 0
    assert await dispatcher.drained(0.05) is True


async def test_transfer_is_refused_when_forbidden_or_outside_the_profile(registry: ToolRegistry) -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=1)
    forbidden = admitted(registry, admission, policy=AllowOnly(frozenset()))
    with pytest.raises(TransferRefused) as refused:
        async with forbidden.transfer("artifact_get", CONTEXT, InvocationCancellation()):
            pytest.fail("a forbidden transfer ran")
    assert refused.value.kind is DispatchKind.FORBIDDEN
    assert refused.value.issue.code is IssueCode.UNAUTHORIZED

    unprofiled = admitted(registry, admission, profile=profile_tools("custom", custom={"web_search"}))
    with pytest.raises(TransferRefused) as refused:
        async with unprofiled.transfer("artifact_get", CONTEXT, InvocationCancellation()):
            pytest.fail("a transfer outside the profile ran")
    assert refused.value.kind is DispatchKind.UNAVAILABLE
    assert refused.value.issue.code is IssueCode.UNSUPPORTED_CAPABILITY
    assert admission.running() == 0


async def test_transfer_is_refused_as_unavailable_once_admission_closes(registry: ToolRegistry) -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=1)
    dispatcher = admitted(registry, admission)
    admission.close()
    with pytest.raises(TransferRefused) as refused:
        async with dispatcher.transfer("artifact_get", CONTEXT, InvocationCancellation()):
            pytest.fail("a transfer ran after admission closed")
    assert refused.value.kind is DispatchKind.UNAVAILABLE


@dataclass
class PastDeadline:
    """A synchronous search handler that runs past its deadline.

    With ``honor`` unset it ignores its cancellation signal, so only the
    dispatcher's hard bound stops it; with ``honor`` set it answers the
    signal with ``timed_out`` and a partial result.
    """

    honor: bool = False
    signaled: list[CancelReason | None] = field(default_factory=list)

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        if not self.honor:
            await asyncio.sleep(3600)
            raise AssertionError("not reached")
        await invocation.cancellation.wait()
        self.signaled.append(invocation.cancellation.reason)
        timeout = Issue(IssueCode.TIMEOUT, "the search did not finish before its deadline", retryable=True)
        return ToolOutcome(Status.TIMED_OUT, result=SEARCH_RESULT, issues=[timeout])


def deadline_bound(registry: ToolRegistry, handler: PastDeadline, admission: Admission) -> ToolDispatcher:
    return ToolDispatcher(
        registry,
        handlers={"web_search": handler},
        policy=AllowAll(),
        profile=profile_tools("full"),
        max_request_bytes=64 * 1024,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
        cancel_grace_seconds=0.1,
        admission=admission,
        max_wait_seconds=1.0,
        work_timeout_seconds=0.2,
    )


@pytest.mark.gate("F-G11", "F-G18")
async def test_a_sync_call_that_ignores_cancellation_is_cut_off(registry: ToolRegistry) -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=1)
    dispatcher = deadline_bound(registry, PastDeadline(), admission)
    started = time.monotonic()
    result = await asyncio.wait_for(dispatcher.invoke("web_search", {"query": "q"}, CONTEXT), 5)
    elapsed = time.monotonic() - started
    assert elapsed < 0.2 + 2 * 0.1 + 0.5
    assert result.envelope is not None
    assert result.envelope["status"] == "timed_out"
    assert "result" not in result.envelope
    assert [issue["code"] for issue in result.envelope["issues"]] == ["timeout"]
    assert admission.running() == 0
    assert await dispatcher.drained(0.05) is True


@pytest.mark.gate("F-G11", "F-G18")
async def test_a_sync_call_that_honors_the_signal_returns_its_partial_result(registry: ToolRegistry) -> None:
    handler = PastDeadline(honor=True)
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=1)
    started = time.monotonic()
    dispatcher = deadline_bound(registry, handler, admission)
    result = await asyncio.wait_for(dispatcher.invoke("web_search", {"query": "q"}, CONTEXT), 5)
    elapsed = time.monotonic() - started
    assert handler.signaled == [CancelReason.TIMEOUT]
    # The signal comes at the deadline plus the grace, not at the deadline.
    assert 0.2 + 0.1 - 0.05 <= elapsed < 0.2 + 2 * 0.1 + 0.5
    assert result.envelope is not None
    assert result.envelope["status"] == "timed_out"
    assert result.envelope["result"] == SEARCH_RESULT
    assert admission.running() == 0
