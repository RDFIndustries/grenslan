"""Retained artifacts streamed over real local HTTPS by ``GET /api/v1/artifacts/{artifact_id}`` (R-G19, AD-430).

The service is started from files on disk; each test publishes into the live
artifact store directly, as a producer would, for a credential's exact context,
then fetches the bytes over HTTPS with that credential.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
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

from grenslan.contracts.registry import ToolRegistry
from grenslan.server.auth import ApplicationCredential, token_digest
from grenslan.service.artifacts import CaptureFacts
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

from fixture_providers import FixtureSet, fixture_config
from service_fixtures import service_data

pytestmark = pytest.mark.integration

REGISTRY = ToolRegistry.load()
PDF = b"%PDF-1.7\n" + bytes(range(256)) * 64
LARGE = 48 * 1024 * 1024
NOT_FOUND = "no artifact with this URI is available to this context"


def token(name: str, generation: int = 0) -> str:
    return f"artifact-test-token-{name}-{generation}-" + "a" * 32


def credential(
    application: str,
    user: str = "user",
    *,
    name: str,
    permissions: tuple[str, ...] = ("capabilities_get", "artifact_get"),
    generation: int = 0,
) -> dict[str, Any]:
    return {
        "application_id": application,
        "token_sha256": token_digest(token(name, generation)).hex(),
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
    "release-only": credential("app-x", name="release-only", permissions=("artifact_release",)),
}


def deployment(
    tmp_path: Path,
    *,
    cache: dict[str, Any] | None = None,
    limits: dict[str, Any] | None = None,
    tools: dict[str, Any] | None = None,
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
    running.write(service_data(**sections))
    return running


def headers(name: str, generation: int = 0) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(name, generation)}"}


def principal_of(name: str, entry: dict[str, Any]) -> ApplicationCredential:
    return ApplicationCredential(
        credential_id=name,
        application_id=entry["application_id"],
        token_sha256=bytes.fromhex(entry["token_sha256"]),
        permissions=frozenset(entry["permissions"]),
        delegation=False,
        user_id=entry["identity"]["user_id"],
        agent_id=entry["identity"]["agent_id"],
        instance_id=None,
    )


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


async def publish(service: Deployment, name: str, data: bytes, media_type: str = "application/pdf") -> str:
    """Publish ``data`` for the exact context the ingress derives for credential ``name``."""
    store = service.artifacts
    assert store is not None
    entry = CREDENTIALS[name]
    context = context_of(name)
    invocation = Invocation("req_publish", "artifact_get", {}, context, principal=principal_of(name, entry))
    url = "https://example.test/report.pdf"
    capture = store.open_capture(context, CaptureFacts("http", url, url, time.time()))

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(data), 1 << 20):
            yield data[start : start + (1 << 20)]

    published = await store.publish(invocation, capture, chunks(), media_type=media_type)
    assert published.artifact is not None, published.issue
    return str(published.artifact["artifact_id"])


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


def without_request_id(response: httpx2.Response) -> dict[str, Any]:
    body = response.json()
    assert REGISTRY.output_errors("artifact_get", body) == []
    return {key: value for key, value in body.items() if key != "request_id"}


def issue_codes(response: httpx2.Response) -> list[str]:
    return [issue["code"] for issue in response.json()["issues"]]


@pytest.mark.gate("R-G19")
async def test_get_returns_exact_bytes_with_digest_and_safe_headers(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        response = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))
        head = await http.head(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))
    assert response.status_code == 200
    assert response.content == PDF
    # HEAD would verify and read the artifact without delivering it, so only GET is served.
    assert head.status_code == 405
    digest = base64.b64encode(hashlib.sha256(PDF).digest()).decode("ascii")
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-length"] == str(len(PDF))
    assert response.headers["repr-digest"] == f"sha-256=:{digest}:"
    assert response.headers["content-disposition"] == "attachment"
    assert response.headers.get_list("x-content-type-options") == ["nosniff"]
    assert response.headers.get_list("cache-control") == ["private, no-store"]
    assert response.headers["content-security-policy"] == "sandbox; default-src 'none'"


@pytest.mark.gate("R-G19")
async def test_get_by_another_application_or_user_or_unknown_id_is_the_same_404(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        answers = [
            await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("other-user")),
            await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("other-app")),
            await http.get("/api/v1/artifacts/art_" + "A" * 43, headers=headers("owner")),
        ]
        own = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))
    assert [answer.status_code for answer in answers] == [404, 404, 404]
    bodies = {json.dumps(without_request_id(answer), sort_keys=True) for answer in answers}
    assert len(bodies) == 1
    assert [(i["code"], i["message"]) for i in answers[0].json()["issues"]] == [("not_found", NOT_FOUND)]
    assert own.status_code == 200
    assert own.content == PDF


@pytest.mark.gate("R-G19")
async def test_get_of_a_malformed_id_is_not_found(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        unknown = await http.get("/api/v1/artifacts/art_" + "A" * 43, headers=headers("owner"))
        answers = [
            await http.get(f"/api/v1/artifacts/{malformed}", headers=headers("owner"))
            for malformed in ("x", "art_" + "A" * 42, "art_" + "!" * 43, "cap_" + "A" * 43)
        ]
    assert unknown.status_code == 404
    assert {answer.status_code for answer in answers} == {404}
    assert {json.dumps(without_request_id(answer), sort_keys=True) for answer in answers} == {
        json.dumps(without_request_id(unknown), sort_keys=True)
    }


async def test_get_without_credentials_is_challenged(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        missing = await http.get(f"/api/v1/artifacts/{artifact_id}")
        wrong = await http.get(f"/api/v1/artifacts/{artifact_id}", headers={"Authorization": "Bearer wrong"})
        delegated = await http.get(
            f"/api/v1/artifacts/{artifact_id}", headers={**headers("owner"), "Grenslan-User-Id": "someone"}
        )
    assert missing.status_code == 401
    assert "www-authenticate" in missing.headers
    assert wrong.status_code == 401
    assert delegated.status_code == 403
    assert PDF not in missing.content + wrong.content + delegated.content


async def test_get_without_artifact_get_permission_is_403_and_not_in_profile_is_unavailable(tmp_path: Path) -> None:
    service = deployment(tmp_path / "full")
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        forbidden = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("no-get"))
    assert forbidden.status_code == 403
    assert issue_codes(forbidden) == ["unauthorized"]

    search_only = ["web_search", "image_search", "capabilities_get"]
    tools = {"profile": "search_only", "custom_profiles": {"search_only": search_only}}
    narrowed = deployment(tmp_path / "narrowed", tools=tools)
    async with narrowed.running() as http:
        unavailable = await http.get("/api/v1/artifacts/art_" + "A" * 43, headers=headers("owner"))
    assert unavailable.status_code == 503
    assert issue_codes(unavailable) == ["unsupported_capability"]


@pytest.mark.gate("R-G19")
async def test_get_of_expired_is_410_and_of_tampered_is_409(tmp_path: Path) -> None:
    service = deployment(tmp_path, cache={"artifact_lifetime_ms": 1500})
    async with service.running() as http:
        expiring = await publish(service, "owner", b"expiring bytes")
        await asyncio.sleep(1.8)
        expired = await http.get(f"/api/v1/artifacts/{expiring}", headers=headers("owner"))

        tampered = await publish(service, "owner", b"original bytes")
        path = stored_file(b"original bytes")
        path.chmod(0o600)
        path.write_bytes(b"TAMPERED BYTES")
        path.chmod(0o400)
        corrupt = await http.get(f"/api/v1/artifacts/{tampered}", headers=headers("owner"))

        missing = await publish(service, "owner", b"removed bytes")
        stored_file(b"removed bytes").unlink()
        unavailable = await http.get(f"/api/v1/artifacts/{missing}", headers=headers("owner"))
    assert expired.status_code == 410
    assert issue_codes(expired) == ["artifact_expired"]
    assert corrupt.status_code == 409
    assert issue_codes(corrupt) == ["integrity_error"]
    assert b"TAMPERED" not in corrupt.content
    assert unavailable.status_code == 503
    assert issue_codes(unavailable) == ["artifact_unavailable"]
    for answer in (expired, corrupt, unavailable):
        assert tempfile.gettempdir() not in answer.text


@pytest.mark.gate("R-G19")
async def test_completed_get_releases_after_the_delivery_grace(tmp_path: Path) -> None:
    service = deployment(tmp_path, cache={"artifact_retain_after_delivery_ms": 1000})
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        first = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))
        assert first.status_code == 200
        assert first.content == PDF
        await asyncio.sleep(1.5)
        second = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))
    assert second.status_code == 410
    assert issue_codes(second) == ["artifact_expired"]


async def _stream_first_chunk(http: httpx2.AsyncClient, url: str, name: str) -> tuple[Any, httpx2.Response, Any]:
    """Open a streamed GET and read its first chunk; returns the open stream, the response and its iterator."""
    stream = http.stream("GET", url, headers=headers(name))
    response = await stream.__aenter__()
    assert response.status_code == 200
    chunks = response.aiter_raw()
    first = await chunks.__anext__()
    assert first
    return stream, response, chunks


async def _rest_of(chunks: Any) -> tuple[int, BaseException | None]:
    received = 0
    try:
        async for chunk in chunks:
            received += len(chunk)
    except httpx2.HTTPError as exc:
        return received, exc
    return received, None


@pytest.mark.gate("R-G19")
async def test_revocation_during_a_get_aborts_the_transfer(tmp_path: Path) -> None:
    service = deployment(tmp_path, cache={"artifact_retain_after_delivery_ms": 1000})
    data = os.urandom(LARGE)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", data)
        url = f"/api/v1/artifacts/{artifact_id}"
        stream, _, chunks = await _stream_first_chunk(http, url, "owner")
        try:
            # The owner's token is replaced by a new one for the same identity, so the artifact stays reachable.
            rotated = {**CREDENTIALS, "owner": credential("app-x", name="owner", generation=1)}
            service.write(service_data(credentials=rotated))
            os.kill(os.getpid(), signal.SIGHUP)
            for _ in range(250):
                answer = await http.post("/api/v1/tools/capabilities_get", json={}, headers=headers("owner"))
                if answer.status_code == 401:
                    break
                await asyncio.sleep(0.02)
            received, error = await _rest_of(chunks)
        finally:
            await stream.__aexit__(None, None, None)
        assert error is not None
        assert received < LARGE

        # An aborted transfer is not a delivery, so it does not cut the artifact's life to the grace.
        await asyncio.sleep(1.5)
        again = await http.get(url, headers=headers("owner", generation=1))
    assert again.status_code == 200
    assert again.content == data


async def reload(
    service: Deployment, http: httpx2.AsyncClient, credentials: dict[str, Any], ready: str, generation: int = 0
) -> None:
    """Replace the credentials on disk, signal a reload and wait until credential ``ready``'s token is accepted."""
    service.write(service_data(credentials=credentials))
    os.kill(os.getpid(), signal.SIGHUP)
    for _ in range(250):
        answer = await http.post("/api/v1/tools/capabilities_get", json={}, headers=headers(ready, generation))
        if answer.status_code == 200:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the credential reload was not applied")


