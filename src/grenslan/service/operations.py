"""Asynchronous operations: a bounded, in-memory, owner-scoped store (TC-007, TC-053; EXECUTION-DESIGN.md E3, E4).

An explicitly asynchronous work request is accepted as an operation. It waits
in the shared admission queue, runs once it has a slot, and keeps its outcome
until ``operation_lifetime_ms`` after acceptance. The store never evicts a live
or unexpired operation to make room: once a bound would be exceeded, new
requests are refused with ``resource_limit``.

An operation is visible only to the exact trusted context that started it
(application, user, agent and instance) and only while that context is still
permitted the operation's originating tool. Every other lookup, like an unknown
or expired ID, finds nothing, so the answers cannot be told apart.

A terminal state is final: the first outcome recorded is the one reported.
"""

from __future__ import annotations

import json
import math
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol

import anyio
from anyio.abc import TaskGroup, TaskStatus

from grenslan.config.service_config import ExecutionSettings
from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.search.cursors import Owner, owner_of
from grenslan.service.admission import Admission, AdmissionRefused, Release, Ticket, is_heavy
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.execution import CancelReason, InvocationCancellation, cancellation_outcome

QUEUED = "queued"
RUNNING = "running"
_STATE_BY_STATUS = {
    Status.COMPLETED: "completed",
    Status.PARTIAL: "partial",
    Status.FAILED: "failed",
    Status.CANCELED: "cancelled",
    Status.TIMED_OUT: "timed_out",
    Status.INTERRUPTED: "interrupted",
}
_SWEEP_SECONDS = 1.0

Work = Callable[[Invocation], Awaitable[ToolOutcome]]


class Policy(Protocol):
    def permits(self, context: InvocationContext, tool: str) -> bool: ...


class Reach(Protocol):
    """The ingress authority: who can still act as an operation's owner (EXECUTION-DESIGN.md E6)."""

    def still_reaches(self, principal: object, owner: Owner, tool: str) -> bool: ...

    def on_replace(self, callback: Callable[[], None]) -> None: ...


@dataclass(eq=False)
class OperationRecord:
    operation_id: str
    owner: Owner
    tool: str
    application_id: str
    created_at: float
    expires_at: float
    deadline: float
    created_wall: float
    expires_wall: float
    reserved_bytes: int
    principal: object
    """The credential or token principal that started the operation, re-checked on credential changes."""
    cancellation: InvocationCancellation = field(default_factory=InvocationCancellation)
    state: str = QUEUED
    progress: dict[str, Any] | None = None
    outcome: ToolOutcome | None = None
    stored_bytes: int = 0
    """The stored result's size, measured once when the outcome is recorded."""
    ticket: Ticket | None = None

    @property
    def terminal(self) -> bool:
        return self.state not in (QUEUED, RUNNING)


def _timestamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")


def result_bytes(result: Mapping[str, Any] | None) -> int:
    """The stored size of a result: its compact UTF-8 JSON."""
    if result is None:
        return 0
    return len(json.dumps(result, separators=(",", ":"), ensure_ascii=False).encode())


