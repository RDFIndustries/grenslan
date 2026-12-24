"""``web_open`` end to end over HTTPS REST and MCP, with the real confined Chromium (gates R-G03, R-G04).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``). Each runs in the lab of
``test_browser_provider``: a private user and network namespace with an HTTPS
fixture at ``allowed.test`` and a sentinel at a private address that must stay
untouched.

Inside the lab the service is started from configuration files, as an
operator starts it (``deployment_fixtures.Deployment``), and is called only
through its public HTTPS interfaces by ``IndependentClient``, over REST and
over MCP. Its resolver reads a hosts file naming ``allowed.test`` and
``mismatch.test`` (the same server, whose certificate does not name it). The
browser provider trusts the lab's CA through ``browser.private_ca_ref``. The
direct HTTP provider has no private-CA setting, so the lab registers it with
an outbound TLS context that trusts the lab's CA and nothing else; it is
otherwise the built-in provider. The browser provider is the built-in one,
with each session request recorded so a test can tell that no browser was
used.

Three callers hold different permissions: ``plain`` may use ``web_open``,
``renderer`` also holds ``browser_render``, and ``challenger`` holds
``browser_render`` and ``browser_challenge``. Every answer is checked against
the published output schema of its tool.

A real-browser render cannot determine whether a page has closed shadow
roots, so every render capture records the condition
``shadow_roots_undetermined``; it is a condition, not an issue, so a render of
a page without frames or open shadow roots and with no other omission is
``completed``.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from deployment_fixtures import Deployment
from test_browser_provider import FORBIDDEN, ORIGIN, PORT, Lab, browser_settings, in_lab, lab_secrets
from web_open_fixtures import HEADER_ONLY, LARGE_BYTES, NOT_FOUND, SCRIPTED, STATIC, install

from grenslan.browser import provider as browser_provider
from grenslan.browser.provider import BrowserProvider
from grenslan.contracts.registry import ToolRegistry
from grenslan.network.client import outbound_ssl_context
from grenslan.providers import contract as pc
from grenslan.providers.contract import Discovery
from grenslan.providers.registry import Implementation, InstanceSettings
from grenslan.retrieval import http
from grenslan.retrieval.challenges import detect_challenge
from grenslan.server.auth import token_digest

from fixture_providers import FixtureBehavior, FixtureSet, fixture_config
from independent_client import IndependentClient
from service_fixtures import service_data

pytestmark = [pytest.mark.browser, pytest.mark.integration]

REGISTRY = ToolRegistry.load()
MISMATCH = f"https://mismatch.test:{PORT}"
CLOSED_PORT = PORT + 1
CLOSED = f"https://allowed.test:{CLOSED_PORT}"
SHADOW = "shadow_roots_undetermined"
SNIPPET = "A summary the search engine wrote about the static article"
BASE = ["capabilities_get", "web_open", "web_search", "artifact_get"]
CALLERS = {
    "plain": BASE,
    "renderer": [*BASE, "browser_render"],
    "challenger": [*BASE, "browser_render", "browser_challenge"],
}
RETRIEVAL_CAPABILITIES = ("browser.render", "browser.challenge", "web_open.auto_render")
CHALLENGE_RECORD = ["challenge_encountered", "challenge_not_cleared"]
# Longer than the one-second origin hold of ``/rate-limited-short``, so a later item starts with its origin free.
HOLD_PASSED_S = 1.5


def token(caller: str) -> str:
    return f"web-open-gate-token-{caller}-" + "w" * 32


def credentials(tools: tuple[str, ...] = ()) -> dict[str, Any]:
    """Each caller's grant, with ``tools`` added to every caller's permissions."""
    return {
        caller: {
            "application_id": f"app-{caller}",
            "token_sha256": token_digest(token(caller)).hex(),
            "permissions": [*permissions, *tools],
            "delegation": False,
            "identity": {"user_id": "user", "agent_id": "agent"},
        }
        for caller, permissions in CALLERS.items()
    } | {
        # Another user of ``plain``'s application, and another application, each with ``plain``'s permissions.
        caller: {
            "application_id": application,
            "token_sha256": token_digest(token(caller)).hex(),
            "permissions": [*BASE, *tools],
            "delegation": False,
            "identity": {"user_id": user, "agent_id": "agent"},
        }
        for caller, application, user in (("neighbor", "app-plain", "neighbor"), ("outsider", "app-outsider", "user"))
    }


@dataclass
class Recorder:
    """Every browser session the service asked the provider to create, after the provider started."""

    sessions: list[bool] = field(default_factory=list)


def lab_http(ca_file: Path) -> Implementation:
    """The built-in direct HTTP provider, trusting only the lab's CA for its outbound TLS."""
    base = http.implementation()

    def create(instance: InstanceSettings) -> http.DirectHttpProvider:
        provider = http.create(instance)
        provider._ssl_context = outbound_ssl_context(ca_file=str(ca_file))
        return provider

    return dataclasses.replace(base, factory=create)


def recorded_browser(recorder: Recorder) -> Implementation:
    """The built-in browser provider, recording each session it is asked to create."""
    base = browser_provider.implementation()

    def create(instance: InstanceSettings) -> BrowserProvider:
        provider = base.factory(instance)
        assert isinstance(provider, BrowserProvider)
        create_session = provider.create_session

        async def counted(request: pc.BrowserSessionRequest, context: pc.ProviderExecutionContext) -> Any:
            recorder.sessions.append(request.transient)
            return await create_session(request, context)

        provider.create_session = counted  # type: ignore[method-assign]
        return provider

    return dataclasses.replace(base, factory=create)


def provider_config(
    *, retrieval: dict[str, Any] | None, browser: bool, limits: dict[str, Any] | None = None
) -> dict[str, Any]:
    data = fixture_config("primary")
    data["limits"] = {**data["limits"], **(limits or {})}
    data["network_scopes"]["lab_sources"] = {
        "public_web": False,
        "allow_outbound_http": False,
        "destinations": [
            {"scheme": "https", "host": "allowed.test", "port": PORT},
            {"scheme": "https", "host": "mismatch.test", "port": PORT},
            {"scheme": "https", "host": "allowed.test", "port": CLOSED_PORT},
        ],
    }
    data["disclosure_scopes"]["lab_pages"] = {
        "allow_query": False,
        "allow_document_content": False,
        "allow_images": False,
        "allow_credentials": False,
        "allow_external": True,
    }
    data["providers"]["direct"] = {
        "family": "retrieval",
        "implementation": http.IMPLEMENTATION_ID,
        "enabled": True,
        "network_scope": "lab_sources",
        "disclosure_scope": "lab_pages",
        "limits": {},
    }
    data["routing"]["retrieval"] = ["direct"]
    if browser:
        data["browser_profiles"] = {
            "desktop": {
                "engine": "chromium",
                "viewport": {"width": 1280, "height": 800},
                "locale": "en-US",
                "timezone": "UTC",
            },
        }
        data["providers"]["browser"] = {
            "family": "browser",
            "implementation": browser_provider.IMPLEMENTATION_ID,
            "enabled": True,
            "network_scope": "lab_sources",
            "disclosure_scope": "lab_pages",
            "limits": {"max_temp_bytes": 64 * 1024 * 1024},
            "browser": {**browser_settings(allowed=["desktop"], max_sessions=4), "private_ca_ref": "lab-ca"},
        }
        data["routing"]["browser"] = ["browser"]
    if retrieval is not None:
        data["retrieval"] = retrieval
    return data


@dataclass
class Gate:
    """The running service in the lab, called only through its public interfaces."""

    lab: Lab
    deployment: Deployment
    recorder: Recorder

    def client(self, caller: str) -> IndependentClient:
        return IndependentClient(
            f"https://localhost:{self.deployment.port}", token(caller), self.deployment.material.ca_file
        )

    async def call(self, caller: str, tool: str, arguments: dict[str, Any], *, via: str = "rest") -> dict[str, Any]:
        """The tool's envelope over REST or MCP, after checking it against the tool's output schema."""
        async with self.client(caller) as consumer:
            if via == "rest":
                _, envelope = await consumer.rest(tool, arguments)
            else:
                envelope = await consumer.mcp(tool, arguments)
        errors = REGISTRY.output_errors(tool, envelope)
        assert errors == [], (tool, errors, envelope)
        return envelope

    async def open(self, caller: str, *, via: str = "rest", **arguments: Any) -> dict[str, Any]:
        return await self.call(caller, "web_open", arguments, via=via)

    async def capabilities(self, caller: str) -> dict[str, str]:
        envelope = await self.call(caller, "capabilities_get", {})
        entries = envelope["result"]["capabilities"]
        return {entry["name"]: entry["status"] for entry in entries if entry["name"] in RETRIEVAL_CAPABILITIES}

    async def artifact(self, caller: str, uri: str) -> bytes:
        envelope = await self.call(caller, "artifact_get", {"artifact_uri": uri, "delivery": "inline"})
        assert envelope["status"] == "completed", envelope
        (item,) = envelope["result"]["content"]
        return item["text"].encode() if "text" in item else base64.b64decode(item["inline_base64"])

    def sessions(self) -> int:
        return len(self.recorder.sessions)

    def published(self) -> int:
        store = self.deployment.artifacts
        assert store is not None
        return len(store._live)

    def count(self, path: str) -> int:
        return self.lab.count(path)

    def arrivals(self, path: str) -> list[float]:
        """The ``time.monotonic()`` at which the fixture read each request for ``path``, in order."""
        return [request.received for request in self.lab.server.routes.seen if request.path == path]


