"""What the synchronous and asynchronous clients share: profiles, outcomes, errors, TLS and verification.

Nothing here imports the service. The clients reach Grenslan only through its
public REST interface over HTTPS (docs/implementation/CLIENTS.md).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import ssl
import stat
import tomllib
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROFILE_VARIABLE = "GRENSLAN_PROFILE"
CLIENT_CONFIG_VARIABLE = "GRENSLAN_CLIENT_CONFIG"
URL_VARIABLE = "GRENSLAN_URL"
TOKEN_VARIABLE = "GRENSLAN_TOKEN"  # noqa: S105 - the name of a variable, not a token
TOKEN_FILE_VARIABLE = "GRENSLAN_TOKEN_FILE"  # noqa: S105 - the name of a variable, not a token
CA_FILE_VARIABLE = "GRENSLAN_CA_FILE"
CLIENT_VARIABLES = frozenset(
    {PROFILE_VARIABLE, CLIENT_CONFIG_VARIABLE, URL_VARIABLE, TOKEN_VARIABLE, TOKEN_FILE_VARIABLE, CA_FILE_VARIABLE}
)
"""The client's own variables; the service ignores them, so both can share an environment."""

DEFAULT_CLIENT_CONFIG = Path("~/.config/grenslan/client.toml")
TLS_GROUPS = "*X25519MLKEM768:SecP256r1MLKEM768:SecP384r1MLKEM1024"
"""Hybrid post-quantum groups only: Grenslan's endpoint accepts nothing else."""

TOOL_PATH = "/api/v1/tools/"
UPLOAD_PATH = "/api/v1/uploads"
FAILED_STATUSES = frozenset({"failed", "cancelled", "timed_out", "interrupted"})
RUNNING_STATES = frozenset({"queued", "running"})
_IDENTITY_HEADERS = {
    "user_id": "Grenslan-User-Id",
    "agent_id": "Grenslan-Agent-Id",
    "instance_id": "Grenslan-Instance-Id",
}
_MAX_TOKEN_FILE_BYTES = 64 * 1024


class GrenslanError(Exception):
    """Every error the client raises."""


class ConfigurationError(GrenslanError):
    """The profile is incomplete or unsafe: no URL or token, a non-HTTPS URL, a token file others can read."""


class TransportError(GrenslanError):
    """No answer: the connection failed or the server's certificate was not verified."""


class ProtocolError(GrenslanError):
    """An answer that is not a Grenslan response."""


class Refused(GrenslanError):
    """An HTTP refusal answered with ``{"error": code}`` instead of an envelope."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"HTTP {status}: {code}")
        self.status = status
        self.code = code


class AuthenticationError(Refused):
    """The service did not accept the credential (HTTP 401)."""


class IntegrityError(GrenslanError):
    """Downloaded bytes did not match their announced length or digest; nothing was kept."""


class ToolFailed(GrenslanError):
    """A tool call ended ``failed``, ``cancelled``, ``timed_out`` or ``interrupted``."""

    def __init__(self, outcome: Outcome) -> None:
        issues = "; ".join(f"{issue.get('code')}: {issue.get('message')}" for issue in outcome.issues)
        super().__init__(f"{outcome.status}: {issues}" if issues else outcome.status)
        self.outcome = outcome


@dataclass(frozen=True)
class Outcome:
    """A tool call's envelope as the service sent it."""

    raw: Mapping[str, Any]
    http_status: int

    @property
    def status(self) -> str:
        return str(self.raw.get("status"))

    @property
    def issues(self) -> list[dict[str, Any]]:
        return list(self.raw.get("issues") or [])

    @property
    def result(self) -> Any:
        return self.raw.get("result")

    @property
    def operation(self) -> dict[str, Any] | None:
        return self.raw.get("operation")

    @property
    def request_id(self) -> str | None:
        return self.raw.get("request_id")

    @property
    def effective_mode(self) -> str | None:
        return self.raw.get("effective_mode")

    @property
    def artifact(self) -> dict[str, Any] | None:
        """The stored artifact of an upload."""
        return self.raw.get("artifact")

    @property
    def ok(self) -> bool:
        return self.status == "completed"

    @property
    def failed(self) -> bool:
        return self.status in FAILED_STATUSES

    def raise_for_failure(self) -> Outcome:
        if self.failed:
            raise ToolFailed(self)
        return self


