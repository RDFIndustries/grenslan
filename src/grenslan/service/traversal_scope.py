"""Visited-page keys and the boundary of a traversal (Tool Contract TC-018 Boundary, Visited pages)."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlsplit, urlunsplit

from grenslan.network.policy import DestinationDenied, normalize_host
from grenslan.search.urls import MAX_URL_CHARS

_DEFAULT_PORTS = {"http": 80, "https": 443}


def _host(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in _DEFAULT_PORTS or not parts.hostname:
        return None
    return _ascii_host(parts.hostname)


def _ascii_host(host: str) -> str | None:
    """``host`` in the IDNA form link hosts are compared in, or None when it is not a valid host name."""
    try:
        return normalize_host(host.strip())
    except DestinationDenied:
        return None


def visit_key(url: str) -> str | None:
    """The key under which ``url`` counts as visited, or None when it is never followed.

    The fragment is dropped, the scheme and host are lower-cased, a default port is removed and one trailing
    ``/`` is removed from a path other than ``/``; the query is kept. None for a scheme other than ``http`` or
    ``https``, a URL that cannot be parsed, or one longer than the service's URL bound.
    """
    if len(url) > MAX_URL_CHARS:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.hostname:
        return None
    host = parts.hostname.rstrip(".").lower()
    if ":" in host:
        host = f"[{host}]"
    netloc = host if port is None or port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def _without_www(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


class TraversalScope:
    """The hosts a traversal may follow links to: the starting host, plus each ``include_domains`` entry with its
    subdomains. It only narrows: network policy still decides whether a destination may be reached."""

    def __init__(self, start_url: str, include_domains: Sequence[str]) -> None:
        start = _host(start_url)
        self._hosts: set[str] = {start} if start is not None else set()
        self._domains = tuple(domain for domain in (_ascii_host(entry) for entry in include_domains) if domain)

    def admit_start_redirect(self, final_url: str) -> bool:
        """Whether the start page's final URL lies within the boundary, after letting a host that differs from a
        starting host only by a leading ``www.`` join it."""
        host = _host(final_url)
        if host is None:
            return False
        if any(_without_www(host) == _without_www(start) for start in self._hosts):
            self._hosts.add(host)
        return self.contains(final_url)

    def contains(self, url: str) -> bool:
        """Whether ``url``'s host is a starting host or an ``include_domains`` host or subdomain."""
        host = _host(url)
        if host is None:
            return False
        return host in self._hosts or any(host == domain or host.endswith("." + domain) for domain in self._domains)
