"""An agent runtime's Grenslan client: each artifact reaches the agent that asked for it.

This sample is for an agent runtime that makes tool calls on behalf of its
agents and sees each result before the model does. For every call it sends the
calling agent's identity in the ``Grenslan-User-Id``, ``Grenslan-Agent-Id`` and
``Grenslan-Instance-Id`` headers, so every artifact the call produces belongs to
that agent alone. It then fetches each artifact over HTTPS, verifies the bytes,
hands them to the application's own storage and releases the artifact, and gives
the model the application's references instead of ``grenslan://`` URIs.

It imports nothing from Grenslan: everything it does goes through Grenslan's
public HTTPS interfaces, as any independent consumer's would.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import ssl
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx2


@dataclass(frozen=True)
class Identity:
    """Who a call is made for. A single-agent system uses the same values on every call."""

    user_id: str
    agent_id: str
    instance_id: str

    def headers(self) -> dict[str, str]:
        """All three identity headers.

        Every one is always sent: Grenslan fills a header that is left out from
        the credential's configured identity, which would make the call's
        results belong to a different owner.
        """
        return {
            "Grenslan-User-Id": self.user_id,
            "Grenslan-Agent-Id": self.agent_id,
            "Grenslan-Instance-Id": self.instance_id,
        }


def tls_context(ca_file: Path) -> ssl.SSLContext:
    """TLS 1.3, verified against the deployment's CA.

    Grenslan accepts only TLS 1.3 with a hybrid post-quantum key exchange, which
    needs Python 3.15 or OpenSSL 3.5 on the client.
    """
    context = ssl.create_default_context(cafile=str(ca_file))
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    return context


def parse_repr_digest(value: str | None) -> bytes | None:
    """The SHA-256 in a ``Repr-Digest`` header (RFC 9530), or None when it has none that parses."""
    if value is None:
        return None
    for member in value.split(","):
        name, separator, encoded = member.strip().partition("=")
        if separator != "=" or name.strip().lower() != "sha-256":
            continue
        if len(encoded) < 2 or not (encoded.startswith(":") and encoded.endswith(":")):
            return None
        try:
            digest = base64.b64decode(encoded[1:-1], validate=True)
        except binascii.Error, ValueError:
            return None
        return digest if len(digest) == hashlib.sha256().digest_size else None
    return None


class DownloadRefused(Exception):
    """The downloaded bytes could not be shown to be the artifact's; nothing was kept."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def download_verified(
    http: httpx2.AsyncClient,
    url: str,
    headers: Mapping[str, str],
    expected_sha256: str,
    work_dir: Path,
) -> Path:
    """Download ``url`` into a new file in ``work_dir`` and return it once its bytes are verified.

    The bytes must match the ``Content-Length`` and ``Repr-Digest`` the server
    sent and the SHA-256 in the artifact's descriptor (``expected_sha256``,
    lowercase hex). Otherwise the file is deleted and ``DownloadRefused`` is
    raised, so storage never receives bytes that were not verified.
    """
    descriptor, name = tempfile.mkstemp(dir=work_dir, prefix="artifact-")
    path = Path(name)
    try:
        hasher = hashlib.sha256()
        received = 0
        try:
            with os.fdopen(descriptor, "wb") as file:
                async with http.stream("GET", url, headers=dict(headers)) as response:
                    if response.status_code != 200:
                        raise DownloadRefused(f"the download answered HTTP {response.status_code}")
                    announced = response.headers.get("Content-Length")
                    digest = parse_repr_digest(response.headers.get("Repr-Digest"))
                    if digest is None:
                        raise DownloadRefused("the download has no SHA-256 Repr-Digest")
                    async for chunk in response.aiter_bytes():
                        hasher.update(chunk)
                        received += len(chunk)
                        file.write(chunk)
        except httpx2.HTTPError as error:
            raise DownloadRefused(f"the download failed: {type(error).__name__}") from error
        if announced is None or not announced.isdigit() or int(announced) != received:
            raise DownloadRefused(f"the download sent {received} bytes, not the announced {announced}")
        if hasher.digest() != digest:
            raise DownloadRefused("the downloaded bytes do not match the Repr-Digest")
        if hasher.hexdigest() != expected_sha256.lower():
            raise DownloadRefused("the downloaded bytes do not match the artifact's sha256")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path
