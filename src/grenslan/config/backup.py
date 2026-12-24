"""Configuration backup and restore (AD-414): one encrypted archive of every file the configuration needs.

A backup holds the service and provider files and each file they name that belongs to the deployment rather than
to the image: the TLS pair, OAuth key sets, the tracker rules, the resolver's hosts file and the regular files of
the secrets directory. Each file keeps its absolute path and mode. Consumer tokens are never in it, since the
configuration holds only their digests, so a restored configuration authorizes exactly as the saved one did.

The archive is encrypted and authenticated as a whole with AES-256-GCM, under a key derived from the operator's
passphrase with scrypt. Its first line names the format, its second the key derivation settings and nonce, both
authenticated with the content. A wrong passphrase, and any change, truncation or addition to the file, are one
failure: the archive cannot be told apart from a damaged one, so it is reported as damaged or the passphrase is
wrong, and nothing is written.

A restore writes each file to its recorded path under a root directory, refusing files that exist unless asked to
replace them. Files are written to a temporary name and renamed into place, and each is read back and checked
against its recorded digest.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import secrets
import stat
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, TypeIs

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

import grenslan
from grenslan.config.loader import SUPPORTED_CONFIG_VERSIONS, ConfigLoadError, read_config_data
from grenslan.config.service_config import load_service_config_file, secret_store
from grenslan.contracts.registry import ToolRegistry

__all__ = [
    "MIN_PASSPHRASE_CHARS",
    "SUPPORTED_CONFIG_VERSIONS",
    "BackupError",
    "create_backup",
    "restore_backup",
]

FORMAT = 1
MAGIC = b"GRENSLAN-CONFIG-BACKUP"
MIN_PASSPHRASE_CHARS = 12

SCRYPT_N = 2**17
"""The work factor written into new archives: 128 MiB and about half a second."""
SCRYPT_R = 8
SCRYPT_P = 1
_MIN_N, _MAX_N = 2**12, 2**18
_MAX_R, _MAX_P = 8, 4
"""Bounds on an archive's own settings, so a crafted archive cannot demand more than 256 MiB or long work."""
_SALT_BYTES = 16
_NONCE_BYTES = 12

MAX_FILE_BYTES = 1024 * 1024
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
_SETTINGS_LINE_BYTES = 1024

_DAMAGED = "the backup is damaged or the passphrase is wrong"
_ROLES = frozenset(
    {
        "service_config",
        "provider_config",
        "tls_certificate",
        "tls_private_key",
        "oauth_key_set",
        "tracker_rules",
        "resolver_hosts",
        "secret",
    }
)


class BackupError(Exception):
    """A backup or restore that did not happen; the message names no secret value."""


@dataclass(frozen=True, slots=True)
class _Entry:
    role: str
    path: PurePosixPath
    mode: int
    content: bytes


