"""The HTTPS application: REST tool invocation, artifact download and the MCP endpoint (TC-002, TC-036, TC-048, TC-050).

Every request first passes the request gate. It needs exactly one ``Host``
header naming a configured host, and an ``Origin``, if present, must be
configured; a present but unlisted origin gets 403. Each protected request is
then authenticated independently. The trusted context is established from the
credential and any permitted delegation headers, and the request is handed to
the common dispatcher. If the credential is revoked or changed while its work
runs, the work is canceled.

``GET /api/v1/artifacts/{artifact_id}`` streams a retained artifact's exact
bytes, and ``POST /api/v1/uploads`` accepts a direct upload into the store
(``uploads_route``); each is registered only when the service runs what it
needs.
"""

from __future__ import annotations

import base64
import ipaddress
import logging
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import anyio
import anyio.lowlevel
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from grenslan.contracts import envelope as env
from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.contracts.json_input import MalformedInput, decode_arguments
from grenslan.contracts.registry import ToolRegistry
from grenslan.server.app_support import (
    VALIDATED_HOST_KEY,
    IngressSettings,
    RequestAudit,
    authenticate,
    cancel_on_disconnect,
    error_response,
    header_values,
    json_response,
    record_refusal,
    run_while_authorized,
    send_json,
    transfer_artifact,
    unauthorized,
    validated_host,
)
from grenslan.server.authenticator import Authenticator, Principal
from grenslan.server.health import HEALTH_PATH, HealthReport
from grenslan.server.mcp_endpoint import build_mcp_app
from grenslan.server.oauth import AccessTokenValidator
from grenslan.server.security_events import SecurityEvent, SecurityLog
from grenslan.server.uploads_route import UPLOAD_PATH, UploadRoute
from grenslan.service.artifact_tools import DOWNLOAD_PATH
from grenslan.service.artifacts import ARTIFACT_TOOL, ArtifactRefused, ArtifactStore, Delivery
from grenslan.service.browser_sessions import BrowserSessionStore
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
from grenslan.service.operations import OperationStore
from grenslan.service.profiles import HEALTH_PERMISSION
from grenslan.service.uploads import Uploads

__all__ = ["IngressSettings", "create_app"]

