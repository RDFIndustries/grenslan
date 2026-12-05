"""The agent-runtime client sample against a real local Grenslan over HTTPS.

The service runs with an in-memory fixture browser whose observations stage a
fixed DOM and screenshot as real artifacts, so the sample's whole flow (call,
fetch, verify, save, release) runs through the public interfaces without
starting a browser.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from client_fixtures import TOKEN, client_deployment
from deployment_fixtures import Deployment
from runtime_handler import ArtifactHandler, Identity, LoginRefused, ModelResult, NotSaved, Saved

from fixture_providers import FIXTURE_DOM, FIXTURE_PNG

pytestmark = pytest.mark.integration

RESEARCHER = Identity("alice", "researcher", "run-1")
OBSERVE = {"include": ["text", "dom", "screenshot"]}


class Storage:
    """An application's own storage: keeps each saved file's bytes under a reference."""

    def __init__(self, failures: int = 0) -> None:
        self.files: dict[str, bytes] = {}
        self.failures = failures

    async def __call__(self, path: Path, artifact: Mapping[str, Any]) -> str:
        if self.failures:
            self.failures -= 1
            raise OSError("the application's storage is unavailable")
        reference = f"saved-file-{len(self.files) + 1}"
        self.files[reference] = path.read_bytes()
        return reference


def handler(service: Deployment, tmp_path: Path, storage: Storage, identity: Identity = RESEARCHER) -> ArtifactHandler:
    work_dir = tmp_path / "work"
    work_dir.mkdir(exist_ok=True)
    url = f"https://localhost:{service.port}"
    return ArtifactHandler(url, TOKEN, service.material.ca_file, identity, storage, work_dir)


async def navigated(runtime: ArtifactHandler) -> str:
    created = await runtime.tool("browser_session_create", {})
    session = str(created["result"]["session"]["browser_session_id"])
    await runtime.tool("browser_navigate", {"browser_session_id": session, "url": "https://example.com/a"})
    return session


async def observe_through(runtime: ArtifactHandler) -> ModelResult:
    session = await navigated(runtime)
    return await runtime.call_tool("browser_observe", {"browser_session_id": session, **OBSERVE})


async def observed_artifacts(runtime: ArtifactHandler) -> list[dict[str, Any]]:
    """The artifact descriptors of a plain observe, which collects nothing."""
    session = await navigated(runtime)
    observed = await runtime.tool("browser_observe", {"browser_session_id": session, **OBSERVE})
    return list(observed["result"]["artifacts"])


def codes(envelope: Mapping[str, Any]) -> list[str]:
    return [issue["code"] for issue in envelope.get("issues", [])]


async def eventually(condition: Callable[[], Awaitable[bool]], timeout: float = 10.0) -> None:
    ends = time.monotonic() + timeout
    while not await condition():
        assert time.monotonic() < ends, "the condition did not hold in time"
        await asyncio.sleep(0.05)


async def test_each_observed_artifact_is_saved_verified_and_released(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    storage = Storage()
    async with service.running():
        async with handler(service, tmp_path, storage) as runtime:
            answer = await observe_through(runtime)
        assert service.artifacts is not None
        live = dict(service.artifacts._live)
    assert [item.media_type for item in answer.saved] == ["text/html", "image/png"]
    assert answer.not_saved == ()
    assert [storage.files[item.reference] for item in answer.saved] == [FIXTURE_DOM, FIXTURE_PNG]
    assert [item.size for item in answer.saved] == [len(FIXTURE_DOM), len(FIXTURE_PNG)]
    assert "artifacts" not in answer.envelope["result"]
    assert "grenslan://" not in answer.for_model()
    assert live == {}


async def test_another_agent_of_the_same_user_cannot_fetch_the_artifact(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    async with service.running():
        async with handler(service, tmp_path, Storage(failures=2)) as runtime:
            answer = await observe_through(runtime)
        writer = Identity("alice", "writer", "run-1")
        async with handler(service, tmp_path, Storage(), writer) as other:
            seen = await other.tool("artifact_get", {"artifact_uri": answer.not_saved[0].uri})
    assert codes(seen) == ["not_found"]


async def test_a_new_instance_of_the_same_agent_cannot_fetch_the_artifact(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    async with service.running():
        async with handler(service, tmp_path, Storage(failures=2)) as runtime:
            answer = await observe_through(runtime)
        restarted = Identity("alice", "researcher", "run-2")
        async with handler(service, tmp_path, Storage(), restarted) as other:
            seen = await other.tool("artifact_get", {"artifact_uri": answer.not_saved[0].uri})
    assert codes(seen) == ["not_found"]


async def test_a_failed_save_is_retryable_and_the_retry_releases(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    storage = Storage(failures=1)
    async with service.running(), handler(service, tmp_path, storage) as runtime:
        dom, _ = await observed_artifacts(runtime)
        first = await runtime.collect(dom)
        second = await runtime.collect(dom)
        after = await runtime.tool("artifact_get", {"artifact_uri": dom["uri"]})
    assert isinstance(first, NotSaved)
    assert (first.uri, first.retryable) == (dom["uri"], True)
    assert isinstance(second, Saved)
    assert storage.files[second.reference] == FIXTURE_DOM
    assert codes(after) == ["not_found"]
    assert list((tmp_path / "work").iterdir()) == []


async def test_an_expired_artifact_is_not_retryable(tmp_path: Path) -> None:
    service = client_deployment(tmp_path, cache={"artifact_lifetime_ms": 1000})
    async with service.running(), handler(service, tmp_path, Storage()) as runtime:
        dom, _ = await observed_artifacts(runtime)

        async def expired() -> bool:
            return codes(await runtime.tool("artifact_get", {"artifact_uri": dom["uri"]})) == ["artifact_expired"]

        await eventually(expired)
        outcome = await runtime.collect(dom)
    assert isinstance(outcome, NotSaved)
    assert outcome.retryable is False


async def test_a_result_without_artifacts_passes_through(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    async with service.running(), handler(service, tmp_path, Storage()) as runtime:
        raw = await runtime.tool("capabilities_get", {})
        answer = await runtime.call_tool("capabilities_get", {})
    assert answer.envelope["status"] == raw["status"] == "completed"
    assert answer.envelope["result"] == raw["result"]
    assert (answer.saved, answer.not_saved) == ((), ())


class FailingCalls(ArtifactHandler):
    """A handler whose calls of one tool raise, as a dropped connection would."""

    failing = ""

    async def tool(self, tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if tool == self.failing and (tool != "artifact_get" or arguments.get("delivery") == "download"):
            raise ConnectionError(f"{tool}: the connection was lost")
        return await super().tool(tool, arguments)


def failing_handler(service: Deployment, tmp_path: Path, storage: Storage, failing: str) -> FailingCalls:
    work_dir = tmp_path / "work"
    work_dir.mkdir(exist_ok=True)
    url = f"https://localhost:{service.port}"
    runtime = FailingCalls(url, TOKEN, service.material.ca_file, RESEARCHER, storage, work_dir)
    runtime.failing = failing
    return runtime


async def test_a_failed_release_still_reports_the_saved_copies(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    storage = Storage()
    async with service.running(), failing_handler(service, tmp_path, storage, "artifact_release") as runtime:
        answer = await observe_through(runtime)
    assert [storage.files[item.reference] for item in answer.saved] == [FIXTURE_DOM, FIXTURE_PNG]
    assert [item.released for item in answer.saved] == [False, False]
    assert answer.not_saved == ()


async def test_a_failed_lookup_is_reported_as_not_saved_and_the_rest_are_collected(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    async with service.running(), failing_handler(service, tmp_path, Storage(), "artifact_get") as runtime:
        answer = await observe_through(runtime)
    assert answer.saved == ()
    assert [item.reason for item in answer.not_saved] == ["the artifact could not be fetched: ConnectionError"] * 2


PASSWORD = "s3ntinel-Passw0rd"  # noqa: S105 - a sentinel searched for in what the model sees


@pytest.mark.gate("R-G08")
async def test_a_runtime_supplies_a_login_without_the_model_seeing_it(tmp_path: Path) -> None:
    service = client_deployment(tmp_path)
    async with service.running(), handler(service, tmp_path, Storage()) as runtime:
        session = await navigated(runtime)
        # The runtime supplies the user's login itself; the model is given only its ID.
        login_id = await runtime.add_login(session, "https://example.com", "alice", PASSWORD)
        observed = await runtime.call_tool("browser_observe", {"browser_session_id": session, "include": ["elements"]})
        state = observed.envelope["result"]["page"]["page_state_id"]
        ids = {element["name"]: element["element_id"] for element in observed.envelope["result"]["elements"]}
        answers = []
        for name, field in (("Username", "username"), ("Password", "password")):
            action = {"type": "fill_login", "element_id": ids[name], "login_id": login_id, "field": field}
            answers.append(
                await runtime.call_tool(
                    "browser_interact", {"browser_session_id": session, "page_state_id": state, "action": action}
                )
            )
        submit = {"type": "click", "element_id": ids["Sign in"]}
        answers.append(
            await runtime.call_tool(
                "browser_interact", {"browser_session_id": session, "page_state_id": state, "action": submit}
            )
        )
        with pytest.raises(LoginRefused) as refused:
            await runtime.add_login("bs_unknown", "https://example.com", "alice", PASSWORD)
    assert login_id.startswith("lg_")
    assert [answer.envelope["status"] for answer in answers] == ["completed"] * 3
    assert all(PASSWORD not in answer.for_model() for answer in answers)
    assert (refused.value.status, refused.value.codes) == (404, ("not_found",))
    assert PASSWORD not in str(refused.value)
