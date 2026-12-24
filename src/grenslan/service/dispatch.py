"""The common invocation boundary shared by every public interface.

MCP and REST both call :class:`ToolDispatcher`, so authorization, profile
exposure, input validation, request-ID assignment, failure containment and
output validation are applied identically whichever interface carried the
request (TC-005, TC-047, TC-049, TC-054).

Order of checks: the tool must exist in the canonical registry; the trusted
context must be permitted to use it; it must be implemented in this deployment
and exposed by the configured profile; its arguments must stay within the
operator's size and depth bounds, then pass the projected input schema and the
handler's semantic checks. Only then is the handler run.
Every envelope the dispatcher returns has passed the tool's output schema.

A byte transfer that answers outside the tool envelope (an artifact download)
enters through :meth:`ToolDispatcher.transfer`, which applies the same
permission, profile, admission and drain rules as the tool it stands for.
"""

from __future__ import annotations

import contextlib
import logging
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol

import anyio

from grenslan.contracts import envelope as env
from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.contracts.json_input import MalformedInput, decode_arguments
from grenslan.contracts.registry import SchemaError, ToolRegistry
from grenslan.service.admission import Admission, AdmissionRefused, is_heavy
from grenslan.service.context import InvocationContext
from grenslan.service.execution import CancelReason, InvocationCancellation, cancellation_outcome

if TYPE_CHECKING:
    from grenslan.service.operations import OperationStore

_log = logging.getLogger(__name__)

_UNSUPPORTED = Issue(IssueCode.UNSUPPORTED_CAPABILITY, "this tool is not available in this deployment")
_FORBIDDEN = Issue(IssueCode.UNAUTHORIZED, "the authenticated context is not permitted to use this tool")
_INTERNAL = Issue(IssueCode.INTERNAL_ERROR, "the service could not complete the request")
_TOO_LARGE = Issue(IssueCode.RESOURCE_LIMIT, "request body exceeds the configured size limit")
_NO_ASYNC = Issue(IssueCode.UNSUPPORTED_CAPABILITY, "asynchronous execution is not available in this deployment")
_DRAIN_POLL_SECONDS = 0.01
# Tools that name a protected object (an operation, browser session, artifact or citation): a failure that is
# wholly not_found means that object is unknown or not the caller's, answered as REST 404 (TC-050).
_OBJECT_TOOLS = frozenset({
    "operation_status", "operation_results", "operation_cancel",
    "browser_session_close", "browser_navigate", "browser_observe", "browser_interact", "browser_screenshot",
    "web_read", "web_find", "web_links", "artifact_get", "artifact_release",
    "document_open", "document_inspect", "document_read", "document_find", "document_tables", "document_render",
    "document_media", "image_open", "image_inspect", "image_transform", "image_ocr",
    "citation_get", "quotation_verify", "source_verify",
})  # fmt: skip
# Issues meaning the object's current state conflicts with the request, answered as REST 409.
_CONFLICT_CODES = frozenset({IssueCode.CONFLICT, IssueCode.STALE_HANDLE})