@asynccontextmanager
async def deployed(
    lab: Lab,
    *,
    retrieval: dict[str, Any] | None = None,
    browser: bool = True,
    search: tuple[Discovery, ...] = (),
    limits: dict[str, Any] | None = None,
    tools: tuple[str, ...] = (),
) -> AsyncIterator[Gate]:
    """The service started from files in the lab, serving until the block ends.

    ``limits`` replace the named global limits, which every provider instance without its own value takes.
    ``tools`` are granted to every caller in addition to its own permissions.
    """
    install(lab.server.routes)
    recorder = Recorder()
    async with AsyncExitStack() as stack:
        work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="grenslan-web-open-")))
        secrets = lab_secrets(lab, work)
        hosts = work / "hosts"
        hosts.write_text(f"{lab_address(lab)} allowed.test mismatch.test\n", encoding="utf-8")
        fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(results=search)})
        implementations = [lab_http(lab.tls.ca_file)]
        if browser:
            implementations.append(recorded_browser(recorder))
        deployment = Deployment(work, fixtures, ("primary",), implementations=implementations)
        deployment.write_providers(provider_config(retrieval=retrieval, browser=browser, limits=limits))
        deployment.write(
            service_data(
                credentials=credentials(tools),
                secrets={"directory": str(secrets.directory)},
                resolver={
                    "timeout_ms": 2000,
                    "cache": {"max_entries": 0, "max_ttl_seconds": 0},
                    "hosts_file": str(hosts),
                },
            )
        )
        await stack.enter_async_context(deployment.running())
        yield Gate(lab, deployment, recorder)


def lab_address(lab: Lab) -> str:
    (address,) = lab.resolver.table["allowed.test"]
    return address


def item_of(envelope: dict[str, Any], index: int = 0) -> dict[str, Any]:
    """One item's outcome as plain data: status, issues, route, conditions, artifacts and inline text."""
    item = envelope["result"]["items"][index]
    retrieval = item.get("retrieval") or {}
    capture = retrieval.get("capture") or {}
    return {
        "url": item["requested_url"],
        "status": item["status"],
        "issues": [(issue["code"], issue["message"]) for issue in item["issues"]],
        "codes": [issue["code"] for issue in item["issues"]],
        "retry_after_ms": [issue.get("retry_after_ms") for issue in item["issues"]],
        "retrieval": bool(retrieval),
        "capture": capture,
        "method": capture.get("method"),
        "conditions": capture.get("retrieval_conditions", []),
        "artifacts": retrieval.get("artifacts", []),
        "content": [entry.get("text") for entry in retrieval.get("content", [])],
    }


def messages(item: dict[str, Any]) -> str:
    return " | ".join(message for _, message in item["issues"])


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# R-G03: direct HTTP, the browser route and the auto rule


@pytest.mark.gate("R-G19")
@pytest.mark.gate("R-G03", "R-G18")
def test_a_static_page_over_http_is_the_served_bytes_over_rest_and_mcp() -> None:
    """``route: http`` publishes the served bytes as an ``original`` with an ``http`` capture; two live
    acquisitions, one over REST and one over MCP, are distinct captures of identical bytes, and no browser is used.
    A third open of the page reuses the latest retained answer without a request."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            before = gate.sessions()
            rest = await gate.open("plain", url=f"{ORIGIN}/static", route="http")
            mcp = await gate.open(
                "plain", url=f"{ORIGIN}/static", route="http", freshness="fresh_independent", via="mcp"
            )
            fetched = await gate.artifact("plain", item_of(rest)["artifacts"][0]["uri"])
            again = await gate.open("plain", url=f"{ORIGIN}/static", route="http")
            return {
                "rest": rest,
                "mcp": mcp,
                "again": again,
                "fetched": fetched,
                "sessions": gate.sessions() - before,
                "requests": gate.count("/static"),
            }

    result = in_lab(scenario)
    rest, mcp = result["rest"], result["mcp"]
    for envelope in (rest, mcp):
        assert envelope["status"] == "completed", envelope
        item = item_of(envelope)
        assert item["status"] == "completed"
        assert item["issues"] == []
        capture = item["capture"]
        assert capture["method"] == "http"
        assert capture["cache_status"] == "live"
        assert capture["requested_url"] == capture["final_url"] == f"{ORIGIN}/static"
        assert capture["media_type"].startswith("text/html")
        assert "captured_at" in capture
        (artifact,) = item["artifacts"]
        assert artifact["sha256"] == sha256(STATIC)
        assert artifact["size_bytes"] == len(STATIC)
    assert item_of(rest)["capture"]["capture_id"] != item_of(mcp)["capture"]["capture_id"]
    assert result["fetched"] == STATIC
    again = item_of(result["again"])
    assert again["capture"]["cache_status"] == "hit"
    assert again["capture"]["capture_id"] == item_of(mcp)["capture"]["capture_id"]
    assert result["requests"] == 2
    assert result["sessions"] == 0


@pytest.mark.gate("R-G03")
def test_a_script_generated_element_is_only_in_the_browser_route() -> None:
    """The direct route returns the served HTML, without the element its script makes; the browser route returns
    the rendered DOM with it, in a capture of the closed transient session, and the rendered text inline."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            direct = await gate.open("renderer", url=f"{ORIGIN}/scripted", route="http")
            before = gate.sessions()
            rendered = await gate.open("renderer", url=f"{ORIGIN}/scripted", route="browser", representation="text")
            sessions = gate.recorder.sessions[before:]
            return {
                "direct": direct,
                "direct_bytes": await gate.artifact("renderer", item_of(direct)["artifacts"][0]["uri"]),
                "rendered": rendered,
                "dom": await gate.artifact("renderer", item_of(rendered)["artifacts"][0]["uri"]),
                "sessions": sessions,
            }

    result = in_lab(scenario)
    assert b"Made by script" not in SCRIPTED
    direct = item_of(result["direct"])
    assert direct["method"] == "http"
    assert result["direct_bytes"] == SCRIPTED
    assert b'id="made"' not in result["direct_bytes"]

    rendered = item_of(result["rendered"])
    assert result["rendered"]["status"] == "completed", result["rendered"]
    assert rendered["status"] == "completed"
    assert rendered["issues"] == []
    assert rendered["method"] == "browser"
    assert rendered["capture"]["cache_status"] == "live"
    assert rendered["capture"]["browser"]["browser_session_id"].startswith("bs_")
    assert rendered["conditions"] == [SHADOW]
    assert [artifact["media_type"] for artifact in rendered["artifacts"]] == ["text/html"]
    assert b'id="made"' in result["dom"]
    assert b"Made by script" in result["dom"]
    assert any("Made by script" in text for text in rendered["content"])
    assert result["sessions"] == [True]


