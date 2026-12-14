"""Temporary directories with a record of the process that owns them (AD-411, T-436).

A directory is ``<prefix>-<suffix>``, mode 0700, with a file
``<prefix>-<suffix>.owner`` beside it naming the owning process's pid, so
what a process that died left behind can be told from what a running one
uses. The record is beside the directory, not in it, because a directory may
be shared with a confined worker. Nothing in them survives a restart: the
first time a process makes a directory of a kind under a root, it removes
that kind's directories there whose process no longer exists, and those
naming its own pid that it did not make (an earlier process that had the
same pid left them). Only this user's directories with a record are
considered. A process that reuses a dead owner's pid keeps that owner's
directories until it exits, which only delays their removal.
"""

from __future__ import annotations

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

    ``suffix`` is 8 to 16 lowercase hex digits, 8 random ones when not given.
    """
    if suffix is None:
        suffix = secrets.token_hex(4)
    if re.fullmatch(r"[0-9a-f]{8,16}", suffix) is None:
        raise ValueError("a directory suffix is 8 to 16 lowercase hex digits")
    parent = Path(root if root is not None else tempfile.gettempdir())
    with _lock:
        sweep = (parent.resolve(), prefix) not in _swept
        _swept.add((parent.resolve(), prefix))
    if sweep:
        _remove_stale(parent, prefix)
    path = parent / f"{prefix}-{suffix}"
    path.mkdir(mode=0o700)
    descriptor = os.open(_record(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as record:
        record.write(f"{os.getpid()}\n")
    with _lock:
        _own.add(path)
    return path


def remove(path: Path) -> None:
    """Remove a directory :func:`make` made, and everything in it."""
    shutil.rmtree(path, ignore_errors=True)
    _record(path).unlink(missing_ok=True)
    with _lock:
        _own.discard(path)


def _record(path: Path) -> Path:
    return path.with_name(path.name + ".owner")


def _owner(path: Path) -> int | None:
    """The pid the directory's record names, or None when it has no readable record of this user's."""
    record = _record(path)
    try:
        status = record.lstat()
        if not stat.S_ISREG(status.st_mode) or status.st_uid != os.getuid():
            return None
        text = record.read_text(encoding="ascii").strip()
    except OSError, UnicodeDecodeError:
        return None
    return int(text) if re.fullmatch(r"[1-9][0-9]{0,9}", text) else None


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


def _stale(path: Path, pid: int) -> bool:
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
