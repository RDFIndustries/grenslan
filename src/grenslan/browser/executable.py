"""An operator-installed browser executable, pinned by its SHA-256 (PC-026).

The browser provider runs another Chromium executable only when the
operator configures its path and its SHA-256. The path is resolved, so a
symbolic link such as ``/usr/bin/brave-origin`` pins and binds its
target. The file is hashed once when the provider is created; before each
launch its identity (device, inode, size, modification and change times)
is compared with the hashed file's, and the file is hashed again only
when that changed. The identity and the hash are read through one open
file, so they describe the same bytes. Replacing or rewriting a file
always changes its change time, so an unchanged identity is the same
bytes. A file that failed the check is remembered by its identity and is
not hashed again until it changes.

The check runs before the worker starts the browser by its path, so it
does not exclude a file replaced in between: only the executable is
pinned, and the integrity of the installation rests on the operator's
package source and an install that the service cannot write.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from grenslan.providers.registry import ConfigurationProblem

READ_CHUNK = 1024 * 1024

Identity = tuple[int, int, int, int, int]


def stream_sha256(stream: BinaryIO) -> str:
    """The SHA-256 of an open file's bytes from its current position, in lower-case hex."""
    digest = hashlib.sha256()
    while chunk := stream.read(READ_CHUNK):
        digest.update(chunk)
    return digest.hexdigest()


def file_sha256(path: Path) -> str:
    """The SHA-256 of a file's bytes, in lower-case hex."""
    with path.open("rb") as stream:
        return stream_sha256(stream)


def _identity(stream: BinaryIO) -> Identity:
    status = os.fstat(stream.fileno())
    return (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)


@dataclass
class PinnedExecutable:
    """A resolved executable file whose bytes matched ``sha256`` when it was opened."""

    path: Path
    sha256: str
    _identity: Identity = field(repr=False)
    _failed: tuple[Identity, str] | None = field(default=None, repr=False)

    @classmethod
    def open(cls, path: Path, sha256: str) -> PinnedExecutable:
        location = "/adapter_settings/executable_path"
        if not path.is_absolute():
            raise ConfigurationProblem(location, "the browser executable path must be absolute")
        try:
            resolved = path.resolve(strict=True)
        except OSError:
            raise ConfigurationProblem(location, "the browser executable does not exist") from None
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise ConfigurationProblem(location, "the browser executable is not an executable file")
        with resolved.open("rb") as stream:
            identity, actual = _identity(stream), stream_sha256(stream)
        if actual != sha256:
            raise ConfigurationProblem(
                "/adapter_settings/executable_sha256", "the browser executable does not match its configured SHA-256"
            )
        return cls(resolved, sha256, identity)

    def verify(self) -> str | None:
        """None while the file still has the pinned bytes, otherwise why it cannot be launched.

        Blocking: it may hash the whole file, so an event loop runs it in a thread.
        """
        try:
            with self.path.open("rb") as stream:
                identity = _identity(stream)
                if identity == self._identity:
                    self._failed = None
                    return None
                if self._failed is not None and self._failed[0] == identity:
                    return self._failed[1]
                if stream_sha256(stream) != self.sha256:
                    self._failed = (identity, "the browser executable no longer matches its configured SHA-256")
                    return self._failed[1]
        except OSError:
            return "the browser executable can no longer be read"
        self._identity = identity
        self._failed = None
        return None