class AuthorizationPolicy(Protocol):
    def permits(self, context: InvocationContext, tool: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class Invocation:
    """What a handler receives: validated, immutable arguments and trusted context."""

    request_id: str
    tool: str
    arguments: Mapping[str, Any]
    context: InvocationContext
    cancellation: InvocationCancellation = field(default_factory=InvocationCancellation)
    progress: Callable[[Mapping[str, Any]], None] | None = None
    """Where a handler reports known progress while it runs; None when nobody is watching."""
    deadline: float | None = None
    """A ``time.monotonic()`` deadline fixed before the handler started (an operation's, set at acceptance)."""
    principal: object | None = None
    """The authenticated credential or token principal of the call, for later revocation checks.

    An operation's (asynchronous) handler receives the principal that started
    the operation; the operation store also checks its revocation itself.
    """
    host: str | None = None
    """The ingress-validated Host of the HTTP request, for building download URLs; None when there is none."""


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """A handler's result before envelope construction and output validation."""

    status: Status
    result: Mapping[str, Any] | None = None
    issues: Sequence[Issue] = ()
    operation: Mapping[str, Any] | None = None


class ToolHandler(Protocol):
    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        """Cross-field checks the schema cannot express; empty when the request is acceptable."""
        ...

    async def __call__(self, invocation: Invocation) -> ToolOutcome: ...


class DispatchKind(Enum):
    """How the transport should frame the result (REST status, MCP error or tool result)."""

    OUTCOME = "outcome"
    UNKNOWN_TOOL = "unknown_tool"
    FORBIDDEN = "forbidden"
    INVALID_REQUEST = "invalid_request"
    TOO_LARGE = "too_large"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"


@dataclass(frozen=True, slots=True)
class DispatchResult:
    kind: DispatchKind
    request_id: str
    envelope: dict[str, Any] | None = field(default=None)
    retry_after_ms: int | None = None


def new_request_id() -> str:
    """A fresh server-assigned request ID."""
    return "req_" + secrets.token_urlsafe(16)


class TransferRefused(Exception):
    """A transfer refused before it started; ``kind`` frames the refusal and ``issue`` explains it."""

    def __init__(self, kind: DispatchKind, issue: Issue, retry_after_ms: int | None = None) -> None:
        super().__init__(issue.message)
        self.kind = kind
        self.issue = issue
        self.retry_after_ms = retry_after_ms


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True, slots=True)
class ArgumentLimits:
    """Operator policy bounds on decoded arguments, applied before schema validation (TC-049)."""

    max_string_chars: int
    max_array_items: int
    max_depth: int

    def __post_init__(self) -> None:
        if min(self.max_string_chars, self.max_array_items, self.max_depth) < 1:
            raise ValueError("argument limits must be positive")


def _bound_issue(arguments: Any, limits: ArgumentLimits) -> Issue | None:
    """Return the first bound violation, walking breadth first without recursion."""
    pending: deque[tuple[Any, tuple[str, ...], int]] = deque([(arguments, (), 1)])
    while pending:
        value, path, depth = pending.popleft()
        location = "/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in path)
        if isinstance(value, str):
            if len(value) > limits.max_string_chars:
                return Issue(IssueCode.INVALID_REQUEST, f"{location}: string exceeds the configured maximum length")
        elif isinstance(value, dict | list | tuple):
            if depth > limits.max_depth:
                return Issue(IssueCode.INVALID_REQUEST, f"{location}: arguments exceed the configured maximum depth")
            if isinstance(value, dict):
                for key, item in value.items():
                    if isinstance(key, str) and len(key) > limits.max_string_chars:
                        return Issue(
                            IssueCode.INVALID_REQUEST,
                            f"{location}: property name exceeds the configured maximum length",
                        )
                    pending.append((item, (*path, str(key)), depth + 1))
            else:
                if len(value) > limits.max_array_items:
                    return Issue(IssueCode.INVALID_REQUEST, f"{location}: array exceeds the configured maximum size")
                pending.extend((item, (*path, str(index)), depth + 1) for index, item in enumerate(value))
    return None


def _schema_issues(errors: Sequence[SchemaError]) -> list[Issue]:
    return [Issue(IssueCode.INVALID_REQUEST, f"{error.location}: {error.message}") for error in errors]


def _admission_kind(refused: AdmissionRefused) -> DispatchKind:
    """Closed admission (shutdown) is unavailability; anything else is the concurrency limit."""
    if refused.issue.code is IssueCode.PROVIDER_UNAVAILABLE:
        return DispatchKind.UNAVAILABLE
    return DispatchKind.RATE_LIMITED


def _refusal(request_id: str, refused: AdmissionRefused) -> DispatchResult:
    return DispatchResult(
        _admission_kind(refused),
        request_id,
        env.failed(request_id, issues=[refused.issue]),
        retry_after_ms=refused.retry_after_ms,
    )


