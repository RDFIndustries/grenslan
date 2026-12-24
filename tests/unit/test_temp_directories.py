"""Temporary directories named for the process that owns them, removed once that process is gone (T-436)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from grenslan import temp_directories

pytestmark = pytest.mark.gate("R-G22")


@pytest.fixture
def live_pid() -> Iterator[int]:
    """A process that stays alive through the test (the test's parent may be no process, as in a container)."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        yield process.pid
    finally:
        process.kill()
        process.wait()


def dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def test_a_directory_is_named_for_its_process_and_owner_only(tmp_path: Path) -> None:
    made = temp_directories.make("grenslan-staging", tmp_path)
    assert made.parent == tmp_path
    assert made.name.startswith("grenslan-staging-")
    assert made.stat().st_mode & 0o777 == 0o700
    pid, namespace, boot = (tmp_path / (made.name + ".owner")).read_text().split()
    assert (int(pid), namespace, boot) == (os.getpid(), NAMESPACE, BOOT)


NAMESPACE = os.readlink("/proc/self/ns/pid")
BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def owned(path: Path, pid: int | None, *, namespace: str = NAMESPACE, boot: str = BOOT) -> Path:
    path.mkdir(parents=True)
    if pid is not None:
        path.with_name(path.name + ".owner").write_text(f"{pid} {namespace} {boot}\n")
    return path


def test_a_dead_process_directory_is_removed_and_a_live_one_kept(tmp_path: Path, live_pid: int) -> None:
    dead = owned(tmp_path / "grenslan-searxng-0123abcd", dead_pid())
    (dead / "inner").mkdir()
    live = owned(tmp_path / "grenslan-searxng-1111abcd", live_pid)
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


def test_another_namespaces_directory_is_kept_and_an_earlier_boots_removed(tmp_path: Path, live_pid: int) -> None:
    """A root shared with another container holds directories whose pid means nothing here: they stay."""
    elsewhere = owned(tmp_path / "grenslan-staging-0123abcd", dead_pid(), namespace="pid:[1]")
    earlier = owned(tmp_path / "grenslan-staging-4567abcd", live_pid, boot="00000000-0000-0000-0000-000000000000")
    temp_directories.make("grenslan-staging", tmp_path)
    assert elsewhere.exists()
    assert not earlier.exists()


def test_a_directory_that_could_not_be_removed_keeps_its_record(tmp_path: Path) -> None:
    made = temp_directories.make("grenslan-staging", tmp_path)
    (made / "inner").mkdir()
    (made / "inner" / "file").write_bytes(b"x")
    (made / "inner").chmod(0o500)
    try:
        assert temp_directories.remove(made) is False
        assert (tmp_path / (made.name + ".owner")).exists()
    finally:
        (made / "inner").chmod(0o700)
    assert temp_directories.remove(made) is True
    assert list(tmp_path.iterdir()) == []


def test_a_named_directory_already_taken_is_refused_not_renamed(tmp_path: Path) -> None:
    made = temp_directories.make("grenslan-browser", tmp_path, "0123456789abcdef")
    with pytest.raises(FileExistsError):
        temp_directories.make("grenslan-browser", tmp_path, "0123456789abcdef")
    assert temp_directories.remove(made) is True


async def test_an_async_sweep_runs_off_the_event_loop_and_make_does_not_sweep_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = owned(tmp_path / "grenslan-staging-0123abcd", dead_pid())
    threads: list[int] = []
    remove_stale = temp_directories._remove_stale

    def recorded(parent: Path, prefix: str) -> None:
        threads.append(threading.get_ident())
        remove_stale(parent, prefix)

    monkeypatch.setattr(temp_directories, "_remove_stale", recorded)
    await temp_directories.sweep("grenslan-staging", tmp_path)
    assert not stale.exists()
    assert threads
    assert threads[0] != threading.get_ident()
    temp_directories.make("grenslan-staging", tmp_path)
    assert len(threads) == 1
