"""The browser write guard: no request that would change data on a server leaves outside an action's allowance.

Every browser context has one guard for its whole life, not only while an
action runs, because a page can send a request later (a timer, an unload
beacon). Requests whose method is GET, HEAD or OPTIONS pass; every other
method is refused unless the action running at that moment allows it:

- ``submit``: one request with the form's method to the form's action URL;
- ``authenticate``: one request with the login form's method to its action URL, on the login's origin.

Purchases, messages and comments need such a request, so they are refused
even when the core misjudged the element an action targets (TC-059). A site
that changes state through a plain GET is not stopped here; that is the
accepted risk the contract states.

The guard does not replace destination enforcement, which the egress proxy
keeps. WebSocket connections are refused separately by the controller, and the
worker's network namespace carries no traffic but the relay to the proxy, so
UDP transports (WebTransport, WebRTC) cannot leave at all.

A refusal is kept as the request's method and origin only, never its URL or
body, at most ``MAX_REFUSALS`` of them with a count of the rest, until drained.

Background writes (TC-059) are refused like any other request; only how they are
reported differs. A refused request is background when it is not a navigation and
it is a beacon (resource type ``ping``), or its host is not the same site as the
top-level page's host, or its host is one the operator listed. Connections and
shared workers, refused through ``refuse``, never are, and neither is a request
whose host or page host cannot be read. Background refusals are counted exactly
and drained apart from the others, which the answer reports as an issue.
Without a public suffix list, two hosts that share their last two labels are
taken as one site; that error can only report a request, never hide one.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

from grenslan.providers.effects import Allowed

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MAX_REFUSALS = 64
SUMMARY_MAX_CHARS = 1024
# Only this much of a URL is parsed for its origin, however long the page made it.
_URL_PREFIX_CHARS = 4096
_METHOD_CHARS = 16
# The most distinct background origins one drain names, for the service's debug log.
MAX_BACKGROUND_ORIGINS = 16


@dataclass(frozen=True, slots=True)
class Refusal:
    method: str
    origin: str


def normalize_host(host: str | None) -> str | None:
    """``host`` in lower case without a trailing dot, or None when there is none."""
    if not host:
        return None
    normalized = host.lower().rstrip(".")
    return normalized or None


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def same_site(host: str, page_host: str) -> bool:
    """Whether two hosts are the same site: equal, DNS names sharing their last two labels, or a single-label
    host and a name under it (``intranet`` and ``api.intranet``), so that a write between them is reported."""
    first, second = normalize_host(host), normalize_host(page_host)
    if first is None or second is None:
        return False
    if first == second:
        return True
    if _is_ip(first) or _is_ip(second):
        return False
    if "." not in first or "." not in second:
        return first.endswith("." + second) or second.endswith("." + first)
    return first.split(".")[-2:] == second.split(".")[-2:]


def _host_of(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parts = urlsplit(url[:_URL_PREFIX_CHARS])
    except ValueError:
        return None
    if not parts.scheme:
        return None
    return normalize_host(parts.hostname)


def origin_of(url: str) -> str:
    """``scheme://host[:port]`` of ``url``, or ``unknown`` when it has none."""
    try:
        parts = urlsplit(url[:_URL_PREFIX_CHARS])
        port = parts.port
    except ValueError:
        return "unknown"
    if not parts.scheme or parts.hostname is None:
        return "unknown"
    host = parts.hostname if ":" not in parts.hostname else f"[{parts.hostname}]"
    default = {"https": 443, "http": 80}.get(parts.scheme.lower())
    suffix = "" if port is None or port == default else f":{port}"
    return f"{parts.scheme.lower()}://{host}{suffix}"


def _without_fragment(url: str) -> str:
    return url[:_URL_PREFIX_CHARS].split("#", 1)[0]


# The allowance of an action whose page has moved on: it admits nothing beyond the safe methods.
_NO_ALLOWANCE = Allowed("read")


