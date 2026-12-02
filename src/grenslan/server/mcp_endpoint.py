"""MCP Streamable HTTP endpoint, current protocol revision only (TC-001, TC-048).

The SDK always serves both protocol eras. :class:`McpGate` runs in front of it
and admits only POST requests that carry exactly one ``MCP-Protocol-Version``
header naming the supported revision. Every handshake-era request therefore
fails before the SDK sees it, and legacy session headers are removed.

Each request is authenticated by the gate. The resulting trusted context is
placed in the ASGI scope, where the tool handlers read it. Tool discovery lists
only the tools the context may use, with the canonical projected schemas. Tool
results carry the canonical envelope as ``structuredContent``.

When an artifact store is served, ``resources/read`` returns a retained
artifact's whole bytes (TC-036, AD-430); ``resources/list`` enumerates nothing.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
from mcp.server import Server, ServerRequestContext
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp.types import (
    BlobResourceContents,
    CallToolRequestParams,
    CallToolResult,
    ListResourcesResult,
    ListToolsResult,
    PaginatedRequestParams,
    ReadResourceRequestParams,
    ReadResourceResult,
    TextContent,
    TextResourceContents,
    Tool,
)
from mcp_types.jsonrpc import INVALID_PARAMS, INVALID_REQUEST
from starlette.applications import Starlette
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from grenslan import __version__
from grenslan.contracts import envelope as env
from grenslan.contracts.envelope import FAILURE_STATUSES, IssueCode
from grenslan.contracts.registry import ToolRegistry
from grenslan.server.app_support import (
    IngressSettings,
    RequestAudit,
    authenticate,
    header_values,
    record_refusal,
    run_while_authorized,
    send_json,
    transfer_artifact,
    validated_host,
)
from grenslan.server.auth import ApplicationCredential
from grenslan.server.authenticator import Authenticator, Principal
from grenslan.server.oauth import TokenPrincipal
from grenslan.server.security_events import SecurityEvent, SecurityLog
from grenslan.service.artifact_tools import InlineText, inline_payload, may_fit_inline
from grenslan.service.artifacts import ARTIFACT_TOOL, ArtifactRefused, ArtifactStore, Delivery, artifact_id_from_uri
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import DispatchKind, DispatchResult, ToolDispatcher, TransferRefused, new_request_id
from grenslan.service.execution import CancelReason, InvocationCancellation

SUPPORTED_PROTOCOL_VERSION = "2026-07-28"
HEADER_MISMATCH = -32020
UNSUPPORTED_PROTOCOL_VERSION = -32022
MAX_TEXT_CONTENT_BYTES = 8192
_CONTEXT_KEY = "grenslan_context"
_CREDENTIAL_KEY = "grenslan_credential"
_AUDIT_KEY = "grenslan_audit"
_CANCELLATION_KEY = "grenslan_cancellation"
_HOST_KEY = "grenslan_host"
_LEGACY_HEADERS = (b"mcp-session-id", b"last-event-id")
_FAILURE_VALUES = frozenset(status.value for status in FAILURE_STATUSES)


def _jsonrpc_error(code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "error": error}


def _trusted(ctx: ServerRequestContext[Any, Any]) -> tuple[InvocationContext, Principal, RequestAudit]:
    request = ctx.request
    state = request.scope.get("state", {}) if request is not None else {}
    context, credential, audit = state.get(_CONTEXT_KEY), state.get(_CREDENTIAL_KEY), state.get(_AUDIT_KEY)
    if (
        not isinstance(context, InvocationContext)
        or not isinstance(credential, ApplicationCredential | TokenPrincipal)
        or not isinstance(audit, RequestAudit)
    ):
        raise MCPError(INVALID_REQUEST, "request was not authenticated")
    return context, credential, audit


def _cancellation(ctx: ServerRequestContext[Any, Any]) -> InvocationCancellation | None:
    """The disconnect signal the gate attached to this HTTP request."""
    request = ctx.request
    state = request.scope.get("state", {}) if request is not None else {}
    cancellation = state.get(_CANCELLATION_KEY)
    return cancellation if isinstance(cancellation, InvocationCancellation) else None


def _host(ctx: ServerRequestContext[Any, Any]) -> str | None:
    """The validated Host of the Streamable HTTP request that carried this call."""
    request = ctx.request
    state = request.scope.get("state", {}) if request is not None else {}
    host = state.get(_HOST_KEY)
    return host if isinstance(host, str) else None


def _text_summary(envelope: dict[str, Any]) -> str:
    serialized = json.dumps(envelope, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) <= MAX_TEXT_CONTENT_BYTES:
        return serialized
    return f"status={envelope['status']} request_id={envelope['request_id']}; the full envelope is in structuredContent"


def _resource_not_found(uri: str) -> MCPError:
    """The one answer for every artifact URI this context cannot read, so none reveals that an artifact exists."""
    return MCPError(INVALID_PARAMS, "resource not found", data={"uri": uri})


_REVOKED = "the credential is no longer authorized"
_OVER_READ_LIMIT = (
    "the artifact is larger than the MCP read limit; download it over HTTPS with artifact_get delivery download"
)
_BUSY = "busy; retry later"
_SHUTTING_DOWN = "the service is shutting down; retry later"
_READ_TIMED_OUT = "the read timed out; retry later"


class _ArtifactReader:
    """``resources/read`` of a retained artifact's URI: its whole verified bytes as one contents item.

    The read is admitted as ``artifact_get`` work and tracked for the shutdown
    drain. Admission, the store's verified delivery and the read all run in one
    task inside ``run_while_authorized``, so revoking the credential stops the
    read. An artifact over ``max_read_bytes`` (counted by its base64 size when
    it is not returned as text) is refused with a pointer to the HTTPS
    download. Only a read that returned the whole artifact counts as a delivery.

    The read has a total deadline, as a synchronous tool call does: its size
    is already capped by the read limit. Admission, verified delivery and
    building the contents are cut off ``deadline_seconds`` plus the
    dispatcher's cancellation grace after the read starts, and the read then
    answers that it timed out without counting as a delivery.
    """

    def __init__(
        self,
        dispatcher: ToolDispatcher,
        authenticator: Authenticator,
        store: ArtifactStore,
        max_read_bytes: int,
        deadline_seconds: float,
    ) -> None:
        if max_read_bytes < 1:
            raise ValueError("the MCP read limit must be positive")
        if deadline_seconds <= 0:
            raise ValueError("the MCP read deadline must be positive")
        self._dispatcher = dispatcher
        self._authenticator = authenticator
        self._store = store
        self._limit = max_read_bytes
        self._bound = deadline_seconds + dispatcher.cancel_grace_seconds

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], params: ReadResourceRequestParams
    ) -> ReadResourceResult:
        context, credential, audit = _trusted(ctx)
        uri = str(params.uri)
        artifact_id = artifact_id_from_uri(uri)
        if artifact_id is None:
            raise _resource_not_found(uri)
        cancellation = _cancellation(ctx) or InvocationCancellation()
        try:
            result = await run_while_authorized(
                self._authenticator,
                credential,
                lambda: self._read(context, artifact_id, uri, cancellation),
                audit,
            )
        except TransferRefused as refused:
            request_id = new_request_id()
            refusal = DispatchResult(refused.kind, request_id, env.failed(request_id, issues=[refused.issue]))
            record_refusal(audit, credential, ARTIFACT_TOOL, refusal)
            if refused.kind is DispatchKind.RATE_LIMITED:
                raise MCPError(INVALID_REQUEST, _BUSY) from None
            if refused.issue.code is IssueCode.PROVIDER_UNAVAILABLE:
                raise MCPError(INVALID_REQUEST, _SHUTTING_DOWN) from None
            # Not permitted or not in the profile: answering otherwise would reveal that the artifact exists.
            raise _resource_not_found(uri) from None
        except ArtifactRefused as refused:
            if refused.issue.code is IssueCode.NOT_FOUND:
                raise _resource_not_found(uri) from None
            raise MCPError(INVALID_PARAMS, refused.issue.message) from None
        if result is not None:
            return result
        if cancellation.reason is CancelReason.SHUTDOWN:
            raise MCPError(INVALID_REQUEST, _SHUTTING_DOWN)
        if cancellation.reason is not None:
            # Stopped by a disconnect: the client has gone, so this answer is never read.
            raise MCPError(INVALID_REQUEST, "the request was cancelled")
        raise MCPError(INVALID_REQUEST, _REVOKED)

    async def _read(
        self, context: InvocationContext, artifact_id: str, uri: str, cancellation: InvocationCancellation
    ) -> ReadResourceResult | None:
        """Admit, verify and read; None when the read was cancelled before it completed."""
        with anyio.move_on_after(self._bound) as bound:
            outcome = await transfer_artifact(
                self._dispatcher,
                self._store,
                context,
                artifact_id,
                cancellation,
                lambda delivery: self._contents(delivery, uri, cancellation),
                screen=self._over_limit,
            )
        if bound.cancelled_caught:
            raise MCPError(INVALID_REQUEST, _READ_TIMED_OUT)
        if isinstance(outcome, TransferRefused | ArtifactRefused | MCPError):
            raise outcome
        return outcome

    def _over_limit(self, descriptor: dict[str, Any]) -> MCPError | None:
        """The over-limit error when the recorded size can never fit the read limit, before any byte is hashed."""
        if may_fit_inline(descriptor["media_type"], descriptor["size_bytes"], self._limit):
            return None
        return MCPError(INVALID_PARAMS, _OVER_READ_LIMIT)

    async def _contents(
        self, delivery: Delivery, uri: str, cancellation: InvocationCancellation
    ) -> ReadResourceResult | MCPError | None:
        """The whole artifact as one contents item, an error when it is over the limit, or None when cancelled."""
        payload = await inline_payload(delivery, self._limit)
        if payload is None:
            return MCPError(INVALID_PARAMS, _OVER_READ_LIMIT)
        # Verification and reading run in worker threads a drain or disconnect cannot interrupt;
        # notice them here, before the read counts as a delivery.
        await anyio.lowlevel.checkpoint()
        if cancellation.requested():
            return None
        contents: TextResourceContents | BlobResourceContents
        if isinstance(payload, InlineText):
            contents = TextResourceContents(uri=uri, mime_type=delivery.media_type, text=payload.value)
        else:
            contents = BlobResourceContents(uri=uri, mime_type=delivery.media_type, blob=payload.value)
        delivery.complete()
        return ReadResourceResult(contents=[contents])


async def _list_no_resources(
    ctx: ServerRequestContext[Any, Any], params: PaginatedRequestParams | None
) -> ListResourcesResult:
    """Artifacts are read by the URI a tool returned; they are never enumerated."""
    _trusted(ctx)
    return ListResourcesResult(resources=[])


def build_mcp_server(
    registry: ToolRegistry,
    dispatcher: ToolDispatcher,
    authenticator: Authenticator,
    *,
    artifacts: ArtifactStore | None = None,
    max_read_bytes: int | None = None,
    read_deadline_seconds: float | None = None,
) -> Server[Any]:
    """``artifacts``, when given, is read through ``resources/read`` up to ``max_read_bytes`` per artifact.

    Each read has a total deadline of ``read_deadline_seconds`` plus the dispatcher's cancellation grace.
    """
    if artifacts is not None and (max_read_bytes is None or read_deadline_seconds is None):
        raise ValueError("reading artifacts needs a read limit and a read deadline")
    tools = {
        name: Tool(
            name=name,
            description=registry.description(name),
            input_schema=registry.input_schema(name),
            output_schema=registry.output_schema(name),
        )
        for name in registry.tool_names
    }

    async def list_tools(ctx: ServerRequestContext[Any, Any], params: PaginatedRequestParams | None) -> ListToolsResult:
        context, _, _ = _trusted(ctx)
        return ListToolsResult(tools=[tools[name] for name in dispatcher.exposed_tools(context)])

    async def call_tool(ctx: ServerRequestContext[Any, Any], params: CallToolRequestParams) -> CallToolResult:
        context, credential, audit = _trusted(ctx)
        arguments = params.arguments if params.arguments is not None else {}
        cancellation = _cancellation(ctx)
        result = await run_while_authorized(
            authenticator,
            credential,
            lambda: dispatcher.invoke(
                params.name, arguments, context, cancellation=cancellation, principal=credential, host=_host(ctx)
            ),
            audit,
        )
        if result is None:
            raise MCPError(INVALID_REQUEST, _REVOKED)
        if result.kind is DispatchKind.UNKNOWN_TOOL or result.envelope is None:
            raise MCPError(INVALID_PARAMS, "unknown tool")
        record_refusal(audit, credential, params.name, result)
        envelope = result.envelope
        return CallToolResult(
            content=[TextContent(type="text", text=_text_summary(envelope))],
            structured_content=envelope,
            is_error=envelope["status"] in _FAILURE_VALUES,
        )

    if artifacts is None or max_read_bytes is None or read_deadline_seconds is None:
        return Server("grenslan", version=__version__, on_list_tools=list_tools, on_call_tool=call_tool)
    return Server(
        "grenslan",
        version=__version__,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_resources=_list_no_resources,
        on_read_resource=_ArtifactReader(dispatcher, authenticator, artifacts, max_read_bytes, read_deadline_seconds),
    )


class McpGate:
    """Admit only authenticated, current-revision POST requests to the SDK app."""

    def __init__(
        self, sdk_app: ASGIApp, authenticator: Authenticator, settings: IngressSettings, security: SecurityLog
    ) -> None:
        self._sdk_app = sdk_app
        self._authenticator = authenticator
        self._settings = settings
        self._security = security

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] != "POST":
            await send_json(send, 405, None, [(b"allow", b"POST")])
            return
        headers = header_values(scope)
        audit = RequestAudit.for_scope(self._security, scope, "mcp")
        authenticated = authenticate(self._authenticator, headers, audit)
        if not isinstance(authenticated, tuple):
            await authenticated(scope, receive, send)
            return
        credential, context = authenticated
        versions = headers.get("mcp-protocol-version", [])
        if len(versions) != 1:
            mismatch = _jsonrpc_error(HEADER_MISMATCH, "exactly one MCP-Protocol-Version header is required")
            await send_json(send, 400, mismatch)
            return
        requested = versions[0].decode("latin-1")
        if requested != SUPPORTED_PROTOCOL_VERSION:
            data = {"supported": [SUPPORTED_PROTOCOL_VERSION], "requested": requested}
            await send_json(
                send, 400, _jsonrpc_error(UNSUPPORTED_PROTOCOL_VERSION, "unsupported protocol version", data)
            )
            return

        body = await _read_bounded(receive, self._settings.max_request_bytes, headers)
        if body is None:
            audit.record(SecurityEvent.REQUEST_TOO_LARGE, principal=credential)
            await send_json(send, 413, {"error": "request_too_large"})
            return

        forwarded = dict(scope)
        forwarded["headers"] = [(k, v) for k, v in scope["headers"] if k.lower() not in _LEGACY_HEADERS]
        state = dict(scope.get("state", {}))
        state[_CONTEXT_KEY] = context
        state[_CREDENTIAL_KEY] = credential
        state[_AUDIT_KEY] = audit
        cancellation = InvocationCancellation()
        state[_CANCELLATION_KEY] = cancellation
        state[_HOST_KEY] = validated_host(scope)
        forwarded["state"] = state
        await _serve_watching_disconnect(self._sdk_app, forwarded, body, receive, send, cancellation)


async def _read_bounded(receive: Receive, limit: int, headers: dict[str, list[bytes]]) -> bytes | None:
    declared = headers.get("content-length", [])
    if len(declared) == 1 and declared[0].isdigit() and int(declared[0]) > limit:
        return None
    received = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return bytes(received)
        received.extend(message.get("body", b""))
        if len(received) > limit:
            return None
        if not message.get("more_body", False):
            return bytes(received)


async def _serve_watching_disconnect(
    app: ASGIApp, scope: Scope, body: bytes, receive: Receive, send: Send, cancellation: InvocationCancellation
) -> None:
    """Run the SDK app on the already-read body, signalling ``disconnected`` if the client goes away.

    The SDK does not watch the connection itself while a tool call runs, so the
    gate becomes the only reader of ``receive`` once the body is consumed. The
    SDK gets the body first, and any later ``receive`` it makes is answered
    with the disconnect once the gate has seen it.
    """
    delivered = False
    disconnected = anyio.Event()

    async def replay() -> Message:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def watch() -> None:
        while (await receive())["type"] != "http.disconnect":
            pass
        cancellation.cancel(CancelReason.DISCONNECTED)
        disconnected.set()

    async with anyio.create_task_group() as group:
        group.start_soon(watch)
        await app(scope, replay, send)
        group.cancel_scope.cancel()


def build_mcp_app(
    registry: ToolRegistry,
    dispatcher: ToolDispatcher,
    authenticator: Authenticator,
    settings: IngressSettings,
    security: SecurityLog,
    *,
    artifacts: ArtifactStore | None = None,
    max_read_bytes: int | None = None,
    read_deadline_seconds: float | None = None,
) -> tuple[ASGIApp, Any]:
    """Return the gated MCP ASGI app and an async context manager for its lifespan."""
    server = build_mcp_server(
        registry,
        dispatcher,
        authenticator,
        artifacts=artifacts,
        max_read_bytes=max_read_bytes,
        read_deadline_seconds=read_deadline_seconds,
    )
    # Host and Origin are enforced for every route by the outer request gate.
    sdk_app: Starlette = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        max_request_body_size=settings.max_request_bytes,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan() -> AsyncIterator[None]:
        async with server.session_manager.run():
            yield

    return McpGate(sdk_app, authenticator, settings, security), lifespan
