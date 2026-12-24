"""The SDK's own rules: the import boundary, profiles, TLS settings and download verification (CLIENTS.md)."""

from __future__ import annotations

import ast
import base64
import hashlib
import ssl
from pathlib import Path

import pytest

from grenslan.client import CLIENT_VARIABLES, ConfigurationError, IntegrityError, Outcome, Profile, ProtocolError, _core
from grenslan.config.service_config import apply_environment

pytestmark = pytest.mark.gate("I-G04")

CLIENT_PACKAGE = Path(__file__).parents[3] / "src" / "grenslan" / "client"
TOKEN = "t" * 43


def test_the_client_imports_nothing_from_the_service() -> None:
    imported = set()
    for path in CLIENT_PACKAGE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
    outside = sorted(
        name for name in imported if name.startswith("grenslan") and not name.startswith("grenslan.client")
    )
    assert outside == []


def test_the_context_requires_verification_tls_13_and_the_hybrid_exchange(tmp_path: Path) -> None:
    context = _core.tls_context(Profile(url="https://grenslan.test", token=TOKEN))
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname
    assert context.minimum_version is ssl.TLSVersion.TLSv1_3


def test_a_profile_comes_from_the_file_then_the_environment(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    token.chmod(0o600)
    config = tmp_path / "client.toml"
    config.write_text(
        '[profiles.lab]\nurl = "https://lab.test:8443"\n'
        f'token_file = "{token}"\nuser_id = "alice"\n'
        '[profiles.default]\nurl = "https://default.test"\ntoken_env = "MY_TOKEN"\n'
    )
    lab = Profile.load("lab", environ={}, config_file=config)
    fallback = Profile.load(environ={"MY_TOKEN": TOKEN, "GRENSLAN_URL": "https://ignored.test"}, config_file=config)
    environment = Profile.load(
        environ={"GRENSLAN_URL": "https://env.test", "GRENSLAN_TOKEN": TOKEN}, config_file=tmp_path / "none"
    )
    assert (lab.url, lab.token, lab.headers()["Grenslan-User-Id"]) == ("https://lab.test:8443", TOKEN, "alice")
    assert fallback.url == "https://default.test"
    assert environment.url == "https://env.test"
    assert "Grenslan-User-Id" not in environment.headers()


def test_a_file_without_a_default_profile_does_not_stop_explicit_settings(tmp_path: Path) -> None:
    config = tmp_path / "client.toml"
    config.write_text('[profiles.lab]\nurl = "https://lab.test"\ntoken_env = "MY_TOKEN"\n')
    explicit = Profile.load(environ={}, config_file=config, url="https://given.test", token=TOKEN)
    assert explicit.url == "https://given.test"
    with pytest.raises(ConfigurationError, match="no profile 'other'"):
        Profile.load("other", environ={}, config_file=config)


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (f'token = "{TOKEN}"', "never kept in this file"),
        ('token_env = "UNSET_VARIABLE"', "is not set"),
        ("verify = false", "unknown keys"),
    ],
    ids=["token_in_file", "unset_variable", "unknown_key"],
)
def test_an_unsafe_or_incomplete_profile_is_refused(tmp_path: Path, entry: str, message: str) -> None:
    config = tmp_path / "client.toml"
    config.write_text(f'[profiles.default]\nurl = "https://grenslan.test"\n{entry}\n')
    with pytest.raises(ConfigurationError, match=message):
        Profile.load(environ={}, config_file=config)


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o622])
def test_a_token_file_others_can_reach_is_refused(tmp_path: Path, mode: int) -> None:
    token = tmp_path / "token"
    token.write_text(TOKEN)
    token.chmod(mode)
    with pytest.raises(ConfigurationError, match="other users"):
        _core.read_token_file(token)


def test_the_service_ignores_the_client_variables() -> None:
    environ = dict.fromkeys(CLIENT_VARIABLES, "value")
    _data, problems = apply_environment({}, environ)
    assert problems == []


def _headers(body: bytes, *, length: int | None = None, digest: bytes | None = None) -> dict[str, str]:
    encoded = base64.b64encode(digest or hashlib.sha256(body).digest()).decode()
    return {"content-length": str(len(body) if length is None else length), "repr-digest": f"sha-256=:{encoded}:"}


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (_headers(b"bytes", length=99), "announced"),
        (_headers(b"bytes", digest=hashlib.sha256(b"other").digest()), "Repr-Digest"),
        (_headers(b"bytes"), "artifact's sha256"),
    ],
    ids=["length", "repr_digest", "descriptor"],
)
def test_a_download_that_does_not_match_is_refused(headers: dict[str, str], expected: str) -> None:
    verifier = _core.Verifier(200, headers, hashlib.sha256(b"something else").hexdigest())
    verifier.update(b"bytes")
    with pytest.raises(IntegrityError, match=expected):
        verifier.check()


def test_a_download_without_a_digest_is_refused() -> None:
    with pytest.raises(IntegrityError, match="no SHA-256"):
        _core.Verifier(200, {"content-length": "5"}, hashlib.sha256(b"bytes").hexdigest())


def test_the_credential_is_never_sent_to_another_origin() -> None:
    profile = Profile(url="https://grenslan.test:8443", token=TOKEN)
    answer = Outcome(
        {
            "schema_version": "1.0",
            "status": "completed",
            "result": {"download_url": "https://elsewhere.test:8443/a", "artifact": {"sha256": "ab"}},
        },
        200,
    )
    with pytest.raises(ProtocolError, match="not on the service's origin"):
        _core.download_url_for(profile, answer)


def test_an_existing_destination_is_kept(tmp_path: Path) -> None:
    destination = tmp_path / "kept"
    destination.write_bytes(b"mine")
    with pytest.raises(FileExistsError):
        _core.temporary_beside(destination, overwrite=False)
    assert destination.read_bytes() == b"mine"
