"""Provider secrets read from files in an operator-controlled directory.

A provider credential reference (``credential_refs.<id>.secret_ref`` in the
provider configuration) names a file in the secrets directory, as Docker and
Kubernetes mount secrets (by default ``/run/secrets``). The file holds one
token. It is read when the provider initializes, never logged, and never
included in an error message; messages name the reference only.

The file is refused when:

- the reference is not a plain file name, or the resolved file lies outside
  the directory (symbolic links that stay inside it, as Kubernetes mounts
  use, are followed);
- it is not a regular file, or it, or the directory, is writable by group or
  others;
- it is larger than ``MAX_SECRET_BYTES``, is not UTF-8, or after removing one
  trailing line break is empty or contains whitespace or control characters.

Secrets are read again only when the provider restarts, like the rest of the
provider configuration.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

DEFAULT_SECRETS_DIRECTORY = Path("/run/secrets")
MAX_SECRET_BYTES = 4096
_REFERENCE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")


class SecretUnavailable(Exception):
    """A secret could not be read. The message names the reference, never the content."""


class SecretStore:
    def __init__(self, directory: Path) -> None:
        if not directory.is_absolute():
            raise ValueError("the secrets directory must be an absolute path")
        self.directory = directory

    def read(self, secret_ref: str) -> str:
        if not _REFERENCE.fullmatch(secret_ref) or secret_ref in (".", ".."):
            raise SecretUnavailable("the secret reference is not a valid file name")
        try:
            root = Path(os.path.realpath(self.directory))
            directory = os.stat(root)
            target = Path(os.path.realpath(root / secret_ref))
        except OSError:
            raise SecretUnavailable(f"the secrets directory for {secret_ref!r} cannot be read") from None
        if directory.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise SecretUnavailable("the secrets directory is writable by group or others")
        if root not in target.parents:
            raise SecretUnavailable(f"the secret {secret_ref!r} resolves outside the secrets directory")
        try:
            descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except OSError:
            raise SecretUnavailable(f"the secret {secret_ref!r} cannot be read") from None
        try:
            status = os.fstat(descriptor)
            if not stat.S_ISREG(status.st_mode):
                raise SecretUnavailable(f"the secret {secret_ref!r} is not a regular file")
            if status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise SecretUnavailable(f"the secret {secret_ref!r} is writable by group or others")
            if status.st_size > MAX_SECRET_BYTES:
                raise SecretUnavailable(f"the secret {secret_ref!r} exceeds {MAX_SECRET_BYTES} bytes")
            raw = os.read(descriptor, MAX_SECRET_BYTES + 1)
        finally:
            os.close(descriptor)
        if len(raw) > MAX_SECRET_BYTES:
            raise SecretUnavailable(f"the secret {secret_ref!r} exceeds {MAX_SECRET_BYTES} bytes")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise SecretUnavailable(f"the secret {secret_ref!r} is not UTF-8 text") from None
        text = text.removesuffix("\n").removesuffix("\r")
        if not text or not all(character.isprintable() and not character.isspace() for character in text):
            raise SecretUnavailable(f"the secret {secret_ref!r} must be one token without whitespace")
        return text