class WriteGuard:
    """One browser context's guard; ``decide`` is called for every request the context makes."""

    def __init__(self, background_hosts: frozenset[str] = frozenset()) -> None:
        """``background_hosts`` are hosts the operator listed, whose refused requests are background writes."""
        self._background_hosts = frozenset(host for host in map(normalize_host, background_hosts) if host)
        self._allowed: Allowed | None = None
        self._submissions = 0
        self._refusals: list[Refusal] = []
        self._dropped = 0
        self._refused = 0
        self._foreground_refused = 0
        self._background = 0
        self._background_origins: list[str] = []

    @property
    def refused(self) -> int:
        """How many requests and connections the guard has refused in all, drained or not."""
        return self._refused

    @property
    def foreground_refused(self) -> int:
        """How many refused requests and connections were not background writes, drained or not."""
        return self._foreground_refused

    def decide(
        self,
        method: str,
        url: str,
        *,
        resource_type: str | None = None,
        page_url: str | None = None,
        navigation: bool = False,
    ) -> bool:
        """Whether the request may proceed; a refused one is recorded, as a background write when it is one.

        ``page_url`` is the URL of the top-level document of the request's page.
        """
        verb = method.upper()[:_METHOD_CHARS]
        if verb in SAFE_METHODS or self._admits(verb, url):
            return True
        if not navigation and self._is_background(url, resource_type, page_url):
            self._refused += 1
            self._background += 1
            origin = origin_of(url)
            if len(self._background_origins) < MAX_BACKGROUND_ORIGINS and origin not in self._background_origins:
                self._background_origins.append(origin)
            return False
        self.refuse(verb, url)
        return False

    def _is_background(self, url: str, resource_type: str | None, page_url: str | None) -> bool:
        host, page_host = _host_of(url), _host_of(page_url)
        if host is None or page_host is None:
            return False
        if resource_type == "ping":
            return True
        allowed = self._allowed
        if allowed is not None and allowed.effect_class in ("submit", "authenticate"):
            # During a submit or login, a write to any host may be the action's own effect: it is reported.
            return False
        return not same_site(host, page_host) or host in self._background_hosts

    def refuse(self, kind: str, url: str) -> None:
        """Record a refused request or connection (``kind`` is its method, or ``WEBSOCKET``); never background."""
        self._refused += 1
        self._foreground_refused += 1
        if len(self._refusals) < MAX_REFUSALS:
            self._refusals.append(Refusal(kind.upper()[:_METHOD_CHARS], origin_of(url)))
        else:
            self._dropped += 1

    def _admits(self, verb: str, url: str) -> bool:
        allowed = self._allowed
        if allowed is None:
            return False
        if allowed.effect_class in ("submit", "authenticate"):
            if allowed.effect_class == "authenticate" and (
                allowed.login_origin is None or origin_of(url) != allowed.login_origin
            ):
                return False
            if (
                self._submissions == 0
                and allowed.method is not None
                and allowed.action_url is not None
                and verb == allowed.method.upper()
                and _without_fragment(url) == _without_fragment(allowed.action_url)
            ):
                self._submissions += 1
                return True
            return False
        return False

    @contextmanager
    def allow(self, allowed: Allowed) -> Iterator[None]:
        """Open ``allowed``'s allowance for the duration of one action."""
        if self._allowed is not None:
            raise RuntimeError("an action is already running under this guard")
        self._allowed, self._submissions = allowed, 0
        try:
            yield
        finally:
            self._allowed = None

    def end_allowance(self) -> None:
        """End the running action's allowance early; requests are judged as outside any action until it ends."""
        if self._allowed is not None:
            self._allowed = _NO_ALLOWANCE

    def drain(self) -> tuple[tuple[Refusal, ...], int]:
        """The refusals other than background writes since the last drain, and how many more were not kept."""
        refusals, dropped = tuple(self._refusals), self._dropped
        self._refusals.clear()
        self._dropped = 0
        return refusals, dropped

    def drain_background(self) -> tuple[int, tuple[str, ...]]:
        """How many background writes were refused since the last call, exactly, and up to 16 of their origins."""
        count, origins = self._background, tuple(self._background_origins)
        self._background = 0
        self._background_origins.clear()
        return count, origins


def summary(refusals: tuple[Refusal, ...], dropped: int) -> str:
    """One issue message naming the refused requests by method and origin, at most ``SUMMARY_MAX_CHARS`` long."""
    total = len(refusals) + dropped
    head = f"the browser refused {total} request(s) that would change data on a server: "
    named: list[str] = []
    length = len(head)
    for refusal in refusals:
        item = f"{refusal.method} {refusal.origin}"
        # Room is kept for the closing "and N more".
        if length + len(item) + 2 > SUMMARY_MAX_CHARS - 24:
            break
        named.append(item)
        length += len(item) + 2
    rest = total - len(named)
    if rest:
        named.append(f"and {rest} more")
    return (head + ", ".join(named))[:SUMMARY_MAX_CHARS]
