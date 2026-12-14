"""Temporary directories with a record of the process that owns them (AD-411, T-436).

A directory is ``<prefix>-<suffix>``, mode 0700, with a file
``<prefix>-<suffix>.owner`` beside it naming the owning process: its pid,
its PID namespace and the boot it ran in, so
what a process that died left behind can be told from what a running one
uses. The record is beside the directory, not in it, because a directory may
be shared with a confined worker. Nothing in them survives a restart: the
first time a process makes a directory of a kind under a root, it removes
that kind's directories there whose process no longer exists, and those
naming its own pid that it did not make (an earlier process that had the
same pid left them). A directory from an earlier boot is stale. One from
another PID namespace in this boot, as when a root is shared between
containers, is left alone: its pid cannot be checked from here. Only this
user's directories with a record are considered. A process that reuses a dead owner's pid keeps that owner's
directories until it exits, which only delays their removal.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_own: set[Path] = set()
_swept: set[tuple[Path, str]] = set()


def make(prefix: str, root: Path | None = None, suffix: str | None = None) -> Path:
    """Make an owner-only directory ``<prefix>-<suffix>`` under ``root`` (the system temporary directory).

    ``suffix`` is 8 to 16 lowercase hex digits, 8 random ones when not given. A random name already taken is
    chosen again; a given one raises ``FileExistsError``.
    """
    chosen = suffix is not None
    if suffix is None:
        suffix = secrets.token_hex(4)
    if re.fullmatch(r"[0-9a-f]{8,16}", suffix) is None:
        raise ValueError("a directory suffix is 8 to 16 lowercase hex digits")
    parent = _parent(root)
    if _claim(parent, prefix):
        _remove_stale(parent, prefix)
    while True:
        path = parent / f"{prefix}-{suffix}"
        # The record comes first, so a directory is never left without one.
        try:
            descriptor = os.open(_record(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            if chosen:
                raise  # the caller named this directory: it is not renamed behind the caller's back
            suffix = secrets.token_hex(4)
            continue
        # Owned before its record names this process, so a sweep running in another thread keeps it.
        with _lock:
            _own.add(path)
        try:
            with os.fdopen(descriptor, "w", encoding="ascii") as record:
                record.write(f"{os.getpid()} {_namespace()} {_boot()}\n")
            path.mkdir(mode=0o700)
        except BaseException:
            _record(path).unlink(missing_ok=True)
            with _lock:
                _own.discard(path)
            raise
        return path


async def sweep(prefix: str, root: Path | None = None) -> None:
    """Remove the stale directories of a kind under ``root`` in a worker thread, so a large tree a dead process
    left does not hold up the event loop. Only the first sweep or :func:`make` of a kind under a root removes
    anything; an async caller sweeps before it makes."""
    parent = _parent(root)
    if _claim(parent, prefix):
        await asyncio.to_thread(_remove_stale, parent, prefix)


def _parent(root: Path | None) -> Path:
    return Path(root if root is not None else tempfile.gettempdir())


def _claim(parent: Path, prefix: str) -> bool:
    """True for the first caller of this process to sweep ``prefix`` under ``parent``."""
    key = (parent.resolve(), prefix)
    with _lock:
        if key in _swept:
            return False
        _swept.add(key)
        return True


def remove(path: Path) -> bool:
    """Remove a directory :func:`make` made, and everything in it; False, logged, when it could not be.

    The record is removed only with the directory, so what is left is removed by a later process's sweep.
    """
    with _lock:
        _own.discard(path)
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.warning("could not remove temporary directory %s: %s", path, error.strerror)
        return False
    _record(path).unlink(missing_ok=True)
    return True


def _namespace() -> str:
    try:
        return os.readlink("/proc/self/ns/pid").replace(" ", "")
    except OSError:
        return "-"


def _boot() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip() or "-"
    except OSError:
        return "-"


def _record(path: Path) -> Path:
    return path.with_name(path.name + ".owner")


def _owner(path: Path) -> tuple[int, str, str] | None:
    """The pid, PID namespace and boot the directory's record names, or None with no readable record of this
    user's."""
    record = _record(path)
    try:
        status = record.lstat()
        if not stat.S_ISREG(status.st_mode) or status.st_uid != os.getuid():
            return None
        text = record.read_text(encoding="ascii").strip()
    except OSError, UnicodeDecodeError:
        return None
    match = re.fullmatch(r"([1-9][0-9]{0,9}) (\S+) (\S+)", text)
    return None if match is None else (int(match.group(1)), match.group(2), match.group(3))


def _remove_stale(parent: Path, prefix: str) -> None:
    pattern = re.compile(re.escape(prefix) + r"-[0-9a-f]{8,16}")
    uid = os.getuid()
    try:
        entries = list(parent.iterdir())
    except OSError as error:
        logger.warning("could not list %s for stale directories: %s", parent, error.strerror)
        return
    for entry in entries:
        match = pattern.fullmatch(entry.name)
        if match is None:
            continue
        try:
            status = entry.lstat()
        except FileNotFoundError:
            continue
        owner = _owner(entry)
        if not stat.S_ISDIR(status.st_mode) or status.st_uid != uid or owner is None or not _stale(entry, owner):
            continue
        try:
            shutil.rmtree(entry)
            _record(entry).unlink(missing_ok=True)
        except OSError as error:
            logger.warning("could not remove stale directory %s: %s", entry, error.strerror)


def _stale(path: Path, owner: tuple[int, str, str]) -> bool:
    pid, namespace, boot = owner
    if boot != _boot():
        return True  # a process of an earlier boot
    if namespace != _namespace():
        return False  # its pid means nothing here
    if pid == os.getpid():
        with _lock:
            return path not in _own
    try:
        os.kill(pid, 0)
    except ProcessLookupError, OverflowError, ValueError:
        return True  # no such process; a pid too large for the platform belongs to none
    except PermissionError:
        return False  # another user's process
    return False