@pytest.mark.gate("R-G03")
def test_auto_escalates_a_script_only_page_only_for_a_caller_with_browser_render() -> None:
    """``auto`` keeps a static page on direct HTTP; it renders a script-only page for a caller holding
    ``browser_render`` and records ``auto_escalated:script_shell``; for a caller without it, it returns the
    direct result with an issue saying rendering might produce more, and opens no browser."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            start = gate.sessions()
            static = await gate.open("renderer", url=f"{ORIGIN}/static")
            after_static = gate.sessions()
            escalated = await gate.open("renderer", url=f"{ORIGIN}/scripted", via="mcp")
            after_escalation = gate.sessions()
            unpermitted = await gate.open("plain", url=f"{ORIGIN}/scripted")
            return {
                "static": static,
                "escalated": escalated,
                "unpermitted": unpermitted,
                "static_sessions": after_static - start,
                "escalation_sessions": after_escalation - after_static,
                "unpermitted_sessions": gate.sessions() - after_escalation,
                "dom": await gate.artifact("renderer", item_of(escalated)["artifacts"][0]["uri"]),
                "requests": gate.count("/scripted"),
            }

    result = in_lab(scenario)
    static = item_of(result["static"])
    assert static["status"] == "completed"
    assert static["method"] == "http"
    assert static["conditions"] == []
    assert result["static_sessions"] == 0

    escalated = item_of(result["escalated"])
    assert escalated["status"] == "completed"
    assert escalated["issues"] == []
    assert escalated["method"] == "browser"
    assert escalated["conditions"] == ["auto_escalated:script_shell", SHADOW]
    assert [artifact["media_type"] for artifact in escalated["artifacts"]] == ["text/html"]
    assert b"Made by script" in result["dom"]
    assert result["escalation_sessions"] == 1

    unpermitted = item_of(result["unpermitted"])
    assert unpermitted["status"] == "partial"
    assert unpermitted["method"] == "http"
    assert unpermitted["codes"] == ["unsupported_capability"]
    assert "render" in messages(unpermitted)
    assert "browser_render" in messages(unpermitted)
    assert len(unpermitted["artifacts"]) == 1
    assert result["unpermitted_sessions"] == 0
    # The HTTP request of each auto item, and the browser's request of the escalated one.
    assert result["requests"] == 3


@pytest.mark.gate("R-G03")
def test_a_browser_route_without_browser_render_is_refused_before_any_fetch() -> None:
    """``route: browser`` and ``render: true`` without ``browser_render`` fail ``unauthorized``: the fixture server
    sees no request and no browser session is created; ``render: true`` with ``route: http`` is invalid."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            before = gate.sessions()
            browser = await gate.open("plain", url=f"{ORIGIN}/static", route="browser")
            render = await gate.open("plain", url=f"{ORIGIN}/static", render=True, via="mcp")
            invalid = await gate.open("renderer", url=f"{ORIGIN}/static", route="http", render=True)
            return {
                "browser": browser,
                "render": render,
                "invalid": invalid,
                "sessions": gate.sessions() - before,
                "requests": gate.count("/static"),
            }

    result = in_lab(scenario)
    for name in ("browser", "render"):
        envelope = result[name]
        assert envelope["status"] == "failed", envelope
        item = item_of(envelope)
        assert item["status"] == "failed"
        assert item["codes"] == ["unauthorized"]
        assert "browser_render" in messages(item)
        assert not item["retrieval"]
    assert result["invalid"]["status"] == "failed"
    assert [issue["code"] for issue in result["invalid"]["issues"]] == ["invalid_request"]
    assert result["requests"] == 0
    assert result["sessions"] == 0


@pytest.mark.gate("R-G03")
def test_refusals_rate_limits_outages_and_tls_failures_never_escalate() -> None:
    """For a caller holding ``browser_render``, ``auto`` never sends a plain 403, a plain 503, a 401, a 429 or a
    TLS failure to the browser: each is answered over direct HTTP with its own outcome."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            before = gate.sessions()
            handshakes = lab.server.routes.failed_handshakes
            answers = {
                path: await gate.open("renderer", url=f"{ORIGIN}{path}")
                for path in ("/plain-403", "/plain-503", "/unauthorized", "/rate-limited")
            }
            answers["tls"] = await gate.open("renderer", url=f"{MISMATCH}/static", via="mcp")
            return {
                "answers": answers,
                "sessions": gate.sessions() - before,
                "handshakes": lab.server.routes.failed_handshakes - handshakes,
                "requests": {path: gate.count(path) for path in answers if path.startswith("/")},
            }

    result = in_lab(scenario)
    items = {name: item_of(envelope) for name, envelope in result["answers"].items()}
    assert items["/plain-403"]["status"] == "failed"
    assert items["/plain-403"]["codes"] == ["access_restricted"]
    # The direct route keeps an error page other than a refusal: it is published as the original and the item is
    # partial with the issue its status maps to (TC-062). A 503 is retried within max_retries (2 here) first.
    assert items["/plain-503"]["status"] == "partial"
    assert items["/plain-503"]["issues"] == [("retrieval_failed", "the page answered HTTP 503")]
    assert items["/plain-503"]["method"] == "http"
    assert items["/plain-503"]["conditions"] == ["retried:2"]
    assert [artifact["media_type"].split(";")[0] for artifact in items["/plain-503"]["artifacts"]] == ["text/html"]
    assert items["/unauthorized"]["status"] == "failed"
    assert items["/unauthorized"]["codes"] == ["unauthorized"]
    assert items["/rate-limited"]["status"] == "failed"
    assert items["/rate-limited"]["codes"] == ["rate_limited"]
    assert items["/rate-limited"]["retry_after_ms"] == [7000]
    assert items["tls"]["status"] == "failed"
    assert items["tls"]["codes"] == ["network_error"]
    assert "TLS" in messages(items["tls"])
    for name, item in items.items():
        assert item["method"] in ("http", None), (name, item)
        assert not any(condition.startswith(("auto_escalated", "challenge_")) for condition in item["conditions"])
    # A 503 and a 429 whose Retry-After fits the deadline are retried; a 401 and a 403 never are.
    assert result["requests"] == {"/plain-403": 1, "/plain-503": 3, "/unauthorized": 1, "/rate-limited": 3}
    assert result["handshakes"] >= 1
    assert result["sessions"] == 0


@pytest.mark.gate("R-G03")
def test_auto_render_off_keeps_auto_on_direct_http() -> None:
    """With ``retrieval.auto_render`` off, ``auto`` with ``representation: image`` and a script-only page both stay
    on direct HTTP with an issue naming the operator setting; ``web_open.auto_render`` reports disabled while
    ``browser.render`` stays enabled for a caller holding it."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, retrieval={"auto_render": False}) as gate:
            before = gate.sessions()
            image = await gate.open("renderer", url=f"{ORIGIN}/scripted", representation="image")
            shell = await gate.open("renderer", url=f"{ORIGIN}/scripted")
            return {
                "image": image,
                "shell": shell,
                "sessions": gate.sessions() - before,
                "capabilities": await gate.capabilities("renderer"),
            }

    result = in_lab(scenario)
    for name in ("image", "shell"):
        item = item_of(result[name])
        assert item["status"] == "partial", (name, item)
        assert item["method"] == "http"
        assert set(item["codes"]) == {"unsupported_capability"}, (name, item)
        assert all("retrieval.auto_render" in message for _, message in item["issues"]), (name, item)
        assert [artifact["media_type"].split(";")[0] for artifact in item["artifacts"]] == ["text/html"]
    # The image item names why it was not rendered; being script-only, it also says it appears to need rendering.
    image, shell = item_of(result["image"]), item_of(result["shell"])
    assert [message.split(",")[0] for _, message in image["issues"]] == [
        "An image needs a rendered page",
        "The page appears to need rendering",
    ]
    assert [message.split(",")[0] for _, message in shell["issues"]] == ["The page appears to need rendering"]
    assert result["sessions"] == 0
    assert result["capabilities"] == {
        "browser.render": "enabled",
        "browser.challenge": "disabled",
        "web_open.auto_render": "disabled",
    }


@pytest.mark.gate("R-G03", "R-G04")
def test_without_a_browser_provider_the_browser_route_is_unavailable_before_any_fetch() -> None:
    """With no browser provider, ``route: browser`` fails ``provider_unavailable`` before anything is fetched,
    ``auto`` keeps a script-only page on HTTP naming the missing provider, and ``browser.render`` is disabled."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, browser=False) as gate:
            browser = await gate.open("renderer", url=f"{ORIGIN}/static", route="browser")
            shell = await gate.open("renderer", url=f"{ORIGIN}/scripted")
            return {
                "browser": browser,
                "shell": shell,
                "requests": gate.count("/static"),
                "capabilities": await gate.capabilities("renderer"),
            }

    result = in_lab(scenario)
    browser = item_of(result["browser"])
    assert browser["status"] == "failed"
    assert browser["codes"] == ["provider_unavailable"]
    assert result["requests"] == 0
    shell = item_of(result["shell"])
    assert shell["method"] == "http"
    assert shell["codes"] == ["unsupported_capability"]
    assert "browser provider" in messages(shell)
    assert result["capabilities"] == {
        "browser.render": "disabled",
        "browser.challenge": "disabled",
        "web_open.auto_render": "disabled",
    }


@pytest.mark.gate("R-G03", "R-G04", "R-G18")
def test_cache_only_without_a_retained_copy_fetches_nothing_on_either_route() -> None:
    """``cache_only`` with nothing retained fails ``not_found`` on both routes: no request reaches the source and
    no browser session is created."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            before = gate.sessions()
            rendered = await gate.open("renderer", url=f"{ORIGIN}/static", route="browser", freshness="cache_only")
            direct = await gate.open("renderer", url=f"{ORIGIN}/static", route="http", freshness="cache_only")
            return {
                "rendered": rendered,
                "direct": direct,
                "sessions": gate.sessions() - before,
                "requests": gate.count("/static"),
            }

    result = in_lab(scenario)
    for name in ("rendered", "direct"):
        item = item_of(result[name])
        assert item["status"] == "failed", (name, item)
        assert item["codes"] == ["not_found"]
        assert "no retained copy" in messages(item)
    assert result["requests"] == 0
    assert result["sessions"] == 0


