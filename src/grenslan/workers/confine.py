"""Run a command with no network except a relay to an egress proxy socket (SEARXNG-EGRESS.md S1).

Shared by the bundled SearXNG process and the browser worker, and invoked by
the supervisor as ``python -m grenslan.workers.confine``. The
process enters new user and network namespaces, mapping only its own user and
group IDs, so it gains no privilege outside them. It brings up loopback and
refuses to continue if any other interface exists. On ``127.0.0.1:PORT`` it
relays each connection, byte for byte, to the egress proxy's Unix socket,
which is reachable because the filesystem is shared. Then it runs the command
as a child. The command's only route off the host is therefore the proxy.
The launcher exits with the child's status, and passes SIGTERM and SIGINT to
it.

Without ``--relay-port`` and ``--egress-socket`` (they go together) no relay
runs: the command has loopback only and no route off the host at all, as a
parser worker needs.

Two options serve workers that need more than an outbound route.
``--control-socket`` with ``--control-port`` adds one inbound channel: an
owner-only Unix socket, created in the caller's filesystem view (under
``--private-root``, after the pivot, at a bound path the caller also sees),
each of whose connections is relayed to ``127.0.0.1:<control port>`` inside
the namespaces and to nothing else. ``--rlimit-data`` sets the data-segment
limit, and ``--rlimit-cpu`` the CPU-time limit in seconds, in the process that
starts the command, so the command inherits them. The command
stays in the launcher's process group, so a caller that signals the
launcher's group reaches every descendant that stays in it. Without
``--private-root``, a descendant that starts a process group of its own must
be stopped through that group.
The child also inherits standard input, so options can be passed without appearing in
a command line.

``--private-root`` gives the command a private filesystem view and a PID
namespace of its own. The launcher enters user, network, mount and PID
namespaces in one call and forks; the child is process 1 (the init) of the new
PID namespace. The init has the kernel kill it when the launcher exits, brings
up loopback and, before the relays or the command start, pivots into a fresh
read-only root that holds only: the host's top-level ``/bin``, ``/sbin`` and
``/lib*`` entries (recreated as symlinks where the host has symlinks, bound
read-only otherwise), each ``--bind-ro`` path (read-only, with everything mounted beneath it),
``--bind-rw`` path (read-write) and ``--bind-rw-noexec`` path (read-write,
``noexec``, ``nosuid`` and ``nodev``, without anything mounted beneath it; if
the kernel refuses those flags the confinement fails rather than using the
bind without them) at its own absolute path, each ``--tmpfs
PATH:SIZE`` (an owner-only ``nosuid``, ``nodev``, ``noexec`` tmpfs of at
most SIZE bytes at PATH, so what the command writes there stays in memory,
within that cap, and never reaches the directory beneath), the ``--etc`` names from
``ETC_ALLOWLIST``, a fresh procfs that lists only the namespace's processes
(with the paths Docker masks or makes read-only in a container's ``/proc``
masked or read-only too),
private ``/tmp`` and ``/dev/shm`` tmpfs mounts and the ``/dev`` nodes
``null``, ``zero``, ``random`` and ``urandom``. Nothing else of the host's
filesystem is reachable, including other Unix sockets. The egress and control
sockets are opened after the pivot, so they must lie under a bound path. A
bind of a missing path, or any failed namespace step or mount, exits with
status 70 before the command runs.

The init then runs the relays and the command, reaps every process that ends
in the namespace, and exits with the command's status when the command
exits. The launcher passes SIGTERM and SIGINT to the init, which passes them
to the command, and exits with the init's status. When the init exits, or is
killed with the launcher's process group, the kernel kills every process left
in the namespace, including any that started a process group or session of
its own.

Standard library only. The namespaces are created first, before any thread
exists, because a multithreaded process cannot create a user namespace.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import errno
import fcntl
import os
import random
import re
import resource
import select
import signal
import socket
import struct
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

SIOCGIFFLAGS = 0x8913
SIOCSIFFLAGS = 0x8914
IFF_UP = 0x1
NAMESPACE_UNAVAILABLE = 70
RELAY_BYTES = 65536

# mount(2) flags, from <linux/mount.h>.
MS_RDONLY = 0x1
MS_NOSUID = 0x2
MS_NODEV = 0x4
MS_NOEXEC = 0x8
MS_REMOUNT = 0x20
MS_NOATIME = 0x400
MS_NODIRATIME = 0x800
MS_BIND = 0x1000
MS_REC = 0x4000
MS_PRIVATE = 0x40000
MS_RELATIME = 0x200000
MNT_DETACH = 0x2
PR_SET_PDEATHSIG = 1
PIVOT_ROOT_SYSCALL = {"x86_64": 155, "aarch64": 41}
# A user namespace refuses a remount that would clear one of these on a mount
# inherited from the host, so a read-only remount repeats the source's own.
LOCKED_FLAGS = (
    (os.ST_NOSUID, MS_NOSUID),
    (os.ST_NODEV, MS_NODEV),
    (os.ST_NOEXEC, MS_NOEXEC),
    (os.ST_NOATIME, MS_NOATIME),
    (os.ST_NODIRATIME, MS_NODIRATIME),
    (os.ST_RELATIME, MS_RELATIME),
)
NEW_ROOT = Path("/mnt")
LINKED_TOP_LEVEL = ("bin", "sbin", "lib", "lib32", "lib64", "libx32")
DEVICES = ("null", "zero", "random", "urandom")
DEVICE_LINKS = (
    ("fd", "/proc/self/fd"),
    ("stdin", "/proc/self/fd/0"),
    ("stdout", "/proc/self/fd/1"),
    ("stderr", "/proc/self/fd/2"),
)
TMPFS_SIZES = (("tmp", "512m"), ("dev/shm", "256m"))
# Docker's default masked and read-only /proc paths (MaskedPaths and ReadonlyPaths in moby's
# oci/defaults.go), which a bind of the container's /proc kept and a fresh procfs does not have.
PROC_MASKED_FILES = ("interrupts", "kcore", "keys", "latency_stats", "timer_list", "timer_stats", "sched_debug")
PROC_MASKED_DIRECTORIES = ("acpi", "asound", "scsi")
PROC_READ_ONLY = ("bus", "fs", "irq", "sys", "sysrq-trigger")
ETC_ALLOWLIST: tuple[str, ...] = ("ld.so.cache", "fonts", "passwd", "group", "nsswitch.conf", "localtime")


# How a bound path is mounted: read-only, read-write, or read-write with noexec, nosuid and nodev.
type BindKind = Literal["ro", "rw", "rw-noexec"]


class ConfinementError(Exception):
    pass


def enter_namespaces(*, private: bool = False) -> None:
    """Enter new user and network namespaces, and with ``private`` new mount and PID namespaces too.

    The PID namespace holds this process's next child, not this process.
    """
    uid, gid = os.getuid(), os.getgid()
    flags = os.CLONE_NEWUSER | os.CLONE_NEWNET
    if private:
        flags |= os.CLONE_NEWNS | os.CLONE_NEWPID
    try:
        os.unshare(flags)
    except OSError as error:
        kinds = "user, network, mount and PID" if private else "user and network"
        raise ConfinementError(f"cannot create {kinds} namespaces: {error.strerror}") from error
    with open("/proc/self/setgroups", "w") as setgroups:
        setgroups.write("deny")
    with open("/proc/self/uid_map", "w") as uid_map:
        uid_map.write(f"{uid} {uid} 1")
    with open("/proc/self/gid_map", "w") as gid_map:
        gid_map.write(f"{gid} {gid} 1")


def bring_up_loopback() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        request = struct.pack("16sH14x", b"lo", 0)
        flags = struct.unpack("16sH14x", fcntl.ioctl(control, SIOCGIFFLAGS, request))[1]
        fcntl.ioctl(control, SIOCSIFFLAGS, struct.pack("16sH14x", b"lo", flags | IFF_UP))


def require_loopback_only() -> None:
    names = sorted(name for _, name in socket.if_nameindex())
    if names != ["lo"]:
        raise ConfinementError(f"the confined network has unexpected interfaces: {names}")


class _Mounts:
    """The mount(2), umount2(2) and pivot_root(2) calls, raising ConfinementError on failure."""

    def __init__(self) -> None:
        machine = os.uname().machine
        if machine not in PIVOT_ROOT_SYSCALL:
            raise ConfinementError(f"pivot_root is not supported on {machine}")
        self._pivot_root = PIVOT_ROOT_SYSCALL[machine]
        self._libc = ctypes.CDLL(None, use_errno=True)
        self._libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
        self._libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]

    @staticmethod
    def _check(status: int, call: str, target: str) -> None:
        if status != 0:
            number = ctypes.get_errno()
            raise ConfinementError(f"{call} {target}: {os.strerror(number)}")

    def mount(self, source: str | None, target: str, fstype: str | None, flags: int, data: str | None = None) -> None:
        status = self._libc.mount(
            os.fsencode(source) if source is not None else None,
            os.fsencode(target),
            fstype.encode() if fstype is not None else None,
            flags,
            data.encode() if data is not None else None,
        )
        self._check(status, "mount", target)

    def umount2(self, target: str, flags: int) -> None:
        self._check(self._libc.umount2(os.fsencode(target), flags), "umount2", target)

    def pivot_root(self, new_root: str, put_old: str) -> None:
        status = self._libc.syscall(ctypes.c_long(self._pivot_root), os.fsencode(new_root), os.fsencode(put_old))
        self._check(status, "pivot_root", new_root)

    def bind(self, source: str, target: Path, *, read_only: bool) -> None:
        """Bind ``source`` and everything mounted beneath it at ``target``; with ``read_only``, all of it read-only.

        A read-only remount changes only the mount it names, so each submount
        that the recursive bind brought along is remounted read-only as well,
        repeating its own locked flags.
        """
        self.mount(source, str(target), None, MS_BIND | MS_REC)
        if read_only:
            self.mount(None, str(target), None, MS_REMOUNT | MS_BIND | MS_RDONLY | _locked_flags(source))
            for submount in _mount_points_beneath(target):
                self.mount(None, submount, None, MS_REMOUNT | MS_BIND | MS_RDONLY | _locked_flags(submount))

    def bind_noexec(self, source: str, target: Path) -> None:
        """Bind ``source`` read-write at ``target``, remounted ``noexec``, ``nosuid`` and ``nodev``.

        The bind is not recursive, so no mount beneath ``source``, which could
        allow execution, comes along. The remount repeats the source mount's
        locked flags; if the kernel still refuses it, ConfinementError is
        raised and the bind is never used without the three flags.
        """
        self.mount(source, str(target), None, MS_BIND)
        flags = MS_REMOUNT | MS_BIND | MS_NOEXEC | MS_NOSUID | MS_NODEV | _locked_flags(source)
        try:
            self.mount(None, str(target), None, flags)
        except ConfinementError as error:
            raise ConfinementError(f"bind {source} noexec, nosuid, nodev: {error}") from error


def _locked_flags(path: str) -> int:
    """The mount flags of the mount at ``path`` that a user namespace keeps a remount from clearing."""
    flags = os.statvfs(path).f_flag
    locked = 0
    for statvfs_flag, mount_flag in LOCKED_FLAGS:
        if flags & statvfs_flag:
            locked |= mount_flag
    return locked


def _unescape_mount_point(field: bytes) -> str:
    """A mount point from /proc/self/mountinfo, where space, tab, newline and backslash are octal escapes."""
    return os.fsdecode(re.sub(rb"\\([0-7]{3})", lambda escape: bytes([int(escape.group(1), 8)]), field))


def _mount_points_beneath(target: Path) -> list[str]:
    """Mount points strictly beneath ``target`` in this mount namespace, parents first."""
    prefix = str(target).rstrip("/") + "/"
    found = set()
    with open("/proc/self/mountinfo", "rb") as mountinfo:
        for line in mountinfo:
            point = _unescape_mount_point(line.split()[4])
            if point.startswith(prefix):
                found.add(point)
    return sorted(found, key=lambda point: len(Path(point).parts))


def _mask_proc(mounts: _Mounts, proc: Path) -> None:
    """Hide and protect in the fresh procfs at ``proc`` what Docker hides and protects in a container's /proc.

    A masked file becomes /dev/null, a masked directory an empty read-only
    tmpfs, and a read-only path a read-only bind of itself. Paths this kernel
    does not have are skipped; a failure on one it has raises ConfinementError.
    """
    for name in PROC_MASKED_FILES:
        if os.path.lexists(proc / name):
            mounts.mount("/dev/null", str(proc / name), None, MS_BIND)
    for name in PROC_MASKED_DIRECTORIES:
        if os.path.lexists(proc / name):
            mounts.mount("tmpfs", str(proc / name), "tmpfs", MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC, "size=4k")
    for name in PROC_READ_ONLY:
        if os.path.lexists(proc / name):
            mounts.mount(str(proc / name), str(proc / name), None, MS_BIND | MS_REC)
            mounts.mount(
                None, str(proc / name), None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC
            )


def _inside(root: Path, path: str) -> Path:
    return root / os.path.normpath(path).lstrip("/")


def _mount_point(target: Path, source: Path) -> None:
    if source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.touch()


def tmpfs_option(value: str) -> tuple[str, int]:
    """``PATH:SIZE`` from ``--tmpfs``: an absolute path and a positive size in bytes."""
    path, separator, size = value.rpartition(":")
    if not separator or not os.path.isabs(path) or not size.isdigit() or int(size) <= 0:
        raise argparse.ArgumentTypeError(f"{value!r} is not PATH:SIZE with an absolute PATH and SIZE in bytes")
    return os.path.normpath(path), int(size)


def build_private_root(
    ro: Sequence[str],
    rw: Sequence[str],
    etc: Sequence[str],
    tmpfs: Sequence[tuple[str, int]] = (),
    *,
    rw_noexec: Sequence[str] = (),
) -> None:
    """Pivot into a new read-only root holding only the given paths (see the module description).

    Must run as the init of a new PID namespace, inside new user and mount
    namespaces, so that the fresh procfs can be mounted. Bound paths and sized
    tmpfs mounts keep their own absolute paths; a parent is mounted before
    anything beneath it.
    """
    binds: list[tuple[str, BindKind]] = [(os.path.normpath(path), "ro") for path in ro]
    binds += [(os.path.normpath(path), "rw") for path in rw]
    binds += [(os.path.normpath(path), "rw-noexec") for path in rw_noexec]
    for path, _ in binds:
        if not os.path.isabs(path):
            raise ConfinementError(f"bind {path}: not an absolute path")
        if not os.path.exists(path):
            raise ConfinementError(f"bind {path}: {os.strerror(errno.ENOENT)}")
    for path, cap in tmpfs:
        if not os.path.isabs(path) or cap <= 0:
            raise ConfinementError(f"tmpfs {path}: needs an absolute path and a positive size")
    for name in etc:
        if name not in ETC_ALLOWLIST:
            raise ConfinementError(f"/etc/{name} is not in the /etc allowlist")
    mounts = _Mounts()
    new = NEW_ROOT
    mounts.mount(None, "/", None, MS_REC | MS_PRIVATE)
    mounts.mount("tmpfs", str(new), "tmpfs", MS_NOSUID | MS_NODEV, "mode=0755,size=16m")
    for name in LINKED_TOP_LEVEL:
        host = Path("/") / name
        if host.is_symlink():
            os.symlink(os.readlink(host), new / name)
        elif host.is_dir():
            (new / name).mkdir()
            mounts.bind(str(host), new / name, read_only=True)
    (new / "etc").mkdir()
    for name in etc:
        host = Path("/etc") / name
        if host.is_symlink():
            os.symlink(os.readlink(host), new / "etc" / name)
        elif host.exists():
            _mount_point(new / "etc" / name, host)
            mounts.bind(str(host), new / "etc" / name, read_only=True)
    (new / "proc").mkdir()
    # This process is the PID namespace's init, so the fresh procfs shows only the namespace's processes.
    mounts.mount("proc", str(new / "proc"), "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    _mask_proc(mounts, new / "proc")
    for place, size in TMPFS_SIZES:
        (new / place).mkdir(parents=True)
        mounts.mount("tmpfs", str(new / place), "tmpfs", MS_NOSUID | MS_NODEV, f"mode=1777,size={size}")
    for device in DEVICES:
        (new / "dev" / device).touch()
        mounts.mount(f"/dev/{device}", str(new / "dev" / device), None, MS_BIND)
    for name, link in DEVICE_LINKS:
        os.symlink(link, new / "dev" / name)
    # After the tmpfs mounts, which would otherwise hide a bound path beneath them.
    placed: list[tuple[str, BindKind | int]] = [*binds, *tmpfs]
    for path, kind in sorted(placed, key=lambda entry: len(Path(entry[0]).parts)):
        target = _inside(new, path)
        if kind == "rw-noexec":
            _mount_point(target, Path(path))
            mounts.bind_noexec(path, target)
        elif isinstance(kind, str):
            _mount_point(target, Path(path))
            mounts.bind(path, target, read_only=kind == "ro")
        else:
            target.mkdir(parents=True, exist_ok=True)
            flags = MS_NOSUID | MS_NODEV | MS_NOEXEC
            mounts.mount("tmpfs", str(target), "tmpfs", flags, f"mode=0700,size={kind}")
    os.chdir(new)
    mounts.pivot_root(".", ".")
    mounts.umount2(".", MNT_DETACH)
    os.chdir("/")
    # The root tmpfs was created in this namespace, so it carries no locked flags.
    mounts.mount(None, "/", None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | MS_NODEV)


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while chunk := await reader.read(RELAY_BYTES):
            writer.write(chunk)
            await writer.drain()
    except ConnectionError, OSError:
        pass
    finally:
        with contextlib.suppress(ConnectionError, OSError):
            writer.close()


async def _relay_connection(egress: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        upstream_reader, upstream_writer = await asyncio.open_unix_connection(egress)
    except OSError:
        writer.close()
        return
    await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))


async def _control_connection(port: int, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", port)
    except OSError:
        writer.close()
        return
    await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))


async def _start_control_server(path: str, port: int) -> asyncio.Server:
    """Listen on an owner-only Unix socket, bound inside a private directory and restricted before use."""
    directory = Path(path).parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    old_mask = os.umask(0o077)
    try:
        server = await asyncio.start_unix_server(lambda r, w: _control_connection(port, r, w), path=path)
    finally:
        os.umask(old_mask)
    os.chmod(path, 0o600)
    return server


# The egress relay's loopback port and the egress proxy's socket, or None for a command with no network at all.
type Relay = tuple[int, str] | None


async def _start_servers(relay: Relay, control: tuple[str, int] | None) -> list[asyncio.Server]:
    servers: list[asyncio.Server] = []
    if relay is not None:
        port, egress = relay
        servers.append(
            await asyncio.start_server(lambda r, w: _relay_connection(egress, r, w), host="127.0.0.1", port=port)
        )
    if control:
        servers.append(await _start_control_server(*control))
    return servers


async def _run(command: Sequence[str], relay: Relay, control: tuple[str, int] | None = None) -> int:
    """Serve the relays and run the command; return its status.

    SIGTERM and SIGINT are passed to the command. When the process that
    started the launcher dies, the kernel sends the launcher SIGUSR1
    (``PR_SET_PDEATHSIG``), and the launcher then kills the command, and its
    whole process group when it leads one of its own (as bundled SearXNG's
    does), descendants included, since nothing is left to stop them: a
    command that ignores SIGTERM must not outlive the service. The kernel
    also sends that signal when only the thread that started the launcher
    exits, so the launcher acts on it only once its parent has changed.
    """
    parent = os.getppid()
    servers = await _start_servers(relay, control)
    child = await asyncio.create_subprocess_exec(*command)
    loop = asyncio.get_running_loop()

    def orphaned() -> None:
        if os.getppid() == parent:
            return  # only the thread that started the launcher exited
        if os.getpgrp() == os.getpid():
            os.killpg(os.getpgrp(), signal.SIGKILL)  # a group of its own: only what it started is in it
        child.kill()

    def stop(number: signal.Signals) -> None:
        if os.getppid() != parent:
            orphaned()
        child.send_signal(number)

    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop, number)
    loop.add_signal_handler(signal.SIGUSR1, orphaned)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_PDEATHSIG, signal.SIGUSR1, 0, 0, 0) != 0:
        raise ConfinementError(f"prctl PR_SET_PDEATHSIG: {os.strerror(ctypes.get_errno())}")
    orphaned()  # the parent may have died before the signal was asked for
    try:
        return await child.wait()
    finally:
        for server in servers:
            server.close()


async def _run_as_init(command: Sequence[str], relay: Relay, control: tuple[str, int] | None = None) -> int:
    """Serve the relays and run the command as the PID namespace's init; return the command's status.

    Every orphan in the namespace becomes this process's child, so it reaps
    every child that exits, not only the command. When the command exits this
    returns; once this process exits the kernel kills whatever is left in the
    namespace. SIGTERM and SIGINT are passed to the command (an init receives
    only the signals it handles, apart from SIGKILL and SIGSTOP sent from
    outside the namespace).
    """
    servers = await _start_servers(relay, control)
    loop = asyncio.get_running_loop()
    exited: asyncio.Future[int] = loop.create_future()
    child = 0

    def reap() -> None:
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            if pid == child and not exited.done():
                exited.set_result(os.waitstatus_to_exitcode(status))

    def forward(number: signal.Signals) -> None:
        # Once the command is reaped its PID may belong to another process.
        if not exited.done():
            os.kill(child, number)

    loop.add_signal_handler(signal.SIGCHLD, reap)
    # Python ignores SIGPIPE and SIGXFSZ; the command gets the default actions back, as subprocess gives them.
    child = os.posix_spawnp(command[0], list(command), os.environ, setsigdef=(signal.SIGPIPE, signal.SIGXFSZ))
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, forward, number)
    try:
        return await exited
    finally:
        for server in servers:
            server.close()


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _relay(arguments: argparse.Namespace) -> Relay:
    return None if arguments.relay_port is None else (arguments.relay_port, arguments.egress_socket)


def _set_limits(arguments: argparse.Namespace) -> None:
    """Apply the resource limits the command inherits; the process applying them runs nothing heavy itself."""
    if arguments.rlimit_data is not None:
        resource.setrlimit(resource.RLIMIT_DATA, (arguments.rlimit_data, arguments.rlimit_data))
    if arguments.rlimit_cpu is not None:
        resource.setrlimit(resource.RLIMIT_CPU, (arguments.rlimit_cpu, arguments.rlimit_cpu))
    if arguments.cpu_count is not None:
        allowed = sorted(os.sched_getaffinity(0))
        if len(allowed) > arguments.cpu_count:
            # Any of the allowed processors will do; a random choice spreads workers over them.
            os.sched_setaffinity(0, random.SystemRandom().sample(allowed, arguments.cpu_count))


def _exit_status(status: int) -> int:
    """A wait status from ``waitstatus_to_exitcode`` as an exit status: a signal N becomes 128 + N."""
    return status if status >= 0 else 128 - status


def _exit_if_parent_gone(parent_alive: int) -> None:
    """Have the kernel SIGKILL this process when its parent exits, and stop now if the parent already has.

    ``getppid()`` is 0 for a PID namespace's init, so the parent's liveness
    is read from a pipe whose write end only the parent holds: once the
    parent has exited, the read end is at end of file.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
        raise ConfinementError(f"prctl PR_SET_PDEATHSIG: {os.strerror(ctypes.get_errno())}")
    readable, _, _ = select.select([parent_alive], [], [], 0)
    if readable:
        raise ConfinementError("the launcher exited before the namespace was set up")


