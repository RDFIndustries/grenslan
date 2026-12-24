"""User logins held in memory for one browser session, bound to an origin (TC-059)."""

from __future__ import annotations

import pytest

from grenslan.service.logins import (
    MAX_LOGINS_PER_SESSION,
    MAX_ORIGIN_CHARS,
    MAX_SECRET_CHARS,
    LoginRefused,
    LoginVault,
)

pytestmark = pytest.mark.gate("R-G08")

SENTINEL = "s3ntinel-Passw0rd"


def test_a_login_is_found_by_its_id() -> None:
    vault = LoginVault()
    login = vault.add("https://example.org", "alice", SENTINEL)
    assert vault.get(login.login_id) is login
    assert login.origin == "https://example.org"
    assert login.username == "alice"
    assert login.password == SENTINEL
    assert vault.get("unknown") is None


def test_login_ids_are_distinct_and_opaque() -> None:
    vault = LoginVault()
    first = vault.add("https://example.org", "alice", SENTINEL)
    second = vault.add("https://example.org", "alice", SENTINEL)
    assert first.login_id != second.login_id
    assert len(first.login_id) >= 22
    assert "example" not in first.login_id


def test_a_fifth_login_is_refused() -> None:
    vault = LoginVault()
    for _ in range(MAX_LOGINS_PER_SESSION):
        vault.add("https://example.org", "alice", SENTINEL)
    with pytest.raises(LoginRefused) as excinfo:
        vault.add("https://example.org", "alice", SENTINEL)
    assert excinfo.value.field is None
    assert MAX_LOGINS_PER_SESSION == 4


@pytest.mark.parametrize(
    ("origin", "normalized"),
    [
        ("https://Example.ORG", "https://example.org"),
        ("https://example.org:443", "https://example.org"),
        ("https://example.org:8443", "https://example.org:8443"),
        ("https://example.org/", "https://example.org"),
    ],
)
def test_origins_are_normalized(origin: str, normalized: str) -> None:
    assert LoginVault().add(origin, "alice", SENTINEL).origin == normalized


@pytest.mark.parametrize(
    "origin",
    [
        "http://example.org",
        "https://example.org/login",
        "https://example.org?x=1",
        "https://example.org#top",
        "https://user@example.org",
        "https://exa mple.org",
        "https://example.org\n",
        "ftp://example.org",
        "example.org",
        "https://",
        "https://" + "a" * MAX_ORIGIN_CHARS,
    ],
)
def test_an_origin_that_is_not_an_https_origin_is_refused(origin: str) -> None:
    with pytest.raises(LoginRefused) as excinfo:
        LoginVault().add(origin, "alice", SENTINEL)
    assert excinfo.value.field == "origin"


@pytest.mark.parametrize(
    ("username", "password", "field"),
    [
        ("a" * (MAX_SECRET_CHARS + 1), SENTINEL, "username"),
        ("alice", "p" * (MAX_SECRET_CHARS + 1), "password"),
        ("", SENTINEL, "username"),
        ("alice", "", "password"),
        ("é" * 1025, SENTINEL, "username"),
    ],
)
def test_empty_or_oversize_values_are_refused(username: str, password: str, field: str) -> None:
    with pytest.raises(LoginRefused) as excinfo:
        LoginVault().add("https://example.org", username, password)
    assert excinfo.value.field == field


def test_the_repr_never_contains_the_password() -> None:
    vault = LoginVault()
    login = vault.add("https://example.org", "alice", SENTINEL)
    for text in (repr(login), str(login), repr(vault), str(vault)):
        assert SENTINEL not in text
        assert "alice" not in text
    assert login.login_id in repr(login)
    with pytest.raises(LoginRefused) as excinfo:
        vault.add("http://example.org", "alice", SENTINEL)
    assert SENTINEL not in str(excinfo.value)
    assert SENTINEL not in repr(excinfo.value)


def test_cleared_logins_are_gone() -> None:
    vault = LoginVault()
    login = vault.add("https://example.org", "alice", SENTINEL)
    vault.clear()
    assert vault.get(login.login_id) is None
    vault.add("https://example.org", "alice", SENTINEL)
    assert len(vault) == 1


def test_logins_cannot_be_pickled_or_copied_out() -> None:
    import copy
    import pickle

    login = LoginVault().add("https://example.org", "alice", SENTINEL)
    with pytest.raises(TypeError):
        pickle.dumps(login)
    with pytest.raises(TypeError):
        copy.deepcopy(login)
    with pytest.raises(TypeError):
        pickle.dumps(LoginVault())
