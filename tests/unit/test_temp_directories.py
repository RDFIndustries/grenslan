"""Temporary directories named for the process that owns them, removed once that process is gone (T-436)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from grenslan import temp_directories

pytestmark = pytest.mark.gate("R-G22")


def dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def test_a_directory_is_named_for_its_process_and_owner_only(tmp_path: Path) -> None:
    made = temp_directories.make("grenslan-staging", tmp_path)
    assert made.parent == tmp_path
    assert made.name.startswith("grenslan-staging-")
    assert made.stat().st_mode & 0o777 == 0o700
    assert (tmp_path / (made.name + ".owner")).read_text() == f"{os.getpid()}\n"


def owned(path: Path, pid: int | None) -> Path:
    path.mkdir(parents=True)
    if pid is not None:
        path.with_name(path.name + ".owner").write_text(f"{pid}\n")
    return path


def test_a_dead_process_directory_is_removed_and_a_live_one_kept(tmp_path: Path) -> None:
    dead = owned(tmp_path / "grenslan-searxng-0123abcd", dead_pid())
    (dead / "inner").mkdir()
    live = owned(tmp_path / "grenslan-searxng-1111abcd", os.getppid())
    own_unknown = owned(tmp_path / "grenslan-searxng-2222abcd", os.getpid())
    other_kind = owned(tmp_path / "grenslan-staging-0123abcd", dead_pid())
    lookalike = owned(tmp_path / "grenslan-searxng-contact-abc", dead_pid())
    unrecorded = owned(tmp_path / "grenslan-searxng-3333abcd", None)
    made = temp_directories.make("grenslan-searxng", tmp_path)
    assert not dead.exists()
    assert not own_unknown.exists()  # this pid's, but no directory this process made: an earlier owner's
    assert live.exists()
    assert other_kind.exists()  # swept when a directory of its own kind is first made
    assert lookalike.exists()
    assert unrecorded.exists()  # no record of its owner: not one of these
    assert not (tmp_path / "grenslan-searxng-0123abcd.owner").exists()
    assert made.exists()


def test_a_root_is_swept_once_per_process(tmp_path: Path) -> None:
    temp_directories.make("grenslan-browser", tmp_path)
    late = owned(tmp_path / "grenslan-browser-0123abcd", dead_pid())
    temp_directories.make("grenslan-browser", tmp_path)
    assert late.exists()


def test_a_removed_directory_is_forgotten(tmp_path: Path) -> None:
    made = temp_directories.make("grenslan-staging", tmp_path)
    temp_directories.remove(made)
    assert not made.exists()
    assert list(tmp_path.iterdir()) == []
    temp_directories.remove(made)  # already gone: nothing to do