@dataclass(frozen=True)
class Profile:
    """Where the service is and who is calling."""

    url: str
    token: str = field(repr=False)
    ca_file: Path | None = None
    user_id: str | None = None
    agent_id: str | None = None
    instance_id: str | None = None

    def __post_init__(self) -> None:
        parsed = urllib.parse.urlsplit(self.url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ConfigurationError("the service URL must be an https:// URL")
        if parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise ConfigurationError("the service URL must not carry credentials, a query or a fragment")
        if not self.token or any(ord(character) < 0x21 for character in self.token):
            raise ConfigurationError("the token is empty or holds whitespace or control characters")

    @property
    def base(self) -> str:
        return self.url.rstrip("/")

    @property
    def origin(self) -> tuple[str, str, int]:
        return _origin(self.url)

    def headers(self) -> dict[str, str]:
        headers = {"Authorization": "Bearer " + self.token}
        for name, header in _IDENTITY_HEADERS.items():
            value = getattr(self, name)
            if value is not None:
                headers[header] = value
        return headers

    @classmethod
    def load(
        cls,
        name: str | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        config_file: Path | None = None,
        **overrides: Any,
    ) -> Profile:
        """The profile from the arguments, the named profile of the client file, then the variables."""
        env = os.environ if environ is None else environ
        settings: dict[str, Any] = {}
        name = name or env.get(PROFILE_VARIABLE)
        path = config_file or Path(env.get(CLIENT_CONFIG_VARIABLE) or DEFAULT_CLIENT_CONFIG).expanduser()
        if path.is_file():
            settings = _profile_from_file(path, name or "default", env, required=name is not None)
        elif name is not None:
            raise ConfigurationError(f"profile {name!r}: no client file at {path}")
        if URL_VARIABLE in env:
            settings.setdefault("url", env[URL_VARIABLE])
        if CA_FILE_VARIABLE in env:
            settings.setdefault("ca_file", env[CA_FILE_VARIABLE])
        if "token" not in settings:
            if TOKEN_VARIABLE in env:
                settings["token"] = env[TOKEN_VARIABLE]
            elif TOKEN_FILE_VARIABLE in env:
                settings["token"] = read_token_file(Path(env[TOKEN_FILE_VARIABLE]))
        settings.update({key: value for key, value in overrides.items() if value is not None})
        for required in ("url", "token"):
            if not settings.get(required):
                raise ConfigurationError(f"no {required}: set it in a profile, as an argument or in the environment")
        ca_file = settings.get("ca_file")
        return cls(
            url=str(settings["url"]),
            token=str(settings["token"]),
            ca_file=None if ca_file is None else Path(ca_file).expanduser(),
            user_id=settings.get("user_id"),
            agent_id=settings.get("agent_id"),
            instance_id=settings.get("instance_id"),
        )


_PROFILE_KEYS = frozenset({"url", "ca_file", "token_file", "token_env", "user_id", "agent_id", "instance_id"})


def _profile_from_file(path: Path, name: str, env: Mapping[str, str], *, required: bool) -> dict[str, Any]:
    """The named profile's settings; a file without ``default`` gives none unless that name was asked for."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigurationError(f"{path}: cannot be read as TOML: {error}") from None
    profiles = data.get("profiles")
    if not isinstance(profiles, dict) or not isinstance(profiles.get(name), dict):
        if not required and (profiles is None or isinstance(profiles, dict)):
            return {}
        raise ConfigurationError(f"{path}: has no profile {name!r}")
    entry: dict[str, Any] = profiles[name]
    unknown = sorted(set(entry) - _PROFILE_KEYS)
    if unknown:
        hint = " (a token is never kept in this file: use token_file or token_env)" if "token" in unknown else ""
        raise ConfigurationError(f"{path}: profile {name!r}: unknown keys {', '.join(unknown)}{hint}")
    if not all(isinstance(value, str) for value in entry.values()):
        raise ConfigurationError(f"{path}: profile {name!r}: every value must be a string")
    settings: dict[str, Any] = {
        key: entry[key] for key in ("url", "ca_file", "user_id", "agent_id", "instance_id") if key in entry
    }
    if "token_file" in entry and "token_env" in entry:
        raise ConfigurationError(f"{path}: profile {name!r}: give token_file or token_env, not both")
    if "token_file" in entry:
        settings["token"] = read_token_file(Path(entry["token_file"]).expanduser())
    elif "token_env" in entry:
        if entry["token_env"] not in env:
            raise ConfigurationError(f"profile {name!r}: the variable {entry['token_env']} is not set")
        settings["token"] = env[entry["token_env"]]
    return settings


def read_token_file(path: Path) -> str:
    """One token line; a file other users can read or write is refused."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as error:
        raise ConfigurationError(f"the token file {path} cannot be opened: {error.strerror}") from None
    with os.fdopen(descriptor, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ConfigurationError(f"the token file {path} is not a regular file")
        if info.st_mode & 0o077:
            raise ConfigurationError(f"the token file {path} is readable or writable by other users (chmod 600)")
        raw = file.read(_MAX_TOKEN_FILE_BYTES + 1)
    if len(raw) > _MAX_TOKEN_FILE_BYTES:
        raise ConfigurationError(f"the token file {path} is too large to hold one token")
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise ConfigurationError(f"the token file {path} is not ASCII text") from None
    return text.removesuffix("\n").removesuffix("\r")


def tls_context(profile: Profile) -> ssl.SSLContext:
    """TLS 1.3 with a hybrid post-quantum key exchange, verified against the profile's CA or the system store.

    Verification cannot be turned off and nothing falls back to an unverified or plaintext connection.
    """
    try:
        context = ssl.create_default_context(cafile=None if profile.ca_file is None else str(profile.ca_file))
    except (OSError, ssl.SSLError) as error:
        raise ConfigurationError(f"the CA file {profile.ca_file} cannot be used: {error}") from None
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    try:
        context.set_groups(TLS_GROUPS)
    except ssl.SSLError, ValueError, AttributeError:
        raise ConfigurationError(
            f"this Python's TLS library ({ssl.OPENSSL_VERSION}) cannot offer the hybrid post-quantum key exchange "
            "Grenslan requires (Python 3.15, or OpenSSL 3.5 or later)"
        ) from None
    return context


def tool_body(arguments: Mapping[str, Any], mode: str | None, timeout_ms: int | None) -> bytes:
    body = dict(arguments)
    if mode is not None or timeout_ms is not None:
        execution = dict(body.get("execution") or {})
        if mode is not None:
            execution["mode"] = mode
        if timeout_ms is not None:
            execution["timeout_ms"] = timeout_ms
        body["execution"] = execution
    return json.dumps(body, separators=(",", ":")).encode()


def check_tool_name(tool: str) -> str:
    if not tool or not all(character.isascii() and (character.isalnum() or character == "_") for character in tool):
        raise ValueError(f"not a tool name: {tool!r}")
    return tool


def outcome_of(status: int, content_type: str | None, body: bytes) -> Outcome:
    """The envelope of an answer, or the exception its refusal stands for."""
    try:
        decoded = json.loads(body) if body else None
    except ValueError:
        decoded = None
    if not isinstance(decoded, dict) or not (content_type or "").startswith("application/json"):
        raise ProtocolError(f"HTTP {status}: the answer is not a Grenslan JSON response")
    if "status" in decoded and "schema_version" in decoded:
        return Outcome(decoded, status)
    code = decoded.get("error")
    if isinstance(code, str):
        if status == 401:
            raise AuthenticationError(status, code)
        raise Refused(status, code)
    raise ProtocolError(f"HTTP {status}: the answer is neither an envelope nor a refusal")


def download_url_for(profile: Profile, answer: Outcome) -> tuple[str, str]:
    """The download URL ``artifact_get`` gave, and the artifact's SHA-256; credentials go only to the service."""
    answer.raise_for_failure()
    result = answer.result or {}
    url, artifact = result.get("download_url"), result.get("artifact") or {}
    sha256 = artifact.get("sha256")
    if not isinstance(url, str) or not isinstance(sha256, str):
        raise ProtocolError("artifact_get gave no download URL or digest")
    if _origin(url) != profile.origin:
        raise ProtocolError("the download URL is not on the service's origin; the credential is not sent there")
    return url, sha256.lower()


def repr_digest(value: str | None) -> bytes | None:
    """The SHA-256 of a ``Repr-Digest`` header (RFC 9530), or None."""
    for member in (value or "").split(","):
        name, separator, encoded = member.strip().partition("=")
        if separator != "=" or name.strip().lower() != "sha-256":
            continue
        if len(encoded) < 2 or not (encoded.startswith(":") and encoded.endswith(":")):
            return None
        try:
            digest = base64.b64decode(encoded[1:-1], validate=True)
        except binascii.Error:
            return None
        return digest if len(digest) == hashlib.sha256().digest_size else None
    return None


class Verifier:
    """Checks a download as it is written: length, ``Repr-Digest`` and the descriptor's SHA-256."""

    def __init__(self, status: int, headers: Mapping[str, str], expected_sha256: str) -> None:
        if status != 200:
            raise Refused(status, "download_refused")
        self._announced = headers.get("content-length")
        self._digest = repr_digest(headers.get("repr-digest"))
        if self._digest is None:
            raise IntegrityError("the download carries no SHA-256 Repr-Digest")
        self._expected = expected_sha256
        self._hasher = hashlib.sha256()
        self.received = 0

    def update(self, chunk: bytes) -> None:
        self._hasher.update(chunk)
        self.received += len(chunk)

    def check(self) -> None:
        if self._announced is None or not self._announced.isdigit() or int(self._announced) != self.received:
            raise IntegrityError(f"received {self.received} bytes, not the announced {self._announced}")
        if self._hasher.digest() != self._digest:
            raise IntegrityError("the bytes do not match the Repr-Digest")
        if self._hasher.hexdigest() != self._expected:
            raise IntegrityError("the bytes do not match the artifact's sha256")


def temporary_beside(destination: Path, overwrite: bool) -> tuple[int, Path]:
    """A new owner-only file in the destination's directory; the destination must not exist unless ``overwrite``."""
    if destination.exists() and not overwrite:
        raise FileExistsError(f"{destination} exists; pass overwrite to replace it")
    directory = destination.parent
    for attempt in range(100):
        candidate = directory / f".{destination.name}.{os.getpid()}.{attempt}.part"
        try:
            return os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), candidate
        except FileExistsError:
            continue
    raise FileExistsError(f"no temporary name is free beside {destination}")


def upload_headers(profile: Profile, file_name: str | None) -> dict[str, str]:
    headers = profile.headers() | {"Content-Type": "application/octet-stream"}
    if file_name is not None:
        headers["Grenslan-File-Name"] = file_name
    return headers


def _origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlsplit(url)
    default = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, (parsed.hostname or "").lower(), parsed.port or default
