"""The pinned browser executable an operator configures for the browser provider."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from grenslan.browser import executable as executable_module
from grenslan.browser.executable import PinnedExecutable
from grenslan.providers.registry import ConfigurationProblem

BROWSER = b"#!/bin/sh\necho browser\n"


def install(directory: Path, content: bytes = BROWSER, name: str = "chrome") -> Path:
    path = directory / name
    path.write_bytes(content)
    path.chmod(0o755)
    return path


def digest(content: bytes = BROWSER) -> str:
    return hashlib.sha256(content).hexdigest()


def test_a_matching_executable_is_pinned_at_its_resolved_path(tmp_path: Path) -> None:
    (tmp_path / "opt").mkdir()
    target = install(tmp_path / "opt")
    link = tmp_path / "brave-origin"
    link.symlink_to(target)
    pinned = PinnedExecutable.open(link, digest())
    assert pinned.path == target.resolve()
    assert pinned.verify() is None


def test_a_hash_mismatch_is_refused_without_naming_the_pin(tmp_path: Path) -> None:
    path = install(tmp_path)
    wrong = "0" * 64
    with pytest.raises(ConfigurationProblem) as refused:
        PinnedExecutable.open(path, wrong)
    assert str(refused.value).startswith("/adapter_settings/executable_sha256:")
    assert wrong not in str(refused.value)
    assert digest() not in str(refused.value)


@pytest.mark.parametrize("kind", ["missing", "directory", "not executable", "relative"])
def test_a_path_that_is_not_an_executable_file_is_refused(tmp_path: Path, kind: str) -> None:
    path = {
        "missing": tmp_path / "absent",
        "directory": tmp_path,
        "not executable": install(tmp_path),
        "relative": Path("chrome"),
    }[kind]
    if kind == "not executable":
        path.chmod(0o644)
    with pytest.raises(ConfigurationProblem) as refused:
        PinnedExecutable.open(path, digest())
    assert str(refused.value).startswith("/adapter_settings/executable_path:")


def test_a_replaced_executable_fails_verification(tmp_path: Path) -> None:
    path = install(tmp_path)
    pinned = PinnedExecutable.open(path, digest())
    replacement = install(tmp_path, b"#!/bin/sh\necho other\n", name="other")
    os.replace(replacement, path)
    assert pinned.verify() is not None


def test_an_executable_rewritten_in_place_fails_verification(tmp_path: Path) -> None:
    path = install(tmp_path)
    pinned = PinnedExecutable.open(path, digest())
    path.write_bytes(b"#!/bin/sh\necho changed\n")
    assert pinned.verify() is not None


def test_a_removed_executable_fails_verification(tmp_path: Path) -> None:
    path = install(tmp_path)
    pinned = PinnedExecutable.open(path, digest())
    path.unlink()
    assert pinned.verify() is not None


def test_an_unchanged_executable_is_not_rehashed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = install(tmp_path)
    pinned = PinnedExecutable.open(path, digest())
    hashed: list[object] = []
    original = executable_module.stream_sha256

    def counting(stream: object) -> str:
        hashed.append(stream)
        return original(stream)  # type: ignore[arg-type]

    monkeypatch.setattr(executable_module, "stream_sha256", counting)
    assert pinned.verify() is None
    assert pinned.verify() is None
    assert hashed == []


def test_a_failed_executable_is_not_rehashed_while_it_stays_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = install(tmp_path)
    pinned = PinnedExecutable.open(path, digest())
    path.write_bytes(b"#!/bin/sh\necho changed\n")
    first = pinned.verify()
    hashed: list[object] = []
    original = executable_module.stream_sha256

    def counting(stream: object) -> str:
        hashed.append(stream)
        return original(stream)  # type: ignore[arg-type]

    monkeypatch.setattr(executable_module, "stream_sha256", counting)
    assert first is not None
    assert pinned.verify() == first
    assert hashed == []


def test_a_restored_executable_passes_again(tmp_path: Path) -> None:
    path = install(tmp_path)
    pinned = PinnedExecutable.open(path, digest())
    replacement = install(tmp_path, b"#!/bin/sh\necho other\n", name="other")
    os.replace(replacement, path)
    assert pinned.verify() is not None
    install(tmp_path)
    assert pinned.verify() is None
