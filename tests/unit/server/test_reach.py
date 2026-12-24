"""Whether any remaining authority can still reach an operation (EXECUTION-DESIGN.md E6)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from grenslan.server.auth import ApplicationCredential, CredentialStore, token_digest
from grenslan.server.authenticator import Authenticator
from grenslan.server.oauth import AccessTokenValidator, TokenPolicy, TrustedIssuer

from jwt_fixtures import ISSUER, RESOURCE, SigningKey, claims, rsa_key

pytestmark = pytest.mark.gate("F-G05")

OWNER = ("app-a", "user-1", "agent-1", None)
TOOLS = frozenset({"web_search", "operation_status"})


def credential(name: str, application: str = "app-a", **overrides: Any) -> ApplicationCredential:
    values: dict[str, Any] = {
        "credential_id": name,
        "application_id": application,
        "token_sha256": token_digest(f"token-{name}-" + "x" * 32),
        "permissions": TOOLS,
        "delegation": False,
        "user_id": "user-1",
        "agent_id": "agent-1",
        "instance_id": None,
    }
    values.update(overrides)
    return ApplicationCredential(**values)


@pytest.fixture(scope="module")
def key() -> SigningKey:
    return rsa_key()


@pytest.fixture(scope="module")
def other_key() -> SigningKey:
    return rsa_key("rsa-2")


def issuer(*keys: SigningKey, application: str = "app-q") -> TrustedIssuer:
    return TrustedIssuer(
        issuer=ISSUER,
        application_id=application,
        keys=tuple(k.public_jwk() for k in keys),
        scope_permissions={"grenslan.search": TOOLS},
        user_claim="sub",
    )


def validator(*issuers: TrustedIssuer) -> AccessTokenValidator:
    return AccessTokenValidator(TokenPolicy(resource=RESOURCE, leeway_seconds=30, max_lifetime_seconds=3600), issuers)


def test_same_credential_reaches() -> None:
    original = credential("a")
    assert Authenticator(CredentialStore([original])).still_reaches(original, OWNER, "web_search")


@pytest.mark.parametrize(
    ("replacement", "reaches"),
    [
        (credential("b"), True),
        (credential("b", delegation=True, user_id=None, agent_id=None), True),
        (credential("b", agent_id="agent-2"), False),
        (credential("b", application="app-b"), False),
        (credential("b", permissions=frozenset({"operation_status"})), False),
    ],
)
def test_rotation_reaches_only_through_a_matching_credential(replacement: ApplicationCredential, reaches: bool) -> None:
    original = credential("a")
    store = CredentialStore([original])
    authenticator = Authenticator(store)
    store.replace([replacement])
    assert authenticator.still_reaches(original, OWNER, "web_search") is reaches


def test_revocation_reaches_nothing() -> None:
    original = credential("a")
    store = CredentialStore([original])
    authenticator = Authenticator(store)
    store.replace([])
    assert authenticator.still_reaches(original, OWNER, "web_search") is False


def test_token_expiry_alone_keeps_reach(key: SigningKey) -> None:
    tokens = validator(issuer(key))
    now = time.time()
    principal = tokens.validate(key.sign(claims(scope="grenslan.search", iat=int(now), exp=int(now) + 60)))
    owner = (principal.application_id, principal.user_id, None, None)
    authenticator = Authenticator(CredentialStore([]), tokens)
    assert authenticator.still_reaches(principal, owner, "web_search")
    expired = principal.__class__(**{**{f: getattr(principal, f) for f in principal.__slots__}, "expires_at": 0.0})
    assert authenticator.still_reaches(expired, owner, "web_search")


def test_issuer_key_removal_ends_reach(key: SigningKey, other_key: SigningKey) -> None:
    tokens = validator(issuer(key, other_key))
    principal = tokens.validate(key.sign(claims(scope="grenslan.search")))
    owner = (principal.application_id, principal.user_id, None, None)
    authenticator = Authenticator(CredentialStore([]), tokens)
    tokens.replace([issuer(other_key)])
    assert authenticator.still_reaches(principal, owner, "web_search") is False


def test_issuer_remapped_to_another_application_ends_reach(key: SigningKey) -> None:
    tokens = validator(issuer(key))
    principal = tokens.validate(key.sign(claims(scope="grenslan.search")))
    owner = (principal.application_id, principal.user_id, None, None)
    authenticator = Authenticator(CredentialStore([]), tokens)
    tokens.replace([issuer(key, application="app-other")])
    assert authenticator.still_reaches(principal, owner, "web_search") is False


def test_replacement_callbacks_run_on_every_replacement(key: SigningKey) -> None:
    store = CredentialStore([credential("a")])
    tokens = validator(issuer(key))
    authenticator = Authenticator(store, tokens)
    seen: list[str] = []
    authenticator.on_replace(lambda: seen.append("replaced"))
    store.replace([credential("b")])
    store.replace([])
    tokens.replace([])
    assert seen == ["replaced", "replaced", "replaced"]


def test_a_delegating_credential_cannot_reach_an_owner_without_an_identity_it_always_fills() -> None:
    """Delegation can set an identity but never clear the credential's fixed one, so it cannot produce None there."""
    anonymous = ("app-a", None, None, None)
    original = credential("a", user_id=None, agent_id=None)
    store = CredentialStore([original])
    authenticator = Authenticator(store)
    assert authenticator.still_reaches(original, anonymous, "web_search")
    store.replace([credential("b", delegation=True, user_id="fixed-user", agent_id=None)])
    assert not authenticator.still_reaches(original, anonymous, "web_search")
    store.replace([credential("c", delegation=True, user_id=None, agent_id=None)])
    assert authenticator.still_reaches(original, anonymous, "web_search")