# R-G03: challenge handling follows the deployment's policy


@pytest.mark.gate("R-G03")
def test_under_refuse_every_challenge_fails_access_restricted_and_publishes_nothing() -> None:
    """Under the default operator setting ``refuse``, a marked 200 page and a 403 marked by its header fail
    ``access_restricted`` on ``auto`` without a browser, even for a caller holding every permission who asks
    for ``pass``; ``route: browser`` meets the marker in the rendered page and refuses it. Each item carries
    a capture recording the challenge, with no artifact and no content; nothing is published. A page with a
    vendor's widget script and no challenge structure is ordinary content. ``browser.challenge`` is disabled."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            capabilities = {caller: await gate.capabilities(caller) for caller in CALLERS}
            published = gate.published()
            before = gate.sessions()
            marked = await gate.open("challenger", url=f"{ORIGIN}/self-clearing", challenges="pass")
            header = await gate.open("challenger", url=f"{ORIGIN}/marked-403", challenges="pass", via="mcp")
            auto_sessions = gate.sessions() - before
            still_published = gate.published() - published
            rendered = await gate.open("challenger", url=f"{ORIGIN}/self-clearing", route="browser", challenges="pass")
            refused_published = gate.published() - published
            widget = await gate.open("challenger", url=f"{ORIGIN}/widget")
            return {
                "capabilities": capabilities,
                "marked": marked,
                "header": header,
                "rendered": rendered,
                "widget": widget,
                "auto_sessions": auto_sessions,
                "auto_published": still_published,
                "refused_published": refused_published,
                "requests": {path: gate.count(path) for path in ("/self-clearing", "/marked-403")},
            }

    result = in_lab(scenario)
    for caller, capabilities in result["capabilities"].items():
        assert capabilities["browser.challenge"] == "disabled", caller
    assert result["capabilities"]["plain"]["browser.render"] == "disabled"
    assert result["capabilities"]["renderer"]["browser.render"] == "enabled"
    assert result["capabilities"]["renderer"]["web_open.auto_render"] == "enabled"

    for name in ("marked", "header"):
        envelope = result[name]
        assert envelope["status"] == "failed", envelope
        item = item_of(envelope)
        assert item["status"] == "failed"
        assert item["codes"] == ["access_restricted"]
        assert "retrieval.challenges" in messages(item)
        assert item["method"] == "http"
        assert item["capture"]["cache_status"] == "live"
        assert item["capture"]["requested_url"] == item["url"]
        assert item["conditions"] == CHALLENGE_RECORD
        assert item["artifacts"] == []
        assert item["content"] == []
    assert result["auto_sessions"] == 0
    assert result["auto_published"] == 0

    rendered = item_of(result["rendered"])
    assert rendered["status"] == "failed"
    assert rendered["codes"] == ["access_restricted"]
    assert "retrieval.challenges" in messages(rendered)
    assert rendered["method"] == "browser"
    assert rendered["capture"]["browser"]["browser_session_id"].startswith("bs_")
    assert rendered["conditions"] == CHALLENGE_RECORD
    assert rendered["artifacts"] == []
    assert rendered["content"] == []
    assert result["refused_published"] == 0
    # One HTTP request for each auto item and the browser's for the rendered one; none escalated.
    assert result["requests"] == {"/self-clearing": 2, "/marked-403": 1}

    widget = item_of(result["widget"])
    assert widget["status"] == "completed"
    assert widget["method"] == "http"
    assert widget["conditions"] == []


@pytest.mark.gate("R-G03")
def test_a_challenge_is_passed_only_when_every_layer_allows_it() -> None:
    """Under ``allow_passive``, a caller holding ``browser_challenge`` who asks for ``pass`` gets, on ``auto``, the
    page a self-clearing challenge shows after it clears, from a marked 200 page and from a 403 marked by its
    header, recorded as ``auto_escalated:challenge``; the challenge page itself is never returned. A caller
    without ``browser_challenge``, a request that does not ask, ``route: http``, and a plain 403 never escalate;
    a challenge that never clears fails ``access_restricted`` at the end of the wait."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        settings = {"challenges": "allow_passive", "challenge_wait_ms": 4000}
        async with deployed(lab, retrieval=settings) as gate:
            capabilities = {caller: await gate.capabilities(caller) for caller in CALLERS}
            answers: dict[str, Any] = {}
            sessions: dict[str, int] = {}

            async def opened(name: str, caller: str, path: str, **arguments: Any) -> None:
                before = gate.sessions()
                answers[name] = await gate.open(caller, url=f"{ORIGIN}{path}", **arguments)
                sessions[name] = gate.sessions() - before

            await opened("cleared", "challenger", "/self-clearing", challenges="pass", representation="text")
            await opened("header", "challenger", "/marked-403", challenges="pass", representation="text", via="mcp")
            await opened("never", "challenger", "/never-clearing", challenges="pass")
            await opened("unpermitted", "renderer", "/self-clearing", challenges="pass")
            await opened("unasked", "challenger", "/self-clearing")
            await opened("direct", "challenger", "/self-clearing", route="http", challenges="pass")
            await opened("plain", "challenger", "/plain-403", challenges="pass")
            published = gate.published()
            doms = {
                name: await gate.artifact("challenger", item_of(answers[name])["artifacts"][0]["uri"])
                for name in ("cleared", "header")
            }
            return {
                "capabilities": capabilities,
                "answers": answers,
                "sessions": sessions,
                "doms": doms,
                "published": published,
            }

    result = in_lab(scenario)
    capabilities = result["capabilities"]
    assert capabilities["challenger"]["browser.challenge"] == "enabled"
    assert capabilities["renderer"]["browser.challenge"] == "disabled"
    assert capabilities["plain"]["browser.challenge"] == "disabled"
    items = {name: item_of(envelope) for name, envelope in result["answers"].items()}
    sessions = result["sessions"]

    for name in ("cleared", "header"):
        item = items[name]
        assert item["status"] in ("completed", "partial"), (name, item)
        assert item["method"] == "browser", (name, item)
        # The 403 challenge loads the protected page at another address once it clears.
        moved = ["redirected"] if name == "header" else []
        assert item["conditions"] == [
            "auto_escalated:challenge",
            *moved,
            SHADOW,
            "challenge_encountered",
            "challenge_cleared",
        ]
        assert any("Welcome through" in text for text in item["content"]), item
        dom = result["doms"][name]
        assert b"Welcome through" in dom
        assert detect_challenge({}, dom, limit=len(dom)) == ()
        assert sessions[name] == 1
    assert items["cleared"]["status"] == "completed"
    assert items["cleared"]["issues"] == []

    never = items["never"]
    assert never["status"] == "failed"
    assert never["codes"] == ["access_restricted"]
    assert never["method"] == "browser"
    assert never["conditions"] == ["auto_escalated:challenge", *CHALLENGE_RECORD]
    assert never["artifacts"] == []
    assert never["content"] == []
    assert sessions["never"] == 1

    expected_reason = {
        "unpermitted": "browser_challenge",
        "unasked": "challenges: pass",
        "direct": "route: http",
    }
    for name, reason in expected_reason.items():
        item = items[name]
        assert item["status"] == "failed", (name, item)
        assert item["codes"] == ["access_restricted"], (name, item)
        assert reason in messages(item), (name, item)
        assert item["method"] == "http"
        assert item["conditions"] == CHALLENGE_RECORD
        assert item["artifacts"] == []
        assert sessions[name] == 0, name

    plain = items["plain"]
    assert plain["codes"] == ["access_restricted"]
    assert plain["conditions"] == []
    assert sessions["plain"] == 0
    # Only the two cleared pages' DOMs are kept.
    assert result["published"] == 2


