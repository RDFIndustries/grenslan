"""The consumer commands of ``grenslan``: ``call``, ``tools``, ``upload``, ``artifact`` and ``operation``.

They are built on the SDK and reach the service only through its public REST
interface (docs/implementation/CLIENTS.md §5). The envelope is printed as JSON
on standard output. Exit status: 0 for ``completed`` and ``partial``, 1 for any
other outcome, 2 for a usage error, 3 when no envelope was received.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from grenslan.client._core import GrenslanError, Outcome, ToolFailed
from grenslan.client._sync import Client

COMMANDS = frozenset({"call", "tools", "upload", "artifact", "operation"})
EXIT_OUTCOME_FAILED = 1
EXIT_USAGE = 2
EXIT_NO_ANSWER = 3


def add_commands(commands: Any) -> None:
    """Add the consumer commands to the ``grenslan`` command's subparsers."""
    profile = argparse.ArgumentParser(add_help=False)
    profile.add_argument("--profile", help="the client profile to use (else $GRENSLAN_PROFILE, else default)")

    call = commands.add_parser("call", parents=[profile], help="call a tool and print its envelope")
    call.add_argument("tool", help="the tool's name, for example web_search")
    call.add_argument("arguments", nargs="?", help="the tool's arguments as a JSON object")
    call.add_argument("--arguments-file", type=Path, help="read the arguments from a JSON file ('-' for stdin)")
    call.add_argument("--async", dest="asynchronous", action="store_true", help="ask for asynchronous execution")
    call.add_argument("--wait", action="store_true", help="with --async, wait and print the operation's results")

    commands.add_parser("tools", parents=[profile], help="list the tools this credential may use")

    upload = commands.add_parser("upload", parents=[profile], help="upload a file as an artifact")
    upload.add_argument("file", type=Path)
    upload.add_argument("--name", help="display label (default: the file's name)")

    artifact = commands.add_parser("artifact", help="fetch or release an artifact")
    artifact_commands = artifact.add_subparsers(dest="artifact_command", required=True)
    get = artifact_commands.add_parser("get", parents=[profile], help="download and verify an artifact")
    get.add_argument("uri", help="grenslan://artifacts/...")
    get.add_argument("--output", type=Path, required=True, help="the file to write")
    get.add_argument("--overwrite", action="store_true", help="replace an existing file")
    release = artifact_commands.add_parser("release", parents=[profile], help="release an artifact")
    release.add_argument("uri")

    operation = commands.add_parser("operation", help="follow an asynchronous operation")
    operation_commands = operation.add_subparsers(dest="operation_command", required=True)
    for name, text in (
        ("status", "print the operation's state"),
        ("results", "print the operation's results"),
        ("cancel", "cancel the operation"),
        ("wait", "wait for the operation to end and print its results"),
    ):
        command = operation_commands.add_parser(name, parents=[profile], help=text)
        command.add_argument("operation_id")


def run(arguments: argparse.Namespace, out: TextIO = sys.stdout, err: TextIO = sys.stderr) -> int:
    """Run a parsed consumer command."""
    try:
        action = _action(arguments)
    except (ValueError, OSError) as error:
        print(f"error: {error}", file=err)
        return EXIT_USAGE
    try:
        with Client.from_profile(arguments.profile) as client:
            outcome = action(client)
    except ToolFailed as failed:
        outcome = failed.outcome
    except FileExistsError as error:
        print(f"error: {error}", file=err)
        return EXIT_USAGE
    except (GrenslanError, TimeoutError, OSError) as error:
        print(f"error: {error}", file=err)
        return EXIT_NO_ANSWER
    if isinstance(outcome, Path):
        print(json.dumps({"written": str(outcome)}), file=out)
        return 0
    print(json.dumps(outcome.raw, indent=2, ensure_ascii=False), file=out)
    return EXIT_OUTCOME_FAILED if outcome.failed else 0


def _action(arguments: argparse.Namespace) -> Callable[[Client], Outcome | Path]:
    command = arguments.command
    if command == "call":
        tool_arguments = _tool_arguments(arguments)
        mode = "async" if arguments.asynchronous else None
        if arguments.wait and not arguments.asynchronous:
            raise ValueError("--wait needs --async")

        def call(client: Client) -> Outcome:
            outcome = client.call(arguments.tool, tool_arguments, mode=mode)
            if arguments.wait and outcome.operation is not None:
                return client.wait(outcome)
            return outcome

        return call
    if command == "tools":
        return lambda client: client.call("capabilities_get", {})
    if command == "upload":
        if not arguments.file.is_file():
            raise ValueError(f"{arguments.file} is not a file")
        return lambda client: client.upload(arguments.file, file_name=arguments.name)
    if command == "artifact":
        if arguments.artifact_command == "get":
            return lambda client: client.download(arguments.uri, arguments.output, overwrite=arguments.overwrite)
        return lambda client: client.release(arguments.uri)
    operation_id = arguments.operation_id
    match arguments.operation_command:
        case "status":
            return lambda client: client.call("operation_status", {"operation_id": operation_id})
        case "results":
            return lambda client: client.call("operation_results", {"operation_id": operation_id})
        case "cancel":
            return lambda client: client.cancel(operation_id)
        case _:
            return lambda client: client.wait(operation_id)


def _tool_arguments(arguments: argparse.Namespace) -> dict[str, Any]:
    if arguments.arguments is not None and arguments.arguments_file is not None:
        raise ValueError("give the arguments inline or in --arguments-file, not both")
    if arguments.arguments_file is not None:
        text = sys.stdin.read() if str(arguments.arguments_file) == "-" else arguments.arguments_file.read_text()
    else:
        text = arguments.arguments or "{}"
    try:
        decoded = json.loads(text)
    except ValueError as error:
        raise ValueError(f"the arguments are not JSON: {error}") from None
    if not isinstance(decoded, dict):
        raise ValueError("the arguments must be a JSON object")
    return decoded
