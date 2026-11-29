"""Provider secrets from files (PC-022, AGENTS.md credential protection)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from grenslan.config.secrets import MAX_CA_BYTES, MAX_SECRET_BYTES, SecretStore, SecretUnavailable

from tls_fixtures import make_tls_material

pytestmark = pytest.mark.gate("F-G14")

TOKEN = "ghp_EXAMPLEexample0123456789"  # noqa: S105 - a fixture, not a credential


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    root = tmp_path / "secrets"
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    return root


def put(directory: Path, name: str, content: bytes, mode: int = 0o400) -> Path:
    path = directory / name
    path.write_bytes(content)
    path.chmod(mode)
    return path


@pytest.mark.parametrize("content", [TOKEN.encode(), (TOKEN + "\n").encode(), (TOKEN + "\r\n").encode()])
def test_a_token_file_is_read_without_its_trailing_line_break(directory: Path, content: bytes) -> None:
    put(directory, "github_token", content)
    assert SecretStore(directory).read("github_token") == TOKEN


def test_docker_style_read_only_files_are_accepted(directory: Path) -> None:
    put(directory, "github_token", TOKEN.encode(), mode=0o444)
    assert SecretStore(directory).read("github_token") == TOKEN


def test_kubernetes_style_links_inside_the_directory_are_followed(directory: Path) -> None:
    version = directory / "..2026_11_28_00_00_00.000000001"
    version.mkdir()
    put(version, "github_token", TOKEN.encode())
    (directory / "..data").symlink_to(version.name)
    (directory / "github_token").symlink_to("..data/github_token")
    assert SecretStore(directory).read("github_token") == TOKEN


def test_a_link_leaving_the_directory_is_refused(directory: Path, tmp_path: Path) -> None:
    put(tmp_path, "outside", TOKEN.encode())
    (directory / "github_token").symlink_to(tmp_path / "outside")
    with pytest.raises(SecretUnavailable, match="outside the secrets directory"):
        SecretStore(directory).read("github_token")


@pytest.mark.parametrize("reference", ["../outside", "a/b", "", ".hidden", "UPPER"])
def test_references_must_be_plain_names(directory: Path, reference: str) -> None:
    with pytest.raises(SecretUnavailable, match="not a valid file name"):
        SecretStore(directory).read(reference)


@pytest.mark.parametrize("mode", [0o620, 0o602, 0o666])
def test_files_writable_by_others_are_refused(directory: Path, mode: int) -> None:
    put(directory, "token", TOKEN.encode(), mode=mode)
    with pytest.raises(SecretUnavailable, match="writable by group or others"):
        SecretStore(directory).read("token")


def test_a_directory_writable_by_others_is_refused(directory: Path) -> None:
    put(directory, "token", TOKEN.encode())
    directory.chmod(0o777)
    with pytest.raises(SecretUnavailable, match="directory is writable"):
        SecretStore(directory).read("token")


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"", "one token"),
        (b"\n", "one token"),
        (b"two words", "one token"),
        (b"tab\there", "one token"),
        (b"bell\x07", "one token"),
        (b"\xff\xfe", "not UTF-8"),
        (b"x" * (MAX_SECRET_BYTES + 1), "exceeds"),
    ],
)
def test_malformed_content_is_refused_without_revealing_it(directory: Path, content: bytes, reason: str) -> None:
    put(directory, "token", content)
    with pytest.raises(SecretUnavailable, match=reason) as raised:
        SecretStore(directory).read("token")
    if content.strip():
        assert content.decode("utf-8", "replace")[:20] not in str(raised.value)


def test_missing_and_non_regular_files_are_refused(directory: Path) -> None:
    with pytest.raises(SecretUnavailable, match="cannot be read"):
        SecretStore(directory).read("absent")
    os.mkfifo(directory / "pipe", 0o600)
    (directory / "folder").mkdir()
    for name in ("pipe", "folder"):
        with pytest.raises(SecretUnavailable):
            SecretStore(directory).read(name)


def test_the_directory_must_be_absolute() -> None:
    with pytest.raises(ValueError, match="absolute"):
        SecretStore(Path("relative"))


# Private CA bundles


@pytest.fixture
def ca_pem(tmp_path: Path) -> bytes:
    return make_tls_material(tmp_path).ca_file.read_bytes()


@pytest.mark.gate("F-G06", "F-G14")
def test_a_ca_bundle_is_returned_as_checked_pem_text(directory: Path, ca_pem: bytes) -> None:
    put(directory, "corp_ca", ca_pem)
    assert SecretStore(directory).ca_bundle("corp_ca") == ca_pem.decode()


@pytest.mark.gate("F-G14")
def test_ca_file_outside_or_writable_is_refused(directory: Path, ca_pem: bytes, tmp_path: Path) -> None:
    """A CA bundle gets the same location and permission checks as a secret; nothing is loaded otherwise."""
    outside = tmp_path / "outside.pem"
    outside.write_bytes(ca_pem)
    (directory / "escapes").symlink_to(outside)
    put(directory, "writable", ca_pem, mode=0o664)
    put(directory, "huge", b"-" * (MAX_CA_BYTES + 1))
    put(directory, "not_pem", b"not a certificate")
    put(directory, "empty", b"")
    put(directory, "binary", b"\xff\xfe" + ca_pem)
    store = SecretStore(directory)
    for name in ("escapes", "writable", "huge", "not_pem", "empty", "binary", "absent", "../x"):
        with pytest.raises(SecretUnavailable) as raised:
            store.ca_bundle(name)
        assert "BEGIN" not in str(raised.value)