class OperationStore:
    def __init__(
        self,
        settings: ExecutionSettings,
        admission: Admission,
        *,
        policy: Policy,
        work_timeout_seconds: float,
        max_output_bytes: int,
        reach: Reach | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        """``work_timeout_seconds`` and ``max_output_bytes`` are the operator's ceilings for one invocation.

        With ``reach``, every credential or token configuration replacement
        re-checks each operation, and one that no remaining authority can reach
        is stopped and discarded, so it reads as unknown (revocation). One that
        a replacement credential can still reach carries on (rotation).
        """
        self._settings = settings
        self._admission = admission
        self._policy = policy
        self._timeout = work_timeout_seconds
        self._max_output = max_output_bytes
        self._clock = clock
        self._wall = wall
        self._records: dict[str, OperationRecord] = {}
        self._group: TaskGroup | None = None
        self._reach = reach
        if reach is not None:
            reach.on_replace(self.recheck)

    # Lifecycle

    async def run(self, *, task_status: TaskStatus[None] = anyio.TASK_STATUS_IGNORED) -> None:
        """Host running operations and expire records; runs for the service's lifetime."""
        async with anyio.create_task_group() as group:
            self._group = group
            task_status.started()
            try:
                while True:
                    await anyio.sleep(_SWEEP_SECONDS)
                    self.expire()
            finally:
                self._group = None

    # Submission

    def submit(self, tool: str, invocation: Invocation, principal: object, work: Work) -> dict[str, Any]:
        """Accept ``invocation`` as an operation and return its initial snapshot.

        Raises :class:`AdmissionRefused` with ``resource_limit`` when a store bound
        would be exceeded, or ``provider_unavailable`` once admission is closed.
        """
        if self._group is None:
            raise RuntimeError("the operation store is not running")
        self._admission.refuse_if_closed()
        self.expire()
        context = invocation.context
        execution = invocation.arguments.get("execution", {})
        reserved = min(int(execution.get("max_output_bytes", self._max_output)), self._max_output)
        self._check_bounds(context.application_id, reserved)

        now, wall = self._clock(), self._wall()
        timeout = min(int(execution.get("timeout_ms", self._timeout * 1000)) / 1000, self._timeout)
        lifetime = self._settings.operation_lifetime_ms / 1000
        operation_id = "op_" + secrets.token_urlsafe(32)
        record = OperationRecord(
            operation_id=operation_id,
            owner=owner_of(context),
            tool=tool,
            application_id=context.application_id,
            created_at=now,
            expires_at=now + lifetime,
            deadline=now + timeout,
            created_wall=wall,
            expires_wall=wall + lifetime,
            reserved_bytes=reserved,
            principal=principal,
        )
        self._records[operation_id] = record

        def start(release: Release) -> None:
            record.ticket = None
            if self._group is None:
                self._stop_queued(record, CancelReason.SHUTDOWN)
            if record.terminal or self._group is None:
                release()
                return
            remaining = record.deadline - self._clock()
            if remaining <= 0:
                # Its deadline passed while it waited: it ends timed_out without running.
                self._stop_queued(record, CancelReason.TIMEOUT)
                release()
                return
            record.state = RUNNING
            # The work runs for the principal that started it, so what it publishes or opens is held for that
            # principal and ends with it, as the operation does.
            running = replace(
                invocation,
                cancellation=record.cancellation,
                progress=self._progress(record),
                deadline=time.monotonic() + remaining,
                principal=principal,
            )
            self._group.start_soon(self._execute, record, running, work, release, remaining)

        try:
            ticket = self._admission.enqueue(context.application_id, start, heavy=is_heavy(tool, invocation.arguments))
        except AdmissionRefused:
            del self._records[operation_id]
            raise
        if record.state == QUEUED:
            record.ticket = ticket
        return self.snapshot(record)

    def _check_bounds(self, application_id: str, reserved: int) -> None:
        settings = self._settings
        count = len(self._records)
        mine = sum(1 for record in self._records.values() if record.application_id == application_id)
        retained = sum(self._retained(record) for record in self._records.values())
        if (
            count >= settings.max_operations
            or mine >= settings.max_operations_per_application
            or retained + reserved > settings.max_retained_bytes
        ):
            wait = self._until_earliest_expiry()
            issue = Issue(
                IssueCode.RESOURCE_LIMIT,
                "the service is holding as many operations as it is configured to; retry later",
                retryable=True,
                retry_after_ms=wait,
            )
            raise AdmissionRefused(issue, wait)

    def _retained(self, record: OperationRecord) -> int:
        return record.reserved_bytes if record.outcome is None else record.stored_bytes

    def _until_earliest_expiry(self) -> int | None:
        if not self._records:
            return None
        earliest = min(record.expires_at for record in self._records.values())
        return max(1, math.ceil((earliest - self._clock()) * 1000))

    def _progress(self, record: OperationRecord) -> Callable[[Mapping[str, Any]], None]:
        def report(progress: Mapping[str, Any]) -> None:
            if not record.terminal:
                record.progress = dict(progress)

        return report

    async def _execute(
        self, record: OperationRecord, invocation: Invocation, work: Work, release: Release, remaining: float
    ) -> None:
        """Run admitted work. The handler stops itself at its deadline; past that plus the grace, it is told to."""
        try:
            async with anyio.create_task_group() as group:

                async def deadline() -> None:
                    await anyio.sleep(remaining + self._settings.cancel_grace_ms / 1000)
                    record.cancellation.cancel(CancelReason.TIMEOUT)

                group.start_soon(deadline)
                outcome = await work(invocation)
                group.cancel_scope.cancel()
            self.finish(record, outcome)
        finally:
            release()

    # Transitions

    def finish(self, record: OperationRecord, outcome: ToolOutcome) -> None:
        """Record the terminal outcome; a record that is already terminal keeps its first one."""
        if record.terminal:
            return
        record.outcome = outcome
        record.stored_bytes = result_bytes(outcome.result)
        record.state = _STATE_BY_STATUS.get(outcome.status, "failed")

    def _stop_queued(self, record: OperationRecord, reason: CancelReason) -> None:
        if record.ticket is not None:
            self._admission.withdraw(record.ticket)
            record.ticket = None
        record.cancellation.cancel(reason)
        status, issue = cancellation_outcome(reason)
        self.finish(record, ToolOutcome(status, issues=[issue]))

    def expire(self) -> None:
        """Drop records past their lifetime and time out queued work whose deadline has passed."""
        now = self._clock()
        for operation_id, record in list(self._records.items()):
            if now >= record.expires_at:
                self.discard(operation_id)
            elif record.state == QUEUED and now >= record.deadline:
                self._stop_queued(record, CancelReason.TIMEOUT)

    # Lookup and control

    def find(self, operation_id: str, context: InvocationContext) -> OperationRecord | None:
        """The caller's own operation, or None for every case that must look the same as an unknown ID."""
        self.expire()
        record = self._records.get(operation_id)
        if record is None or record.owner != owner_of(context) or not self._policy.permits(context, record.tool):
            return None
        return record

    def cancel(self, record: OperationRecord) -> str:
        if record.terminal:
            return "already_terminal"
        if record.state == QUEUED:
            self._stop_queued(record, CancelReason.CANCELED)
        else:
            record.cancellation.cancel(CancelReason.CANCELED)
        return "requested"

    def interrupt_all(self) -> None:
        """Interrupt every queued operation now and signal every running one to stop."""
        for record in list(self._records.values()):
            if record.state == QUEUED:
                self._stop_queued(record, CancelReason.SHUTDOWN)
            elif record.state == RUNNING:
                record.cancellation.cancel(CancelReason.SHUTDOWN)

    def discard(self, operation_id: str) -> None:
        """Forget an operation and stop any work it still has; its result is never disclosed."""
        record = self._records.pop(operation_id, None)
        if record is None:
            return
        if record.state == QUEUED:
            self._stop_queued(record, CancelReason.CANCELED)
        elif record.state == RUNNING:
            record.cancellation.cancel(CancelReason.CANCELED)

    def recheck(self) -> None:
        """Discard every operation that no current authority can reach any more."""
        if self._reach is None:
            return
        for operation_id, record in list(self._records.items()):
            if not self._reach.still_reaches(record.principal, record.owner, record.tool):
                self.discard(operation_id)

    def live(self) -> list[OperationRecord]:
        """Queued and running operations."""
        return [record for record in self._records.values() if not record.terminal]

    def snapshot(self, record: OperationRecord) -> dict[str, Any]:
        snapshot: dict[str, Any] = {
            "operation_id": record.operation_id,
            "state": record.state,
            "tool_name": record.tool,
            "created_at": _timestamp(record.created_wall),
            "expires_at": _timestamp(record.expires_wall),
            "results_available": record.outcome is not None and record.outcome.result is not None,
        }
        if record.progress is not None:
            snapshot["progress"] = dict(record.progress)
        return snapshot
