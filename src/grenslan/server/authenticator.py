"""Bearer authentication across both TC-048 profiles.

A bearer token is first looked up among the operator-issued application
credentials. If it is not one of them and OAuth is configured, it is validated
as an access token. Either way, every failure is the same ``401``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from grenslan.search.cursors import Owner
from grenslan.server.auth import ApplicationCredential, AuthenticationFailed, CredentialStore, bearer_token
from grenslan.server.oauth import AccessTokenValidator, InvalidAccessToken, TokenPrincipal

Principal = ApplicationCredential | TokenPrincipal


class Authenticator:
    def __init__(self, credentials: CredentialStore, tokens: AccessTokenValidator | None = None) -> None:
        self.credentials = credentials
        self.tokens = tokens

    def authenticate(self, authorization: Sequence[bytes]) -> Principal:
        token = bearer_token(authorization)
        credential = self.credentials.lookup(token)
        if credential is not None:
            return credential
        if self.tokens is None:
            raise AuthenticationFailed("unknown_credential")
        try:
            return self.tokens.validate(token.decode("ascii"))
        except InvalidAccessToken as error:
            # A value that is not JWT-shaped was meant as an application credential.
            reason = "unknown_credential" if error.reason == "malformed" else f"token_{error.reason}"
            raise AuthenticationFailed(reason) from None

    def watch(self, principal: Principal, callback: Callable[[], None]) -> Callable[[], None]:
        """Call ``callback`` once if the principal is revoked or its grant changes."""
        if isinstance(principal, TokenPrincipal):
            if self.tokens is None:
                callback()
                return lambda: None
            return self.tokens.watch(principal, callback)
        return self.credentials.watch(principal, callback)

    def still_reaches(self, principal: object, owner: Owner, tool: str) -> bool:
        """Whether some current authority can still act as ``owner`` with ``tool`` (EXECUTION-DESIGN.md E6).

        For an application credential: a current credential of the same
        application that permits ``tool`` and either delegates identity or has
        exactly the owner's fixed user, agent and instance. For an access token:
        the issuer settings and key that admitted it are unchanged and it
        permits ``tool``; its expiry alone does not end reach.
        """
        application, *identity = owner
        if isinstance(principal, TokenPrincipal):
            return (
                self.tokens is not None
                and principal.application_id == application
                and tool in principal.permissions
                and self.tokens.trusts(principal)
            )
        if not isinstance(principal, ApplicationCredential):
            return False
        return any(
            credential.application_id == application
            and tool in credential.permissions
            and _produces(credential, identity)
            for credential in self.credentials.current()
        )

    def on_replace(self, callback: Callable[[], None]) -> None:
        """Call ``callback`` after every credential or access-token configuration replacement."""
        self.credentials.on_replace(callback)
        if self.tokens is not None:
            self.tokens.on_replace(callback)

    def challenge(self, *, token_presented: bool) -> str:
        """The ``WWW-Authenticate`` value for a 401 (RFC 6750, RFC 9728)."""
        parameters = ['realm="grenslan"']
        if self.tokens is not None:
            parameters.append(f'resource_metadata="{self.tokens.metadata_url}"')
        if token_presented:
            parameters.append('error="invalid_token"')
        return "Bearer " + ", ".join(parameters)


def _produces(credential: ApplicationCredential, identity: list[str | None]) -> bool:
    """Whether a request with ``credential`` can carry exactly this user, agent and instance.

    Without delegation the context is the credential's fixed identity. With
    delegation a header may set each identity but never clear a fixed one, so
    an identity the owner lacks must be one the credential lacks too.
    """
    fixed = [credential.user_id, credential.agent_id, credential.instance_id]
    if not credential.delegation:
        return fixed == identity
    return all(wanted is not None or default is None for wanted, default in zip(identity, fixed, strict=True))
