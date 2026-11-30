"""Execution gates that span components: shared provider rate limits and budgets that cannot grow (T-398, T-444)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from outbound_fixtures import fixture_server

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.search.web_search import WebSearchHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

from fixture_providers import FixtureBehaviour
from search_fixtures import d, searcher

pytestmark = [pytest.mark.integration, pytest.mark.gate("F-G11")]

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"


class EveryPath(dict[str, tuple[int, list[tuple[str, str]], bytes]]):
    """Fixture server routes that give every path the same answer."""

    def __init__(self, answer: tuple[int, list[tuple[str, str]], bytes]) -> None:
        super().__init__()
        self.answer = answer

    def get(self, key: str, default: Any = None) -> tuple[int, list[tuple[str, str]], bytes]:
        return self.answer


def openalex_at(port: int) -> dict[str, Any]:
    data = read_config_data(SAMPLE)
    data["providers"] = {"openalex": {**data["providers"]["openalex"], "enabled": True}}
    data["providers"]["openalex"]["endpoint"] = {"url": f"http://127.0.0.1:{port}"}
    data["network_scopes"]["openalex_api"] = {
        "public_web": False,
        "allow_outbound_http": True,
        "destinations": [{"scheme": "http", "host": "127.0.0.1", "port": port, "allow_private_address": True}],
    }
    data["routing"] = {family: [] for family in data["routing"]}
    data["routing"]["search"] = ["openalex"]
    return data


def caller(application: str) -> InvocationContext:
    return InvocationContext(
        application_id=application,
        user_id="user",
        agent_id="agent",
        instance_id=None,
        permissions=frozenset({"web_search"}),
    )


async def test_shared_provider_rate_limit_across_applications() -> None:
    """A provider's Retry-After pauses it for every application, without another request being sent (T-398)."""
    with fixture_server() as server:
        server.routes.responses = EveryPath((429, [("Retry-After", "2")], b'{"reason": "requests_per_second"}'))
        registry = builtin_registry()
        config = validate_provider_config(openalex_at(server.port), registry.specs())
        providers = await ProviderSet.start(config, registry, resolver=system_resolver)
        try:
            search = WebSearchHandler(providers=providers, limits=config.data["limits"], cache=config.data["cache"])
            outcomes = []
            for application in ("app-a", "app-b"):
                arguments = {"query": "graphene", "category": "academic", "cache": {"mode": "bypass"}}
                invocation = Invocation(f"req_{application}", "web_search", arguments, caller(application))
                outcomes.append(await search(invocation))
        finally:
            await providers.shutdown()
    first, second = ([issue for issue in outcome.issues if issue.code == "rate_limited"] for outcome in outcomes)
    assert first
    assert first[0].retry_after_ms == 2000
    assert second, "the second application's search was not refused locally"
    assert second[0].retry_after_ms is not None
    assert 0 < second[0].retry_after_ms <= 2000
    assert len(server.routes.seen) == 1


async def test_nested_budget_cannot_enlarge() -> None:
    """A request cannot raise the operator's download ceiling, and providers are told only the shared budget (T-444)."""
    behaviours = {
        name: FixtureBehaviour(results=(d(1, f"https://example.org/{name}"),), download_charge=400)
        for name in ("one", "two", "three")
    }
    search = await searcher(behaviours, max_download_bytes=500)
    await search(execution={"max_download_bytes": 1_000_000})
    charged = sum(search.calls[name].charged for name in behaviours)
    assert charged == 400
    for name in behaviours:
        (context,) = search.calls[name].contexts
        assert context.limits.max_download_bytes <= 500