@pytest.mark.gate("R-G22")
async def test_an_artifact_is_deleted_when_no_credential_of_its_application_reaches_its_owner(
    tmp_path: Path,
) -> None:
    service = deployment(tmp_path)
    twin = credential("app-x", name="twin")
    async with service.running() as http:
        await reload(service, http, {**CREDENTIALS, "twin": twin}, "twin")
        kept = await publish(service, "owner", b"kept while a twin reaches the owner")
        removed = await publish(service, "owner", PDF)

        # The publishing credential goes, but another credential of the application still reaches the owner.
        await reload(service, http, {"twin": twin}, "twin")
        still = await http.get(f"/api/v1/artifacts/{kept}", headers=headers("twin"))

        # Now no current credential of the application reaches the owner for artifact_get.
        without_get = credential("app-x", name="twin", permissions=("capabilities_get",), generation=1)
        await reload(service, http, {"twin": without_get}, "twin", generation=1)
        stored = list(Path(tempfile.gettempdir()).glob(f"grenslan-artifacts-{os.getpid()}-*/*"))

        # Restoring the permission does not bring the artifacts back: they were deleted, not hidden.
        await reload(service, http, {"twin": twin}, "twin")
        answers = [await http.get(f"/api/v1/artifacts/{a}", headers=headers("twin")) for a in (kept, removed)]
    assert still.status_code == 200
    assert still.content == b"kept while a twin reaches the owner"
    assert stored == []
    assert [answer.status_code for answer in answers] == [404, 404]
    for answer in answers:
        assert [(i["code"], i["message"]) for i in answer.json()["issues"]] == [("not_found", NOT_FOUND)]


