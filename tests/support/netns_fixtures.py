"""Run a test body inside a private, unprivileged user and network namespace.

Some forbidden destinations cannot sit on host loopback: private ranges,
link-local and metadata addresses, or a public-looking address on port 443.
``run_in_namespace`` forks a child that enters a new user and network
namespace, puts the requested addresses on its own ``lo`` and runs the body
there, so real sentinels can listen on those addresses. The namespace has no
interface but ``lo``, so nothing it does can leave the host, and the child
gains no privilege outside it.

The body's return value (or its traceback) comes back to the parent over a
pipe. A body that raises, exits early or hangs fails the test. A host that
cannot create the namespace skips the test as BLOCKED, so it is never counted
as a pass.
"""

from __future__ import annotations

import ipaddress
import os
import pickle
import select
import shutil
import signal
import subprocess
import time
import traceback
from collections.abc import Callable, Sequence
from typing import Any

import pytest

NAMESPACE_TIMEOUT_SECONDS = 60.0

_in_namespace = False


class NamespaceError(Exception):
    """The namespace child failed; the message carries its error."""


class _Blocked(Exception):
    pass


def in_private_namespace() -> bool:
    """True only inside a child set up by ``run_in_namespace``."""
    return _in_namespace


def _write(path: str, text: str) -> None:
    with open(path, "w") as handle:
        handle.write(text)


def _enter(addresses: Sequence[str]) -> None:
    uid, gid = os.getuid(), os.getgid()
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    except OSError as error:
        raise _Blocked(f"cannot create a user and network namespace: {error}") from error
    # Mapping to root inside the namespace lets ``ip`` keep the namespace's capabilities when executed.
    _write("/proc/self/setgroups", "deny")
    _write("/proc/self/uid_map", f"0 {uid} 1")
    _write("/proc/self/gid_map", f"0 {gid} 1")
    tool = shutil.which("ip")
    if tool is None:
        raise _Blocked("iproute2 'ip' is not available")
    commands = [[tool, "link", "set", "lo", "up"]]
    for address in addresses:
        if ipaddress.ip_address(address).is_loopback:
            continue  # already on lo once it is up
        if ipaddress.ip_address(address).version == 6:
            commands.append([tool, "-6", "addr", "add", f"{address}/128", "dev", "lo", "nodad"])
        else:
            commands.append([tool, "addr", "add", f"{address}/32", "dev", "lo"])
    for command in commands:
        result = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603 - fixed ip arguments
        if result.returncode != 0:
            raise _Blocked(f"{' '.join(command[1:])} failed: {result.stderr.strip()}")


def _child(addresses: Sequence[str], body: Callable[[], Any], writer: int) -> None:
    global _in_namespace
    outcome: tuple[str, Any]
    try:
        _enter(addresses)
        _in_namespace = True
        outcome = ("ok", body())
    except _Blocked as error:
        outcome = ("blocked", str(error))
    except pytest.skip.Exception as error:
        outcome = ("skip", str(error.msg))
    except BaseException:  # noqa: BLE001 - every failure must reach the parent
        outcome = ("error", traceback.format_exc())
    try:
        payload = pickle.dumps(outcome)
    except Exception:  # noqa: BLE001 - an unpicklable result is reported, not lost
        payload = pickle.dumps(("error", f"the result could not be returned:\n{traceback.format_exc()}"))
    with os.fdopen(writer, "wb") as pipe:
        pipe.write(payload)


def _read_all(reader: int, deadline: float) -> bytes | None:
    """Everything the child writes, or None if it is still writing at the deadline."""
    data = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        ready, _, _ = select.select([reader], [], [], remaining)
        if not ready:
            return None
        chunk = os.read(reader, 65536)
        if not chunk:
            return bytes(data)
        data += chunk


def run_in_namespace[T](
    addresses: Sequence[str], body: Callable[[], T], *, timeout: float = NAMESPACE_TIMEOUT_SECONDS
) -> T:
    """Run ``body`` in a new user and network namespace with ``addresses`` on its loopback interface."""
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(reader)
        try:
            _child(addresses, body, writer)
        finally:
            os._exit(0)
    os.close(writer)
    try:
        data = _read_all(reader, time.monotonic() + timeout)
    finally:
        os.close(reader)
    if data is None:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        raise NamespaceError(f"the namespace body timed out after {timeout} s")
    _, status = os.waitpid(pid, 0)
    if not data:
        code = os.waitstatus_to_exitcode(status)
        raise NamespaceError(f"the namespace child exited without a result (exit status {code})")
    kind, value = pickle.loads(data)  # noqa: S301 - written by this test's own forked child
    if kind == "ok":
        return value  # type: ignore[no-any-return]
    if kind == "blocked":
        pytest.skip(f"BLOCKED: {value}")
    if kind == "skip":
        pytest.skip(value)
    raise NamespaceError(f"the namespace body failed:\n{value}")