def _namespace_init(arguments: argparse.Namespace, parent_alive: int) -> int:
    """The PID namespace's init: finish the confinement, then serve the relays and run the command."""
    try:
        _exit_if_parent_gone(parent_alive)
        bring_up_loopback()
        require_loopback_only()
        build_private_root(
            arguments.bind_ro, arguments.bind_rw, arguments.etc, arguments.tmpfs, rw_noexec=arguments.bind_rw_noexec
        )
    except (ConfinementError, OSError) as error:
        print(f"confinement failed: {error}", file=sys.stderr)
        return NAMESPACE_UNAVAILABLE
    finally:
        os.close(parent_alive)
    if arguments.probe:
        return 0
    _set_limits(arguments)
    control = (arguments.control_socket, arguments.control_port) if arguments.control_socket else None
    return _exit_status(asyncio.run(_run_as_init(arguments.command, _relay(arguments), control)))


def _wait_for_init(init: int) -> int:
    """Pass SIGTERM and SIGINT to the namespace's init until it exits, then return its exit status."""

    def forward(number: int, _frame: object) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(init, number)

    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, forward)
    # Wait without reaping, so the PID cannot be reused while signals are still passed to it.
    os.waitid(os.P_PID, init, os.WEXITED | os.WNOWAIT)
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, signal.SIG_DFL)
    _, status = os.waitpid(init, 0)
    return _exit_status(os.waitstatus_to_exitcode(status))


