"""Retained artifacts read through MCP ``resources/read`` over real local HTTPS (R-G19, TC-036, AD-430).

The service is started from files on disk; each test publishes into the live
artifact store directly, as a producer would, for a credential's exact context,
then reads the artifact's URI with an MCP client using that credential.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import signal
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from artifact_hold import has_expired, hold_measure, until
from deployment_fixtures import Deployment
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, INVALID_REQUEST, BlobResourceContents, TextResourceContents

from grenslan.server.auth import ApplicationCredential, token_digest
from grenslan.service import artifacts as artifact_module
from grenslan.service.artifacts import CaptureFacts, artifact_id_from_uri
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

from fixture_providers import FixtureSet, fixture_config
from service_fixtures import EXECUTION, service_data

pytestmark = pytest.mark.integration

MCP_VERSION = "2026-07-28"
MARKDOWN = "# Findings\n\nGrenslan keeps the exact bytes: é, ü, 漢字.\n".encode()
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
OVER_LIMIT = (
    "the artifact is larger than the MCP read limit; download it over HTTPS with artifact_get delivery download"
)


def token(name: str) -> str:
    return f"artifact-mcp-token-{name}-" + "m" * 32


def credential(
    application: str,
    user: str = "user",
    *,
    name: str,
    permissions: tuple[str, ...] = ("capabilities_get", "artifact_get"),
) -> dict[str, Any]:
    return {
        "application_id": application,
        "token_sha256": token_digest(token(name)).hex(),
        "permissions": list(permissions),
        "delegation": False,
        "identity": {"user_id": user, "agent_id": "agent"},
    }


FETCH_AND_RELEASE = ("capabilities_get", "artifact_get", "artifact_release")
CREDENTIALS = {
    "owner": credential("app-x", name="owner", permissions=FETCH_AND_RELEASE),
    "other-user": credential("app-x", "other", name="other-user", permissions=FETCH_AND_RELEASE),
    "other-app": credential("app-y", name="other-app", permissions=FETCH_AND_RELEASE),
    "no-get": credential("app-x", name="no-get", permissions=("capabilities_get",)),
}


def deployment(
    tmp_path: Path,
    *,
    cache: dict[str, Any] | None = None,
    limits: dict[str, Any] | None = None,
    tools: dict[str, Any] | None = None,
    execution: dict[str, Any] | None = None,
) -> Deployment:
    tmp_path.mkdir(parents=True, exist_ok=True)
    running = Deployment(tmp_path, FixtureSet())
    providers = fixture_config()
    providers["cache"].update(cache or {})
    providers["limits"].update(limits or {})
    running.write_providers(providers)
    sections: dict[str, Any] = {"credentials": CREDENTIALS}
    if tools is not None:
        sections["tools"] = tools
    if execution is not None:
        sections["execution"] = {**EXECUTION, **execution}
    running.write(service_data(**sections))
    return running


def context_of(name: str) -> InvocationContext:
    """The exact context the ingress derives for credential ``name``."""
    entry = CREDENTIALS[name]
    return InvocationContext(
        application_id=entry["application_id"],
        user_id=entry["identity"]["user_id"],
        agent_id=entry["identity"]["agent_id"],
        instance_id=None,
        permissions=frozenset(entry["permissions"]),
    )


async def publish(service: Deployment, name: str, data: bytes, media_type: str) -> str:
    """Publish ``data`` for the exact context the ingress derives for credential ``name``; returns its URI."""
    store = service.artifacts
    assert store is not None
    entry = CREDENTIALS[name]
    context = context_of(name)
    principal = ApplicationCredential(
        credential_id=name,
        application_id=entry["application_id"],
        token_sha256=bytes.fromhex(entry["token_sha256"]),
        permissions=frozenset(entry["permissions"]),
        delegation=False,
        user_id=entry["identity"]["user_id"],
        agent_id=entry["identity"]["agent_id"],
        instance_id=None,
    )
    invocation = Invocation("req_publish", "artifact_get", {}, context, principal=principal)
    url = "https://example.test/findings"
    capture = store.open_capture(context, CaptureFacts("http", url, url, time.time()))

    async def chunks() -> AsyncIterator[bytes]:
        yield data

    published = await store.publish(invocation, capture, chunks(), media_type=media_type)
    assert published.artifact is not None, published.issue
    return str(published.artifact["uri"])


def stored_file(data: bytes) -> Path:
    """The retained file holding ``data`` in this process's artifact directories."""
    root = Path(tempfile.gettempdir())
    (path,) = [
        path
        for directory in root.glob(f"grenslan-artifacts-{os.getpid()}-*")
        for path in directory.iterdir()
        if path.read_bytes() == data
    ]
    return path


