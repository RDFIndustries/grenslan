"""An agent runtime's Grenslan client: each artifact reaches the agent that asked for it.

This sample is for an agent runtime that makes tool calls on behalf of its
agents and sees each result before the model does. For every call it sends the
calling agent's identity in the ``Grenslan-User-Id``, ``Grenslan-Agent-Id`` and
``Grenslan-Instance-Id`` headers, so every artifact the call produces belongs to
that agent alone. It then fetches each artifact over HTTPS, verifies the bytes,
hands them to the application's own storage and releases the artifact, and gives
the model the application's references instead of ``grenslan://`` URIs.

When a site needs the user to log in, the runtime asks the user for the login
and supplies it with ``add_login``, over Grenslan's REST login route. The model
gets only the login ID, which it names in a ``fill_login`` action; it never
sees the username or password, and no tool result carries them.

It imports nothing from Grenslan: everything it does goes through Grenslan's
public HTTPS interfaces, as any independent consumer's would.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import dataclasses
import hashlib
import json
import os
import ssl
import sys
import tempfile
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

MCP_PROTOCOL_VERSION = "2026-07-28"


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
        except ValueError:  # binascii.Error is a ValueError
            return None
        return digest if len(digest) == hashlib.sha256().digest_size else None
    return None


LOGIN_ROUTE = "/api/v1/browser/sessions/{session}/logins"
"""Grenslan's REST route for a user's login; it is not an MCP tool, so a model can neither call nor read it."""


class LoginRefused(Exception):
    """Grenslan did not accept a login. The message names the HTTP status and issue codes, never the login."""

    def __init__(self, status: int, codes: tuple[str, ...]) -> None:
        super().__init__(f"the login was refused: HTTP {status} {', '.join(codes) or 'without issues'}")
        self.status = status
        self.codes = codes


async def post_login(
    http: httpx2.AsyncClient, base_url: str, session_id: str, origin: str, username: str, password: str
) -> str:
    """Supply a user's login for ``session_id`` over REST and return its login ID.

    ``http`` carries the credential, which needs the ``browser_authenticate``
    permission, and the identity of the session's owner. The login is sent only
    in the request body over TLS; nothing here logs it or puts it in an error.
    """
    url = base_url + LOGIN_ROUTE.format(session=urllib.parse.quote(session_id, safe=""))
    response = await http.post(url, json={"origin": origin, "username": username, "password": password})
    if response.status_code != 201:
        try:
            issues = response.json().get("issues") or []
        except ValueError:
            issues = []
        codes = tuple(str(issue.get("code")) for issue in issues if isinstance(issue, dict))
        raise LoginRefused(response.status_code, codes)
    return str(response.json()["login_id"])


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


class SaveHook(Protocol):
    """The application's storage. It receives a verified file and the artifact's descriptor.

    It returns the application's own reference for the saved copy (a file
    name, a database key). It may move or copy the file; any file left in
    the work directory is deleted afterwards. Raising means the bytes were not
    saved, and the artifact is then kept for a retry.
    """

    async def __call__(self, path: Path, artifact: Mapping[str, Any]) -> str: ...


@dataclass(frozen=True)
class Saved:
    """An artifact now in the application's storage.

    ``released`` is false when the release call failed after the save; Grenslan
    then keeps the artifact until it expires, and the saved copy is unaffected.
    """

    reference: str
    media_type: str
    size: int
    sha256: str
    released: bool


@dataclass(frozen=True)
class NotSaved:
    """An artifact that could not be saved.

    ``retryable`` is true while Grenslan still holds the artifact for this
    agent; ``collect`` can then be called again with the same descriptor.
    """

    uri: str
    reason: str
    retryable: bool


@dataclass(frozen=True)
class ModelResult:
    """What the runtime gives its model for one tool call.

    ``envelope`` is Grenslan's result envelope without its ``artifacts``; the
    model learns about the artifacts only through ``saved`` and ``not_saved``.
    """

    envelope: dict[str, Any]
    saved: tuple[Saved, ...]
    not_saved: tuple[NotSaved, ...]

    def for_model(self) -> str:
        """The result as text for the model's context."""
        return json.dumps(
            {
                "envelope": self.envelope,
                "saved": [dataclasses.asdict(item) for item in self.saved],
                "not_saved": [dataclasses.asdict(item) for item in self.not_saved],
            },
            ensure_ascii=False,
        )


