"""Configuration backup and restore (AD-414, T-447): an encrypted archive of every file the configuration needs."""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
from pathlib import Path

import pytest
import yaml

from grenslan.cli import check_config, main
from grenslan.config import backup as backup_module
from grenslan.config.backup import (
    MIN_PASSPHRASE_CHARS,
    BackupError,
    create_backup,
    restore_backup,
)
from grenslan.contracts.registry import ToolRegistry
from grenslan.providers.builtin import builtin_registry
from grenslan.server.runner import ConfigPaths, validate_configuration

from fixture_providers import fixture_config
from jwt_fixtures import ec_key
from service_fixtures import QOR_TOKEN, oauth_section, service_data, write_jwks, write_service_file
from tls_fixtures import make_tls_material

pytestmark = pytest.mark.gate("I-G03")

PASSPHRASE = "correct horse battery staple"  # noqa: S105 - a test passphrase, not a credential
SECRET_TEXT = "provider-secret-0123456789"  # noqa: S105 - a marker to look for, not a credential


@pytest.fixture(autouse=True)
def _fast_kdf(monkeypatch: pytest.MonkeyPatch) -> None:
    """The archive records its own work factor; a small one keeps the tests fast."""
    monkeypatch.setattr(backup_module, "SCRYPT_N", 2**12)


def deployment(root: Path) -> dict[str, str]:
    """A valid deployment under ``root`` naming every kind of file a backup carries."""
    config = root / "etc"
    secrets = root / "secrets"
    config.mkdir(parents=True)
    secrets.mkdir(mode=0o700)
    material = make_tls_material(config)
    material.ca_file.rename(root.parent / f"{root.name}-clients-ca.pem")  # what clients trust, not configuration
    jwks = write_jwks(config / "idp.jwks.json", ec_key())
    (secrets / "api_token").write_text(SECRET_TEXT + "\n", encoding="utf-8")
    (secrets / "api_token").chmod(0o600)
    (secrets / ".hidden").write_text("not a secret file", encoding="utf-8")
    hosts = config / "hosts"
    hosts.write_text("192.0.2.10 internal.example\n", encoding="utf-8")
    data = service_data(oauth=oauth_section(jwks), secrets={"directory": str(secrets)})
    data["resolver"] = {"timeout_ms": 2000, "cache": {"max_entries": 0, "max_ttl_seconds": 0}, "hosts_file": str(hosts)}
    service = write_service_file(config / "service.yaml", data, material)
    service.chmod(0o640)
    providers = config / "providers.yaml"
    providers.write_text(yaml.safe_dump(fixture_config()), encoding="utf-8")
    return {"GRENSLAN_SERVICE_CONFIG": str(service), "GRENSLAN_PROVIDER_CONFIG": str(providers)}


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path.relative_to(root)): (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.name.startswith(".")
    }


