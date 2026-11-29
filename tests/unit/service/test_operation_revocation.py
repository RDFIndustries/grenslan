"""Operations survive credential rotation and end on revocation (EXECUTION-DESIGN.md E6)."""

from __future__ import annotations

import anyio
import pytest
from operation_fixtures import OPERATION_TOOLS, Harness, caller, harness

from grenslan.server.auth import ApplicationCredential, CredentialStore, token_digest
from grenslan.server.authenticator import Authenticator

from fixture_providers import FixtureBehaviour
from search_fixtures import d

pytestmark = pytest.mark.gate("F-G05")

FAST = FixtureBehaviour(results=(d(1, "https://fast.example/a"),))
SLOW = FixtureBehaviour(results=(d(1, "https://slow.example/a"),), search_delay=30)
PERMISSIONS = frozenset({"web_search", *OPERATION_TOOLS})


def credential(
    name: str,
    application: str = "app-a",
    *,
    delegation: bool = False,
    user: str | None = "user-1",
    agent: str | None = "agent-1",
) -> ApplicationCredential:
    return ApplicationCredential(
        credential_id=name,
        application_id=application,
        token_sha256=token_digest(f"token-{name}-" + "x" * 32),
        permissions=PERMISSIONS,
        delegation=delegation,
        user_id=None if delegation else user,
        agent_id=None if delegation else agent,
        instance_id=None,
    )


async def provider_stopped(h: Harness, provider: str) -> bool:
    with anyio.fail_after(5):
        while not h.calls[provider].contexts:
            await anyio.sleep(0.01)
        while not h.calls[provider].contexts[0].cancellation.requested():
            await anyio.sleep(0.01)
    return True


async def running(h: Harness, operation_id: str, principal: ApplicationCredential) -> None:
    with anyio.fail_after(5):
        while h.calls["slow"].contexts == []:
            await anyio.sleep(0.01)
    assert h.store.find(operation_id, caller()) is not None


async def test_revocation_cancels_and_discards() -> None:
    original = credential("a")
    store = CredentialStore([original])
    async with harness({"slow": SLOW}, reach=Authenticator(store)) as h:
        operation_id = await h.start(principal=original)
        await running(h, operation_id, original)
        store.replace([])
        assert h.store.find(operation_id, caller()) is None
        assert await provider_stopped(h, "slow")


async def test_rotation_keeps_operation_readable() -> None:
    original = credential("a")
    store = CredentialStore([original])
    async with harness({"fast": FAST}, reach=Authenticator(store)) as h:
        operation_id = await h.start(principal=original)
        await h.until_terminal(operation_id)
        store.replace([credential("b", delegation=True)])
        results = await h.results(operation_id)
        assert results["result"]["output"]["result"]["results"]


async def test_rotation_to_matching_fixed_identity_keeps_running_operation() -> None:
    original = credential("a")
    store = CredentialStore([original])
    async with harness({"slow": SLOW}, reach=Authenticator(store)) as h:
        operation_id = await h.start(principal=original)
        await running(h, operation_id, original)
        store.replace([credential("b")])
        record = h.store.find(operation_id, caller())
        assert record is not None
        assert not record.cancellation.requested()
        await h.cancel(operation_id)


async def test_rotation_to_non_matching_fixed_identity_cancels() -> None:
    original = credential("a")
    store = CredentialStore([original])
    async with harness({"slow": SLOW}, reach=Authenticator(store)) as h:
        operation_id = await h.start(principal=original)
        await running(h, operation_id, original)
        store.replace([credential("b", agent="agent-2")])
        assert h.store.find(operation_id, caller()) is None
        assert await provider_stopped(h, "slow")


async def test_rotation_then_revocation_of_replacement() -> None:
    original = credential("a")
    store = CredentialStore([original])
    async with harness({"slow": SLOW}, reach=Authenticator(store)) as h:
        operation_id = await h.start(principal=original)
        await running(h, operation_id, original)
        replacement = credential("b", delegation=True)
        store.replace([replacement])
        assert h.store.find(operation_id, caller()) is not None
        store.replace([])
        assert h.store.find(operation_id, caller()) is None
        assert await provider_stopped(h, "slow")


async def test_rotation_losing_the_originating_tool_cancels() -> None:
    original = credential("a")
    store = CredentialStore([original])
    async with harness({"slow": SLOW}, reach=Authenticator(store)) as h:
        operation_id = await h.start(principal=original)
        await running(h, operation_id, original)
        narrowed = ApplicationCredential(
            credential_id="b",
            application_id="app-a",
            token_sha256=token_digest("token-b-" + "x" * 32),
            permissions=frozenset(OPERATION_TOOLS),
            delegation=True,
            user_id=None,
            agent_id=None,
            instance_id=None,
        )
        store.replace([narrowed])
        assert h.store.find(operation_id, caller()) is None
        assert await provider_stopped(h, "slow")


async def test_revoking_one_application_leaves_another_untouched() -> None:
    mine, theirs = credential("a"), credential("b", application="app-b")
    store = CredentialStore([mine, theirs])
    async with harness({"fast": FAST}, reach=Authenticator(store)) as h:
        kept = await h.start(caller("app-b"), principal=theirs)
        lost = await h.start(principal=mine)
        await h.until_terminal(kept, caller("app-b"))
        store.replace([theirs])
        assert h.store.find(lost, caller()) is None
        assert (await h.status(kept, caller("app-b")))["result"]["operation"]["state"] == "completed"
