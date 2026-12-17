"""The layout and table-structure model files the layout worker loads, pinned by revision and digest.

The files are fetched once, at image build time, by
``scripts/fetch_layout_models.py``; nothing is downloaded at run time. Each
file lives under ``<root>/<owner>--<name>/<path>``, the layout Docling reads
from its artifacts path. ``verify`` is run before the layout worker starts: a
missing file or one whose digest differs keeps the worker from starting.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

PINS = Path(__file__).with_name("layout_models.json")
_CHUNK = 1 << 20


@dataclass(frozen=True, slots=True)
class Pinned:
    """One model file: where it comes from, its digest and size, and its license."""

    repo: str
    revision: str
    path: str
    sha256: str
    size: int
    license: str


@cache
def _read() -> tuple[Pinned, ...]:
    data = json.loads(PINS.read_text(encoding="utf-8"))
    return tuple(Pinned(**item) for item in data["files"])


def pinned() -> tuple[Pinned, ...]:
    """Every pinned model file."""
    return _read()


def location(root: Path, item: Pinned) -> Path:
    """Where ``item`` is kept under ``root``."""
    return root / item.repo.replace("/", "--") / item.path


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK):
            hasher.update(chunk)
    return hasher.hexdigest()


def verify(root: Path) -> list[str]:
    """The problems with the model files under ``root``: each missing file and each whose size or digest is not
    the pinned one. Empty when every file is sound."""
    problems: list[str] = []
    for item in pinned():
        path = location(root, item)
        name = f"{item.repo}/{item.path}"
        if not path.is_file():
            problems.append(f"{name}: the file is missing")
        elif path.stat().st_size != item.size or digest(path) != item.sha256:
            problems.append(f"{name}: the digest is not the pinned one")
    return problems
