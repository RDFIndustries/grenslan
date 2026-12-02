"""Ingress pieces shared by the REST and MCP interfaces."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import anyio
import anyio.lowlevel
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from grenslan.server.auth import AuthenticationFailed, ContextRejected, establish_context
from grenslan.server.authenticator import Authenticator, Principal
from grenslan.server.oauth import TokenPrincipal
from grenslan.server.security_events import SecurityEvent, SecurityLog
from grenslan.service.artifacts import ARTIFACT_TOOL, ArtifactRefused, ArtifactStore, Delivery
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import DispatchKind, DispatchResult, ToolDispatcher, TransferRefused
from grenslan.service.execution import CancelReason, InvocationCancellation

VALIDATED_HOST_KEY = "grenslan.validated_host"
"""The ASGI scope key under which the request gate leaves the request's validated Host, or None."""


def validated_host(scope: Scope) -> str | None:
    """The request's Host as the request gate validated it, or None when it gave none."""
    host = scope.get(VALIDATED_HOST_KEY)
    return host if isinstance(host, str) else None


@dataclass(frozen=True, slots=True)
class RequestAudit:
    """Security-event context for one request: the interface and the client address."""

    log: SecurityLog
    interface: str | None
    client: str | None

    @classmethod
    def for_scope(cls, log: SecurityLog, scope: Scope, interface: str | None) -> RequestAudit:
        client = scope.get("client")
        return cls(log, interface, client[0] if client else None)

    def record(
        self,
        event: SecurityEvent,
        *,
        principal: Principal | None = None,
        reason: str | None = None,
        detail: dict[str, str] | None = None,
    ) -> None:
        self.log.record(
            event, interface=self.interface, client=self.client, principal=principal, reason=reason, detail=detail
        )


@dataclass(frozen=True, slots=True)
class IngressSettings:
    """Operator-configured ingress policy.

    ``allowed_hosts`` are host names (without port) that the ``Host`` header
    may carry. ``allowed_origins`` are exact ``Origin`` values a browser-based
    client may send; requests without an ``Origin`` header are not affected.
    """

    allowed_hosts: frozenset[str]
    allowed_origins: frozenset[str]
    max_request_bytes: int

    def __post_init__(self) -> None:
        if self.max_request_bytes < 1:
            raise ValueError("max_request_bytes must be positive")
        if not self.allowed_hosts:
            raise ValueError("at least one allowed host is required")


def encode_json(body: Any) -> bytes:
    return json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def json_response(status: int, body: Any, headers: dict[str, str] | None = None) -> Response:
    return Response(encode_json(body), status_code=status, media_type="application/json", headers=headers)


def error_response(status: int, code: str, headers: dict[str, str] | None = None) -> Response:
    return json_response(status, {"error": code}, headers)


def unauthorized(challenge: str) -> Response:
    return error_response(401, "unauthorized", {"WWW-Authenticate": challenge})


async def send_json(
    send: Send, status: int, body: Any | None, extra_headers: list[tuple[bytes, bytes]] | None = None
) -> None:
    """Send a complete response from raw ASGI code; ``None`` sends an empty body."""
    payload = b"" if body is None else encode_json(body)
    headers = [(b"content-length", str(len(payload)).encode())]
    if body is not None:
        headers.append((b"content-type", b"application/json"))
    await send({"type": "http.response.start", "status": status, "headers": headers + (extra_headers or [])})
    await send({"type": "http.response.body", "body": payload})


def header_values(scope: dict[str, Any] | Any) -> dict[str, list[bytes]]:
    """All request headers by lowercase name, keeping every repeated value."""
    grouped: dict[str, list[bytes]] = {}
    for name, value in scope["headers"]:
        grouped.setdefault(name.decode("latin-1").lower(), []).append(value)
    return grouped


def authenticate(
    authenticator: Authenticator, headers: dict[str, list[bytes]], audit: RequestAudit
) -> tuple[Principal, InvocationContext] | Response:
    authorization = headers.get("authorization", [])
    try:
        credential = authenticator.authenticate(authorization)
    except AuthenticationFailed as exc:
        audit.record(SecurityEvent.AUTHENTICATION_FAILED, reason=exc.reason)
        return unauthorized(authenticator.challenge(token_presented=bool(authorization)))
    try:
        return credential, establish_context(credential, headers)
    except ContextRejected as exc:
        code = "invalid_context" if exc.status == 400 else "delegation_not_permitted"
        audit.record(SecurityEvent.CONTEXT_REJECTED, principal=credential, reason=code)
        return error_response(exc.status, code)


def record_refusal(audit: RequestAudit, principal: Principal, tool: str, result: DispatchResult) -> None:
    """Record a dispatcher refusal that matters for security: a denied tool or oversized arguments."""
    if result.kind is DispatchKind.FORBIDDEN:
        audit.record(SecurityEvent.AUTHORIZATION_DENIED, principal=principal, detail={"tool": tool})
    elif result.kind is DispatchKind.TOO_LARGE:
        audit.record(SecurityEvent.REQUEST_TOO_LARGE, principal=principal, detail={"tool": tool})


