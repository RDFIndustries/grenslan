"""URL handling for discovery results (AD-373, PC-018).

Two different things happen to a result URL:

- **Cleaning** removes tracking parameters, through the operator's tracker
  rules. The cleaned URL is what the consumer receives; the original is not
  returned. Until rules are loaded, nothing is removed.
- **Comparison** produces a key that identifies exact duplicate URLs. It is
  deliberately conservative: only differences that cannot change the resource
  are removed (case of the scheme and host, a default port, an empty path, the
  fragment). Query parameters, path case, trailing slashes and the scheme
  itself are kept, because any of them may select different content.
"""

from __future__ import annotations

import hashlib
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

from grenslan.network.policy import DEFAULT_PORTS, DestinationDenied, normalize_host

MAX_URL_CHARS = 8192


class UrlCleaner(Protocol):
    def clean(self, url: str) -> str:
        """The URL with tracking parameters removed; unchanged when no rule applies."""
        ...


class NoCleaning:
    """Leaves every URL unchanged."""

    def clean(self, url: str) -> str:
        return url


def comparison_key(url: str) -> str | None:
    """The key under which two result URLs count as the same URL; ``None`` if the URL is unusable.

    A usable URL is absolute ``http`` or ``https``, has a valid host and no user information.
    """
    if len(url) > MAX_URL_CHARS:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
        hostname = parts.hostname
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS or not hostname or parts.username is not None or parts.password is not None:
        return None
    try:
        host = normalize_host(hostname)
    except DestinationDenied:
        return None
    if ":" in host:
        host = f"[{host}]"
    netloc = host if port is None or port == DEFAULT_PORTS[scheme] else f"{host}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def host_of(key: str) -> str:
    """The normalized host of a comparison key, without brackets or port."""
    hostname = urlsplit(key).hostname
    return hostname or ""


def source_id(key: str) -> str:
    """A stable, opaque source identifier for a compared URL.

    It identifies the discovered source, not a capture, and grants nothing:
    anyone holding the URL can compute it.
    """
    return "src_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