@contextlib.asynccontextmanager
async def mcp(service: Deployment, caller: str) -> AsyncIterator[Client]:
    async with httpx2.AsyncClient(
        verify=service.material.client_context(),
        trust_env=False,
        headers={"Authorization": f"Bearer {token(caller)}"},
    ) as http:
        transport = streamable_http_client(
            f"https://localhost:{service.port}/mcp", http_client=http, terminate_on_close=False
        )
        async with Client(transport, mode=MCP_VERSION) as client:
            yield client


async def read_error(service: Deployment, caller: str, uri: str) -> MCPError:
    async with mcp(service, caller) as client:
        with pytest.raises(MCPError) as excinfo:
            await client.read_resource(uri, cache_mode="bypass")
    return excinfo.value


def not_found_answer(error: MCPError, uri: str) -> tuple[int, str, Any]:
    assert error.code == INVALID_PARAMS
    assert error.message == "resource not found"
    assert error.data == {"uri": uri}
    return error.code, error.message, error.data


@pytest.mark.gate("R-G19")
async def test_mcp_read_returns_text_for_markdown_and_blob_for_png(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running():
        markdown_uri = await publish(service, "owner", MARKDOWN, "text/markdown")
        png_uri = await publish(service, "owner", PNG, "image/png")
        async with mcp(service, "owner") as client:
            discovered = await client.session.send_discover(MCP_VERSION)
            text = await client.read_resource(markdown_uri, cache_mode="bypass")
            blob = await client.read_resource(png_uri, cache_mode="bypass")
    # Artifacts are readable but never listed or subscribed to.
    assert discovered["capabilities"]["resources"] == {"subscribe": False, "listChanged": False}
    (text_item,) = text.contents
    assert isinstance(text_item, TextResourceContents)
    assert text_item.uri == markdown_uri
    assert text_item.mime_type == "text/markdown"
    assert text_item.text.encode("utf-8") == MARKDOWN
    (blob_item,) = blob.contents
    assert isinstance(blob_item, BlobResourceContents)
    assert blob_item.uri == png_uri
    assert blob_item.mime_type == "image/png"
    assert base64.b64decode(blob_item.blob, validate=True) == PNG


@pytest.mark.gate("R-G19")
async def test_mcp_read_by_another_owner_or_unknown_uri_is_resource_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = deployment(tmp_path / "full")
    unknown = "grenslan://artifacts/art_" + "A" * 43
    async with service.running():
        uri = await publish(service, "owner", PNG, "image/png")
        answers = [
            not_found_answer(await read_error(service, caller, uri), uri)
            for caller in ("other-user", "other-app", "no-get")
        ]
        answers.append(not_found_answer(await read_error(service, "owner", unknown), unknown))
        for malformed in ("grenslan://artifacts/x", "grenslan://artifacts/cap_" + "A" * 43, "https://example.test/a"):
            answers.append(not_found_answer(await read_error(service, "owner", malformed), malformed))
        async with mcp(service, "owner") as client:
            own = await client.read_resource(uri, cache_mode="bypass")
    assert {(code, message) for code, message, _ in answers} == {(INVALID_PARAMS, "resource not found")}
    (item,) = own.contents
    assert isinstance(item, BlobResourceContents)
    assert base64.b64decode(item.blob) == PNG

    search_only = ["web_search", "image_search", "capabilities_get"]
    tools = {"profile": "search_only", "custom_profiles": {"search_only": search_only}}
    narrowed = deployment(tmp_path / "narrowed", tools=tools)
    async with narrowed.running():
        # The store would neither publish nor deliver for a context without artifact_get in its profile. Letting
        # it do both leaves the transfer's own profile check as the only thing between the reader and real bytes.
        store = narrowed.artifacts
        assert store is not None
        monkeypatch.setattr(store, "_fetchable", lambda _context: True)
        narrowed_uri = await publish(narrowed, "owner", PNG, "image/png")
        not_found_answer(await read_error(narrowed, "owner", narrowed_uri), narrowed_uri)


@pytest.mark.gate("R-G19")
async def test_mcp_read_over_the_limit_points_to_https_download(tmp_path: Path) -> None:
    # 3075 binary bytes fit 4096 raw but not once base64 encoded (4100 characters); text counts its own bytes.
    service = deployment(tmp_path, limits={"max_output_bytes": 4096}, cache={"artifact_retain_after_delivery_ms": 1000})
    binary = os.urandom(3075)
    text = b"x" * 4097
    fitting_text = b"y" * 4096
    async with service.running():
        binary_uri = await publish(service, "owner", binary, "application/octet-stream")
        text_uri = await publish(service, "owner", text, "text/plain")
        fitting_uri = await publish(service, "owner", fitting_text, "text/plain")
        errors = [await read_error(service, "owner", uri) for uri in (binary_uri, text_uri)]
        async with mcp(service, "owner") as client:
            fitting = await client.read_resource(fitting_uri, cache_mode="bypass")
        # A refused read returned no bytes, so it is not a delivery and does not cut the artifact's life.
        await asyncio.sleep(1.5)
        again = [await read_error(service, "owner", uri) for uri in (binary_uri, text_uri)]
    assert [error.message for error in again] == [OVER_LIMIT, OVER_LIMIT]
    for error in errors:
        assert error.code == INVALID_PARAMS
        assert error.message == OVER_LIMIT
    (item,) = fitting.contents
    assert isinstance(item, TextResourceContents)
    assert item.text.encode() == fitting_text


@pytest.mark.gate("R-G19")
async def test_mcp_read_over_the_limit_is_refused_from_the_recorded_size_without_hashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = deployment(tmp_path, limits={"max_output_bytes": 4096})
    measured: list[int] = []
    measure = artifact_module._measure

    def spy(descriptor: int) -> tuple[int, str]:
        measured.append(descriptor)
        return measure(descriptor)

    monkeypatch.setattr(artifact_module, "_measure", spy)
    async with service.running():
        binary_uri = await publish(service, "owner", os.urandom(3075), "application/octet-stream")
        text_uri = await publish(service, "owner", b"x" * 4097, "text/plain")
        fitting_uri = await publish(service, "owner", b"y" * 10, "text/plain")
        errors = [await read_error(service, "owner", uri) for uri in (binary_uri, text_uri)]
        refused_measures = list(measured)
        async with mcp(service, "owner") as client:
            await client.read_resource(fitting_uri, cache_mode="bypass")
    assert [(error.code, error.message) for error in errors] == [(INVALID_PARAMS, OVER_LIMIT)] * 2
    assert refused_measures == []
    assert len(measured) == 1


@pytest.mark.gate("R-G19")
async def test_mcp_resource_list_does_not_enumerate_artifacts(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running():
        await publish(service, "owner", PNG, "image/png")
        async with mcp(service, "owner") as client:
            listed = await client.list_resources(cache_mode="bypass")
    assert listed.resources == []
    assert listed.next_cursor is None


@pytest.mark.gate("R-G19")
async def test_mcp_read_marks_delivery(tmp_path: Path) -> None:
    service = deployment(tmp_path, cache={"artifact_retain_after_delivery_ms": 1000})
    async with service.running():
        uri = await publish(service, "owner", MARKDOWN, "text/markdown")
        async with mcp(service, "owner") as client:
            first = await client.read_resource(uri, cache_mode="bypass")
        (item,) = first.contents
        assert isinstance(item, TextResourceContents)
        await asyncio.sleep(1.5)
        expired = await read_error(service, "owner", uri)
    assert expired.code == INVALID_PARAMS
    assert expired.message == "the artifact has expired"


@pytest.mark.gate("R-G19")
async def test_mcp_read_of_corrupt_or_missing_bytes_answers_the_issue_without_paths(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running():
        tampered = await publish(service, "owner", b"original bytes", "text/plain")
        path = stored_file(b"original bytes")
        path.chmod(0o600)
        path.write_bytes(b"TAMPERED BYTES")
        path.chmod(0o400)
        corrupt = await read_error(service, "owner", tampered)

        missing = await publish(service, "owner", b"removed bytes", "text/plain")
        stored_file(b"removed bytes").unlink()
        unavailable = await read_error(service, "owner", missing)
    assert (corrupt.code, corrupt.message) == (
        INVALID_PARAMS,
        "the retained bytes no longer match their recorded digest",
    )
    assert (unavailable.code, unavailable.message) == (INVALID_PARAMS, "the retained bytes are no longer available")
    for error in (corrupt, unavailable):
        assert tempfile.gettempdir() not in str(error.message) + str(error.data)
        assert "TAMPERED" not in str(error.data)


@pytest.fixture
def harmless_sigterm() -> Iterator[None]:
    """SIGTERM must never reach the test process's default handler, whatever the service does with it."""
    previous = signal.signal(signal.SIGTERM, lambda _signal, _frame: None)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@pytest.mark.usefixtures("harmless_sigterm")
async def test_a_drain_while_a_read_is_verifying_answers_shutting_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path)
    async with service.running():
        uri = await publish(service, "owner", MARKDOWN, "text/markdown")
        read = asyncio.create_task(read_error(service, "owner", uri))
        await until(held.measuring.is_set)
        os.kill(os.getpid(), signal.SIGTERM)
        await until(service.draining)
        held.resume.set()
        error = await asyncio.wait_for(read, 10)
        await asyncio.wait_for(service.stopped(), 10)
    assert (error.code, error.message) == (INVALID_REQUEST, "the service is shutting down; retry later")
    assert "credential" not in error.message
    assert MARKDOWN.decode() not in str(error.data)


@pytest.mark.gate("R-G19")
async def test_an_mcp_artifact_read_past_its_deadline_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timeout, grace = 0.5, 0.2
    held = hold_measure(monkeypatch)
    service = deployment(
        tmp_path,
        limits={"timeout_ms": int(timeout * 1000)},
        execution={"cancel_grace_ms": int(grace * 1000)},
        # A read counted as a delivery would end the artifact's life at once.
        cache={"artifact_retain_after_delivery_ms": 0},
    )
    async with service.running():
        uri = await publish(service, "owner", MARKDOWN, "text/markdown")
        read = asyncio.create_task(read_error(service, "owner", uri))
        await until(held.measuring.is_set)
        held_from = time.monotonic()
        # The read began before verification did, so its bound has passed once this has.
        await until(lambda: time.monotonic() - held_from > timeout + grace + 0.1)
        held.resume.set()
        error = await asyncio.wait_for(read, 10)
        async with mcp(service, "owner") as client:
            later = await client.read_resource(uri, cache_mode="bypass")
    assert (error.code, error.message) == (INVALID_REQUEST, "the read timed out; retry later")
    assert MARKDOWN.decode() not in str(error.data)
    (item,) = later.contents
    assert isinstance(item, TextResourceContents)
    assert item.text == MARKDOWN.decode()


async def reload_credentials(service: Deployment, credentials: dict[str, Any], ready: str) -> None:
    """Replace the credentials on disk, signal a reload and wait until credential ``ready``'s token is accepted."""
    service.write(service_data(credentials=credentials))
    os.kill(os.getpid(), signal.SIGHUP)
    async with httpx2.AsyncClient(verify=service.material.client_context(), trust_env=False) as http:
        url = f"https://localhost:{service.port}/api/v1/tools/capabilities_get"
        auth = {"Authorization": f"Bearer {token(ready)}"}
        for _ in range(250):
            if (await http.post(url, json={}, headers=auth)).status_code == 200:
                return
            await asyncio.sleep(0.02)
    raise AssertionError("the credential reload was not applied")


@pytest.mark.gate("R-G19")
async def test_revocation_of_the_caller_during_inline_hashing_returns_no_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "inline text that a revoked caller never receives"
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path)
    twin = credential("app-x", name="twin")
    async with service.running():
        await reload_credentials(service, {**CREDENTIALS, "twin": twin}, "twin")
        uri = await publish(service, "owner", text.encode(), "text/plain")
        arguments = {"artifact_uri": uri, "delivery": "inline"}

        async def call() -> MCPError:
            async with mcp(service, "owner") as client:
                with pytest.raises(MCPError) as excinfo:
                    await client.call_tool("artifact_get", arguments)
            return excinfo.value

        calling = asyncio.create_task(call())
        await until(held.measuring.is_set)
        # The caller's credential is revoked; the twin keeps the artifact reachable, so it is not deleted.
        await reload_credentials(service, {"twin": twin}, "twin")
        held.resume.set()
        error = await asyncio.wait_for(calling, 10)
        # The same call by a credential that is still authorized returns the text inline.
        async with mcp(service, "twin") as client:
            control = await client.call_tool("artifact_get", arguments)
    assert (error.code, error.message) == (INVALID_REQUEST, "the credential is no longer authorized")
    assert text not in str(error.data)
    assert control.structured_content is not None
    assert control.structured_content["result"]["content"][0]["text"] == text


@pytest.mark.gate("R-G19")
async def test_an_artifact_that_expires_during_hashing_is_answered_as_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path, limits={"timeout_ms": 10_000}, cache={"artifact_lifetime_ms": 3000})
    async with service.running():
        uri = await publish(service, "owner", MARKDOWN, "text/markdown")
        read = asyncio.create_task(read_error(service, "owner", uri))
        await until(held.measuring.is_set)
        # Past its life, but not yet past the time its expired record is remembered.
        assert service.artifacts is not None
        artifact_id = artifact_id_from_uri(uri)
        assert artifact_id is not None
        await until(has_expired(service.artifacts, context_of("owner"), artifact_id))
        held.resume.set()
        error = await asyncio.wait_for(read, 10)
    assert (error.code, error.message) == (INVALID_PARAMS, "the artifact has expired")
    assert MARKDOWN.decode() not in str(error.data)