def test_a_restore_recreates_every_file_and_the_same_authorization(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    environ = deployment(origin)
    archive = tmp_path / "config.backup"
    create_backup(environ, archive, PASSPHRASE)
    before = snapshot(origin)
    shutil.rmtree(origin)

    restored = restore_backup(archive, PASSPHRASE, root=Path("/"))

    assert snapshot(origin) == before
    assert {Path(path) for path in restored} == {origin / name for name in before}
    assert check_config(environ, io.StringIO(), io.StringIO()) == 0
    validated = validate_configuration(
        ConfigPaths.from_environment(environ), environ, ToolRegistry.load(), builtin_registry()
    )
    principal = validated.authenticator.authenticate([f"Bearer {QOR_TOKEN}".encode()])
    assert principal.application_id == "qor"


def test_a_restore_under_another_root_keeps_each_files_absolute_path(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    environ = deployment(origin)
    archive = tmp_path / "config.backup"
    create_backup(environ, archive, PASSPHRASE)
    target = tmp_path / "target"
    restore_backup(archive, PASSPHRASE, root=target)
    service = Path(environ["GRENSLAN_SERVICE_CONFIG"])
    assert (target / service.relative_to("/")).read_bytes() == service.read_bytes()
    assert stat.S_IMODE((target / (origin / "secrets").relative_to("/")).stat().st_mode) == 0o700


def test_the_archive_is_owner_only_and_holds_no_readable_secret(tmp_path: Path) -> None:
    environ = deployment(tmp_path / "origin")
    archive = tmp_path / "config.backup"
    create_backup(environ, archive, PASSPHRASE)
    raw = archive.read_bytes()
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    key = (tmp_path / "origin" / "etc").glob("*key*")
    for secret in [SECRET_TEXT.encode(), *(path.read_bytes()[30:90] for path in key), b"service.yaml", b"qor"]:
        assert secret not in raw


def test_an_existing_archive_is_never_overwritten(tmp_path: Path) -> None:
    environ = deployment(tmp_path / "origin")
    archive = tmp_path / "config.backup"
    archive.write_bytes(b"keep")
    with pytest.raises(BackupError, match="already exists"):
        create_backup(environ, archive, PASSPHRASE)
    assert archive.read_bytes() == b"keep"


def test_a_short_passphrase_is_refused(tmp_path: Path) -> None:
    environ = deployment(tmp_path / "origin")
    with pytest.raises(BackupError, match=f"at least {MIN_PASSPHRASE_CHARS} characters"):
        create_backup(environ, tmp_path / "config.backup", "x" * (MIN_PASSPHRASE_CHARS - 1))
    assert not (tmp_path / "config.backup").exists()


def test_a_secret_link_leading_out_of_the_directory_is_refused(tmp_path: Path) -> None:
    environ = deployment(tmp_path / "origin")
    outside = tmp_path / "outside"
    outside.write_text("elsewhere", encoding="utf-8")
    (tmp_path / "origin" / "secrets" / "escape").symlink_to(outside)
    with pytest.raises(BackupError, match="escape"):
        create_backup(environ, tmp_path / "config.backup", PASSPHRASE)
    assert not (tmp_path / "config.backup").exists()


def test_a_configuration_that_does_not_load_is_not_backed_up(tmp_path: Path) -> None:
    environ = deployment(tmp_path / "origin")
    Path(environ["GRENSLAN_SERVICE_CONFIG"]).write_text("config_version: [", encoding="utf-8")
    with pytest.raises(BackupError, match="service configuration"):
        create_backup(environ, tmp_path / "config.backup", PASSPHRASE)


@pytest.mark.parametrize("damage", ["wrong_passphrase", "flipped_byte", "truncated", "appended"])
def test_a_damaged_archive_or_wrong_passphrase_is_reported_and_nothing_is_written(tmp_path: Path, damage: str) -> None:
    environ = deployment(tmp_path / "origin")
    archive = tmp_path / "config.backup"
    create_backup(environ, archive, PASSPHRASE)
    raw = bytearray(archive.read_bytes())
    passphrase = PASSPHRASE
    if damage == "wrong_passphrase":
        passphrase = PASSPHRASE + "!"
    elif damage == "flipped_byte":
        raw[-40] ^= 0x01
    elif damage == "truncated":
        del raw[-10:]
    else:
        raw += b"\x00"
    archive.write_bytes(bytes(raw))
    target = tmp_path / "target"
    with pytest.raises(BackupError, match="damaged or the passphrase is wrong"):
        restore_backup(archive, passphrase, root=target)
    assert not target.exists()


@pytest.mark.parametrize(
    ("header", "message"),
    [
        (b"not a backup at all\n", "not a Grenslan configuration backup"),
        (b"GRENSLAN-CONFIG-BACKUP 9\n", "format 9 is not supported"),
    ],
)
def test_a_file_that_is_not_a_supported_backup_is_refused(tmp_path: Path, header: bytes, message: str) -> None:
    archive = tmp_path / "config.backup"
    archive.write_bytes(header + b"{}\n" + b"\x00" * 64)
    with pytest.raises(BackupError, match=message):
        restore_backup(archive, PASSPHRASE, root=tmp_path / "target")


@pytest.mark.parametrize(
    "parameters",
    [{"n": 2**24}, {"r": 64}, {"p": 16}, {"n": 3}, {"salt": "short"}, {"kdf": "pbkdf2"}],
    ids=["memory", "block", "parallel", "not_power_of_two", "salt", "kdf"],
)
def test_a_work_factor_outside_its_bounds_is_refused_before_any_derivation(
    tmp_path: Path, parameters: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = deployment(tmp_path / "origin")
    archive = tmp_path / "config.backup"
    create_backup(environ, archive, PASSPHRASE)
    magic, header, body = archive.read_bytes().split(b"\n", 2)
    settings = json.loads(header) | parameters
    archive.write_bytes(magic + b"\n" + json.dumps(settings).encode() + b"\n" + body)

    def never(*_: object, **__: object) -> None:
        raise AssertionError("a key was derived")

    monkeypatch.setattr(backup_module, "_derive_key", never)
    with pytest.raises(BackupError, match=r"damaged or the passphrase is wrong|not supported"):
        restore_backup(archive, PASSPHRASE, root=tmp_path / "target")


def test_existing_files_are_kept_unless_replacement_is_asked(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    environ = deployment(origin)
    archive = tmp_path / "config.backup"
    create_backup(environ, archive, PASSPHRASE)
    before = snapshot(origin)
    service = Path(environ["GRENSLAN_SERVICE_CONFIG"])
    service.write_text("config_version: [", encoding="utf-8")
    (origin / "secrets" / "api_token").unlink()

    with pytest.raises(BackupError, match=str(service)):
        restore_backup(archive, PASSPHRASE, root=Path("/"))
    assert service.read_text(encoding="utf-8") == "config_version: ["
    assert not (origin / "secrets" / "api_token").exists()

    restore_backup(archive, PASSPHRASE, root=Path("/"), replace=True)
    assert snapshot(origin) == before


def test_a_backup_of_an_unsupported_configuration_version_is_not_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = deployment(tmp_path / "origin")
    archive = tmp_path / "config.backup"
    create_backup(environ, archive, PASSPHRASE)
    monkeypatch.setattr(backup_module, "SUPPORTED_CONFIG_VERSIONS", frozenset({"2.0"}))
    target = tmp_path / "target"
    with pytest.raises(BackupError, match=r"version 1\.0.*this release reads 2\.0"):
        restore_backup(archive, PASSPHRASE, root=target)
    assert not target.exists()


def test_the_commands_take_the_passphrase_from_a_file_or_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    origin = tmp_path / "origin"
    environ = deployment(origin)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    passphrase_file = tmp_path / "passphrase"
    passphrase_file.write_text(PASSPHRASE + "\n", encoding="utf-8")
    archive = tmp_path / "config.backup"
    assert main(["config", "backup", "--output", str(archive), "--passphrase-file", str(passphrase_file)]) == 0
    before = snapshot(origin)
    shutil.rmtree(origin)

    monkeypatch.setenv("GRENSLAN_BACKUP_PASSPHRASE", PASSPHRASE)
    assert main(["config", "restore", str(archive), "--root", "/"]) == 0
    assert snapshot(origin) == before
    assert main(["check-config"]) == 0
    output = capsys.readouterr()
    assert PASSPHRASE not in output.out + output.err
    assert str(Path(environ["GRENSLAN_SERVICE_CONFIG"])) in output.out


def test_a_command_without_a_passphrase_source_or_terminal_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = deployment(tmp_path / "origin")
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GRENSLAN_BACKUP_PASSPHRASE", raising=False)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert main(["config", "backup", "--output", str(tmp_path / "config.backup")]) == 1
    assert "passphrase" in capsys.readouterr().err
    assert not (tmp_path / "config.backup").exists()
    assert not os.path.exists(tmp_path / "config.backup.tmp")
