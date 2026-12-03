"""Outbound failure classes, kept distinct so callers can report them precisely (PC-023)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from grenslan.network.stream import ResponseHead

FailureKind = Literal[
    "denied",
    "unresolved",
    "connect",
    "tls",
    "timeout",
    "redirect_limit",
    "too_large",
    "budget",
    "protocol",
    "expansion",
    "encoding",
    "incomplete",
]


class OutboundError(Exception):
    """An outbound request did not produce a complete response. ``kind`` says why.

    ``head`` is the final response head when the failure came after it arrived,
    as when a streamed body is cut short; otherwise ``None``.
    """

    def __init__(self, kind: FailureKind, message: str, *, head: ResponseHead | None = None) -> None:
        super().__init__(message)
        self.kind: FailureKind = kind
        self.head: ResponseHead | None = head


class DestinationDenied(OutboundError):
    """The network scope does not permit the destination; nothing was sent to it.

    ``head`` is set when the destination came from a redirect: it is the head of the redirect that pointed there.
    """

    def __init__(self, message: str, *, head: ResponseHead | None = None) -> None:
        super().__init__("denied", message, head=head)


class OutboundTlsUnavailable(ValueError):
    """The TLS library cannot offer the hybrid post-quantum key exchange outbound connections require."""