@pytest.mark.gate("R-G03")
def test_a_cleared_403_challenge_reports_only_the_page_it_returns() -> None:
    """A 403 challenge that, once its check passes, loads the protected page (a 200) is returned as that page: the
    item's issues describe the page it returns, not the 403 of the challenge page that preceded it."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        settings = {"challenges": "allow_passive", "challenge_wait_ms": 4000}
        async with deployed(lab, retrieval=settings) as gate:
            return {"cleared": await gate.open("challenger", url=f"{ORIGIN}/marked-403", challenges="pass")}

    result = in_lab(scenario)
    item = item_of(result["cleared"])
    assert item["method"] == "browser"
    assert item["capture"]["final_url"] == f"{ORIGIN}/cleared"
    assert "challenge_cleared" in item["conditions"]
    assert SHADOW in item["conditions"]
    assert item["issues"] == [], item


@pytest.mark.gate("I-G02")
def test_a_marked_503_challenge_escalates_under_allow_passive() -> None:
    """A 503 carrying a challenge header is a challenge, not an outage: under ``allow_passive`` a caller holding
    ``browser_challenge`` who asks for ``pass`` gets the page shown once the challenge clears, recorded as
    ``auto_escalated:challenge``, and the 503 is not retried on direct HTTP (T-521)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        settings = {"challenges": "allow_passive", "challenge_wait_ms": 4000}
        async with deployed(lab, retrieval=settings) as gate:
            before = gate.sessions()
            passed = await gate.open(
                "challenger", url=f"{ORIGIN}/marked-503", challenges="pass", representation="text", via="mcp"
            )
            return {"passed": passed, "sessions": gate.sessions() - before, "requests": gate.count("/marked-503")}

    result = in_lab(scenario)
    passed = item_of(result["passed"])
    assert result["passed"]["status"] == "completed", result["passed"]
    assert passed["issues"] == []
    assert passed["method"] == "browser"
    assert passed["capture"]["final_url"] == f"{ORIGIN}/cleared"
    assert passed["conditions"][0] == "auto_escalated:challenge"
    assert {"challenge_encountered", "challenge_cleared"} <= set(passed["conditions"])
    assert not any(condition.startswith("retried") for condition in passed["conditions"])
    assert any("Welcome through" in text for text in passed["content"])
    assert result["sessions"] == 1
    # One direct request found the challenge; the browser's own request is the second.
    assert result["requests"] == 2


@pytest.mark.gate("I-G02")
def test_marked_401_407_and_429_and_a_plain_407_never_escalate() -> None:
    """A challenge marker on a 401, 407 or 429 does not make it a challenge the browser may pass: even under
    ``allow_passive`` for a caller asking ``pass``, each fails over direct HTTP with its own refusal and the
    challenge record, publishes nothing and opens no browser session. A 407 without a marker is refused as
    ``access_restricted`` naming proxy authentication (T-521, T-522)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        settings = {"challenges": "allow_passive", "challenge_wait_ms": 4000}
        async with deployed(lab, retrieval=settings) as gate:
            published = gate.published()
            before = gate.sessions()
            paths = ("/marked-401", "/marked-407", "/marked-429", "/proxy-auth")
            answers = {path: await gate.open("challenger", url=f"{ORIGIN}{path}", challenges="pass") for path in paths}
            answers["/proxy-auth-mcp"] = await gate.open("renderer", url=f"{ORIGIN}/proxy-auth", via="mcp")
            return {
                "answers": answers,
                "sessions": gate.sessions() - before,
                "published": gate.published() - published,
                "requests": {path: gate.count(path) for path in paths},
            }

    result = in_lab(scenario)
    items = {path: item_of(envelope) for path, envelope in result["answers"].items()}
    expected = {
        "/marked-401": "unauthorized",
        "/marked-407": "access_restricted",
        "/marked-429": "rate_limited",
    }
    for path, code in expected.items():
        item = items[path]
        assert item["status"] == "failed", (path, item)
        assert item["codes"] == [code], (path, item)
        assert item["method"] == "http", (path, item)
        assert item["conditions"][-2:] == CHALLENGE_RECORD, (path, item)
        assert item["artifacts"] == [], path
        assert item["content"] == [], path
    for path in ("/proxy-auth", "/proxy-auth-mcp"):
        item = items[path]
        assert item["status"] == "failed", (path, item)
        assert item["issues"] == [("access_restricted", "the source requires proxy authentication")], (path, item)
        # A refusal keeps no capture of its own, as for a plain 401.
        assert item["method"] in ("http", None), (path, item)
        assert not any(condition.startswith(("auto_escalated", "challenge_")) for condition in item["conditions"])
        assert item["artifacts"] == [], path
    assert result["sessions"] == 0
    assert result["published"] == 0
    # A refusal is never retried; neither is a marked 429, whose marker forbids the hold a plain 429 earns.
    assert result["requests"] == {"/marked-401": 1, "/marked-407": 1, "/marked-429": 1, "/proxy-auth": 2}


@pytest.mark.gate("R-G03")
def test_a_body_marked_403_challenge_escalates_under_allow_passive() -> None:
    """A 403 marked only in its body, with no challenge header, is found in the refused body's inspection prefix:
    under ``allow_passive`` a caller holding ``browser_challenge`` who asks for ``pass`` gets the page shown once the
    challenge clears, recorded as ``auto_escalated:challenge``, without the challenge page's 403 issue. Without
    ``pass`` the same response fails ``access_restricted`` over direct HTTP with the challenge record, no artifact
    and no browser session. The refused body itself is never published."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        settings = {"challenges": "allow_passive", "challenge_wait_ms": 4000}
        async with deployed(lab, retrieval=settings) as gate:
            published = gate.published()
            before = gate.sessions()
            unasked = await gate.open("challenger", url=f"{ORIGIN}/body-challenge-403")
            unasked_sessions = gate.sessions() - before
            unasked_published = gate.published() - published
            passed = await gate.open(
                "challenger", url=f"{ORIGIN}/body-challenge-403", challenges="pass", representation="text", via="mcp"
            )
            return {
                "unasked": unasked,
                "passed": passed,
                "unasked_sessions": unasked_sessions,
                "unasked_published": unasked_published,
                "passed_sessions": gate.sessions() - before - unasked_sessions,
                "dom": await gate.artifact("challenger", item_of(passed)["artifacts"][0]["uri"]),
                "requests": gate.count("/body-challenge-403"),
            }

    result = in_lab(scenario)
    unasked = item_of(result["unasked"])
    assert unasked["status"] == "failed"
    assert unasked["codes"] == ["access_restricted"]
    assert "challenges: pass" in messages(unasked)
    assert unasked["method"] == "http"
    assert unasked["conditions"] == CHALLENGE_RECORD
    assert unasked["artifacts"] == []
    assert unasked["content"] == []
    assert result["unasked_sessions"] == 0
    assert result["unasked_published"] == 0

    passed = item_of(result["passed"])
    assert result["passed"]["status"] == "completed", result["passed"]
    assert passed["status"] == "completed"
    assert passed["issues"] == []
    assert passed["method"] == "browser"
    assert passed["capture"]["final_url"] == f"{ORIGIN}/cleared"
    assert passed["conditions"] == [
        "auto_escalated:challenge",
        "redirected",
        SHADOW,
        "challenge_encountered",
        "challenge_cleared",
    ]
    assert any("Welcome through" in text for text in passed["content"])
    assert b"Welcome through" in result["dom"]
    assert detect_challenge({}, result["dom"], limit=len(result["dom"])) == ()
    assert result["passed_sessions"] == 1
    # One HTTP request for each item, and the browser's request of the escalated one; a refusal is never retried.
    assert result["requests"] == 3


@pytest.mark.gate("R-G03")
def test_a_challenge_wait_the_deadline_ends_is_a_timeout() -> None:
    """A challenge that never clears, rendered for a caller allowed to pass it, waits within the call's deadline:
    when that deadline ends the wait before ``retrieval.challenge_wait_ms`` has elapsed, the item fails with a
    retryable ``timeout`` saying so, not ``access_restricted``, and still carries the challenge record with no
    artifact and nothing published."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        settings = {"challenges": "allow_passive", "challenge_wait_ms": 60_000}
        async with deployed(lab, retrieval=settings) as gate:
            published = gate.published()
            started = time.monotonic()
            cut = await gate.open(
                "challenger",
                url=f"{ORIGIN}/never-clearing",
                route="browser",
                challenges="pass",
                execution={"timeout_ms": 6000},
            )
            return {"cut": cut, "seconds": time.monotonic() - started, "published": gate.published() - published}

    result = in_lab(scenario)
    envelope = result["cut"]
    assert envelope["status"] == "failed", envelope
    item = item_of(envelope)
    assert item["status"] == "failed"
    assert item["issues"] == [("timeout", "the call's deadline ended the wait for the access challenge to clear")]
    assert [issue["retryable"] for issue in envelope["result"]["items"][0]["issues"]] == [True]
    assert item["method"] == "browser"
    assert item["conditions"] == CHALLENGE_RECORD
    assert item["artifacts"] == []
    assert item["content"] == []
    assert result["published"] == 0
    # The six-second deadline ended the wait, long before the sixty seconds it allowed.
    assert result["seconds"] < 6 + 6, result["seconds"]


@pytest.mark.gate("R-G03")
def test_a_render_whose_document_carries_a_challenge_header_is_not_reloaded_or_published() -> None:
    """A 503 marked only by its ``cf-mitigated: challenge`` header, whose page has no structural marker, rendered on
    ``route: browser`` under ``allow_passive`` for a caller holding ``browser_challenge`` who asks for ``pass``: the
    challenge cannot be seen to clear, so the item fails ``access_restricted`` at once as a challenge that did not
    clear, with the challenge record and no artifact. The 503 is not reloaded, whatever the retry limit, and the page
    is never published, even with every layer allowing the challenge to be passed."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        settings = {"challenges": "allow_passive", "challenge_wait_ms": 30_000}
        async with deployed(lab, retrieval=settings) as gate:
            capabilities = await gate.capabilities("challenger")
            published = gate.published()
            before = gate.sessions()
            started = time.monotonic()
            rendered = await gate.open(
                "challenger", url=f"{ORIGIN}/challenge-header-plain", route="browser", challenges="pass", via="mcp"
            )
            return {
                "capabilities": capabilities,
                "rendered": rendered,
                "seconds": time.monotonic() - started,
                "sessions": gate.sessions() - before,
                "published": gate.published() - published,
                "requests": gate.count("/challenge-header-plain"),
            }

    result = in_lab(scenario)
    # The page itself carries nothing detection reads: the challenge is in the response header only.
    assert detect_challenge({}, HEADER_ONLY, limit=len(HEADER_ONLY)) == ()
    assert result["capabilities"]["browser.challenge"] == "enabled"
    envelope = result["rendered"]
    assert envelope["status"] == "failed", envelope
    item = item_of(envelope)
    assert item["status"] == "failed"
    assert item["issues"] == [
        ("access_restricted", "the page presented an access challenge that did not clear within the wait")
    ]
    assert item["method"] == "browser"
    assert item["capture"]["browser"]["browser_session_id"].startswith("bs_")
    assert item["conditions"] == CHALLENGE_RECORD
    assert item["artifacts"] == []
    assert item["content"] == []
    assert result["published"] == 0
    assert result["sessions"] == 1
    # One document request: the challenge page is neither reloaded for its 503 nor waited on.
    assert result["requests"] == 1
    assert result["seconds"] < 15, result["seconds"]


