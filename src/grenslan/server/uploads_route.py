"""``POST /api/v1/uploads``: direct upload of one file over HTTPS (TC-024, TC-052).

The caller is authenticated as for a tool call and needs the ``upload``
permission and ``artifact_get``, as the store publishes only to a context
that can fetch the result. The body must be ``application/octet-stream``; an
optional ``Grenslan-File-Name`` header is a display label only. The upload is
admitted as heavy ``artifact_get`` work and runs inside
``run_while_authorized``, so revoking the credential stops it. The body is
read as it arrives; a gap of more than the configured stall bound aborts it
(408), and a client that disconnects gets no answer. Once the body has been
read, a disconnect cancels the upload before it is kept. In every case but
success nothing is kept (``Uploads.ingest``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import anyio
import anyio.abc
from starlette.responses import Response
from starlette.types import Message, Receive, Scope, Send

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.server.app_support import (
    RequestAudit,
    authenticate,
    header_values,
    json_response,
    record_refusal,
    run_while_authorized,
    unauthorized,
)
from grenslan.server.authenticator import Authenticator, Principal
from grenslan.server.security_events import SecurityLog
from grenslan.service.artifacts import ARTIFACT_TOOL
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import (
    DispatchKind,
    DispatchResult,
    Invocation,
    ToolDispatcher,
    TransferRefused,
    new_request_id,
)
from grenslan.service.execution import CancelReason, InvocationCancellation
from grenslan.service.uploads import UploadAnswer, Uploads

UPLOAD_PATH = "/api/v1/uploads"
LABEL_HEADER = "grenslan-file-name"
_FORBIDDEN = Issue(IssueCode.UNAUTHORIZED, "the authenticated context is not permitted to upload")
_NOT_OCTET_STREAM = Issue(IssueCode.UNSUPPORTED_CAPABILITY, "an upload's body must be application/octet-stream")
_BAD_LENGTH = Issue(IssueCode.INVALID_REQUEST, "the Content-Length header is not a single non-negative integer")
_STALLED = Issue(IssueCode.TIMEOUT, "the upload stalled: no data arrived within the stall bound", retryable=True)
_STATUS_BY_KIND = {DispatchKind.FORBIDDEN: 403, DispatchKind.RATE_LIMITED: 429, DispatchKind.UNAVAILABLE: 503}


class _Disconnected(Exception):
    """The client went away before the body was complete."""


class _Stalled(Exception):
    """No body data arrived within the stall bound."""


def _failed(status: int, issue: Issue, request_id: str | None = None, retry_after_ms: int | None = None) -> Response:
    body = {
        "schema_version": "1.0",
        "request_id": request_id or new_request_id(),
        "status": "failed",
        "issues": [issue.to_wire()],
    }
    headers = None if retry_after_ms is None else {"Retry-After": str(max(1, -(-retry_after_ms // 1000)))}
    return json_response(status, body, headers)


def _content_type(values: list[bytes]) -> str | None:
    if len(values) != 1:
        return None
    return values[0].split(b";", 1)[0].strip().lower().decode("latin-1")


def _content_length(values: list[bytes]) -> int | Issue | None:
    if not values:
        return None
    if len(values) != 1 or not values[0].strip().isdigit():
        return _BAD_LENGTH
    return int(values[0])


def _label(values: list[bytes]) -> str | None:
    """The header's raw value, decoded as UTF-8 with anything else replaced; only the first of several is kept."""
    return values[0].decode("utf-8", "replace") if values else None


def _only(group: BaseExceptionGroup) -> BaseException | None:
    """The one exception ``group`` holds, through nested groups; None when it holds several."""
    leaves: list[BaseException] = []
    pending: list[BaseException] = [group]
    while pending:
        error = pending.pop()
        if isinstance(error, BaseExceptionGroup):
            pending.extend(error.exceptions)
        else:
            leaves.append(error)
    return leaves[0] if len(leaves) == 1 else None