@pytest.mark.gate("R-G19")
async def test_a_stalled_get_is_aborted_but_a_slow_one_has_no_total_deadline(tmp_path: Path) -> None:
    service = deployment(tmp_path, limits={"timeout_ms": 1000})
    data = os.urandom(LARGE)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", data)
        url = f"/api/v1/artifacts/{artifact_id}"

        stream, _, chunks = await _stream_first_chunk(http, url, "owner")
        try:
            await asyncio.sleep(2.5)
            received, error = await _rest_of(chunks)
        finally:
            await stream.__aexit__(None, None, None)
        assert error is not None
        assert received < LARGE

        started = time.monotonic()
        body = bytearray()
        async with http.stream("GET", url, headers=headers("owner")) as response:
            assert response.status_code == 200
            pause_at = 4 << 20
            async for chunk in response.aiter_raw():
                body.extend(chunk)
                if len(body) >= pause_at:
                    pause_at += 4 << 20
                    await asyncio.sleep(0.2)
    assert time.monotonic() - started > 1.0
    assert bytes(body) == data


async def test_download_url_from_artifact_get_resolves_over_https(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        answer = await http.post(
            "/api/v1/tools/artifact_get",
            json={"artifact_uri": f"grenslan://artifacts/{artifact_id}", "delivery": "download"},
            headers=headers("owner"),
        )
        assert answer.status_code == 200, answer.text
        url = answer.json()["result"]["download_url"]
        assert url == f"https://localhost:{service.port}/api/v1/artifacts/{artifact_id}"
        fetched = await http.get(url, headers=headers("owner"))
    assert fetched.status_code == 200
    assert fetched.content == PDF


@pytest.fixture
def harmless_sigterm() -> Iterator[None]:
    """SIGTERM must never reach the test process's default handler, whatever the service does with it."""
    previous = signal.signal(signal.SIGTERM, lambda _signal, _frame: None)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@pytest.mark.usefixtures("harmless_sigterm")
async def test_a_drain_while_a_get_is_verifying_answers_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        get = asyncio.create_task(http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner")))
        await until(held.measuring.is_set)
        os.kill(os.getpid(), signal.SIGTERM)
        await until(service.draining)
        held.resume.set()
        response = await asyncio.wait_for(get, 10)
        await asyncio.wait_for(service.stopped(), 10)
    assert response.status_code == 503
    assert "www-authenticate" not in response.headers
    assert issue_codes(response) == ["provider_unavailable"]
    assert PDF not in response.content


@pytest.mark.gate("R-G19")
async def test_revocation_during_hashing_is_answered_before_any_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path)
    twin = credential("app-x", name="twin")
    async with service.running() as http:
        await reload(service, http, {**CREDENTIALS, "twin": twin}, "twin")
        artifact_id = await publish(service, "owner", PDF)
        get = asyncio.create_task(http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner")))
        await until(held.measuring.is_set)
        # The reader's credential is revoked; the twin keeps the artifact reachable, so it is not deleted.
        await reload(service, http, {"twin": twin}, "twin")
        held.resume.set()
        response = await asyncio.wait_for(get, 10)
    assert response.status_code == 401
    assert "www-authenticate" in response.headers
    assert PDF not in response.content
    assert "repr-digest" not in response.headers


@pytest.mark.gate("R-G19")
async def test_revocation_of_the_caller_during_inline_hashing_returns_no_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "inline text that a revoked caller never receives"
    held = hold_measure(monkeypatch)
    # A delivery would end the artifact's life at once.
    service = deployment(tmp_path, cache={"artifact_retain_after_delivery_ms": 0})
    twin = credential("app-x", name="twin")
    async with service.running() as http:
        await reload(service, http, {**CREDENTIALS, "twin": twin}, "twin")
        artifact_id = await publish(service, "owner", text.encode(), media_type="text/plain")
        arguments = {"artifact_uri": "grenslan://artifacts/" + artifact_id, "delivery": "inline"}
        call = asyncio.create_task(http.post("/api/v1/tools/artifact_get", json=arguments, headers=headers("owner")))
        await until(held.measuring.is_set)
        # The caller's credential is revoked; the twin keeps the artifact reachable, so it is not deleted.
        await reload(service, http, {"twin": twin}, "twin")
        held.resume.set()
        response = await asyncio.wait_for(call, 10)
        assert service.artifacts is not None
        described = service.artifacts.describe(context_of("owner"), artifact_id).artifact
        # The same call by a credential that is still authorized returns the text inline.
        control = await http.post("/api/v1/tools/artifact_get", json=arguments, headers=headers("twin"))
    assert response.status_code == 401
    assert "www-authenticate" in response.headers
    assert text not in response.text
    # The revoked call was not counted as a delivery.
    assert described is not None
    assert described["availability"] == "available"
    assert control.status_code == 200
    assert control.json()["result"]["content"][0]["text"] == text


@pytest.mark.gate("R-G19")
async def test_revocation_of_the_caller_during_hashing_of_an_over_limit_artifact_returns_no_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Text that is not UTF-8: within the limit by its recorded size, so it is verified, but its base64 is not.
    data = b"\xff" * 900
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path, limits={"max_output_bytes": 1000})
    twin = credential("app-x", name="twin")
    async with service.running() as http:
        await reload(service, http, {**CREDENTIALS, "twin": twin}, "twin")
        artifact_id = await publish(service, "owner", data, media_type="text/plain")
        arguments = {"artifact_uri": "grenslan://artifacts/" + artifact_id, "delivery": "inline"}
        call = asyncio.create_task(http.post("/api/v1/tools/artifact_get", json=arguments, headers=headers("owner")))
        await until(held.measuring.is_set)
        # The caller's credential is revoked; the twin keeps the artifact reachable, so it is not deleted.
        await reload(service, http, {"twin": twin}, "twin")
        held.resume.set()
        response = await asyncio.wait_for(call, 10)
        # The same call by a credential that is still authorized gets the over-limit answer with the descriptor.
        control = await http.post("/api/v1/tools/artifact_get", json=arguments, headers=headers("twin"))
    assert response.status_code == 401
    assert "www-authenticate" in response.headers
    assert artifact_id not in response.text
    assert control.status_code == 200
    assert control.json()["status"] == "partial"
    assert control.json()["result"]["artifact"]["artifact_id"] == artifact_id


@pytest.mark.gate("R-G19")
async def test_an_artifact_that_expires_during_hashing_is_answered_as_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path, cache={"artifact_lifetime_ms": 3000})
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        get = asyncio.create_task(http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner")))
        await until(held.measuring.is_set)
        # Past its life, but not yet past the time its expired record is remembered.
        assert service.artifacts is not None
        await until(has_expired(service.artifacts, context_of("owner"), artifact_id))
        held.resume.set()
        response = await asyncio.wait_for(get, 10)
    assert response.status_code == 410
    assert issue_codes(response) == ["artifact_expired"]
    assert PDF not in response.content


# Release


async def release(http: httpx2.AsyncClient, artifact_id: str, name: str = "owner") -> httpx2.Response:
    response = await http.post(
        "/api/v1/tools/artifact_release",
        json={"artifact_uri": f"grenslan://artifacts/{artifact_id}"},
        headers=headers(name),
    )
    assert REGISTRY.output_errors("artifact_release", response.json()) == []
    return response


def answer_without_request_id(response: httpx2.Response) -> str:
    return json.dumps({key: value for key, value in response.json().items() if key != "request_id"}, sort_keys=True)


@pytest.mark.gate("R-G11")
@pytest.mark.gate("R-G19")
async def test_rest_release_is_owner_only_and_hides_the_artifact_on_every_path(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    unknown = "art_" + "A" * 43
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        others = [await release(http, artifact_id, name) for name in ("other-user", "other-app")]
        others.append(await release(http, unknown))
        forbidden = [await release(http, candidate, "no-get") for candidate in (artifact_id, unknown)]
        still = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))

        released = await release(http, artifact_id)
        again = await release(http, artifact_id)
        download = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))
        unknown_download = await http.get(f"/api/v1/artifacts/{unknown}", headers=headers("owner"))
        tool = await http.post(
            "/api/v1/tools/artifact_get",
            json={"artifact_uri": f"grenslan://artifacts/{artifact_id}"},
            headers=headers("owner"),
        )
        unknown_tool = await http.post(
            "/api/v1/tools/artifact_get",
            json={"artifact_uri": f"grenslan://artifacts/{unknown}"},
            headers=headers("owner"),
        )
    assert [answer.status_code for answer in others] == [404, 404, 404]
    assert len({answer_without_request_id(answer) for answer in others}) == 1
    assert issue_codes(others[0]) == ["not_found"]
    assert [answer.status_code for answer in forbidden] == [403, 403]
    assert answer_without_request_id(forbidden[0]) == answer_without_request_id(forbidden[1])
    assert issue_codes(forbidden[0]) == ["unauthorized"]
    assert still.status_code == 200
    assert still.content == PDF

    for answer in (released, again):
        assert answer.status_code == 200
        assert answer.json()["status"] == "completed"
        assert answer.json()["result"] == {"artifact_uri": f"grenslan://artifacts/{artifact_id}", "state": "released"}
    assert download.status_code == 404
    assert answer_without_request_id(download) == answer_without_request_id(unknown_download)
    assert tool.status_code == 404
    assert answer_without_request_id(tool) == answer_without_request_id(unknown_tool)
    assert not list(Path(tempfile.gettempdir()).glob(f"grenslan-artifacts-{os.getpid()}-*/*"))