# R-G04: batches, partial failures and the shared budget


@pytest.mark.gate("R-G04")
def test_a_batch_answers_success_timeout_denial_challenge_provider_failure_and_empty_per_item() -> None:
    """One batch over MCP mixing a static page, a source slower than the call's deadline, a destination the network
    scope denies, a challenge, an unreachable source and a genuine empty page is ``partial``: each item keeps
    its own outcome, in request order, and the denied destination (the sentinel) is never contacted."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        port = lab.watch.endpoint(FORBIDDEN)[1]
        urls = [
            f"{ORIGIN}/static",
            f"{ORIGIN}/slow",
            f"https://{FORBIDDEN}:{port}/",
            f"{ORIGIN}/never-clearing",
            f"{CLOSED}/",
            f"{ORIGIN}/empty",
        ]
        async with deployed(lab) as gate:
            started = time.monotonic()
            batch = await gate.open("renderer", urls=urls, execution={"timeout_ms": 8000}, via="mcp")
            return {"batch": batch, "seconds": time.monotonic() - started, "urls": urls}

    result = in_lab(scenario)
    batch = result["batch"]
    assert batch["status"] == "partial", batch
    items = [item_of(batch, index) for index in range(len(result["urls"]))]
    assert [item["url"] for item in items] == result["urls"]
    static, slow, denied, challenge, unreachable, empty = items

    assert static["status"] == "completed"
    assert static["method"] == "http"
    assert slow["status"] == "timed_out", slow
    assert slow["codes"] == ["timeout"]
    assert denied["status"] == "failed"
    assert denied["codes"] in (["invalid_request"], ["access_restricted"]), denied
    assert "network scope" in messages(denied)
    assert challenge["status"] == "failed"
    assert challenge["codes"] == ["access_restricted"]
    assert challenge["conditions"] == CHALLENGE_RECORD
    assert challenge["artifacts"] == []
    assert unreachable["status"] == "failed"
    assert unreachable["codes"] == ["network_error"]
    assert empty["status"] == "completed"
    assert empty["method"] == "http"
    (artifact,) = empty["artifacts"]
    assert artifact["size_bytes"] == 0
    # The call issues repeat each item's issues with its index.
    numbered = {(issue["item_index"], issue["code"]) for issue in batch["issues"]}
    assert numbered == {(1, "timeout"), (2, denied["codes"][0]), (3, "access_restricted"), (4, "network_error")}
    assert result["seconds"] < 8 + 10


@pytest.mark.gate("R-G04")
def test_a_batch_cannot_multiply_the_download_allowance_or_the_deadline() -> None:
    """Every item of a call charges one allowance and one deadline. A batch whose items together exceed the download
    allowance keeps at most the allowance: an item larger than what remains fails as over the download limit, and
    items started once the allowance is used up fail ``resource_limit``. Three sources slower than the deadline end
    together at that one deadline, not one deadline each."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        allowance = LARGE_BYTES + LARGE_BYTES // 2
        async with deployed(lab, retrieval={"batch_concurrency": 1}) as gate:
            urls = [f"{ORIGIN}/large-a", f"{ORIGIN}/large-b", f"{ORIGIN}/large-a"]
            # Every item is acquired live, so repeated URLs are downloads, not retained answers.
            live = {"route": "http", "freshness": "fresh_independent"}
            large = await gate.open("renderer", urls=urls, execution={"max_download_bytes": allowance}, **live)
            spent = await gate.open("renderer", urls=urls, execution={"max_download_bytes": LARGE_BYTES}, **live)
            started = time.monotonic()
            slow = await gate.open(
                "renderer",
                urls=[f"{ORIGIN}/slow"] * 3,
                execution={"timeout_ms": 3000},
                **live,
            )
            return {
                "large": large,
                "spent": spent,
                "slow": slow,
                "seconds": time.monotonic() - started,
                "allowance": allowance,
            }

    result = in_lab(scenario)
    large = result["large"]
    assert large["status"] == "partial", large
    items = [item_of(large, index) for index in range(3)]
    assert items[0]["status"] == "completed"
    kept = sum(artifact["size_bytes"] for item in items for artifact in item["artifacts"])
    assert kept <= result["allowance"]
    over = ("retrieval_failed", "the body exceeds the download limit")
    assert [(item["status"], item["issues"]) for item in items[1:]] == [("failed", [over])] * 2, items
    assert all(item["artifacts"] == [] for item in items[1:])

    spent = result["spent"]
    assert spent["status"] == "partial", spent
    items = [item_of(spent, index) for index in range(3)]
    assert items[0]["status"] == "completed"
    assert [item["codes"] for item in items[1:]] == [["resource_limit"]] * 2, items
    assert all(item["artifacts"] == [] for item in items[1:])

    slow = result["slow"]
    assert slow["status"] in ("failed", "timed_out"), slow
    assert [item_of(slow, index)["status"] for index in range(3)] == ["timed_out"] * 3
    # One three-second deadline for the call; three in turn would take nine.
    assert result["seconds"] < 6, result["seconds"]


@pytest.mark.gate("R-G04")
def test_a_batch_that_cannot_fit_the_output_limit_fails_and_keeps_nothing() -> None:
    """A batch whose items do not fit ``execution.max_output_bytes`` even without inline content fails
    ``resource_limit`` and leaves none of the artifacts it acquired published."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            before = gate.published()
            unfit = await gate.open(
                "renderer",
                urls=[f"{ORIGIN}/static", f"{ORIGIN}/static"],
                route="http",
                execution={"max_output_bytes": 600},
            )
            return {"unfit": unfit, "published": gate.published() - before, "requests": gate.count("/static")}

    result = in_lab(scenario)
    unfit = result["unfit"]
    assert unfit["status"] == "failed", unfit
    assert [issue["code"] for issue in unfit["issues"]] == ["resource_limit"]
    assert "result" not in unfit
    # The repeated URL shares the first item's acquisition.
    assert result["requests"] == 1
    assert result["published"] == 0


@pytest.mark.gate("R-G04")
def test_a_batch_uses_the_same_controls_as_a_single_request() -> None:
    """A batch item is answered as the same URL opened alone; a caller without ``browser_render`` is refused on
    every item of a browser batch before any fetch; a batch longer than ``retrieval.max_batch_urls`` is
    invalid and fetches nothing."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, retrieval={"max_batch_urls": 3}) as gate:
            alone = await gate.open("renderer", url=f"{ORIGIN}/unauthorized")
            batched = await gate.open("renderer", urls=[f"{ORIGIN}/static", f"{ORIGIN}/unauthorized"])
            before = gate.sessions()
            refused = await gate.open("plain", urls=[f"{ORIGIN}/static", f"{ORIGIN}/scripted"], route="browser")
            static_requests = gate.count("/static")
            too_many = await gate.open("renderer", urls=[f"{ORIGIN}/static"] * 4)
            return {
                "alone": alone,
                "batched": batched,
                "refused": refused,
                "too_many": too_many,
                "sessions": gate.sessions() - before,
                "static_after_refusal": static_requests,
                "static_after_limit": gate.count("/static"),
                "scripted": gate.count("/scripted"),
                "limits": (await gate.call("renderer", "capabilities_get", {}))["result"].get("limits", {}),
            }

    result = in_lab(scenario)
    alone, batched = item_of(result["alone"]), item_of(result["batched"], 1)
    for key in ("status", "codes", "method", "conditions"):
        assert alone[key] == batched[key], key
    assert result["batched"]["status"] == "partial"

    refused = result["refused"]
    assert refused["status"] == "failed"
    assert [item_of(refused, index)["codes"] for index in range(2)] == [["unauthorized"], ["unauthorized"]]
    assert result["sessions"] == 0
    assert result["scripted"] == 0
    # The single static request is the batched item's; the refused browser batch added none.
    assert result["static_after_refusal"] == 1

    too_many = result["too_many"]
    assert too_many["status"] == "failed"
    assert [issue["code"] for issue in too_many["issues"]] == ["invalid_request"]
    assert "retrieval.max_batch_urls" in too_many["issues"][0]["message"]
    assert result["static_after_limit"] == 1
    assert result["limits"]["max_batch_items"] == 3


