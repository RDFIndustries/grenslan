"""A model endpoint is reached only within its instance's network scope (T-426, PC-048).

An endpoint at a loopback, private, link-local or metadata address is refused unless its scope's destination
allows private addresses; a sentinel on the address sees no contact.
"""

from __future__ import annotations

from typing import Any

import anyio
import pytest
from netns_fixtures import run_in_namespace
from network_fixtures import sentinel

from grenslan.intelligence.transport import ModelFailure, ModelTransport
from grenslan.network.backend import system_resolver
from grenslan.network.policy import NetworkPolicy

pytestmark = pytest.mark.gate("I-G02")


def _scope(host: str, *, allow_private: bool) -> NetworkPolicy:
    destination: dict[str, Any] = {"scheme": "https", "host": host, "port": 443}
    if allow_private:
        destination["allow_private_address"] = True
    return NetworkPolicy.from_scope({"public_web": False, "allow_outbound_http": False, "destinations": [destination]})


async def _post(endpoint: str, policy: NetworkPolicy) -> str:
    transport = ModelTransport(
        endpoint, policy, timeout=3, max_bytes=100_000, resolver=system_resolver, health_path="/health"
    )
    await transport.start()
    try:
        await transport.post_json("/chat", {"prompt": "x"}, timeout=3)
    except ModelFailure as failure:
        return f"{failure.issue.code}: {failure.issue.message}"
    finally:
        await transport.stop()
    return "answered"


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("127.0.0.1", "127.0.0.1"),
        ("169.254.169.254", "169.254.169.254"),
        ("10.0.0.5", "10.0.0.5"),
        ("[::ffff:127.0.0.1]", "127.0.0.1"),
    ],
)
def test_a_model_endpoint_at_a_private_address_needs_the_scope_to_allow_it(host: str, address: str) -> None:
    def body() -> tuple[str, int]:
        with sentinel((address,), port=443) as watch:
            outcome = anyio.run(_post, f"https://{host}/v1", _scope(host.strip("[]"), allow_private=False))
            watch.assert_untouched()
            return outcome, len(watch.contacts)

    outcome, contacts = run_in_namespace([address], body)
    assert contacts == 0
    assert outcome == "access_restricted: the model endpoint is not an approved destination"


def test_the_same_endpoint_is_contacted_when_the_scope_allows_private_addresses() -> None:
    """Control: the refusal above is the scope's, not an endpoint that cannot be reached."""

    def body() -> tuple[str, int]:
        with sentinel(("127.0.0.1",), port=443) as watch:
            outcome = anyio.run(_post, "https://127.0.0.1/v1", _scope("127.0.0.1", allow_private=True))
            return outcome, len(watch.contacts)

    outcome, contacts = run_in_namespace(["127.0.0.1"], body)
    assert contacts >= 1
    assert outcome != "answered"
