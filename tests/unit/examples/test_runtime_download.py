"""The runtime client sample's verified download, against a substituted HTTP transport."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import AsyncIterator
from pathlib import Path

import httpx2
import pytest
from runtime_handler import DownloadRefused, Identity, download_verified, parse_repr_digest

BODY = b"<!DOCTYPE html><p>retained bytes</p>"
URL = "https://grenslan.test/api/v1/artifacts/art_x"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def repr_digest(data: bytes) -> str:
    return "sha-256=:" + base64.b64encode(hashlib.sha256(data).digest()).decode() + ":"


def client(
    body: bytes = BODY,
    *,
    status: int = 200,
    digest: str | None = None,
    length: int | None = None,
) -> httpx2.AsyncClient:
    headers = {"Content-Length": str(len(body) if length is None else length)}
    if digest is not None:
        headers["Repr-Digest"] = digest

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, headers=headers, content=body)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


async def refused(http: httpx2.AsyncClient, work_dir: Path, expected: str = sha256_hex(BODY)) -> DownloadRefused:
    async with http:
        with pytest.raises(DownloadRefused) as excinfo:
            await download_verified(http, URL, {}, expected, work_dir)
    return excinfo.value


async def test_a_matching_download_is_kept(tmp_path: Path) -> None:
    async with client(digest=repr_digest(BODY)) as http:
        path = await download_verified(http, URL, {}, sha256_hex(BODY), tmp_path)
    assert path.read_bytes() == BODY
    assert path.parent == tmp_path


async def test_a_digest_mismatch_is_refused_and_leaves_no_file(tmp_path: Path) -> None:
    error = await refused(client(digest=repr_digest(b"other bytes")), tmp_path)
    assert "digest" in error.reason.lower()
    assert list(tmp_path.iterdir()) == []


async def test_a_short_download_is_refused_and_leaves_no_file(tmp_path: Path) -> None:
    http = client(digest=repr_digest(BODY), length=len(BODY) + 10)
    await refused(http, tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("digest", [None, "sha-512=:AAAA:", "sha-256=:not base64:"])
async def test_a_download_without_a_sha256_repr_digest_is_refused(tmp_path: Path, digest: str | None) -> None:
    await refused(client(digest=digest), tmp_path)
    assert list(tmp_path.iterdir()) == []


async def test_a_descriptor_digest_mismatch_is_refused(tmp_path: Path) -> None:
    await refused(client(digest=repr_digest(BODY)), tmp_path, expected=sha256_hex(b"what the descriptor said"))
    assert list(tmp_path.iterdir()) == []


async def test_a_404_is_refused(tmp_path: Path) -> None:
    error = await refused(client(b"", status=404, digest=repr_digest(b"")), tmp_path, expected=sha256_hex(b""))
    assert "404" in error.reason
    assert list(tmp_path.iterdir()) == []


def test_parse_repr_digest_reads_sha256_among_other_members() -> None:
    expected = hashlib.sha256(BODY).digest()
    assert parse_repr_digest("sha-512=:AAAA:, " + repr_digest(BODY)) == expected
    assert parse_repr_digest(None) is None
    assert parse_repr_digest("sha-256=AAAA") is None


def test_identity_headers_always_name_all_three() -> None:
    assert Identity("alice", "researcher", "run-1").headers() == {
        "Grenslan-User-Id": "alice",
        "Grenslan-Agent-Id": "researcher",
        "Grenslan-Instance-Id": "run-1",
    }


async def test_a_transfer_cut_off_mid_body_is_refused_and_leaves_no_file(tmp_path: Path) -> None:
    class Cut(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield BODY[:10]
            raise httpx2.RemoteProtocolError("peer closed connection without sending complete message body")

    def handler(request: httpx2.Request) -> httpx2.Response:
        headers = {"Content-Length": str(len(BODY)), "Repr-Digest": repr_digest(BODY)}
        return httpx2.Response(200, headers=headers, stream=Cut())

    error = await refused(httpx2.AsyncClient(transport=httpx2.MockTransport(handler)), tmp_path)
    assert "RemoteProtocolError" in error.reason
    assert list(tmp_path.iterdir()) == []
