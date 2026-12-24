"""HTTP to an operator-approved model endpoint, through outbound enforcement (PC-048, PC-051).

The credential, when configured, is attached only to requests for the
endpoint's own origin, and redirects are never followed, so it cannot reach
another destination. A private CA, when configured, alone verifies the
endpoint; verification is never turned off. A reply larger than the instance's
``max_output_bytes`` is refused as it arrives.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from grenslan.config.secrets import SecretUnavailable
from grenslan.network.backend import Resolver
from grenslan.network.client import Credential, OutboundClient, outbound_ssl_context
from grenslan.network.errors import OutboundError
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import Issue, IssueCode

JSON_HEADERS = (("Content-Type", "application/json"), ("Accept", "application/json"))


class ModelFailure(Exception):
    """A request to the model endpoint that produced no usable reply, as the issue to report."""

    def __init__(self, code: IssueCode, message: str, *, retryable: bool = False, retry_after_ms: int | None = None):
        super().__init__(message)
        self.issue = Issue(code=code, message=message, retryable=retryable, retry_after_ms=retry_after_ms)


class ModelTransport:
    def __init__(
        self,
        endpoint: str,
        policy: NetworkPolicy,
        *,
        timeout: float,
        max_bytes: int,
        resolver: Resolver,
        health_path: str,
        credential: Callable[[], str] | None = None,
        private_ca: Callable[[], str] | None = None,
    ) -> None:
        self._base = endpoint.rstrip("/")
        self._policy = policy
        self._timeout = timeout
        self._max_bytes = max_bytes
        self._resolver = resolver
        self._health_path = health_path
        self._read_credential = credential
        self._read_ca = private_ca
        self._credential: Credential | None = None
        self._client: OutboundClient | None = None

    async def start(self) -> None:
        """Read the credential and CA and open the client; raises ``ModelFailure`` when a secret cannot be read."""
        try:
            token = self._read_credential() if self._read_credential is not None else None
            ca = self._read_ca() if self._read_ca is not None else None
        except SecretUnavailable as error:
            raise ModelFailure("provider_unavailable", f"the provider's credential: {error}") from None
        await self.stop()  # a start after an earlier one replaces its client
        if token is not None:
            parts = urlsplit(self._base)
            self._credential = Credential(f"{parts.scheme}://{parts.netloc}", (("Authorization", f"Bearer {token}"),))
        self._client = OutboundClient(
            self._policy,
            resolver=self._resolver,
            ssl_context=outbound_ssl_context(ca_data=ca),
            max_redirects=0,
            max_response_bytes=self._max_bytes,
        )

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._credential = None

    def _require(self) -> OutboundClient:
        if self._client is None:
            raise ModelFailure("provider_unavailable", "the provider is not initialized", retryable=True)
        return self._client

    async def healthy(self) -> bool:
        try:
            response = await self._require().request(
                "GET", f"{self._base}{self._health_path}", timeout=self._timeout, credential=self._credential
            )
        except OutboundError, ModelFailure:
            return False
        return response.status == 200

    async def post_json(self, path: str, body: Mapping[str, Any], *, timeout: float) -> Mapping[str, Any]:
        """Send ``body`` and return the reply's JSON object, or raise ``ModelFailure`` saying why there is none.

        A reply is not a download: it is bounded by the instance's ``max_output_bytes``, not the request's
        download budget.
        """
        try:
            response = await self._require().request(
                "POST",
                f"{self._base}{path}",
                headers=JSON_HEADERS,
                body=json.dumps(body).encode(),
                timeout=min(timeout, self._timeout),
                credential=self._credential,
            )
        except OutboundError as error:
            raise _outbound_failure(error, self._max_bytes) from error
        if response.status == 429:
            after = response.header("Retry-After")
            delay = int(after) * 1000 if after is not None and after.isdigit() else None
            raise ModelFailure(
                "rate_limited", "the model endpoint is rate limiting", retryable=True, retry_after_ms=delay
            )
        if response.status in (401, 403):
            raise ModelFailure("access_restricted", f"the model endpoint refused the request ({response.status})")
        if response.status >= 500:
            raise ModelFailure(
                "provider_unavailable", f"the model endpoint answered with status {response.status}", retryable=True
            )
        if response.status != 200:
            raise ModelFailure("provider_unavailable", f"the model endpoint answered with status {response.status}")
        try:
            data = json.loads(response.body)
        except UnicodeDecodeError, json.JSONDecodeError:
            raise ModelFailure("extraction_failed", "the model endpoint's reply is not JSON") from None
        if not isinstance(data, dict):
            raise ModelFailure("extraction_failed", "the model endpoint's reply is not a JSON object")
        return data


def _outbound_failure(error: OutboundError, max_bytes: int) -> ModelFailure:
    if error.kind == "denied":
        return ModelFailure("access_restricted", "the model endpoint is not an approved destination")
    if error.kind == "timeout":
        return ModelFailure("timeout", "the model did not answer in time", retryable=True)
    if error.kind == "too_large":
        return ModelFailure("resource_limit", f"the model's reply exceeds {max_bytes} bytes")
    if error.kind == "redirect_limit":
        return ModelFailure(
            "provider_unavailable", "the model endpoint redirected the request; redirects are not followed"
        )
    if error.kind == "tls":
        return ModelFailure("network_error", "TLS verification of the model endpoint failed")
    return ModelFailure("network_error", f"the model endpoint could not be reached ({error.kind})", retryable=True)
