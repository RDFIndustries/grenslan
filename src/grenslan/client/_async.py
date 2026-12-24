"""The asynchronous client."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from types import TracebackType
from typing import IO, Any

import anyio
import httpx2

from grenslan.client import _core
from grenslan.client._core import Outcome, Profile


class AsyncClient:
    """Grenslan's public REST interface over verified HTTPS, as coroutines."""

    def __init__(self, profile: Profile, *, timeout: float = 600.0) -> None:
        self.profile = profile
        self._http = httpx2.AsyncClient(
            verify=_core.tls_context(profile),
            follow_redirects=False,
            trust_env=False,
            timeout=httpx2.Timeout(timeout, connect=30.0),
            headers=profile.headers(),
        )

    @classmethod
    def from_profile(cls, name: str | None = None, *, timeout: float = 600.0, **overrides: Any) -> AsyncClient:
        return cls(Profile.load(name, **overrides), timeout=timeout)

    async def __aenter__(self) -> AsyncClient:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def call(
        self,
        tool: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        mode: str | None = None,
        timeout_ms: int | None = None,
    ) -> Outcome:
        """One tool call; the outcome is the envelope the service answered."""
        url = self.profile.base + _core.TOOL_PATH + _core.check_tool_name(tool)
        body = _core.tool_body(arguments or {}, mode, timeout_ms)
        response = await self._send("POST", url, content=body, headers={"Content-Type": "application/json"})
        return _core.outcome_of(response.status_code, response.headers.get("content-type"), response.content)

    async def wait(
        self, operation: Outcome | str, *, poll_interval: float = 1.0, timeout: float | None = None
    ) -> Outcome:
        """Poll an asynchronous operation until it ends, then return its results."""
        operation_id = _operation_id(operation)
        with anyio.fail_after(timeout):
            while True:
                status = (await self.call("operation_status", {"operation_id": operation_id})).raise_for_failure()
                state = ((status.result or {}).get("operation") or status.operation or {}).get("state")
                if state not in _core.RUNNING_STATES:
                    return await self.call("operation_results", {"operation_id": operation_id})
                await anyio.sleep(poll_interval)

    async def cancel(self, operation_id: str) -> Outcome:
        return await self.call("operation_cancel", {"operation_id": operation_id})

    async def upload(self, source: Path | str | bytes | IO[bytes], *, file_name: str | None = None) -> Outcome:
        """Upload one file; the outcome's ``artifact`` is the stored artifact."""
        if isinstance(source, (str, Path)):
            path = Path(source)
            content: Any = _file_chunks(path)
            file_name = file_name or path.name
        elif isinstance(source, bytes):
            content = source
        else:
            content = _stream_chunks(source)
        response = await self._send(
            "POST",
            self.profile.base + _core.UPLOAD_PATH,
            content=content,
            headers=_core.upload_headers(self.profile, file_name),
        )
        return _core.outcome_of(response.status_code, response.headers.get("content-type"), response.content)

    async def download(self, artifact_uri: str, destination: Path | str, *, overwrite: bool = False) -> Path:
        """Stream an artifact into ``destination`` and keep it only when its length and digests match."""
        destination = Path(destination)
        url, sha256 = _core.download_url_for(
            self.profile, await self.call("artifact_get", {"artifact_uri": artifact_uri, "delivery": "download"})
        )
        descriptor, temporary = _core.temporary_beside(destination, overwrite)
        try:
            with os.fdopen(descriptor, "wb") as file:
                try:
                    async with self._http.stream("GET", url) as response:
                        if response.status_code != 200:
                            await response.aread()
                            _core.outcome_of(
                                response.status_code, response.headers.get("content-type"), response.content
                            )
                        verifier = _core.Verifier(response.status_code, response.headers, sha256)
                        async for chunk in response.aiter_bytes():
                            verifier.update(chunk)
                            file.write(chunk)
                except httpx2.HTTPError as error:
                    raise _core.TransportError(f"the download failed: {type(error).__name__}") from error
            verifier.check()
            os.replace(temporary, destination)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return destination

    async def release(self, artifact_uri: str) -> Outcome:
        return await self.call("artifact_release", {"artifact_uri": artifact_uri})

    async def _send(self, method: str, url: str, **options: Any) -> httpx2.Response:
        try:
            return await self._http.request(method, url, **options)
        except httpx2.ConnectError as error:
            raise _core.TransportError(_connect_failure(error)) from error
        except httpx2.HTTPError as error:
            raise _core.TransportError(f"the request failed: {type(error).__name__}") from error


def _operation_id(operation: Outcome | str) -> str:
    if isinstance(operation, str):
        return operation
    if operation.operation is None:
        raise ValueError(f"the outcome has no operation (status {operation.status})")
    return str(operation.operation["operation_id"])


def _connect_failure(error: BaseException) -> str:
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, OSError) and "CERTIFICATE_VERIFY_FAILED" in str(cause):
            return "the server's certificate was not verified; check the profile's ca_file"
        cause = cause.__cause__ or cause.__context__
    return f"cannot connect: {error}"


async def _file_chunks(path: Path) -> AsyncIterator[bytes]:
    async with await anyio.open_file(path, "rb") as file:
        while chunk := await file.read(65536):
            yield chunk


async def _stream_chunks(stream: IO[bytes]) -> AsyncIterator[bytes]:
    while chunk := await anyio.to_thread.run_sync(stream.read, 65536):
        yield chunk