class ToolDispatcher:
    def __init__(
        self,
        registry: ToolRegistry,
        *,
        handlers: Mapping[str, ToolHandler],
        policy: AuthorizationPolicy,
        profile: frozenset[str],
        max_request_bytes: int,
        argument_limits: ArgumentLimits,
        cancel_grace_seconds: float,
        admission: Admission | None,
        max_wait_seconds: float,
        operations: OperationStore | None = None,
        work_timeout_seconds: float | None = None,
        admitted_sync: frozenset[str] = frozenset(),
        served: Callable[[str], bool] | None = None,
    ) -> None:
        """``admission`` bounds work tools; None admits all at once.

        Work tools are those the registry marks async-capable, plus the
        ``admitted_sync`` tools: synchronous-only tools that still take an
        admission slot, a deadline, in-flight tracking for drain and the
        timeout and cancellation outcomes. Each must have a handler.

        ``operations`` runs explicitly asynchronous work requests; without it they are refused.
        ``work_timeout_seconds`` is the operator's timeout for one invocation. A
        synchronous work call's deadline is fixed on arrival from it and the
        requested ``timeout_ms``, so time spent waiting for a slot counts.
        ``served`` tells whether an enabled provider instance declares what a
        tool needs, whether or not it is serving at the moment; a tool it
        rejects is not advertised. None advertises every implemented tool.
        """
        unknown = set(handlers) - set(registry.tool_names)
        if unknown:
            raise ValueError(f"handlers registered for unknown tool names: {sorted(unknown)}")
        if max_request_bytes < 1:
            raise ValueError("max_request_bytes must be positive")
        if cancel_grace_seconds <= 0:
            raise ValueError("cancel_grace_seconds must be positive")
        self._cancel_grace = cancel_grace_seconds
        if max_wait_seconds <= 0:
            raise ValueError("max_wait_seconds must be positive")
        self._admission = admission
        self._max_wait = max_wait_seconds
        self._operations = operations
        self._work_timeout = work_timeout_seconds
        unhandled = admitted_sync - set(handlers)
        if unhandled:
            raise ValueError(f"admitted synchronous tools without a handler: {sorted(unhandled)}")
        self._async_tools = frozenset(tool for tool in handlers if registry.async_supported(tool))
        self._work_tools = self._async_tools | admitted_sync
        self._registry = registry
        self._handlers = dict(handlers)
        self._policy = policy
        self._profile = profile
        self._max_request_bytes = max_request_bytes
        self._argument_limits = argument_limits
        self._served = served
        self._inflight: set[InvocationCancellation] = set()
        self._stopping = False

    @property
    def cancel_grace_seconds(self) -> float:
        """How long canceled work may take to stop before its scope is cut off."""
        return self._cancel_grace

    def exposed_tools(self, context: InvocationContext) -> tuple[str, ...]:
        """Tools to advertise to this context: implemented, provided for, in the profile and permitted."""
        return tuple(
            sorted(
                tool
                for tool in self._handlers
                if tool in self._profile
                and self._policy.permits(context, tool)
                and (self._served is None or self._served(tool))
            )
        )

    def _failed(self, kind: DispatchKind, request_id: str, issues: Sequence[Issue]) -> DispatchResult:
        return DispatchResult(kind, request_id, env.failed(request_id, issues=issues))

    def _gate(self, tool: str, context: InvocationContext, request_id: str) -> DispatchResult | None:
        if tool not in self._registry.tool_names:
            return DispatchResult(DispatchKind.UNKNOWN_TOOL, request_id)
        if not self._policy.permits(context, tool):
            return self._failed(DispatchKind.FORBIDDEN, request_id, [_FORBIDDEN])
        return None

    @contextlib.asynccontextmanager
    async def transfer(
        self, tool: str, context: InvocationContext, cancellation: InvocationCancellation, *, heavy: bool = False
    ) -> AsyncIterator[None]:
        """Hold ``tool``'s admission for a transfer made on its behalf, until the block exits; ``heavy`` admits it as
        heavy work.

        The transfer is refused (``TransferRefused``) when the tool is unknown
        or not permitted to ``context``, when it is not implemented or not in
        the profile, or when no admission slot frees within the configured
        wait. While it runs it counts as in flight for the shutdown drain,
        which signals ``cancellation``; the caller stops the transfer then.
        """
        rejected = self._gate(tool, context, new_request_id())
        if rejected is not None:
            issue = _FORBIDDEN if rejected.kind is DispatchKind.FORBIDDEN else _UNSUPPORTED
            raise TransferRefused(rejected.kind, issue)
        if tool not in self._handlers or tool not in self._profile:
            raise TransferRefused(DispatchKind.UNAVAILABLE, _UNSUPPORTED)
        with self._tracked(cancellation):
            async with contextlib.AsyncExitStack() as stack:
                if self._admission is not None:
                    slot = self._admission.slot(context.application_id, wait_seconds=self._max_wait, heavy=heavy)
                    try:
                        await stack.enter_async_context(slot)
                    except AdmissionRefused as refused:
                        raise TransferRefused(_admission_kind(refused), refused.issue, refused.retry_after_ms) from None
                yield

    async def invoke_body(
        self,
        tool: str,
        body: bytes,
        context: InvocationContext,
        *,
        cancellation: InvocationCancellation | None = None,
        principal: object | None = None,
        host: str | None = None,
    ) -> DispatchResult:
        """Decode a raw JSON argument body strictly, then dispatch it.

        ``host`` is the request's Host as the ingress gate validated it; handlers build download URLs from it.
        """
        request_id = new_request_id()
        rejected = self._gate(tool, context, request_id)
        if rejected is not None:
            return rejected
        try:
            arguments = decode_arguments(body, max_bytes=self._max_request_bytes)
        except MalformedInput as exc:
            if exc.too_large:
                return self._failed(DispatchKind.TOO_LARGE, request_id, [_TOO_LARGE])
            return self._failed(
                DispatchKind.INVALID_REQUEST, request_id, [Issue(IssueCode.INVALID_REQUEST, exc.reason)]
            )
        return await self._dispatch(tool, arguments, context, request_id, cancellation, principal, host)

    async def invoke(
        self,
        tool: str,
        arguments: Any,
        context: InvocationContext,
        *,
        cancellation: InvocationCancellation | None = None,
        principal: object | None = None,
        host: str | None = None,
    ) -> DispatchResult:
        """Dispatch already-decoded arguments (the MCP layer decodes the JSON-RPC message)."""
        request_id = new_request_id()
        rejected = self._gate(tool, context, request_id)
        if rejected is not None:
            return rejected
        return await self._dispatch(tool, arguments, context, request_id, cancellation, principal, host)

    async def _dispatch(
        self,
        tool: str,
        arguments: Any,
        context: InvocationContext,
        request_id: str,
        cancellation: InvocationCancellation | None,
        principal: object | None,
        host: str | None,
    ) -> DispatchResult:
        handler = self._handlers.get(tool)
        if handler is None or tool not in self._profile:
            return self._failed(DispatchKind.OUTCOME, request_id, [_UNSUPPORTED])

        bound = _bound_issue(arguments, self._argument_limits)
        if bound is not None:
            return self._failed(DispatchKind.INVALID_REQUEST, request_id, [bound])
        schema_errors = self._registry.input_errors(tool, arguments)
        if schema_errors:
            return self._failed(DispatchKind.INVALID_REQUEST, request_id, _schema_issues(schema_errors))
        semantic = list(handler.semantic_issues(arguments))
        if semantic:
            return self._failed(DispatchKind.INVALID_REQUEST, request_id, semantic)

        invocation = Invocation(request_id, tool, _freeze(arguments), context, cancellation or InvocationCancellation())
        if tool in self._async_tools and arguments.get("execution", {}).get("mode", "sync") == "async":
            return self._submit(tool, invocation, principal)
        invocation = replace(invocation, principal=principal, host=host)
        if tool not in self._work_tools:
            outcome = await self.run(invocation)
        else:
            invocation = self._with_deadline(invocation, arguments)
            with self._tracked(invocation.cancellation):
                if self._admission is None:
                    outcome = await self.run(invocation)
                else:
                    try:
                        outcome = await self._admitted(invocation, self._admission, self._wait_seconds(invocation))
                    except AdmissionRefused as refused:
                        if not self._past_deadline(invocation):
                            return _refusal(request_id, refused)
                        status, issue = cancellation_outcome(CancelReason.TIMEOUT)
                        outcome = ToolOutcome(status, issues=[issue])
        kind = DispatchKind.OUTCOME
        if (
            tool in _OBJECT_TOOLS
            and outcome.status is Status.FAILED
            and outcome.issues
            and all(issue.code is IssueCode.NOT_FOUND for issue in outcome.issues)
        ):
            kind = DispatchKind.NOT_FOUND
        elif (
            outcome.status is Status.FAILED
            and outcome.issues
            and all(issue.code in _CONFLICT_CODES for issue in outcome.issues)
        ):
            kind = DispatchKind.CONFLICT
        return DispatchResult(kind, request_id, self._envelope(tool, request_id, outcome))

    def _submit(self, tool: str, invocation: Invocation, principal: object | None) -> DispatchResult:
        """Accept an explicitly asynchronous work request as an operation."""
        request_id = invocation.request_id
        if self._operations is None:
            return self._failed(DispatchKind.OUTCOME, request_id, [_NO_ASYNC])
        try:
            snapshot = self._operations.submit(tool, invocation, principal, self._checked)
        except AdmissionRefused as refused:
            return _refusal(request_id, refused)
        outcome = ToolOutcome(Status.ACCEPTED, operation=snapshot)
        return DispatchResult(DispatchKind.OUTCOME, request_id, self._envelope(tool, request_id, outcome))

    async def _checked(self, invocation: Invocation) -> ToolOutcome:
        """Run an operation's work and keep its outcome only if it forms a valid envelope for its tool.

        A synchronous outcome is checked as its envelope is built; an
        operation's is stored, so it is checked here, before it is recorded.
        """
        outcome = await self.run(invocation)
        if self._built(invocation.tool, invocation.request_id, outcome) is None:
            return ToolOutcome(Status.FAILED, issues=[_INTERNAL])
        return outcome

    async def _admitted(self, invocation: Invocation, admission: Admission, wait: float) -> ToolOutcome:
        """Run once admitted. Canceled while still waiting (a disconnect), the caller leaves the queue unrun."""
        outcome: ToolOutcome | None = None
        refused: AdmissionRefused | None = None
        admitted = False
        async with anyio.create_task_group() as group:

            async def abandon() -> None:
                await invocation.cancellation.wait()
                if not admitted:
                    group.cancel_scope.cancel()

            group.start_soon(abandon)
            try:
                heavy = is_heavy(invocation.tool, invocation.arguments)
                async with admission.slot(invocation.context.application_id, wait_seconds=wait, heavy=heavy):
                    admitted = True
                    outcome = await self.run(invocation)
            except AdmissionRefused as exc:
                # Raised outside the task group, so callers see it unwrapped.
                refused = exc
            group.cancel_scope.cancel()
        if refused is not None:
            raise refused
        if outcome is None:
            reason = invocation.cancellation.reason
            if reason is None:
                raise anyio.get_cancelled_exc_class()()
            status, issue = cancellation_outcome(reason)
            return ToolOutcome(status, issues=[issue])
        return outcome

    @contextlib.contextmanager
    def _tracked(self, cancellation: InvocationCancellation) -> Iterator[None]:
        """Count a synchronous work call, waiting or running, as in flight until it returns."""
        self._inflight.add(cancellation)
        if self._stopping:
            cancellation.cancel(CancelReason.SHUTDOWN)
        try:
            yield
        finally:
            self._inflight.discard(cancellation)

    # Shutdown

    def interrupt_running(self) -> None:
        """Signal every synchronous work call in flight, and any that arrives later, to stop for shutdown."""
        self._stopping = True
        for cancellation in list(self._inflight):
            cancellation.cancel(CancelReason.SHUTDOWN)

    async def drained(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for in-flight work and running operations to end; False if some remain."""
        with anyio.move_on_after(timeout):
            while self._inflight or (self._operations is not None and self._operations.live()):
                await anyio.sleep(_DRAIN_POLL_SECONDS)
            return True
        return False

    async def drain(self, timeout: float) -> bool:
        """Stop taking work and end what is running (EXECUTION-DESIGN.md E7).

        Admission closes, so new work is refused while lightweight calls still
        answer. Queued operations are interrupted at once and running work is
        signaled with reason ``shutdown``; each ends ``interrupted`` with any
        partial result, and work that ignores the signal is cut off after the
        cancellation grace. Returns whether everything ended within ``timeout``.
        """
        if self._admission is not None:
            self._admission.close()
        if self._operations is not None:
            self._operations.interrupt_all()
        self.interrupt_running()
        return await self.drained(timeout)

    def _with_deadline(self, invocation: Invocation, arguments: Mapping[str, Any]) -> Invocation:
        """Fix a synchronous work call's deadline on arrival: the lower of the requested and operator timeouts."""
        requested = arguments.get("execution", {}).get("timeout_ms")
        limits = [seconds for seconds in (self._work_timeout,) if seconds is not None]
        if requested is not None:
            limits.append(int(requested) / 1000)
        if not limits:
            return invocation
        return replace(invocation, deadline=time.monotonic() + min(limits))

    @staticmethod
    def _past_deadline(invocation: Invocation) -> bool:
        return invocation.deadline is not None and time.monotonic() >= invocation.deadline

    def _wait_seconds(self, invocation: Invocation) -> float:
        """How long a synchronous call may wait for a slot: the configured wait, and never past its own deadline."""
        if invocation.deadline is None:
            return self._max_wait
        return max(0.0, min(self._max_wait, invocation.deadline - time.monotonic()))

    async def run(self, invocation: Invocation) -> ToolOutcome:
        """Run a validated invocation's handler, containing its failures.

        Cancellation is cooperative: the handler sees ``invocation.cancellation``
        and may return its own outcome, with any partial result. If it has not
        returned ``cancel_grace_seconds`` after cancellation was requested, its
        scope is canceled and the outcome for the reason is reported without a
        result. That interrupts any await; work shielded from cancellation is
        outside what an in-process bound can stop.

        An invocation with a deadline is signaled ``timeout`` at the deadline
        plus ``cancel_grace_seconds``, after the handler's own provider timeouts
        have had their chance, so it holds its slot for at most its timeout plus
        twice the grace (EXECUTION-DESIGN.md E5). The signal keeps the first
        reason given, so an operation its store also signals is unaffected.
        """
        handler = self._handlers[invocation.tool]
        outcome: ToolOutcome | None = None
        async with anyio.create_task_group() as group:

            async def work() -> None:
                nonlocal outcome
                try:
                    outcome = await handler(invocation)
                except Exception as exc:  # noqa: BLE001 - provider and handler failures are contained, never surfaced raw
                    _log.error(
                        "tool handler failed",
                        extra={
                            "tool": invocation.tool,
                            "request_id": invocation.request_id,
                            "error": type(exc).__name__,
                        },
                    )
                    outcome = ToolOutcome(Status.FAILED, issues=[_INTERNAL])
                group.cancel_scope.cancel()

            async def bound() -> None:
                await invocation.cancellation.wait()
                await anyio.sleep(self._cancel_grace)
                group.cancel_scope.cancel()

            async def deadline(at: float) -> None:
                await anyio.sleep(max(0.0, at - time.monotonic()) + self._cancel_grace)
                invocation.cancellation.cancel(CancelReason.TIMEOUT)

            group.start_soon(work)
            group.start_soon(bound)
            if invocation.deadline is not None:
                group.start_soon(deadline, invocation.deadline)
        if outcome is None:
            reason = invocation.cancellation.reason
            if reason is None:
                # The handler was canceled by something other than this invocation's own signal.
                raise anyio.get_cancelled_exc_class()()
            status, issue = cancellation_outcome(reason)
            return ToolOutcome(status, issues=[issue])
        return outcome

    def _envelope(self, tool: str, request_id: str, outcome: ToolOutcome) -> dict[str, Any]:
        built = self._built(tool, request_id, outcome)
        return env.failed(request_id, issues=[_INTERNAL]) if built is None else built

    def _built(self, tool: str, request_id: str, outcome: ToolOutcome) -> dict[str, Any] | None:
        """The outcome's envelope, or None (logged) when it is not a valid envelope for ``tool``."""
        try:
            if outcome.status is Status.ACCEPTED:
                if outcome.operation is None:
                    raise ValueError("accepted outcome without an operation")
                built = env.accepted(request_id, outcome.operation, issues=outcome.issues)
            elif outcome.status is Status.COMPLETED:
                if outcome.result is None:
                    raise ValueError("completed outcome without a result")
                built = env.completed(request_id, outcome.result, issues=outcome.issues)
            elif outcome.status is Status.PARTIAL:
                if outcome.result is None:
                    raise ValueError("partial outcome without a result")
                built = env.partial(request_id, outcome.result, issues=outcome.issues)
            else:
                built = env.failed(request_id, issues=outcome.issues, status=outcome.status, result=outcome.result)
        except ValueError as exc:
            _log.error(
                "tool handler returned an invalid outcome",
                extra={"tool": tool, "request_id": request_id, "error": str(exc)},
            )
            return None

        errors = self._registry.output_errors(tool, built)
        if errors:
            _log.error(
                "tool result failed output schema validation",
                extra={"tool": tool, "request_id": request_id, "locations": [e.location for e in errors]},
            )
            return None
        return built