async def run_while_authorized[T](
    authenticator: Authenticator,
    principal: Principal,
    work: Callable[[], Awaitable[T]],
    audit: RequestAudit,
) -> T | None:
    """Run ``work``; return None if the principal was revoked, changed or expired before it finished."""
    revoked = False
    with anyio.CancelScope() as scope:

        def revoke() -> None:
            nonlocal revoked
            revoked = True
            scope.cancel()

        if isinstance(principal, TokenPrincipal):
            scope.deadline = anyio.current_time() + max(0.0, principal.expires_at - time.time())
        unwatch = authenticator.watch(principal, revoke)
        try:
            return await work()
        finally:
            unwatch()
    audit.record(SecurityEvent.WORK_REVOKED, principal=principal, reason="revoked" if revoked else "expired")
    return None


@asynccontextmanager
async def cancel_on_disconnect(receive: Receive, cancellation: InvocationCancellation) -> AsyncIterator[None]:
    """While the block runs, signal ``disconnected`` if the client goes away (EXECUTION-DESIGN.md E5).

    Call only after the request body has been read in full: the next ASGI
    message is then ``http.disconnect``, which arrives when the client closes
    the connection. Asynchronous operations are never tied to a connection,
    because their work runs in the operation store, not in this block.
    """
    async with anyio.create_task_group() as group:

        async def watch() -> None:
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    cancellation.cancel(CancelReason.DISCONNECTED)
                    return

        group.start_soon(watch)
        try:
            yield
        finally:
            group.cancel_scope.cancel()


async def transfer_artifact[T](
    dispatcher: ToolDispatcher,
    store: ArtifactStore,
    context: InvocationContext,
    artifact_id: str,
    cancellation: InvocationCancellation,
    body: Callable[[Delivery], Awaitable[T]],
    *,
    screen: Callable[[dict[str, Any]], T | None] | None = None,
) -> T | TransferRefused | ArtifactRefused | None:
    """Run ``body`` on one artifact's verified delivery, admitted as ``artifact_get`` work.

    The transfer holds an admission slot and is tracked for the shutdown
    drain. ``screen``, when given, sees the descriptor of an available artifact
    once admitted and before verification; an answer other than None is the
    outcome, and the artifact's bytes are neither hashed nor read. Once the
    bytes are verified and before ``body`` starts, the transfer is checked
    again: a credential revoked while the bytes were hashed stops it as a
    revocation before hashing would, and an artifact that expired or was
    deleted meanwhile, or that the context may no longer fetch, is refused as
    a lookup then would be. An artifact its owner released meanwhile is still
    sent: the transfer was already in progress. ``body`` is stopped when
    ``cancellation`` is signalled (a drain or a disconnect); the result is
    then None. A refusal found before ``body`` starts, or raised while it runs
    (such as bytes that vanish mid-stream), is returned, outside the task
    group, for the caller to answer.
    """
    outcome: T | TransferRefused | ArtifactRefused | None = None
    async with anyio.create_task_group() as group:

        async def stop_when_cancelled() -> None:
            await cancellation.wait()
            group.cancel_scope.cancel()

        group.start_soon(stop_when_cancelled)
        try:
            async with dispatcher.transfer(ARTIFACT_TOOL, context, cancellation):
                screened = None if screen is None else _screen(store, context, artifact_id, screen)
                if screened is not None:
                    outcome = screened
                else:
                    async with store.deliver(context, artifact_id) as delivery:
                        await _still_deliverable(store, context, delivery)
                        outcome = await body(delivery)
        except (TransferRefused, ArtifactRefused) as refused:
            outcome = refused
        finally:
            group.cancel_scope.cancel()
    return outcome


async def _still_deliverable(store: ArtifactStore, context: InvocationContext, delivery: Delivery) -> None:
    """Raise what stops ``delivery`` now, if anything does.

    Hashing runs in a worker thread that revocation cannot interrupt; the
    checkpoint delivers a revocation that arrived meanwhile, and the store's
    re-check finds the delivery's record expired, damaged, removed or no
    longer fetchable meanwhile. A release by the owner meanwhile does not
    stop it: the transfer was already in progress (AD-435).
    """
    await anyio.lowlevel.checkpoint()
    refused = store.delivery_refusal(context, delivery)
    if refused is not None:
        raise ArtifactRefused(refused)


def _screen[T](
    store: ArtifactStore,
    context: InvocationContext,
    artifact_id: str,
    screen: Callable[[dict[str, Any]], T | None],
) -> T | None:
    described = store.describe(context, artifact_id).artifact
    if described is None or described["availability"] != "available":
        # Delivery answers these with its own refusal.
        return None
    return screen(described)
