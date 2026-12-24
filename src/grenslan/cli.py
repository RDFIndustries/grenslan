"""The ``grenslan`` command: the operator's commands and the consumer's.

Operator: ``check-config``, ``serve`` and ``credential new`` are specified in
SERVICE-CONFIGURATION.md (D2, D6); ``tls new`` issues certificates for
deployments without their own issuer (``server/tls_issue.py``); ``config``
backs the configuration up and restores it (D10). Consumer: ``call``,
``tools``, ``upload``, ``artifact`` and ``operation`` are clients of the
service's public interface (``client/cli.py``, CLIENTS.md §5).

Configuration paths come from ``GRENSLAN_SERVICE_CONFIG`` and
``GRENSLAN_PROVIDER_CONFIG``, defaulting to ``/etc/grenslan/``. Problem output
names locations and reasons but never configuration values, digests or keys.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import json
import logging
import os
import secrets
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import TextIO

from grenslan.client import cli as consumer
from grenslan.config.backup import BackupError, create_backup, restore_backup
from grenslan.config.loader import ConfigLoadError, LoadProblem
from grenslan.config.secrets import SecretStore, SecretUnavailable
from grenslan.config.service_config import (
    BACKUP_PASSPHRASE_VARIABLE,
    load_resolver_section,
    load_service_config_file,
)
from grenslan.contracts.registry import ToolRegistry
from grenslan.network.resolver import build_resolver
from grenslan.network.resolver_settings import ResolverSettings
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.registry import Implementation, ImplementationRegistry, ProviderRegistrationError
from grenslan.search.tracker_rules import RuleSet
from grenslan.search.tracker_update import (
    DEFAULT_HASH_SOURCE,
    DEFAULT_SOURCE,
    UpdateFailed,
    outbound_fetch,
    update_rules,
)
from grenslan.server.health import HealthUnknown, ask_service
from grenslan.server.runner import ConfigPaths, run_service, validate_configuration
from grenslan.server.tls import TlsConfigError
from grenslan.server.tls_issue import MAX_CA_DAYS, MAX_SERVER_DAYS, TlsIssueError, issue_certificate

TOKEN_BYTES = 32
PASSPHRASE_VARIABLE = BACKUP_PASSPHRASE_VARIABLE


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="grenslan", description="Grenslan research service")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check-config", help="validate the configuration files and exit")
    commands.add_parser("serve", help="validate the configuration and serve HTTPS")
    credential = commands.add_parser("credential", help="manage consumer credentials")
    credential_commands = credential.add_subparsers(dest="credential_command", required=True)
    new = credential_commands.add_parser("new", help="generate a consumer token and its configuration digest")
    new.add_argument("--json", action="store_true", help="print one JSON object with token and token_sha256")
    health = commands.add_parser("health", help="ask the service running in this container whether it serves")
    health.add_argument("--json", action="store_true", help="print the service's answer")
    health.add_argument("--timeout", type=float, default=5.0, help="seconds to wait for the answer (default 5)")
    tls = commands.add_parser("tls", help="issue TLS certificates when no other issuer is available")
    tls_commands = tls.add_subparsers(dest="tls_command", required=True)
    tls_commands.add_parser("new", help="create a private CA and server certificate", add_help=False)
    tracker = commands.add_parser("tracker-rules", help="manage the tracker-removal rules")
    tracker_commands = tracker.add_subparsers(dest="tracker_command", required=True)
    update = tracker_commands.add_parser("update", help="fetch, verify and validate ClearURLs rules into a file")
    update.add_argument("--output", type=Path, required=True, help="the rules file to replace atomically")
    update.add_argument("--source", default=DEFAULT_SOURCE, help=f"rules URL (default {DEFAULT_SOURCE})")
    update.add_argument(
        "--hash-source", default=DEFAULT_HASH_SOURCE, help=f"SHA-256 digest URL (default {DEFAULT_HASH_SOURCE})"
    )
    config = commands.add_parser("config", help="back up and restore the configuration")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    backup = config_commands.add_parser(
        "backup", help="write an encrypted archive of the configuration and every file it names"
    )
    backup.add_argument("--output", type=Path, required=True, help="the archive to create (never replaced)")
    backup.add_argument(
        "--passphrase-file", type=Path, help=f"file holding the passphrase (else ${PASSPHRASE_VARIABLE})"
    )
    restore = config_commands.add_parser("restore", help="write an archive's files back to their recorded paths")
    restore.add_argument("archive", type=Path, help="the archive to restore")
    restore.add_argument("--root", type=Path, required=True, help="directory the recorded paths are written under")
    restore.add_argument("--replace", action="store_true", help="replace files that already exist")
    restore.add_argument(
        "--passphrase-file", type=Path, help=f"file holding the passphrase (else ${PASSPHRASE_VARIABLE})"
    )
    consumer.add_commands(commands)
    return parser


def _tls_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="grenslan tls new",
        description="Create a server certificate signed by a new private CA, or by an existing CA you supply.",
    )
    parser.add_argument(
        "--name", action="append", required=True, help="host name or IP address clients connect to (repeatable)"
    )
    parser.add_argument("--days", type=int, required=True, help=f"server certificate validity (1-{MAX_SERVER_DAYS})")
    parser.add_argument("--ca-days", type=int, help=f"validity of a new CA (1-{MAX_CA_DAYS}); omit with --ca-key")
    parser.add_argument("--ca-certificate", type=Path, help="existing CA certificate (PEM) to sign with")
    parser.add_argument("--ca-key", type=Path, help="existing CA private key (unencrypted PEM)")
    parser.add_argument("--output-dir", type=Path, required=True, help="directory for the new files")
    return parser


def _report(error: Exception, err: TextIO) -> None:
    if isinstance(error, ConfigLoadError):
        for problem in error.problems:
            print(f"error: {problem}", file=err)
    else:
        print(f"error: {error}", file=err)


def check_config(
    environ: Mapping[str, str], out: TextIO, err: TextIO, implementations: ImplementationRegistry | None = None
) -> int:
    paths = ConfigPaths.from_environment(environ)
    registry = builtin_registry() if implementations is None else implementations
    try:
        validated = validate_configuration(paths, environ, ToolRegistry.load(), registry)
        registry.check(validated.providers)
    except (ConfigLoadError, TlsConfigError, ProviderRegistrationError) as error:
        _report(error, err)
        return 1
    print(f"configuration is valid: {paths.service}, {paths.providers}", file=out)
    return 0


def health(arguments: argparse.Namespace, environ: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    """``health``: exit 0 only when the running service reports ``serving`` (TC-064)."""
    paths = ConfigPaths.from_environment(environ)
    try:
        service = load_service_config_file(paths.service, environ, tool_names=frozenset(ToolRegistry.load().tool_names))
        listen = service.data["listen"]
        body = ask_service(
            listen["host"],
            listen["port"],
            Path(service.data["tls"]["certificate_file"]),
            sorted(service.data["ingress"]["allowed_hosts"])[0],
            arguments.timeout,
        )
    except (ConfigLoadError, HealthUnknown) as error:
        _report(error, err)
        return 1
    if arguments.json:
        print(json.dumps(body, separators=(",", ":")), file=out)
    if body["status"] != "serving":
        print(f"error: the service is {body['status']}", file=err)
        return 1
    return 0


def credential_new(out: TextIO, err: TextIO, *, as_json: bool = False) -> int:
    token = secrets.token_urlsafe(TOKEN_BYTES)
    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
    if as_json:
        print(json.dumps({"token": token, "token_sha256": digest}), file=out)
        return 0
    print(f"token: {token}", file=out)
    print(f"token_sha256: {digest}", file=out)
    print(
        "Give the token to the consumer over a protected channel; it is not shown again.\n"
        "Put the token_sha256 line in the consumer's credential entry.",
        file=err,
    )
    return 0


def tls_new(argv: Sequence[str], out: TextIO, err: TextIO) -> int:
    arguments = _tls_parser().parse_args(argv)
    try:
        files = issue_certificate(
            arguments.output_dir.absolute(),
            names=arguments.name,
            days=arguments.days,
            ca_days=arguments.ca_days,
            ca_certificate=arguments.ca_certificate,
            ca_key=arguments.ca_key,
        )
    except TlsIssueError as error:
        _report(error, err)
        return 1
    print("tls:", file=out)
    print(f"  certificate_file: {files.certificate}", file=out)
    print(f"  private_key_file: {files.private_key}", file=out)
    guidance = [
        f"Give consumers the CA certificate to trust: {files.ca_certificate}",
        "Restart Grenslan to start serving a new certificate.",
    ]
    if files.ca_key is not None:
        guidance.append(
            f"Keep the CA key {files.ca_key} away from the server and protected; it is needed only to issue "
            "replacement certificates with --ca-certificate and --ca-key."
        )
    print("\n".join(guidance), file=err)
    return 0


def tracker_rules_update(
    output: Path, source: str, hash_source: str, out: TextIO, err: TextIO, *, environ: Mapping[str, str]
) -> int:
    """Fetch the rules through the service configuration's resolver, or the system resolver without a service file."""
    service_path = ConfigPaths.from_environment(environ).service
    try:
        settings, store = load_resolver_section(service_path, environ)
        rules = asyncio.run(_update_rules(output, source, hash_source, settings, store))
    except ConfigLoadError as error:
        _report(ConfigLoadError([LoadProblem(f"{service_path}: {p.location}", p.message) for p in error.problems]), err)
        return 1
    except (UpdateFailed, SecretUnavailable, ValueError) as error:
        _report(error, err)
        return 1
    print(f"tracker rules written: {output} ({len(rules.providers)} providers, SHA-256 {rules.sha256})", file=out)
    print("Set tracker_rules_file to this path, then send SIGHUP or restart Grenslan to use it.", file=err)
    return 0