def _run_private(arguments: argparse.Namespace) -> int:
    """Enter all four namespaces, start the PID namespace's init and wait for it.

    The init (the PID namespace's process 1) does the rest of the work. When it
    exits, the kernel kills every process left in the namespace, including any
    that left the launcher's process group. It dies with this process.
    """
    try:
        enter_namespaces(private=True)
        parent_alive, keep_alive = os.pipe()
        init = os.fork()
    except (ConfinementError, OSError) as error:
        print(f"confinement failed: {error}", file=sys.stderr)
        return NAMESPACE_UNAVAILABLE
    if init == 0:
        status = 1
        try:
            os.close(keep_alive)
            status = _namespace_init(arguments, parent_alive)
        except BaseException:  # noqa: BLE001 - nothing may unwind past the fork into the caller's code
            traceback.print_exc()
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(status)
    os.close(parent_alive)
    return _wait_for_init(init)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m grenslan.workers.confine")
    parser.add_argument(
        "--relay-port", type=int, help="loopback port relayed to --egress-socket; omit both for no network"
    )
    parser.add_argument("--egress-socket", help="the egress proxy's Unix socket")
    parser.add_argument("--control-socket", help="owner-only Unix socket relayed to --control-port inside")
    parser.add_argument("--control-port", type=int, help="loopback port inside the namespaces for --control-socket")
    parser.add_argument("--rlimit-data", type=int, help="data-segment limit in bytes, inherited by the command")
    parser.add_argument("--rlimit-cpu", type=positive_int, help="CPU-time limit in seconds, inherited by the command")
    parser.add_argument(
        "--cpu-count", type=positive_int, help="run the command on at most this many of the allowed processors"
    )
    parser.add_argument(
        "--private-root", action="store_true", help="run the command in a private filesystem view and PID namespace"
    )
    parser.add_argument("--bind-ro", action="append", default=[], metavar="PATH", help="bind PATH read-only")
    parser.add_argument("--bind-rw", action="append", default=[], metavar="PATH", help="bind PATH read-write")
    parser.add_argument(
        "--bind-rw-noexec",
        action="append",
        default=[],
        metavar="PATH",
        help="bind PATH alone read-write with noexec, nosuid and nodev",
    )
    parser.add_argument(
        "--tmpfs",
        action="append",
        default=[],
        type=tmpfs_option,
        metavar="PATH:SIZE",
        help="mount a tmpfs of SIZE bytes at PATH (nosuid, nodev, noexec, owner-only)",
    )
    parser.add_argument("--etc", action="append", default=[], choices=ETC_ALLOWLIST, help="include /etc/ETC")
    parser.add_argument("--probe", action="store_true", help="check that confinement works, then exit")
    parser.add_argument("command", nargs="*")
    arguments = parser.parse_args(argv)
    if (arguments.relay_port is None) != (arguments.egress_socket is None):
        parser.error("--relay-port and --egress-socket go together")
    shapes_root = (arguments.bind_ro, arguments.bind_rw, arguments.bind_rw_noexec, arguments.etc, arguments.tmpfs)
    if not arguments.private_root and any(shapes_root):
        parser.error("--bind-ro, --bind-rw, --bind-rw-noexec, --tmpfs and --etc require --private-root")
    if arguments.private_root:
        if not arguments.probe and not arguments.command:
            parser.error("a command is required")
        if (arguments.control_socket is None) != (arguments.control_port is None):
            parser.error("--control-socket and --control-port go together")
        return _run_private(arguments)
    try:
        enter_namespaces()
        bring_up_loopback()
        require_loopback_only()
    except (ConfinementError, OSError) as error:
        print(f"confinement failed: {error}", file=sys.stderr)
        return NAMESPACE_UNAVAILABLE
    if arguments.probe:
        return 0
    if not arguments.command:
        parser.error("a command is required")
    if (arguments.control_socket is None) != (arguments.control_port is None):
        parser.error("--control-socket and --control-port go together")
    _set_limits(arguments)
    control = (arguments.control_socket, arguments.control_port) if arguments.control_socket else None
    return _exit_status(asyncio.run(_run(arguments.command, _relay(arguments), control)))


if __name__ == "__main__":
    sys.exit(main())
