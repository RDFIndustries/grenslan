"""Continuation state for the inspection tools: opaque, owner-scoped, tool-scoped, request-scoped and expiring."""

from __future__ import annotations

import pytest

from grenslan.service.continuations import ContinuationState, ContinuationStore, fingerprint

OWNER = ("app-a", "user-1", "agent-1", "i-1")
OTHER = ("app-a", "user-2", "agent-1", "i-1")
ARGS = {"resource_uri": "grenslan://artifacts/art_x", "max_chars": 10}


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def state(**changes: object) -> ContinuationState:
    values: dict[str, object] = {
        "owner": OWNER,
        "tool": "web_read",
        "fingerprint": fingerprint(ARGS),
        "original_id": "art_x",
        "structured_id": "art_s",
        "position": 10,
        "chain_start": 0,
    }
    values.update(changes)
    return ContinuationState(**values)  # type: ignore[arg-type]


def test_a_token_resolves_for_its_owner_tool_and_request() -> None:
    store = ContinuationStore(lifetime_seconds=60)
    token = store.issue(state())
    assert token.startswith("cnt_")
    assert len(token) <= 512
    assert store.resolve(token, OWNER, "web_read", fingerprint(ARGS)) == state()
    # A token may be presented again until it expires.
    assert store.resolve(token, OWNER, "web_read", fingerprint(ARGS)) == state()


@pytest.mark.gate("E-G07")
@pytest.mark.parametrize(
    ("owner", "tool", "arguments"),
    [
        (OTHER, "web_read", ARGS),
        (OWNER, "web_find", ARGS),
        (OWNER, "web_read", {**ARGS, "max_chars": 11}),
    ],
)
def test_a_token_is_refused_outside_its_scope(owner: tuple[str, ...], tool: str, arguments: dict[str, object]) -> None:
    store = ContinuationStore(lifetime_seconds=60)
    token = store.issue(state())
    assert store.resolve(token, owner, tool, fingerprint(arguments)) is None  # type: ignore[arg-type]


@pytest.mark.gate("E-G07")
def test_unknown_and_expired_tokens_are_refused() -> None:
    clock = Clock()
    store = ContinuationStore(lifetime_seconds=60, clock=clock)
    token = store.issue(state())
    assert store.resolve("cnt_forged", OWNER, "web_read", fingerprint(ARGS)) is None
    clock.now += 60
    assert store.resolve(token, OWNER, "web_read", fingerprint(ARGS)) is None


def test_the_oldest_token_is_dropped_at_capacity() -> None:
    store = ContinuationStore(lifetime_seconds=60, max_tokens=2)
    first = store.issue(state(position=1))
    second = store.issue(state(position=2))
    third = store.issue(state(position=3))
    assert store.resolve(first, OWNER, "web_read", fingerprint(ARGS)) is None
    assert store.resolve(second, OWNER, "web_read", fingerprint(ARGS)) is not None
    assert store.resolve(third, OWNER, "web_read", fingerprint(ARGS)) is not None


def test_the_fingerprint_ignores_continuation_execution_and_key_order() -> None:
    plain = fingerprint({"a": 1, "b": [1, 2]})
    assert fingerprint({"b": [1, 2], "a": 1}) == plain
    assert fingerprint({"a": 1, "b": [1, 2], "continuation": "cnt_x", "execution": {"mode": "sync"}}) == plain
    assert fingerprint({"a": 2, "b": [1, 2]}) != plain


def test_lifetime_and_capacity_must_be_positive() -> None:
    with pytest.raises(ValueError, match="must be positive"):
        ContinuationStore(lifetime_seconds=0)
    with pytest.raises(ValueError, match="must be positive"):
        ContinuationStore(lifetime_seconds=1, max_tokens=0)
