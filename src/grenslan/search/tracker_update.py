"""``grenslan tracker-rules update``: the operator's way to fetch newer ClearURLs rules (T3).

Grenslan never fetches rules by itself. The operator runs this command, on a
schedule they choose (ClearURLs changes every one to two weeks), on the
service host or on a connected machine whose output is copied to a restricted
one. It:

1. fetches the rules and their published SHA-256 digest from ``--source`` and
   ``--hash-source`` (by default ClearURLs' GitHub Pages copy), over verified
   https only, through outbound enforcement scoped to those hosts;
2. checks the digest, then validates the rules exactly as the service will;
3. replaces ``--output`` atomically, so a reader never sees a partial file,
   and leaves it unchanged on any failure.

The service uses the new file after ``SIGHUP`` or a restart, when
``tracker_rules_file`` names it.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

from grenslan.network.backend import Resolver
from grenslan.network.client import OutboundClient, outbound_ssl_context
from grenslan.network.errors import OutboundError
from grenslan.network.policy import NetworkPolicy
from grenslan.search.tracker_rules import MAX_RULES_BYTES, RuleSet, TrackerRulesError, parse_rules

DEFAULT_SOURCE = "https://rules2.clearurls.xyz/data.minify.json"
DEFAULT_HASH_SOURCE = "https://rules2.clearurls.xyz/rules.minify.hash"
TIMEOUT_SECONDS = 60.0

Fetch = Callable[[str], Awaitable[bytes]]


class UpdateFailed(Exception):
    """The update did not complete; the output file is unchanged."""


def _https_target(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None:
        raise UpdateFailed(f"{url}: only https URLs without user information are accepted")
    return parts.hostname, parts.port or 443


def outbound_fetch(*urls: str, resolver: Resolver) -> Fetch:
    """A fetch limited to the hosts of ``urls``, resolved by ``resolver``, with verified TLS and no redirects."""
    destinations = [{"scheme": "https", "host": host, "port": port} for host, port in map(_https_target, urls)]
    policy = NetworkPolicy.from_scope({"public_web": False, "allow_outbound_http": False, "destinations": destinations})

    async def fetch(url: str) -> bytes:
        async with OutboundClient(
            policy,
            resolver=resolver,
            ssl_context=outbound_ssl_context(),
            max_redirects=0,
            max_response_bytes=MAX_RULES_BYTES,
        ) as client:
            try:
                response = await client.request("GET", url, timeout=TIMEOUT_SECONDS, headers=(("Accept", "*/*"),))
            except OutboundError as error:
                raise UpdateFailed(f"{url}: {error}") from None
        if response.status != 200:
            raise UpdateFailed(f"{url}: answered with status {response.status}")
        return response.body

    return fetch


def _write_atomically(output: Path, content: bytes) -> None:
    directory = output.parent
    descriptor, temporary = tempfile.mkstemp(prefix=f".{output.name}.", dir=directory)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, output)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    directory_handle = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(directory_handle)
    finally:
        os.close(directory_handle)


async def update_rules(output: Path, fetch: Fetch, *, source: str, hash_source: str) -> RuleSet:
    if not output.parent.is_dir():
        raise UpdateFailed(f"{output.parent}: the output directory does not exist")
    content = await fetch(source)
    published = (await fetch(hash_source)).decode("ascii", "replace").strip().lower()
    digest = hashlib.sha256(content).hexdigest()
    if published != digest:
        raise UpdateFailed("the rules do not match their published SHA-256 digest")
    try:
        rules = parse_rules(content, description="operator rules file")
    except TrackerRulesError as error:
        raise UpdateFailed(f"the fetched rules are not valid: {error}") from None
    try:
        _write_atomically(output, content)
    except OSError as error:
        raise UpdateFailed(f"{output}: cannot be written ({error.strerror})") from None
    return rules