_SECURITY_HEADERS = [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff")]
_STATUS_BY_KIND = {
    DispatchKind.UNKNOWN_TOOL: 404,
    DispatchKind.FORBIDDEN: 403,
    DispatchKind.INVALID_REQUEST: 400,
    DispatchKind.TOO_LARGE: 413,
    DispatchKind.RATE_LIMITED: 429,
    DispatchKind.UNAVAILABLE: 503,
    DispatchKind.NOT_FOUND: 404,
    DispatchKind.CONFLICT: 409,
}


_LOG = logging.getLogger(__name__)

_TRANSFER_CHUNK_BYTES = 65536
_SHUTTING_DOWN = Issue(IssueCode.PROVIDER_UNAVAILABLE, "the service is shutting down", retryable=True)
_ARTIFACT_STATUS = {
    IssueCode.NOT_FOUND: 404,
    IssueCode.ARTIFACT_EXPIRED: 410,
    IssueCode.INTEGRITY_ERROR: 409,
    IssueCode.ARTIFACT_UNAVAILABLE: 503,
}
# Served bytes are untrusted content: always a download, never rendered or sniffed in this origin.
_ARTIFACT_HEADERS = [
    (b"content-disposition", b"attachment"),
    (b"x-content-type-options", b"nosniff"),
    (b"cache-control", b"private, no-store"),
    (b"content-security-policy", b"sandbox; default-src 'none'"),
]


class _BodyTooLarge(Exception):
    pass


def _is_json(content_types: list[bytes]) -> bool:
    if len(content_types) != 1:
        return False
    media_type, _, parameters = content_types[0].decode("latin-1").partition(";")
    if media_type.strip().lower() != "application/json":
        return False
    for parameter in filter(None, (p.strip() for p in parameters.split(";"))):
        name, _, value = parameter.partition("=")
        if name.strip().lower() == "charset" and value.strip().strip('"').lower() != "utf-8":
            return False
    return True


async def _read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise _BodyTooLarge
    received = bytearray()
    async for chunk in request.stream():
        received.extend(chunk)
        if len(received) > limit:
            raise _BodyTooLarge
    return bytes(received)


def _rest_response(result: DispatchResult) -> Response:
    if result.envelope is None:
        return error_response(404, "unknown_tool")
    if result.kind is DispatchKind.OUTCOME:
        status = 202 if result.envelope["status"] == Status.ACCEPTED.value else 200
    else:
        status = _STATUS_BY_KIND[result.kind]
    headers = None
    if result.retry_after_ms is not None:
        headers = {"Retry-After": str(max(1, math.ceil(result.retry_after_ms / 1000)))}
    return json_response(status, result.envelope, headers)


def _rest_endpoint(
    dispatcher: ToolDispatcher, authenticator: Authenticator, settings: IngressSettings, security: SecurityLog
) -> Callable[[Request], Awaitable[Response]]:
    async def invoke_tool(request: Request) -> Response:
        audit = RequestAudit.for_scope(security, request.scope, "rest")
        headers = header_values(request.scope)
        authenticated = authenticate(authenticator, headers, audit)
        if isinstance(authenticated, Response):
            return authenticated
        credential, context = authenticated
        if not _is_json(headers.get("content-type", [])):
            return error_response(400, "unsupported_content_type")
        try:
            body = await _read_body(request, settings.max_request_bytes)
        except _BodyTooLarge:
            audit.record(SecurityEvent.REQUEST_TOO_LARGE, principal=credential)
            return error_response(413, "request_too_large")
        tool = request.path_params["tool_name"]
        cancellation = InvocationCancellation()
        async with cancel_on_disconnect(request.receive, cancellation):
            result = await run_while_authorized(
                authenticator,
                credential,
                lambda: dispatcher.invoke_body(
                    tool,
                    body,
                    context,
                    cancellation=cancellation,
                    principal=credential,
                    host=validated_host(request.scope),
                ),
                audit,
            )
        if result is None:
            return unauthorized(authenticator.challenge(token_presented=True))
        record_refusal(audit, credential, tool, result)
        return _rest_response(result)

    return invoke_tool


LOGIN_PATH = "/api/v1/browser/sessions/{browser_session_id}/logins"
LOGIN_MAX_BODY_BYTES = 16 * 1024
_LOGIN_FIELDS = ("origin", "username", "password")
_LOGIN_NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no browser session with this ID is available to this context")
_LOGIN_STATUS = {IssueCode.NOT_FOUND: 404, IssueCode.INVALID_REQUEST: 400, IssueCode.RESOURCE_LIMIT: 409}


def _login_refused(issue: Issue) -> Response:
    request_id = new_request_id()
    return json_response(_LOGIN_STATUS.get(issue.code, 400), env.failed(request_id, issues=[issue]))


def _parse_login(body: bytes) -> tuple[str, str, str] | Issue:
    """The login's origin, username and password; a malformed body's issue names the field, never a value."""
    try:
        data = decode_arguments(body, max_bytes=LOGIN_MAX_BODY_BYTES)
    except MalformedInput as error:
        # The decoder's messages describe the body's shape, never its contents.
        return Issue(IssueCode.INVALID_REQUEST, str(error), retryable=False)
    extra = sorted(set(data) - set(_LOGIN_FIELDS))
    if extra:
        return Issue(IssueCode.INVALID_REQUEST, "the body has unknown members", retryable=False)
    values: list[str] = []
    for name in _LOGIN_FIELDS:
        value = data.get(name)
        if not isinstance(value, str):
            return Issue(IssueCode.INVALID_REQUEST, f"{name} must be a string", retryable=False)
        values.append(value)
    return values[0], values[1], values[2]


def _login_endpoint(
    sessions: BrowserSessionStore, authenticator: Authenticator, security: SecurityLog
) -> Callable[[Request], Awaitable[Response]]:
    """``POST /api/v1/browser/sessions/{browser_session_id}/logins``: a user's login for a browser session (TC-059).

    Only the session's own context with ``browser_authenticate`` may supply
    one; every other caller gets the unknown-session answer. The body is read
    into memory only, never logged, and no answer quotes it. The route is not
    an MCP tool, so a model cannot supply or read a login.
    """

    async def add_login(request: Request) -> Response:
        audit = RequestAudit.for_scope(security, request.scope, "rest")
        headers = header_values(request.scope)
        authenticated = authenticate(authenticator, headers, audit)
        if isinstance(authenticated, Response):
            return authenticated
        credential, context = authenticated
        if not _is_json(headers.get("content-type", [])):
            return error_response(400, "unsupported_content_type")
        try:
            body = await _read_body(request, LOGIN_MAX_BODY_BYTES)
        except _BodyTooLarge:
            audit.record(SecurityEvent.REQUEST_TOO_LARGE, principal=credential)
            return error_response(413, "request_too_large")
        parsed = _parse_login(body)
        del body
        if isinstance(parsed, Issue):
            return _login_refused(parsed)
        invocation = Invocation(
            request_id=new_request_id(),
            tool="browser_interact",
            arguments={},
            context=context,
            principal=credential,
            deadline=None,
        )
        answer = sessions.add_login(invocation, request.path_params["browser_session_id"], *parsed)
        del parsed
        if answer.login is None:
            return _login_refused(answer.issue or _LOGIN_NOT_FOUND)
        return json_response(201, {"login_id": answer.login.login_id, "origin": answer.login.origin})

    return add_login


def _artifact_headers(delivery: Delivery) -> list[tuple[bytes, bytes]]:
    digest = base64.b64encode(bytes.fromhex(delivery.sha256)).decode("ascii")
    return [
        (b"content-type", delivery.media_type.encode("ascii")),
        (b"content-length", str(delivery.size).encode("ascii")),
        (b"repr-digest", f"sha-256=:{digest}:".encode("ascii")),
        *_ARTIFACT_HEADERS,
    ]


class _ArtifactDownload:
    """``GET /api/v1/artifacts/{artifact_id}``: one retained artifact's exact bytes (TC-036, AD-430).

    The caller is authenticated as for a tool call, and the transfer is
    admitted as ``artifact_get`` work. Admission, the store's verified delivery,
    the stream and its completion all run in one task inside
    ``run_while_authorized``, so revoking the credential stops the stream, and
    every refusal is answered before a success status is sent. A transfer is
    aborted when no chunk is sent for ``stall_seconds``; it has no total
    deadline. Only a transfer that sent every byte counts as a delivery.
    """

    def __init__(
        self,
        dispatcher: ToolDispatcher,
        authenticator: Authenticator,
        store: ArtifactStore,
        security: SecurityLog,
        stall_seconds: float,
    ) -> None:
        if stall_seconds <= 0:
            raise ValueError("the transfer stall bound must be positive")
        self._dispatcher = dispatcher
        self._authenticator = authenticator
        self._store = store
        self._security = security
        self._stall = stall_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] != "GET":
            # A HEAD would verify and read the artifact without delivering it.
            await error_response(405, "method_not_allowed", {"Allow": "GET"})(scope, receive, send)
            return
        audit = RequestAudit.for_scope(self._security, scope, "rest")
        authenticated = authenticate(self._authenticator, header_values(scope), audit)
        if isinstance(authenticated, Response):
            await authenticated(scope, receive, send)
            return
        credential, context = authenticated
        artifact_id = scope["path_params"]["artifact_id"]
        cancellation = InvocationCancellation()
        started = False

        async def send_tracked(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        async with cancel_on_disconnect(receive, cancellation):
            answer = await run_while_authorized(
                self._authenticator,
                credential,
                lambda: self._transfer(context, artifact_id, cancellation, send_tracked),
                audit,
            )
        if started:
            return
        if isinstance(answer, TransferRefused):
            response = self._refused(credential, audit, answer.kind, answer.issue, answer.retry_after_ms)
        elif isinstance(answer, ArtifactRefused):
            request_id = new_request_id()
            status = _ARTIFACT_STATUS[answer.issue.code]
            response = json_response(status, env.failed(request_id, issues=[answer.issue]))
        elif cancellation.reason is CancelReason.SHUTDOWN:
            response = self._refused(credential, audit, DispatchKind.UNAVAILABLE, _SHUTTING_DOWN)
        elif cancellation.reason is not None:
            # Stopped by a disconnect before anything was sent: there is nobody to answer.
            return
        else:
            # Nothing was sent and nothing refused it: the credential was revoked or expired meanwhile.
            response = unauthorized(self._authenticator.challenge(token_presented=True))
        await response(scope, receive, send)

    @staticmethod
    def _refused(
        credential: Principal,
        audit: RequestAudit,
        kind: DispatchKind,
        issue: Issue,
        retry_after_ms: int | None = None,
    ) -> Response:
        request_id = new_request_id()
        result = DispatchResult(kind, request_id, env.failed(request_id, issues=[issue]), retry_after_ms)
        record_refusal(audit, credential, ARTIFACT_TOOL, result)
        return _rest_response(result)

    async def _transfer(
        self,
        context: InvocationContext,
        artifact_id: str,
        cancellation: InvocationCancellation,
        send: Send,
    ) -> TransferRefused | ArtifactRefused | None:
        """Admit, verify and stream; a refusal found before anything was sent is returned for the caller to answer."""
        return await transfer_artifact(
            self._dispatcher,
            self._store,
            context,
            artifact_id,
            cancellation,
            lambda delivery: self._stream(delivery, cancellation, send),
        )

    async def _stream(self, delivery: Delivery, cancellation: InvocationCancellation, send: Send) -> None:
        """Send the verified bytes, then count the delivery; abort (leaving the response incomplete) otherwise."""
        # Verification runs in a worker thread that a drain or disconnect cannot interrupt; notice them here,
        # before the success status is sent.
        await anyio.lowlevel.checkpoint()
        if cancellation.requested():
            return
        chunks = delivery.chunks(_TRANSFER_CHUNK_BYTES)
        try:
            with anyio.fail_after(self._stall):
                await send({"type": "http.response.start", "status": 200, "headers": _artifact_headers(delivery)})
            while True:
                with anyio.fail_after(self._stall):
                    try:
                        chunk = await anext(chunks)
                    except StopAsyncIteration:
                        # Let a disconnect that arrived with the last chunk be seen before the response completes;
                        # once it is complete, the server reports every later receive as a disconnect.
                        await anyio.lowlevel.checkpoint()
                        if cancellation.requested():
                            return
                        await send({"type": "http.response.body", "body": b"", "more_body": False})
                        # A send that waited for the socket to drain may return after the client went away, the
                        # disconnect (or a drain) already signaled; such a response is not counted as delivered.
                        # Checked with no checkpoint in between: once the response is complete, the server reports
                        # it to the next receive as a disconnect.
                        if cancellation.requested():
                            return
                        delivery.complete()
                        return
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
        except TimeoutError:
            _LOG.info("artifact transfer aborted", extra={"reason": "stalled"})
            return
        except ArtifactRefused as refused:
            _LOG.warning("artifact transfer aborted", extra={"reason": refused.issue.code.value})
            return
        except OSError as exc:
            _LOG.warning("artifact transfer aborted", extra={"reason": "read_failed", "error": type(exc).__name__})
            return
        finally:
            await chunks.aclose()


def _metadata_endpoint(tokens: AccessTokenValidator) -> Callable[[Request], Awaitable[Response]]:
    async def protected_resource_metadata(_request: Request) -> Response:
        return json_response(200, tokens.metadata())

    return protected_resource_metadata


def _health_endpoint(
    report: HealthReport, authenticator: Authenticator, security: SecurityLog
) -> Callable[[Request], Awaitable[Response]]:
    """``GET /health`` (TC-064): answered without a credential; a presented credential must still be valid.

    A request that presents a credential is authenticated as on any other
    path, so a wrong token is refused and never mistaken for a healthy answer.
    Instance states are added only for a grant that holds ``health``.
    """

    async def health(request: Request) -> Response:
        headers = header_values(request.scope)
        detailed = False
        if headers.get("authorization"):
            authenticated = authenticate(
                authenticator, headers, RequestAudit.for_scope(security, request.scope, "rest")
            )
            if isinstance(authenticated, Response):
                return authenticated
            detailed = HEALTH_PERMISSION in authenticated[1].permissions
        return json_response(200, report(detailed))

    return health


_PORT = re.compile(r"[0-9]{1,5}")


def parse_host(value: bytes) -> tuple[str, str] | None:
    """Split a Host header into ``(name, authority)``, or None unless it is a well-formed ``name[:port]``.

    ``name`` is lower-case without brackets or port; ``authority`` is ``name``
    or ``name:port`` with an IPv6 name kept in brackets. Only an IPv6 literal
    may be bracketed. The port must be one to five decimal digits in
    1..65535, so nothing after the name can smuggle userinfo or a second
    authority into a URL built from the value.
    """
    try:
        text = value.decode("ascii").strip().lower()
    except UnicodeDecodeError:
        return None
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            return None
        name, rest, shown = text[1:end], text[end + 1 :], text[: end + 1]
        if not _is_ipv6(name):
            return None
    elif text.count(":") <= 1:
        name, colon, port = text.partition(":")
        rest, shown = colon + port, name
    else:
        return None
    if not name:
        return None
    if rest:
        port = rest[1:]
        if not rest.startswith(":") or _PORT.fullmatch(port) is None or not 1 <= int(port) <= 65535:
            return None
    return name, shown + rest


def _is_ipv6(name: str) -> bool:
    """Whether ``name`` is a plain IPv6 address; a zone ID has no place in a Host value."""
    if "%" in name:
        return False
    try:
        ipaddress.IPv6Address(name)
    except ValueError:
        return False
    return True


def _count_reason(values: list[bytes]) -> str | None:
    if not values:
        return "missing"
    return "duplicate" if len(values) > 1 else None


def _first_value(name: str, values: list[bytes]) -> dict[str, str]:
    return {name: values[0].decode("latin-1")} if values else {}


class RequestGate:
    """Host and Origin checks for every HTTP request, plus no-store and nosniff on every response."""

    def __init__(self, app: ASGIApp, settings: IngressSettings, security: SecurityLog) -> None:
        self.app = app
        self.settings = settings
        self.security = security

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                existing = {name.lower() for name, _ in message.get("headers", [])}
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + [
                    header for header in _SECURITY_HEADERS if header[0] not in existing
                ]
            await send(message)

        audit = RequestAudit.for_scope(self.security, scope, None)
        headers = header_values(scope)
        hosts = headers.get("host", [])
        host = parse_host(hosts[0]) if len(hosts) == 1 else None
        if host is None or host[0] not in self.settings.allowed_hosts:
            audit.record(SecurityEvent.HOST_REJECTED, reason=_count_reason(hosts), detail=_first_value("host", hosts))
            await send_json(send_with_headers, 400, {"error": "host_not_allowed"})
            return
        origins = headers.get("origin", [])
        if origins and (len(origins) != 1 or origins[0].decode("latin-1") not in self.settings.allowed_origins):
            audit.record(
                SecurityEvent.ORIGIN_REJECTED, reason=_count_reason(origins), detail=_first_value("origin", origins)
            )
            body = {"jsonrpc": "2.0", "error": {"code": -32600, "message": "origin not allowed"}}
            await send_json(send_with_headers, 403, body)
            return
        scope = {**scope, VALIDATED_HOST_KEY: host[1]}
        await self.app(scope, receive, send_with_headers)


def create_app(
    *,
    registry: ToolRegistry,
    dispatcher: ToolDispatcher,
    authenticator: Authenticator,
    settings: IngressSettings,
    security: SecurityLog,
    operations: OperationStore | None = None,
    artifacts: ArtifactStore | None = None,
    transfer_stall_seconds: float | None = None,
    mcp_read_bytes: int | None = None,
    mcp_read_deadline_seconds: float | None = None,
    sessions: BrowserSessionStore | None = None,
    uploads: Uploads | None = None,
    may_upload: Callable[[InvocationContext], bool] | None = None,
    health: HealthReport | None = None,
) -> ASGIApp:
    """``operations``, when given, runs for the application's lifetime and hosts asynchronous work.

    ``artifacts``, when given, is served by the artifact download route, where a
    transfer that sends nothing for ``transfer_stall_seconds`` is aborted, and
    by MCP ``resources/read`` for artifacts of at most ``mcp_read_bytes``, each
    read ending within ``mcp_read_deadline_seconds`` plus the cancellation grace.
    The download has no total deadline: a large file over a slow link is legitimate.

    ``sessions``, when given, serves the browser login route (TC-059).

    ``uploads``, when given with ``may_upload``, the test of the ``upload`` permission, serves the upload route.

    ``health``, when given, serves ``GET /health`` (TC-064).
    """
    if artifacts is not None and (
        transfer_stall_seconds is None or mcp_read_bytes is None or mcp_read_deadline_seconds is None
    ):
        raise ValueError("serving artifacts needs a transfer stall bound, an MCP read limit and an MCP read deadline")
    mcp_app, mcp_lifespan = build_mcp_app(
        registry,
        dispatcher,
        authenticator,
        settings,
        security,
        artifacts=artifacts,
        max_read_bytes=mcp_read_bytes,
        read_deadline_seconds=mcp_read_deadline_seconds,
    )

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with mcp_lifespan(), anyio.create_task_group() as group:
            if operations is not None:
                await group.start(operations.run)
            yield
            group.cancel_scope.cancel()

    routes = [
        Route(
            "/api/v1/tools/{tool_name}", _rest_endpoint(dispatcher, authenticator, settings, security), methods=["POST"]
        ),
        Route("/mcp", mcp_app),
    ]
    if artifacts is not None and transfer_stall_seconds is not None:
        download = _ArtifactDownload(dispatcher, authenticator, artifacts, security, transfer_stall_seconds)
        routes.append(Route(DOWNLOAD_PATH + "{artifact_id}", download, methods=["GET"]))
    if uploads is not None and may_upload is not None:
        upload = UploadRoute(dispatcher, authenticator, uploads, may_upload, security)
        routes.append(Route(UPLOAD_PATH, upload, methods=["POST", "GET", "PUT", "DELETE", "PATCH"]))
    if sessions is not None:
        routes.append(Route(LOGIN_PATH, _login_endpoint(sessions, authenticator, security), methods=["POST"]))
    if health is not None:
        routes.append(Route(HEALTH_PATH, _health_endpoint(health, authenticator, security), methods=["GET"]))
    if authenticator.tokens is not None:
        tokens = authenticator.tokens
        routes.append(Route(tokens.metadata_path, _metadata_endpoint(tokens), methods=["GET"]))
    return RequestGate(Starlette(routes=routes, lifespan=lifespan), settings, security)