class UploadRoute:
    """The ASGI handler for ``POST /api/v1/uploads``."""

    def __init__(
        self,
        dispatcher: ToolDispatcher,
        authenticator: Authenticator,
        uploads: Uploads,
        may_upload: Callable[[InvocationContext], bool],
        security: SecurityLog,
    ) -> None:
        self._dispatcher = dispatcher
        self._authenticator = authenticator
        self._uploads = uploads
        self._may_upload = may_upload
        self._security = security
        self._stall = uploads.settings.stall_ms / 1000

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = await self._answer(scope, receive)
        if response is not None:
            await response(scope, receive, send)

    async def _answer(self, scope: Scope, receive: Receive) -> Response | None:
        if scope["method"] != "POST":
            return json_response(405, {"error": "method_not_allowed"}, {"Allow": "POST"})
        audit = RequestAudit.for_scope(self._security, scope, "rest")
        headers = header_values(scope)
        # The label is this route's own header, not a context header, which the authenticator refuses as unknown.
        context_headers = {name: values for name, values in headers.items() if name != LABEL_HEADER}
        authenticated = authenticate(self._authenticator, context_headers, audit)
        if isinstance(authenticated, Response):
            return authenticated
        credential, context = authenticated
        if not self._may_upload(context):
            self._refused(audit, credential, DispatchKind.FORBIDDEN)
            return _failed(403, _FORBIDDEN)
        if _content_type(headers.get("content-type", [])) != "application/octet-stream":
            return _failed(415, _NOT_OCTET_STREAM)
        length = _content_length(headers.get("content-length", []))
        if isinstance(length, Issue):
            return _failed(400, length)
        cancellation = InvocationCancellation()
        invocation = Invocation(
            request_id=new_request_id(),
            tool=ARTIFACT_TOOL,
            arguments={},
            context=context,
            principal=credential,
            cancellation=cancellation,
        )
        body = _Body(receive, self._stall, cancellation)
        try:
            answer = await run_while_authorized(
                self._authenticator,
                credential,
                lambda: self._upload(invocation, body, _label(headers.get(LABEL_HEADER, [])), length),
                audit,
            )
        except _Disconnected:
            return None
        except _Stalled:
            return _failed(408, _STALLED, invocation.request_id)
        if answer is None:
            return unauthorized(self._authenticator.challenge(token_presented=True))
        if isinstance(answer, TransferRefused):
            self._refused(audit, credential, answer.kind)
            status = _STATUS_BY_KIND.get(answer.kind, 503)
            return _failed(status, answer.issue, invocation.request_id, answer.retry_after_ms)
        if cancellation.reason is CancelReason.DISCONNECTED:
            return None
        return json_response(answer.status_code, answer.body)

    async def _upload(
        self, invocation: Invocation, body: _Body, label: str | None, length: int | None
    ) -> UploadAnswer | TransferRefused:
        try:
            async with (
                self._dispatcher.transfer(ARTIFACT_TOOL, invocation.context, invocation.cancellation, heavy=True),
                anyio.create_task_group() as group,
            ):
                answer = await self._uploads.ingest(
                    invocation, body.chunks(group), raw_label=label, content_length=length
                )
                group.cancel_scope.cancel()
        except TransferRefused as refused:
            return refused
        except BaseExceptionGroup as group:
            # The body's own failures surface through the watcher's task group; they are answered as themselves.
            error = _only(group)
            if isinstance(error, TransferRefused):
                return error
            if isinstance(error, _Stalled | _Disconnected):
                raise error from None
            raise
        return answer

    @staticmethod
    def _refused(audit: RequestAudit, credential: Principal, kind: DispatchKind) -> None:
        record_refusal(audit, credential, ARTIFACT_TOOL, DispatchResult(kind, new_request_id()))


class _Body:
    """The request body's chunks as they arrive, each within the stall bound.

    Once the body is complete a watcher marks the upload cancelled if the client disconnects, so an upload
    whose answer nobody will read is not kept.
    """

    def __init__(self, receive: Receive, stall_seconds: float, cancellation: InvocationCancellation) -> None:
        self._receive = receive
        self._stall = stall_seconds
        self._cancellation = cancellation

    async def chunks(self, group: anyio.abc.TaskGroup) -> AsyncIterator[bytes]:
        while True:
            try:
                with anyio.fail_after(self._stall):
                    message: Message = await self._receive()
            except TimeoutError:
                raise _Stalled from None
            if message["type"] == "http.disconnect":
                raise _Disconnected
            chunk = message.get("body", b"")
            if chunk:
                yield chunk
            if not message.get("more_body", False):
                group.start_soon(self._watch)
                return

    async def _watch(self) -> None:
        while True:
            message = await self._receive()
            if message["type"] == "http.disconnect":
                self._cancellation.cancel(CancelReason.DISCONNECTED)
                return