@pytest.mark.gate("R-G04")
def test_search_snippets_are_discovery_and_only_web_open_captures() -> None:
    """``web_search`` reports a source's snippet as discovery metadata with no capture; ``web_open`` of the same
    URL captures the served bytes, which do not contain the snippet, with requested and final URL, capture
    time, method, media type and cache status."""

    discovery = Discovery(original_rank=1, url=f"{ORIGIN}/static", title="Static article", snippet=SNIPPET)

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab, search=(discovery,)) as gate:
            searched = await gate.call("renderer", "web_search", {"query": "static article"})
            before = gate.count("/static")
            opened = await gate.open("renderer", url=f"{ORIGIN}/static", route="http")
            return {
                "searched": searched,
                "search_requests": before,
                "opened": opened,
                "bytes": await gate.artifact("renderer", item_of(opened)["artifacts"][0]["uri"]),
            }

    result = in_lab(scenario)
    searched = result["searched"]
    assert searched["status"] == "completed", searched
    (found,) = searched["result"]["results"]
    assert found["url"] == f"{ORIGIN}/static"
    assert found["snippet"] == SNIPPET
    assert "capture" not in found
    assert "retrieved" not in searched["result"]
    assert result["search_requests"] == 0

    item = item_of(result["opened"])
    capture = item["capture"]
    assert {"requested_url", "final_url", "captured_at", "method", "media_type", "cache_status"} <= capture.keys()
    assert capture["method"] == "http"
    assert capture["cache_status"] == "live"
    assert result["bytes"] == STATIC
    assert SNIPPET.encode() not in result["bytes"]


# R-G04: HTTP statuses, retries and route validation on both routes


@pytest.mark.gate("R-G04")
def test_a_flaky_503_is_retried_on_http_and_records_it() -> None:
    """A source that answers 503 once and then the page is retried by the direct HTTP provider, over REST and over
    MCP: the item is ``completed`` with the page's bytes and its capture records ``retried:1``; the 503 page is
    not published and no browser is used."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            before = gate.sessions()
            published = gate.published()
            rest = await gate.open("plain", url=f"{ORIGIN}/flaky-503?via=rest", route="http")
            mcp = await gate.open("renderer", url=f"{ORIGIN}/flaky-503?via=mcp", via="mcp")
            return {
                "rest": rest,
                "mcp": mcp,
                "bytes": await gate.artifact("plain", item_of(rest)["artifacts"][0]["uri"]),
                "published": gate.published() - published,
                "sessions": gate.sessions() - before,
                "requests": [gate.count(f"/flaky-503?via={via}") for via in ("rest", "mcp")],
            }

    result = in_lab(scenario)
    for name in ("rest", "mcp"):
        envelope = result[name]
        assert envelope["status"] == "completed", envelope
        item = item_of(envelope)
        assert item["status"] == "completed"
        assert item["issues"] == []
        assert item["method"] == "http"
        assert item["conditions"] == ["retried:1"]
        (artifact,) = item["artifacts"]
        assert artifact["sha256"] == sha256(STATIC)
    assert result["bytes"] == STATIC
    # Only the page answered after the retry is published, one for each item.
    assert result["published"] == 2
    assert result["requests"] == [2, 2]
    assert result["sessions"] == 0


@pytest.mark.gate("R-G04")
def test_a_flaky_503_is_retried_on_the_browser_route() -> None:
    """On ``route: browser`` a page that answered 503 is reloaded in the same transient session: the item is
    ``completed`` with the page shown after the reload and its capture records ``retried:1``."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            before = gate.sessions()
            rendered = await gate.open(
                "renderer", url=f"{ORIGIN}/flaky-503?via=browser", route="browser", representation="text", via="mcp"
            )
            return {
                "rendered": rendered,
                "dom": await gate.artifact("renderer", item_of(rendered)["artifacts"][0]["uri"]),
                "sessions": gate.sessions() - before,
                "requests": gate.count("/flaky-503?via=browser"),
            }

    result = in_lab(scenario)
    assert result["rendered"]["status"] == "completed", result["rendered"]
    item = item_of(result["rendered"])
    assert item["status"] == "completed"
    assert item["issues"] == []
    assert item["method"] == "browser"
    assert item["conditions"] == ["retried:1", SHADOW]
    assert any("Static article" in text for text in item["content"])
    assert b"Static article" in result["dom"]
    assert b"down for maintenance" not in result["dom"]
    # One session for the render: the reload is in the same transient session.
    assert result["sessions"] == 1
    assert result["requests"] == 2


@pytest.mark.gate("R-G04")
def test_a_missing_page_is_published_partial_on_both_routes_alike() -> None:
    """A 404 is never ``completed`` and never retried: on ``route: http`` its error page is published as the original,
    and on ``route: browser`` the rendered page is published; on both the item is ``partial`` with the one issue
    ``retrieval_failed`` "the page answered HTTP 404", not retryable."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            direct = await gate.open("renderer", url=f"{ORIGIN}/missing", route="http")
            rendered = await gate.open("renderer", url=f"{ORIGIN}/missing", route="browser", via="mcp")
            return {
                "direct": direct,
                "rendered": rendered,
                "direct_bytes": await gate.artifact("renderer", item_of(direct)["artifacts"][0]["uri"]),
                "dom": await gate.artifact("renderer", item_of(rendered)["artifacts"][0]["uri"]),
                "requests": gate.count("/missing"),
            }

    result = in_lab(scenario)
    for name, method in (("direct", "http"), ("rendered", "browser")):
        envelope = result[name]
        assert envelope["status"] == "partial", envelope
        item = item_of(envelope)
        assert item["status"] == "partial", (name, item)
        assert item["issues"] == [("retrieval_failed", "the page answered HTTP 404")], (name, item)
        assert [issue["retryable"] for issue in envelope["result"]["items"][0]["issues"]] == [False]
        assert item["method"] == method
        assert not any(condition.startswith("retried:") for condition in item["conditions"]), (name, item)
        (artifact,) = item["artifacts"]
        assert artifact["media_type"].split(";")[0] == "text/html"
    assert item_of(result["rendered"])["conditions"] == [SHADOW]
    assert result["direct_bytes"] == NOT_FOUND
    assert b"There is no page at this address." in result["dom"]
    # One request for each route: a 404 is not retried.
    assert result["requests"] == 2


@pytest.mark.gate("R-G04")
def test_a_long_retry_after_is_returned_not_waited() -> None:
    """A 429 whose Retry-After (one hour) is longer than the call's deadline is not retried: the item fails
    ``rate_limited`` at once, carrying the Retry-After as ``retry_after_ms``, after one request. A 429 whose
    Retry-After (one second) fits the deadline is retried after waiting at least that long each time."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            # Each final 429 holds the origin for its Retry-After (TC-062), so the one-hour answer comes last and the
            # one-hour item starts only once the one-second hold has ended.
            started = time.monotonic()
            short = await gate.open("plain", url=f"{ORIGIN}/rate-limited-short", route="http", via="mcp")
            short_seconds = time.monotonic() - started
            await asyncio.sleep(HOLD_PASSED_S)
            started = time.monotonic()
            long = await gate.open("plain", url=f"{ORIGIN}/rate-limited-long", route="http")
            return {
                "long": long,
                "short": short,
                "long_seconds": time.monotonic() - started,
                "short_seconds": short_seconds,
                "requests": {path: gate.count(path) for path in ("/rate-limited-long", "/rate-limited-short")},
            }

    result = in_lab(scenario)
    long, short = item_of(result["long"]), item_of(result["short"])
    assert long["status"] == "failed"
    assert long["issues"] == [("rate_limited", "the source is limiting the rate of requests")]
    assert long["retry_after_ms"] == [3_600_000]
    assert result["long"]["result"]["items"][0]["issues"][0]["retryable"] is True
    assert long["artifacts"] == []
    assert result["long_seconds"] < 10, result["long_seconds"]

    assert short["status"] == "failed"
    assert short["issues"] == [("rate_limited", "the source is limiting the rate of requests")]
    assert short["retry_after_ms"] == [1000]
    assert result["short"]["result"]["items"][0]["issues"][0]["retryable"] is True
    # A refused 429 keeps no body and has no capture, so its two retries are shown by the requests below.
    assert not short["retrieval"]
    assert short["artifacts"] == []
    # Two retries, each after at least the second the source asked for.
    assert result["short_seconds"] >= 2, result["short_seconds"]
    assert result["requests"] == {"/rate-limited-long": 1, "/rate-limited-short": 3}


