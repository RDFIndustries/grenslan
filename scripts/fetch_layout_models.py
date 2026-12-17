"""Fetch the pinned layout and table-structure model files into a directory, or verify a directory holds them.

Run at image build time only: ``fetch_layout_models.py <root>`` downloads each
file of ``src/grenslan/extraction/layout_models.json`` from its pinned commit
over HTTPS with certificate validation, checks its size and SHA-256 digest,
and fails on any mismatch, leaving no partial file behind.
``fetch_layout_models.py --verify <root>`` only checks the files already there.
Grenslan never downloads a model at run time.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

from grenslan.extraction.layout_models import Pinned, digest, location, pinned, verify

SOURCE = "https://huggingface.co/{repo}/resolve/{revision}/{path}"
_CHUNK = 1 << 20
_TIMEOUT_SECONDS = 120


def fetch(root: Path, item: Pinned) -> None:
    """Download ``item`` into ``root``; raises ``ValueError`` when its size or digest is not the pinned one."""
    target = location(root, item)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    hasher = hashlib.sha256()
    size = 0
    url = SOURCE.format(repo=item.repo, revision=item.revision, path=item.path)
    try:
        with urllib.request.urlopen(url, timeout=_TIMEOUT_SECONDS) as response, partial.open("wb") as out:  # noqa: S310 - a fixed HTTPS source
            while chunk := response.read(_CHUNK):
                size += len(chunk)
                if size > item.size:
                    raise ValueError(f"{item.repo}/{item.path}: larger than the pinned {item.size} bytes")
                hasher.update(chunk)
                out.write(chunk)
        if size != item.size or hasher.hexdigest() != item.sha256:
            raise ValueError(f"{item.repo}/{item.path}: the digest is not the pinned one")
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", type=Path, help="the directory the model files are kept in")
    parser.add_argument("--verify", action="store_true", help="only check the files already in the directory")
    arguments = parser.parse_args(argv)
    if not arguments.verify:
        for item in pinned():
            if not present(arguments.root, item):
                print(f"fetching {item.repo}/{item.path}", file=sys.stderr)
                fetch(arguments.root, item)
    problems = verify(arguments.root)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


def present(root: Path, item: Pinned) -> bool:
    """Whether ``item`` is already in ``root`` with its pinned digest, so it need not be fetched again."""
    path = location(root, item)
    return path.is_file() and path.stat().st_size == item.size and digest(path) == item.sha256


if __name__ == "__main__":
    sys.exit(main())