@pytest.mark.gate("R-G19")
@pytest.mark.gate("R-G22")
async def test_release_during_an_https_download_lets_it_finish(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    data = os.urandom(LARGE)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", data)
        url = f"/api/v1/artifacts/{artifact_id}"
        async with http.stream("GET", url, headers=headers("owner")) as response:
            assert response.status_code == 200
            chunks = response.aiter_bytes()
            body = bytearray(await chunks.__anext__())
            released = await release(http, artifact_id)
            after = await http.get(url, headers=headers("owner"))
            # The transfer in progress still holds its file and its bytes.
            assert len(list(Path(tempfile.gettempdir()).glob(f"grenslan-artifacts-{os.getpid()}-*/*"))) == 1
            async for chunk in chunks:
                body.extend(chunk)
        # The file goes when the server's read ends, which may be just after the client has every byte.
        for _ in range(200):
            retained = list(Path(tempfile.gettempdir()).glob(f"grenslan-artifacts-{os.getpid()}-*/*"))
            if not retained:
                break
            await asyncio.sleep(0.01)
    assert released.status_code == 200
    assert released.json()["result"]["state"] == "released"
    assert after.status_code == 404
    assert bytes(body) == data
    assert retained == []


@pytest.mark.gate("R-G11")
async def test_release_without_artifact_get_permission_still_releases_own_artifact(tmp_path: Path) -> None:
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        refused = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("release-only"))
        released = await release(http, artifact_id, "release-only")
        after = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))
    assert refused.status_code == 403
    assert released.status_code == 200
    assert released.json()["result"]["state"] == "released"
    assert after.status_code == 404