class ArtifactHandler:
    """Makes tool calls for one agent and moves every artifact they produce into the application's storage.

    One handler serves one identity. Use one per agent instance, so each
    agent's artifacts are fetched with the identity they belong to.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        ca_file: Path,
        identity: Identity,
        save: SaveHook,
        work_dir: Path,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._ca_file = ca_file
        self._identity = identity
        self._save = save
        self._work_dir = work_dir
        self._http: httpx2.AsyncClient | None = None
        self._mcp: Client | None = None
        self._stack = contextlib.AsyncExitStack()

    async def __aenter__(self) -> ArtifactHandler:
        headers = {"Authorization": f"Bearer {self._token}", **self._identity.headers()}
        http = httpx2.AsyncClient(verify=tls_context(self._ca_file), trust_env=False, headers=headers, timeout=60)
        self._http = await self._stack.enter_async_context(http)
        transport = streamable_http_client(f"{self._base_url}/mcp", http_client=http, terminate_on_close=False)
        self._mcp = await self._stack.enter_async_context(Client(transport, mode=MCP_PROTOCOL_VERSION))
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._stack.__aexit__(exc_type, exc, traceback)
        self._http = None
        self._mcp = None

    async def tool(self, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Call a tool over MCP as this handler's agent; Grenslan's result envelope, unchanged."""
        if self._mcp is None:
            raise RuntimeError("use the handler as an async context manager")
        result = await self._mcp.call_tool(tool, dict(arguments))
        if result.structured_content is None:
            raise RuntimeError(f"{tool}: the MCP result carries no result envelope")
        return dict(result.structured_content)

    async def call_tool(self, tool: str, arguments: Mapping[str, Any]) -> ModelResult:
        """Call a tool, then save and release every artifact it returned; what the model is given."""
        envelope = copy.deepcopy(await self.tool(tool, arguments))
        result = envelope.get("result")
        artifacts = result.pop("artifacts", []) if isinstance(result, dict) else []
        saved: list[Saved] = []
        not_saved: list[NotSaved] = []
        for artifact in artifacts:
            outcome = await self.collect(artifact)
            if isinstance(outcome, Saved):
                saved.append(outcome)
            else:
                not_saved.append(outcome)
        return ModelResult(envelope, tuple(saved), tuple(not_saved))

    async def add_login(self, session_id: str, origin: str, username: str, password: str) -> str:
        """Supply the user's login for one of this agent's browser sessions; the login ID to give the model.

        Never pass the username or password through the model: ask the user for them in the application's own
        interface. Raises ``LoginRefused`` when Grenslan does not accept the login.
        """
        if self._http is None:
            raise RuntimeError("use the handler as an async context manager")
        return await post_login(self._http, self._base_url, session_id, origin, username, password)

    async def collect(self, artifact: Mapping[str, Any]) -> Saved | NotSaved:
        """Fetch one artifact, verify it, save it and release it.

        The artifact is released only after ``save`` returned. A failed
        download or save leaves it in Grenslan, so it can be collected again
        while it is still available. A release that fails after a successful
        save leaves the artifact until it expires; the saved copy is unaffected.
        """
        if self._http is None:
            raise RuntimeError("use the handler as an async context manager")
        uri = str(artifact["uri"])
        try:
            answer = await self.tool("artifact_get", {"artifact_uri": uri, "delivery": "download"})
        except Exception as error:  # noqa: BLE001 - one artifact that cannot be looked up does not stop the others
            return NotSaved(uri, f"the artifact could not be fetched: {type(error).__name__}", retryable=False)
        if answer.get("status") != "completed":
            return NotSaved(uri, _issue_text(answer), retryable=False)
        try:
            path = await download_verified(
                self._http, answer["result"]["download_url"], {}, str(artifact["sha256"]), self._work_dir
            )
        except DownloadRefused as refused:
            return NotSaved(uri, refused.reason, await self._still_available(uri))
        try:
            reference = await self._save(path, artifact)
        except Exception as error:  # noqa: BLE001 - any storage failure leaves the artifact for a retry
            return NotSaved(uri, f"the application could not save it: {error}", await self._still_available(uri))
        finally:
            path.unlink(missing_ok=True)
        try:
            await self.tool("artifact_release", {"artifact_uri": uri})
            released = True
        except Exception:  # noqa: BLE001 - the copy is saved; the artifact then lives until it expires
            released = False
        size, sha256 = int(artifact["size_bytes"]), str(artifact["sha256"])
        return Saved(reference, str(artifact["media_type"]), size, sha256, released)

    async def _still_available(self, uri: str) -> bool:
        try:
            answer = await self.tool("artifact_get", {"artifact_uri": uri})
        except Exception:  # noqa: BLE001 - unknown is reported as not retryable
            return False
        result = answer.get("result") or {}
        return answer.get("status") == "completed" and result.get("artifact", {}).get("availability") == "available"


def _issue_text(envelope: Mapping[str, Any]) -> str:
    issues = envelope.get("issues") or []
    return "; ".join(f"{issue.get('code')}: {issue.get('message')}" for issue in issues) or "no artifact was returned"


async def _main(url: str) -> int:
    saved_dir = Path("saved")
    saved_dir.mkdir(exist_ok=True)

    async def save(path: Path, artifact: Mapping[str, Any]) -> str:
        suffix = {"text/html": ".html", "image/png": ".png"}.get(str(artifact["media_type"]), ".bin")
        target = saved_dir / (str(artifact["sha256"])[:16] + suffix)
        target.write_bytes(path.read_bytes())
        return str(target)

    identity = Identity("example-user", "example-agent", f"run-{os.getpid()}")
    with tempfile.TemporaryDirectory() as work:
        async with ArtifactHandler(
            os.environ["GRENSLAN_URL"],
            os.environ["GRENSLAN_TOKEN"],
            Path(os.environ["GRENSLAN_CA_FILE"]),
            identity,
            save,
            Path(work),
        ) as runtime:
            created = await runtime.tool("browser_session_create", {})
            session = created["result"]["session"]["browser_session_id"]
            try:
                await runtime.tool("browser_navigate", {"browser_session_id": session, "url": url})
                observed = await runtime.call_tool(
                    "browser_observe", {"browser_session_id": session, "include": ["text", "dom", "screenshot"]}
                )
            finally:
                await runtime.tool("browser_session_close", {"browser_session_id": session})
    print(observed.for_model())
    return 0 if not observed.not_saved else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1])))
