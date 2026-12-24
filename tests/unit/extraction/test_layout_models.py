"""The pinned layout and table-structure model files and their verification."""

from __future__ import annotations

import dataclasses
import hashlib
from pathlib import Path

import pytest

from grenslan.extraction import layout_models


def test_every_model_file_is_pinned_with_a_digest_and_license() -> None:
    files = layout_models.pinned()
    assert {item.repo for item in files} == {"docling-project/docling-layout-heron", "docling-project/docling-models"}
    for item in files:
        assert len(item.revision) == 40
        assert len(item.sha256) == 64
        assert item.size > 0
        assert item.license in ("Apache-2.0", "CDLA-Permissive-2.0")
        assert not item.path.startswith("/")
        assert ".." not in Path(item.path).parts


def test_a_wrong_digest_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = layout_models.pinned()[0]
    sound = dataclasses.replace(first, sha256=hashlib.sha256(b"x").hexdigest(), size=1)
    wrong = dataclasses.replace(first, path="other.bin", sha256="0" * 64, size=1)
    monkeypatch.setattr(layout_models, "pinned", lambda: (sound, wrong))
    for item in (sound, wrong):
        target = layout_models.location(tmp_path, item)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
    assert layout_models.verify(tmp_path) == [f"{first.repo}/other.bin: the digest is not the pinned one"]


def test_a_missing_file_is_reported(tmp_path: Path) -> None:
    problems = layout_models.verify(tmp_path)
    assert len(problems) == len(layout_models.pinned())
    assert all(problem.endswith("the file is missing") for problem in problems)
