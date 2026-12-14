"""An operator-installed browser executable, pinned by its SHA-256 (PC-026).

The browser provider runs another Chromium executable only when the
operator configures its path and its SHA-256. The path is resolved, so a
symbolic link such as ``/usr/bin/brave-origin`` pins and binds its
target. The file is hashed once when the provider is created; before each
launch its identity (device, inode, size, modification and change times)
is compared with the hashed file's, and the file is hashed again only
when that changed. Replacing or rewriting a file always changes its change
time, so an unchanged identity is the same bytes. Only the executable is
pinned: the integrity of the rest of the installation rests on the
operator's package source and a read-only, root-owned install.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from grenslan.providers.registry import ConfigurationProblem

READ_CHUNK = 1024 * 1024

Identity = tuple[int, int, int, int, int]


def file_sha256(path: Path) -> str:
    """The SHA-256 of a file's bytes, in lower-case hex."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(READ_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _identity(path: Path) -> Identity:
    status = path.stat()
    return (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)


@dataclass
class PinnedExecutable:
    """A resolved executable file whose bytes matched ``sha256`` when it was opened."""

    path: Path
    sha256: str
    _identity: Identity = field(repr=False)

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
        identity = _identity(resolved)
        if file_sha256(resolved) != sha256:
            raise ConfigurationProblem(
                "/adapter_settings/executable_sha256", "the browser executable does not match its configured SHA-256"
            )
        return cls(resolved, sha256, identity)

    def verify(self) -> str | None:
        """None while the file still has the pinned bytes, otherwise why it cannot be launched."""
        try:
            identity = _identity(self.path)
            if identity == self._identity:
                return None
            if file_sha256(self.path) != self.sha256:
                return "the browser executable no longer matches its configured SHA-256"
        except OSError:
            return "the browser executable can no longer be read"
        self._identity = identity
        return None