async def _update_rules(
    output: Path, source: str, hash_source: str, settings: ResolverSettings | None, store: SecretStore
) -> RuleSet:
    async with build_resolver(settings, store) as resolver:
        fetch = outbound_fetch(source, hash_source, resolver=resolver)
        return await update_rules(output, fetch, source=source, hash_source=hash_source)


def serve(environ: Mapping[str, str], err: TextIO, implementations: ImplementationRegistry | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        asyncio.run(run_service(environ, implementations=implementations))
    except (ConfigLoadError, TlsConfigError, ProviderRegistrationError) as error:
        _report(error, err)
        return 1
    return 0


def _passphrase(source: Path | None, environ: Mapping[str, str], *, confirm: bool) -> str:
    """The passphrase from ``source``, else the environment, else a terminal prompt."""
    if source is not None:
        try:
            text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise BackupError(f"the passphrase file {source} cannot be read") from error
        return text.removesuffix("\n").removesuffix("\r")
    if PASSPHRASE_VARIABLE in environ:
        return environ[PASSPHRASE_VARIABLE]
    if not sys.stdin.isatty():
        raise BackupError(f"no passphrase: give --passphrase-file, set {PASSPHRASE_VARIABLE} or run on a terminal")
    passphrase = getpass.getpass("Backup passphrase: ")
    if confirm and getpass.getpass("Repeat the passphrase: ") != passphrase:
        raise BackupError("the passphrases differ")
    return passphrase


def config_command(arguments: argparse.Namespace, environ: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    """``config backup`` and ``config restore``. Messages name files and reasons, never a secret."""
    try:
        if arguments.config_command == "backup":
            passphrase = _passphrase(arguments.passphrase_file, environ, confirm=True)
            count = create_backup(environ, arguments.output.absolute(), passphrase)
            print(f"backup written: {arguments.output} ({count} files)", file=out)
        else:
            passphrase = _passphrase(arguments.passphrase_file, environ, confirm=False)
            written = restore_backup(
                arguments.archive, passphrase, root=arguments.root.absolute(), replace=arguments.replace
            )
            for path in written:
                print(f"restored: {path}", file=out)
            print("Run `grenslan check-config` before starting the service.", file=err)
    except BackupError as error:
        print(f"error: {error}", file=err)
        return 1
    return 0


def main(argv: Sequence[str] | None = None, *, implementations: Iterable[Implementation] | None = None) -> int:
    """Run a command. ``implementations`` replaces the built-in list; a launcher passes it to add an extension."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:2] == ["tls", "new"]:
        return tls_new(argv[2:], sys.stdout, sys.stderr)
    arguments = _parser().parse_args(argv)
    environ = dict(os.environ)
    registry = None if implementations is None else ImplementationRegistry(implementations)
    if arguments.command == "check-config":
        return check_config(environ, sys.stdout, sys.stderr, registry)
    if arguments.command == "tracker-rules":
        return tracker_rules_update(
            arguments.output.absolute(),
            arguments.source,
            arguments.hash_source,
            sys.stdout,
            sys.stderr,
            environ=environ,
        )
    if arguments.command == "credential":
        return credential_new(sys.stdout, sys.stderr, as_json=arguments.json)
    if arguments.command == "health":
        return health(arguments, environ, sys.stdout, sys.stderr)
    if arguments.command == "config":
        return config_command(arguments, environ, sys.stdout, sys.stderr)
    if arguments.command in consumer.COMMANDS:
        return consumer.run(arguments)
    return serve(environ, sys.stderr, registry)


if __name__ == "__main__":
    sys.exit(main())