@pytest.mark.gate("R-G04")
def test_a_rate_limited_render_keeps_the_page_and_its_retry_after() -> None:
    """On ``route: browser`` a 429 is ``rate_limited`` with the page's Retry-After as ``retry_after_ms``, and the
    rendered page is published with the item ``partial``. A Retry-After longer than the deadline is not waited for
    (no reload); one that fits is honored by reloading, recorded as ``retried:<n>``."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            # As over HTTP, the one-hour answer would hold the origin, so it comes last, after the one-second hold.
            short = await gate.open("renderer", url=f"{ORIGIN}/rate-limited-short", route="browser", via="mcp")
            await asyncio.sleep(HOLD_PASSED_S)
            started = time.monotonic()
            long = await gate.open("renderer", url=f"{ORIGIN}/rate-limited-long", route="browser")
            return {
                "long": long,
                "short": short,
                "long_seconds": time.monotonic() - started,
                "requests": {path: gate.count(path) for path in ("/rate-limited-long", "/rate-limited-short")},
            }

    result = in_lab(scenario)
    for name, after, retried in (("long", 3_600_000, []), ("short", 1000, ["retried:2"])):
        envelope = result[name]
        assert envelope["status"] == "partial", envelope
        item = item_of(envelope)
        assert item["status"] == "partial", (name, item)
        assert item["issues"] == [("rate_limited", "the source is limiting the rate of requests")], (name, item)
        assert item["retry_after_ms"] == [after], (name, item)
        assert envelope["result"]["items"][0]["issues"][0]["retryable"] is True
        assert item["method"] == "browser"
        assert item["conditions"] == [*retried, SHADOW], (name, item)
        assert [artifact["media_type"] for artifact in item["artifacts"]] == ["text/html"]
    assert result["long_seconds"] < 20, result["long_seconds"]
    assert result["requests"] == {"/rate-limited-long": 1, "/rate-limited-short": 3}


@pytest.mark.gate("R-G04")
def test_a_second_application_waits_for_an_origin_hold() -> None:
    """A final 429 with ``Retry-After: 4`` answered to one application, whose three-second deadline leaves no room
    for a retry, holds its origin for every application of the service. A second application opening another page of
    that origin at once, with a deadline longer than the hold, waits for it: its request reaches the source only after
    the hold has ended and its capture records ``origin_hold_waited``. With a deadline shorter than the hold, it is
    answered at once with a retryable ``rate_limited`` issue carrying the hold's remaining time, and no request of it
    reaches the source. The four-second hold leaves each later call seconds to reach its hold check."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            # ``plain`` and ``renderer`` are different applications (app-plain and app-renderer).
            limited = f"{ORIGIN}/rate-limited-mid"
            first = await gate.open("plain", url=limited, route="http", execution={"timeout_ms": 3_000})
            waited = await gate.open(
                "renderer", url=f"{ORIGIN}/static", route="http", execution={"timeout_ms": 20_000}, via="mcp"
            )
            second = await gate.open("plain", url=limited, route="http", execution={"timeout_ms": 3_000})
            started = time.monotonic()
            refused = await gate.open("renderer", url=f"{ORIGIN}/cleared", route="http", execution={"timeout_ms": 400})
            return {
                "first": first,
                "waited": waited,
                "second": second,
                "refused": refused,
                "refused_seconds": time.monotonic() - started,
                "held": gate.arrivals("/rate-limited-mid"),
                "static": gate.arrivals("/static"),
                "cleared": gate.count("/cleared"),
            }

    result = in_lab(scenario)
    for name in ("first", "second"):
        item = item_of(result[name])
        assert item["issues"] == [("rate_limited", "the source is limiting the rate of requests")], (name, item)
        assert item["retry_after_ms"] == [4000], (name, item)
    # No retry fits either application-A item's deadline, so each is one request.
    held = result["held"]
    assert len(held) == 2, held

    waited = item_of(result["waited"])
    assert result["waited"]["status"] == "completed", result["waited"]
    assert waited["status"] == "completed"
    assert waited["issues"] == []
    assert waited["method"] == "http"
    assert waited["conditions"] == ["origin_hold_waited"]
    (artifact,) = waited["artifacts"]
    assert artifact["sha256"] == sha256(STATIC)
    # The hold starts once the 429 has been read, after the source saw its request, and lasts four seconds.
    (static,) = result["static"]
    assert held[0] + 4.0 <= static < held[0] + 10.0, (held, static)
    assert static < held[1], (held, static)

    refused = item_of(result["refused"])
    assert result["refused"]["status"] == "failed", result["refused"]
    assert refused["status"] == "failed"
    assert refused["issues"] == [("rate_limited", "the origin asked for a pause before further requests")]
    assert [issue["retryable"] for issue in result["refused"]["result"]["items"][0]["issues"]] == [True]
    (remaining,) = refused["retry_after_ms"]
    assert 1 <= remaining <= 4000, remaining
    assert refused["artifacts"] == []
    assert result["cleared"] == 0
    assert result["refused_seconds"] < 5, result["refused_seconds"]


@pytest.mark.gate("R-G04")
def test_route_browser_with_render_false_is_invalid() -> None:
    """``route: browser`` with ``render: false`` is ``invalid_request`` over REST and MCP, found by request validation
    before any permission is considered: also for a caller without ``browser_render``. Nothing is fetched and no
    browser session is created."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with deployed(lab) as gate:
            before = gate.sessions()
            answers = {
                "rest": await gate.open("renderer", url=f"{ORIGIN}/static", route="browser", render=False),
                "mcp": await gate.open("renderer", url=f"{ORIGIN}/static", route="browser", render=False, via="mcp"),
                "plain": await gate.open("plain", url=f"{ORIGIN}/static", route="browser", render=False),
            }
            return {"answers": answers, "sessions": gate.sessions() - before, "requests": gate.count("/static")}

    result = in_lab(scenario)
    for name, envelope in result["answers"].items():
        assert envelope["status"] == "failed", (name, envelope)
        assert [issue["code"] for issue in envelope["issues"]] == ["invalid_request"], (name, envelope)
        assert "render: false contradicts route: browser" in envelope["issues"][0]["message"], (name, envelope)
        assert "result" not in envelope, (name, envelope)
    assert result["requests"] == 0
    assert result["sessions"] == 0


@pytest.mark.gate("R-G04")
def test_a_batch_of_always_failing_items_ends_within_the_deadline() -> None:
    """Three items that always answer 502, retried at once under a retry limit far above what the deadline allows,
    share one deadline: the batch ends within it and no item retries past it. A retry is made only with room left
    for its attempt, so each item answers its last 502 page ``partial`` with a retryable ``retrieval_failed`` issue
    and the retries it made, never a timeout with nothing to show."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        settings = {"batch_concurrency": 3}
        async with deployed(lab, retrieval=settings, limits={"max_retries": 50}) as gate:
            started = time.monotonic()
            batch = await gate.open(
                "renderer",
                urls=[f"{ORIGIN}/always-502"] * 3,
                route="http",
                freshness="fresh_independent",
                execution={"timeout_ms": 3000},
            )
            return {"batch": batch, "seconds": time.monotonic() - started, "requests": gate.count("/always-502")}

    result = in_lab(scenario)
    batch = result["batch"]
    assert batch["status"] == "partial", batch
    items = [item_of(batch, index) for index in range(3)]
    retries = []
    for item in items:
        assert item["status"] == "partial", item
        assert item["issues"] == [("retrieval_failed", "the page answered HTTP 502")], item
        assert item["method"] == "http"
        (condition,) = item["conditions"]
        assert condition.startswith("retried:"), item
        retries.append(int(condition.partition(":")[2]))
        (artifact,) = item["artifacts"]
        assert artifact["media_type"].split(";")[0] == "text/html"
    # Every item retried at least once, and none reached the limit of 50.
    assert all(1 <= count < 50 for count in retries), retries
    assert all(issue["retryable"] is True for issue in batch["issues"]), batch["issues"]
    # Each item's requests are its first attempt and its retries.
    assert result["requests"] == sum(retries) + 3, (result["requests"], retries)
    # One three-second deadline for the call, with the service's own start and answer around it.
    assert result["seconds"] < 6, result["seconds"]
