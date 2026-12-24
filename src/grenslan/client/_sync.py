"""The synchronous client."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import TracebackType
from typing import IO, Any

import httpx2

from grenslan.client import _core
from grenslan.client._async import _connect_failure, _operation_id
from grenslan.client._core import Outcome, Profile


class Client:
    """Grenslan's public REST interface over verified HTTPS."""

    def __init__(self, profile: Profile, *, timeout: float = 600.0) -> None:
        self.profile = profile
        self._http = httpx2.Client(
            verify=_core.tls_context(profile),
            follow_redirects=False,
            trust_env=False,
            timeout=httpx2.Timeout(timeout, connect=30.0),
            headers=profile.headers(),
        )

    @classmethod
    def from_profile(cls, name: str | None = None, *, timeout: float = 600.0, **overrides: Any) -> Client:
        return cls(Profile.load(name, **overrides), timeout=timeout)

    def __enter__(self) -> Client:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def call(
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
        response = self._send("POST", url, content=body, headers={"Content-Type": "application/json"})
        return _core.outcome_of(response.status_code, response.headers.get("content-type"), response.content)

    def wait(self, operation: Outcome | str, *, poll_interval: float = 1.0, timeout: float | None = None) -> Outcome:
        """Poll an asynchronous operation until it ends, then return its results."""
        operation_id = _operation_id(operation)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            status = self.call("operation_status", {"operation_id": operation_id}).raise_for_failure()
            state = ((status.result or {}).get("operation") or status.operation or {}).get("state")
            if state not in _core.RUNNING_STATES:
                return self.call("operation_results", {"operation_id": operation_id})
            if deadline is not None and time.monotonic() + poll_interval > deadline:
                raise TimeoutError(f"operation {operation_id} is still {state}")
            time.sleep(poll_interval)

    def cancel(self, operation_id: str) -> Outcome:
        return self.call("operation_cancel", {"operation_id": operation_id})

    def upload(self, source: Path | str | bytes | IO[bytes], *, file_name: str | None = None) -> Outcome:
        """Upload one file; the outcome's ``artifact`` is the stored artifact."""
        if isinstance(source, (str, Path)):
            path = Path(source)
            file_name = file_name or path.name
            with path.open("rb") as file:
                return self._upload(_chunks(file), file_name)
        if isinstance(source, bytes):
            return self._upload(source, file_name)
        return self._upload(_chunks(source), file_name)

    def download(self, artifact_uri: str, destination: Path | str, *, overwrite: bool = False) -> Path:
        """Stream an artifact into ``destination`` and keep it only when its length and digests match."""
        destination = Path(destination)
        url, sha256 = _core.download_url_for(
            self.profile, self.call("artifact_get", {"artifact_uri": artifact_uri, "delivery": "download"})
        )
        descriptor, temporary = _core.temporary_beside(destination, overwrite)
        try:
            with os.fdopen(descriptor, "wb") as file:
                try:
                    with self._http.stream("GET", url) as response:
                        if response.status_code != 200:
                            response.read()
                            _core.outcome_of(
                                response.status_code, response.headers.get("content-type"), response.content
                            )
                        verifier = _core.Verifier(response.status_code, response.headers, sha256)
                        for chunk in response.iter_bytes():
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

    def release(self, artifact_uri: str) -> Outcome:
        return self.call("artifact_release", {"artifact_uri": artifact_uri})

    def _upload(self, content: Any, file_name: str | None) -> Outcome:
        response = self._send(
            "POST",
            self.profile.base + _core.UPLOAD_PATH,
            content=content,
            headers=_core.upload_headers(self.profile, file_name),
        )
        return _core.outcome_of(response.status_code, response.headers.get("content-type"), response.content)

    def _send(self, method: str, url: str, **options: Any) -> httpx2.Response:
        try:
            return self._http.request(method, url, **options)
        except httpx2.ConnectError as error:
            raise _core.TransportError(_connect_failure(error)) from error
        except httpx2.HTTPError as error:
            raise _core.TransportError(f"the request failed: {type(error).__name__}") from error


def _chunks(stream: IO[bytes]) -> Iterator[bytes]:
    while chunk := stream.read(65536):
        yield chunk
