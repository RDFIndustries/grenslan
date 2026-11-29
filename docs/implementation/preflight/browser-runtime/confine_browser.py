"""Disposable spike launcher: ``grenslan.searxng.confine`` plus an inbound control relay.

Not Grenslan service code or conformance evidence. Like the shipped
launcher, it enters new user and network namespaces, brings up loopback,
refuses any other interface, relays ``127.0.0.1:RELAY_PORT`` to the egress
proxy's Unix socket and runs the command as a child. In addition it listens
on the Unix socket ``--control-socket`` (owner-only) and relays each
connection to ``127.0.0.1:CONTROL_PORT`` inside the namespace, and to
nothing else, so a process outside can reach one server inside (the
Playwright browser server) without that server having any route out.

With ``--rlimit-data BYTES`` the command runs with that ``RLIMIT_DATA``.

Usage: python confine_browser.py --relay-port N --egress-socket PATH \
           --control-socket PATH --control-port M [--rlimit-data BYTES] -- command...
"""

from __future__ import annotations

import argparse
import asyncio
import os
import resource
import signal
import sys
from collections.abc import Sequence

from grenslan.searxng.confine import (
    NAMESPACE_UNAVAILABLE,
    ConfinementError,
    _pipe,
    _relay_connection,
    bring_up_loopback,
    enter_namespaces,
    require_loopback_only,
)


async def _control_connection(port: int, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        inner_reader, inner_writer = await asyncio.open_connection("127.0.0.1", port)
    except OSError:
        writer.close()
        return
    await asyncio.gather(_pipe(reader, inner_writer), _pipe(inner_reader, writer))


async def _run(command: Sequence[str], relay_port: int, egress: str, control_socket: str, control_port: int,
               rlimit_data: int | None) -> int:
    relay = await asyncio.start_server(lambda r, w: _relay_connection(egress, r, w), host="127.0.0.1", port=relay_port)
    old_mask = os.umask(0o077)
    try:
        control = await asyncio.start_unix_server(lambda r, w: _control_connection(control_port, r, w), path=control_socket)
    finally:
        os.umask(old_mask)

    def limit() -> None:
        if rlimit_data is not None:
            resource.setrlimit(resource.RLIMIT_DATA, (rlimit_data, rlimit_data))

    child = await asyncio.create_subprocess_exec(*command, preexec_fn=limit)
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, child.send_signal, number)
    try:
        return await child.wait()
    finally:
        relay.close()
        control.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="confine_browser.py")
    parser.add_argument("--relay-port", type=int, required=True)
    parser.add_argument("--egress-socket", required=True)
    parser.add_argument("--control-socket", required=True)
    parser.add_argument("--control-port", type=int, required=True)
    parser.add_argument("--rlimit-data", type=int)
    parser.add_argument("command", nargs="+")
    arguments = parser.parse_args(argv)
    try:
        enter_namespaces()
        bring_up_loopback()
        require_loopback_only()
    except (ConfinementError, OSError) as error:
        print(f"confinement failed: {error}", file=sys.stderr)
        return NAMESPACE_UNAVAILABLE
    status = asyncio.run(_run(arguments.command, arguments.relay_port, arguments.egress_socket,
                              arguments.control_socket, arguments.control_port, arguments.rlimit_data))
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    sys.exit(main())
