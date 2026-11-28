"""``operation_status``, ``operation_results`` and ``operation_cancel`` (TC-044 to TC-046; EXECUTION-DESIGN.md E4).

Each call is itself ``completed`` whatever the operation's state; the state is
reported inside the result. An operation the caller may not see is reported
exactly like an unknown one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.operations import OperationRecord, OperationStore, result_bytes

NOT_FOUND = Issue(IssueCode.NOT_FOUND, "the operation does not exist or is not available to this caller")


class _OperationTool:
    def __init__(self, store: OperationStore) -> None:
        self._store = store

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        record = self._store.find(invocation.arguments["operation_id"], invocation.context)
        if record is None:
            return ToolOutcome(Status.FAILED, issues=[NOT_FOUND])
        return self._answer(record, invocation.arguments)

    def _answer(self, record: OperationRecord, arguments: Mapping[str, Any]) -> ToolOutcome:
        raise NotImplementedError


class OperationStatusHandler(_OperationTool):
    def _answer(self, record: OperationRecord, arguments: Mapping[str, Any]) -> ToolOutcome:
        return ToolOutcome(Status.COMPLETED, result={"operation": self._store.snapshot(record)})


class OperationResultsHandler(_OperationTool):
    def _answer(self, record: OperationRecord, arguments: Mapping[str, Any]) -> ToolOutcome:
        outcome = record.outcome
        result: dict[str, Any] = {
            "operation": self._store.snapshot(record),
            "operation_issues": [issue.to_wire() for issue in outcome.issues] if outcome else [],
        }
        issues: list[Issue] = []
        if outcome is not None and outcome.result is not None:
            output = {"tool_name": record.tool, "result": outcome.result}
            limit = arguments.get("max_output_bytes")
            if limit is not None and result_bytes(output) > int(limit):
                result["omitted"] = True
                issues.append(
                    Issue(
                        IssueCode.RESOURCE_LIMIT,
                        "the operation's result is larger than max_output_bytes and was omitted",
                    )
                )
            else:
                result["output"] = output
        return ToolOutcome(Status.COMPLETED, result=result, issues=issues)


class OperationCancelHandler(_OperationTool):
    def _answer(self, record: OperationRecord, arguments: Mapping[str, Any]) -> ToolOutcome:
        disposition = self._store.cancel(record)
        return ToolOutcome(
            Status.COMPLETED, result={"operation": self._store.snapshot(record), "disposition": disposition}
        )
