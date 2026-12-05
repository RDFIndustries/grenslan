"""User logins supplied to one browser session, held in memory and bound to an origin (TC-059).

A consumer's runtime supplies a user's login through the REST login route,
outside any model's context. The session holds it here until it closes,
expires, is lost or revoked, or the service stops. A login is typed only into
a page of its own origin. Its username and password never appear in a
``repr``, an exception message or a log line, and it cannot be pickled.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Literal, NoReturn
from urllib.parse import urlsplit

from grenslan.config.service_config import is_host

MAX_LOGINS_PER_SESSION = 4
MAX_ORIGIN_CHARS = 2048
MAX_SECRET_CHARS = 1024
MAX_SECRET_UTF8_BYTES = 4096

LoginField = Literal["origin", "username", "password"]


class LoginRefused(ValueError):
    """A login the session does not accept; ``field`` names the offending part, or ``None`` for the session's limit.

    The message describes the problem and never quotes a value.
    """

    def __init__(self, field: LoginField | None, message: str) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class Login:
    login_id: str
    origin: str
    username: str = field(repr=False)
    password: str = field(repr=False)

    def __repr__(self) -> str:
        return f"Login({self.login_id}, {self.origin})"

    __str__ = __repr__

    def __reduce__(self) -> NoReturn:
        raise TypeError("a login cannot be serialized")


def normalize_origin(value: str) -> str:
    """``value`` as ``https://host[:port]``, lower case and without the default port; raises ``LoginRefused``."""
    if len(value) > MAX_ORIGIN_CHARS or any(ord(char) < 0x21 or ord(char) == 0x7F for char in value):
        raise LoginRefused("origin", "the origin must be an https origin")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise LoginRefused("origin", "the origin must be an https origin") from None
    host = parts.hostname
    if (
        parts.scheme.lower() != "https"
        or host is None
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or "?" in value
        or "#" in value
        or not is_host(host)
    ):
        raise LoginRefused("origin", "the origin must be an https origin: scheme, host and optional port only")
    netloc = host.lower() if ":" not in host else f"[{host.lower()}]"
    if port is not None and port != 443:
        netloc = f"{netloc}:{port}"
    return f"https://{netloc}"


def _check_secret(name: Literal["username", "password"], value: str) -> None:
    if not value:
        raise LoginRefused(name, f"the {name} must not be empty")
    if len(value) > MAX_SECRET_CHARS or len(value.encode("utf-8", "surrogatepass")) > MAX_SECRET_UTF8_BYTES:
        raise LoginRefused(name, f"the {name} is longer than {MAX_SECRET_CHARS} characters")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise LoginRefused(name, f"the {name} must not contain control characters")


class LoginVault:
    """One browser session's logins, at most ``MAX_LOGINS_PER_SESSION``."""

    __slots__ = ("_logins",)

    def __init__(self) -> None:
        self._logins: dict[str, Login] = {}

    def __repr__(self) -> str:
        return f"LoginVault({len(self._logins)} logins)"

    __str__ = __repr__

    def __reduce__(self) -> NoReturn:
        raise TypeError("a login vault cannot be serialized")

    def __len__(self) -> int:
        return len(self._logins)

    def add(self, origin: str, username: str, password: str) -> Login:
        if len(self._logins) >= MAX_LOGINS_PER_SESSION:
            raise LoginRefused(None, f"a browser session holds at most {MAX_LOGINS_PER_SESSION} logins")
        normalized = normalize_origin(origin)
        _check_secret("username", username)
        _check_secret("password", password)
        login = Login("lg_" + secrets.token_urlsafe(24), normalized, username, password)
        self._logins[login.login_id] = login
        return login

    def get(self, login_id: str) -> Login | None:
        return self._logins.get(login_id)

    def clear(self) -> None:
        self._logins.clear()