@pytest.mark.gate("R-G11")
@pytest.mark.gate("R-G19")
async def test_mcp_tools_call_releases_and_the_resource_is_then_not_found(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    unknown = "grenslan://artifacts/art_" + "A" * 43
    async with service.running():
        uri = await publish(service, "owner", PNG, "image/png")
        others = []
        for caller in ("other-user", "other-app"):
            async with mcp(service, caller) as client:
                others.append(await client.call_tool("artifact_release", {"artifact_uri": uri}))
        async with mcp(service, "owner") as client:
            listed = {tool.name for tool in (await client.list_tools()).tools}
            others.append(await client.call_tool("artifact_release", {"artifact_uri": unknown}))
            before = await client.read_resource(uri, cache_mode="bypass")
            released = await client.call_tool("artifact_release", {"artifact_uri": uri})
            again = await client.call_tool("artifact_release", {"artifact_uri": uri})
        after = not_found_answer(await read_error(service, "owner", uri), uri)
    assert "artifact_release" in listed
    for answer in others:
        assert answer.is_error is True
        assert answer.structured_content is not None
        assert [issue["code"] for issue in answer.structured_content["issues"]] == ["not_found"]
    assert len({str(answer.structured_content["issues"]) for answer in others}) == 1
    (item,) = before.contents
    assert isinstance(item, BlobResourceContents)
    for answer in (released, again):
        assert answer.is_error is False
        envelope = answer.structured_content
        assert envelope is not None
        assert envelope["status"] == "completed"
        assert envelope["result"] == {"artifact_uri": uri, "state": "released"}
    assert after == (INVALID_PARAMS, "resource not found", {"uri": uri})


@pytest.mark.gate("R-G19")
async def test_release_during_hashing_still_returns_the_verified_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path, limits={"timeout_ms": 10_000})
    async with service.running():
        uri = await publish(service, "owner", MARKDOWN, "text/markdown")

        async def read() -> Any:
            async with mcp(service, "owner") as client:
                return await client.read_resource(uri, cache_mode="bypass")

        reading = asyncio.create_task(read())
        await until(held.measuring.is_set)
        async with mcp(service, "owner") as client:
            released = await client.call_tool("artifact_release", {"artifact_uri": uri})
        held.resume.set()
        result = await asyncio.wait_for(reading, 10)
        later = not_found_answer(await read_error(service, "owner", uri), uri)
    assert released.is_error is False
    (item,) = result.contents
    assert isinstance(item, TextResourceContents)
    assert item.text.encode("utf-8") == MARKDOWN
    assert later == (INVALID_PARAMS, "resource not found", {"uri": uri})