def create_backup(environ: Mapping[str, str], output: Path, passphrase: str) -> int:
    """Write the encrypted backup of the configuration ``environ`` locates to ``output``; return its file count.

    ``output`` must not exist. It is created owner-only.
    """
    if len(passphrase) < MIN_PASSPHRASE_CHARS:
        raise BackupError(f"the passphrase must have at least {MIN_PASSPHRASE_CHARS} characters")
    files, directories, versions = _collect(environ)
    payload = json.dumps(
        {
            "grenslan_version": grenslan.__version__,
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "config_versions": versions,
            "directories": [{"path": str(path), "mode": mode} for path, mode in directories],
            "files": [
                {
                    "role": entry.role,
                    "path": str(entry.path),
                    "mode": entry.mode,
                    "sha256": hashlib.sha256(entry.content).hexdigest(),
                    "content": base64.b64encode(entry.content).decode("ascii"),
                }
                for entry in files
            ],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    salt, nonce = secrets.token_bytes(_SALT_BYTES), secrets.token_bytes(_NONCE_BYTES)
    settings = {
        "kdf": "scrypt",
        "n": SCRYPT_N,
        "r": SCRYPT_R,
        "p": SCRYPT_P,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
    }
    header = MAGIC + f" {FORMAT}\n".encode("ascii") + json.dumps(settings).encode("ascii") + b"\n"
    key = _derive_key(passphrase, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    sealed = AESGCM(key).encrypt(nonce, payload, header)
    try:
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise BackupError(f"{output} already exists; a backup never replaces a file") from None
    except OSError as error:
        raise BackupError(f"{output} cannot be created: {error.strerror}") from None
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(header + sealed)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return len(files)


def restore_backup(archive: Path, passphrase: str, *, root: Path, replace: bool = False) -> list[str]:
    """Write the files of ``archive`` under ``root`` at their recorded paths; return the paths written.

    Nothing is written unless the archive decrypts, every file matches its digest, both configuration versions
    are ones this release reads, and, without ``replace``, none of the files exists.
    """
    payload = _open(archive, passphrase)
    files, directories, versions = _parse_payload(payload)
    for kind in ("service", "provider"):
        version = versions.get(kind)
        if version not in SUPPORTED_CONFIG_VERSIONS:
            supported = ", ".join(sorted(SUPPORTED_CONFIG_VERSIONS))
            raise BackupError(f"the backup's {kind} configuration is version {version}; this release reads {supported}")
    targets = [(_under(root, entry.path), entry) for entry in files]
    if not replace:
        present = [str(target) for target, _ in targets if target.exists() or target.is_symlink()]
        if present:
            raise BackupError("these files exist; restore with replacement to replace them: " + ", ".join(present))
    for path, mode in directories:
        directory = _under(root, path)
        if not directory.exists():
            directory.mkdir(parents=True, mode=mode)
            directory.chmod(mode)
    written: list[str] = []
    for target, entry in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_atomically(target, entry.content, entry.mode)
        if hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(entry.content).digest():
            raise BackupError(f"{target} did not read back as written")
        written.append(str(target))
    return written


def _collect(
    environ: Mapping[str, str],
) -> tuple[list[_Entry], list[tuple[PurePosixPath, int]], dict[str, str]]:
    from grenslan.server.runner import ConfigPaths

    paths = ConfigPaths.from_environment(environ)
    try:
        service = load_service_config_file(paths.service, environ, tool_names=frozenset(ToolRegistry.load().tool_names))
    except ConfigLoadError as error:
        problems = "; ".join(str(problem) for problem in error.problems)
        raise BackupError(f"the service configuration {paths.service} does not load: {problems}") from None
    try:
        provider_version = read_config_data(paths.providers).get("config_version")
    except ConfigLoadError as error:
        problems = "; ".join(str(problem) for problem in error.problems)
        raise BackupError(f"the provider configuration {paths.providers} does not load: {problems}") from None
    data = service.data
    named: list[tuple[str, Path]] = [
        ("service_config", paths.service),
        ("provider_config", paths.providers),
        ("tls_certificate", Path(data["tls"]["certificate_file"])),
        ("tls_private_key", Path(data["tls"]["private_key_file"])),
    ]
    oauth = data.get("oauth")
    if oauth is not None:
        named += [("oauth_key_set", Path(issuer["jwks_file"])) for issuer in oauth["issuers"].values()]
    if data.get("tracker_rules_file") is not None:
        named.append(("tracker_rules", Path(data["tracker_rules_file"])))
    resolver = data.get("resolver")
    if resolver is not None and resolver.get("hosts_file") is not None:
        named.append(("resolver_hosts", Path(resolver["hosts_file"])))
    secrets_directory = secret_store(service).directory
    directories: list[tuple[PurePosixPath, int]] = []
    if secrets_directory.is_dir():
        directories.append((_absolute(secrets_directory), stat.S_IMODE(secrets_directory.stat().st_mode) & ~0o022))
        named += [("secret", path) for path in _secret_files(secrets_directory)]
    files: list[_Entry] = []
    seen: set[PurePosixPath] = set()
    for role, path in named:
        absolute = _absolute(path)
        if absolute in seen:
            continue
        seen.add(absolute)
        files.append(_read_entry(role, path, absolute))
    versions = {"service": str(data["config_version"]), "provider": str(provider_version)}
    return files, directories, versions


def _secret_files(directory: Path) -> Iterator[Path]:
    """The secrets directory's regular files; names starting with a dot (a mount's own bookkeeping) are skipped."""
    resolved_directory = directory.resolve()
    for path in sorted(directory.iterdir()):
        if path.name.startswith("."):
            continue
        resolved = path.resolve()
        if not resolved.is_relative_to(resolved_directory):
            raise BackupError(f"the secret {path.name} leads out of the secrets directory")
        if resolved.is_file():
            yield path


def _read_entry(role: str, path: Path, absolute: PurePosixPath) -> _Entry:
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise BackupError(f"{path} is not a regular file")
        if info.st_size > MAX_FILE_BYTES:
            raise BackupError(f"{path} is larger than {MAX_FILE_BYTES} bytes")
        content = path.read_bytes()
    except OSError as error:
        raise BackupError(f"{path} cannot be read: {error.strerror}") from None
    return _Entry(role, absolute, stat.S_IMODE(info.st_mode) & ~0o022, content)


def _absolute(path: Path) -> PurePosixPath:
    return PurePosixPath(os.path.abspath(path))


def _under(root: Path, path: PurePosixPath) -> Path:
    return root / path.relative_to("/")


def _derive_key(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode("utf-8"))


def _open(archive: Path, passphrase: str) -> bytes:
    try:
        with archive.open("rb") as handle:
            raw = handle.read(MAX_ARCHIVE_BYTES + 1)
    except OSError as error:
        raise BackupError(f"{archive} cannot be read: {error.strerror}") from None
    if len(raw) > MAX_ARCHIVE_BYTES:
        raise BackupError(_DAMAGED)
    first, _, rest = raw.partition(b"\n")
    name, _, number = first.partition(b" ")
    if name != MAGIC or not number.isdigit():
        raise BackupError(f"{archive} is not a Grenslan configuration backup")
    if int(number) != FORMAT:
        raise BackupError(f"backup format {int(number)} is not supported; this release reads format {FORMAT}")
    line, separator, sealed = rest.partition(b"\n")
    if not separator or len(line) > _SETTINGS_LINE_BYTES:
        raise BackupError(_DAMAGED)
    salt, nonce, n, r, p = _settings(line)
    header = first + b"\n" + line + b"\n"
    key = _derive_key(passphrase, salt, n, r, p)
    try:
        return AESGCM(key).decrypt(nonce, sealed, header)
    except InvalidTag:
        raise BackupError(_DAMAGED) from None


def _settings(line: bytes) -> tuple[bytes, bytes, int, int, int]:
    unsupported = BackupError("the backup's key derivation settings are not supported")
    try:
        settings = json.loads(line)
    except ValueError:
        raise BackupError(_DAMAGED) from None
    if not isinstance(settings, dict) or settings.get("kdf") != "scrypt":
        raise unsupported
    n, r, p = settings.get("n"), settings.get("r"), settings.get("p")
    if not (_is_integer(n) and _is_integer(r) and _is_integer(p)):
        raise unsupported
    if not (_MIN_N <= n <= _MAX_N and n & (n - 1) == 0 and 1 <= r <= _MAX_R and 1 <= p <= _MAX_P):
        raise unsupported
    try:
        salt = base64.b64decode(settings.get("salt", ""), validate=True)
        nonce = base64.b64decode(settings.get("nonce", ""), validate=True)
    except binascii.Error, TypeError, ValueError:
        raise unsupported from None
    if len(salt) != _SALT_BYTES or len(nonce) != _NONCE_BYTES:
        raise unsupported
    return salt, nonce, n, r, p


def _is_integer(value: object) -> TypeIs[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_payload(
    payload: bytes,
) -> tuple[list[_Entry], list[tuple[PurePosixPath, int]], dict[str, Any]]:
    """The archive's files, directories and versions; anything malformed is damage."""
    try:
        document = json.loads(payload)
        versions = document["config_versions"]
        directories = [(_recorded_path(item["path"]), _mode(item["mode"])) for item in document["directories"]]
        files: list[_Entry] = []
        for item in document["files"]:
            role = item["role"]
            if role not in _ROLES:
                raise ValueError(role)
            content = base64.b64decode(item["content"], validate=True)
            if hashlib.sha256(content).hexdigest() != item["sha256"]:
                raise ValueError(item["path"])
            files.append(_Entry(role, _recorded_path(item["path"]), _mode(item["mode"]), content))
        if not isinstance(versions, dict):
            raise ValueError("config_versions")
    except ValueError, KeyError, TypeError, binascii.Error:
        raise BackupError(_DAMAGED) from None
    return files, directories, versions


def _recorded_path(value: object) -> PurePosixPath:
    if not isinstance(value, str):
        raise TypeError(value)
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts or str(path) != os.path.normpath(value):
        raise ValueError(value)
    return path


def _mode(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 0o777:
        raise ValueError(value)
    return value & ~0o022


def _write_atomically(target: Path, content: bytes, mode: int) -> None:
    temporary = target.with_name(f".{target.name}.restore-{secrets.token_hex(4)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