@pytest.mark.gate("R-G19")
async def test_release_during_hashing_still_sends_the_verified_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = hold_measure(monkeypatch)
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        url = f"/api/v1/artifacts/{artifact_id}"
        get = asyncio.create_task(http.get(url, headers=headers("owner")))
        await until(held.measuring.is_set)
        released = await release(http, artifact_id)
        held.resume.set()
        response = await asyncio.wait_for(get, 10)
        later = await http.get(url, headers=headers("owner"))
        unknown = await http.get("/api/v1/artifacts/art_" + "A" * 43, headers=headers("owner"))
    assert released.status_code == 200
    assert response.status_code == 200
    assert response.content == PDF
    assert later.status_code == 404
    assert answer_without_request_id(later) == answer_without_request_id(unknown)


async def plaintext_answer(port: int, request: bytes) -> bytes:
    """Everything the service sends back to ``request`` written without TLS to its port."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    await writer.drain()
    received = b""
    with contextlib.suppress(TimeoutError, ConnectionError):
        while chunk := await asyncio.wait_for(reader.read(65536), 5):
            received += chunk
    writer.close()
    return received


@pytest.mark.gate("I-G05")
async def test_the_artifact_route_is_not_served_over_plaintext_http(tmp_path: Path) -> None:
    """A GET of a retained artifact sent without TLS gets no status line, headers or bytes of it (T-499, T-500)."""
    service = deployment(tmp_path)
    async with service.running() as http:
        artifact_id = await publish(service, "owner", PDF)
        request = (
            f"GET /api/v1/artifacts/{artifact_id} HTTP/1.1\r\nHost: localhost:{service.port}\r\n"
            f"Authorization: Bearer {token('owner')}\r\nConnection: close\r\n\r\n"
        ).encode()
        answer = await plaintext_answer(service.port, request)
        served = await http.get(f"/api/v1/artifacts/{artifact_id}", headers=headers("owner"))
    assert not answer.startswith(b"HTTP/")
    assert PDF[:64] not in answer
    assert b"repr-digest" not in answer.lower()
    assert served.status_code == 200
    assert served.content == PDF