@pytest.mark.gate("A-G02")
async def test_references_from_before_a_restart_are_not_found(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    unknown = "grenslan://artifacts/art_" + "A" * 43
    async with service.running():
        uri = await publish(service, "owner", MARKDOWN, "text/markdown")
        before = stored_file(MARKDOWN)
        async with mcp(service, "owner") as client:
            (item,) = (await client.read_resource(uri, cache_mode="bypass")).contents
            assert isinstance(item, TextResourceContents)
    async with service.running():
        # The new process's store starts empty: no earlier directory or file, and nothing charged to its budget.
        store = service.artifacts
        assert store is not None
        assert store._budget.used == 0
        assert store._live == {}
        assert not before.parent.exists()
        after = not_found_answer(await read_error(service, "owner", uri), uri)
        missing = not_found_answer(await read_error(service, "owner", unknown), unknown)
        async with mcp(service, "owner") as client:
            earlier = await client.call_tool("artifact_get", {"artifact_uri": uri})
            never = await client.call_tool("artifact_get", {"artifact_uri": unknown})
    assert after[:2] == missing[:2]
    for answer in (earlier, never):
        assert answer.is_error is True
        assert answer.structured_content is not None
        assert [issue["code"] for issue in answer.structured_content["issues"]] == ["not_found"]
    assert str(earlier.structured_content["issues"]) == str(never.structured_content["issues"])
    assert MARKDOWN.decode() not in str(earlier.structured_content)


@pytest.mark.gate("A-G02")
async def test_revocation_of_the_reader_during_a_resource_read_returns_no_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "resource text that a revoked reader never receives"
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path)
    twin = credential("app-x", name="twin")
    async with service.running():
        await reload_credentials(service, {**CREDENTIALS, "twin": twin}, "twin")
        uri = await publish(service, "owner", text.encode(), "text/plain")
        reading = asyncio.create_task(read_error(service, "owner", uri))
        await until(held.measuring.is_set)
        # The reader's credential is revoked; the twin keeps the artifact reachable, so it is not deleted.
        await reload_credentials(service, {"twin": twin}, "twin")
        held.resume.set()
        error = await asyncio.wait_for(reading, 10)
        async with mcp(service, "twin") as client:
            (item,) = (await client.read_resource(uri, cache_mode="bypass")).contents
    assert text not in str(error.data)
    assert error.code == INVALID_REQUEST
    assert isinstance(item, TextResourceContents)
    assert item.text == text


