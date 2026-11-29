"""Shared helpers for outbound boundary tests (PRP-002 §4, §7).

A boundary test sends one request through the real ``OutboundClient`` and
reports the outcome as a short string: ``"ok:<status>"`` when a response
arrived, or the ``OutboundError`` kind when it did not. Whether a forbidden
destination was actually contacted is judged separately, by a sentinel.
"""

from __future__ import annotations

from typing import Any

from grenslan.network.client import Credential, OutboundClient, OutboundError
from grenslan.network.policy import NetworkPolicy

PUBLIC_ADDRESS = "9.9.9.9"
PUBLIC_ADDRESS_V6 = "2620:fe::9"


def policy(*destinations: dict[str, Any], public_web: bool = False, allow_outbound_http: bool = False) -> NetworkPolicy:
    return NetworkPolicy.from_scope(
        {"destinations": list(destinations), "public_web": public_web, "allow_outbound_http": allow_outbound_http}
    )


def destination(host: str, port: int, scheme: str = "https", *, private: bool = False) -> dict[str, Any]:
    return {"scheme": scheme, "host": host, "port": port, "allow_private_address": private}


async def attempt(
    client: OutboundClient, url: str, *, timeout: float = 5.0, credential: Credential | None = None
) -> str:
    """``"ok:<status>"`` for a response, otherwise the failure kind."""
    try:
        response = await client.request("GET", url, timeout=timeout, credential=credential)
    except OutboundError as error:
        return error.kind
    return f"ok:{response.status}"