@pytest.mark.gate("I-G05")
async def test_mcp_resource_reads_are_not_served_over_plaintext_http(tmp_path: Path) -> None:
    """A ``resources/read`` sent without TLS gets no JSON-RPC answer and none of the artifact (T-499, T-500)."""
    service = deployment(tmp_path)
    async with service.running():
        uri = await publish(service, "owner", MARKDOWN, "text/markdown")
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": uri}}).encode()
        request = (
            f"POST /mcp HTTP/1.1\r\nHost: localhost:{service.port}\r\nAuthorization: Bearer {token('owner')}\r\n"
            f"Content-Type: application/json\r\nAccept: application/json, text/event-stream\r\n"
            f"MCP-Protocol-Version: {MCP_VERSION}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        ).encode() + body
        reader, writer = await asyncio.open_connection("127.0.0.1", service.port)
        writer.write(request)
        await writer.drain()
        answer = b""
        with contextlib.suppress(TimeoutError, ConnectionError):
            while chunk := await asyncio.wait_for(reader.read(65536), 5):
                answer += chunk
        writer.close()
        async with mcp(service, "owner") as client:
            served = await client.read_resource(uri, cache_mode="bypass")
    assert not answer.startswith(b"HTTP/")
    assert b"jsonrpc" not in answer
    assert b"Findings" not in answer
    (item,) = served.contents
    assert isinstance(item, TextResourceContents)
    assert item.text.encode() == MARKDOWN
