"""The launcher's mount calls for a read-write ``noexec`` bind, with the mount layer recorded instead of run.

These tests make no namespace and call no ``mount(2)``: ``_Mounts.mount`` is
replaced by a recorder, so they check which calls the launcher makes and that
a refused remount ends the confinement rather than leaving an exec-capable
bind in use.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from grenslan.workers import confine
from grenslan.workers.confine import (
    MS_BIND,
    MS_NODEV,
    MS_NOEXEC,
    MS_NOSUID,
    MS_REC,
    MS_RELATIME,
    MS_REMOUNT,
    ConfinementError,
    _Mounts,
)

pytestmark = pytest.mark.gate("R-G15")

Call = tuple[str | None, str, str | None, int]


class RecordingMounts(_Mounts):
    """``_Mounts`` whose ``mount`` records each call, refusing those for which ``refuse`` returns True."""

    def __init__(self, refuse: Callable[[Call], bool] = lambda _call: False) -> None:
        super().__init__()
        self.calls: list[Call] = []
        self._refuse = refuse

    def mount(self, source: str | None, target: str, fstype: str | None, flags: int, data: str | None = None) -> None:
        call = (source, target, fstype, flags)
        if self._refuse(call):
            raise ConfinementError(f"mount {target}: Operation not permitted")
        self.calls.append(call)


def test_bind_rw_noexec_remounts_without_exec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(confine, "_locked_flags", lambda _path: MS_RELATIME)
    source, target = tmp_path / "downloads", tmp_path / "inside"
    source.mkdir()
    target.mkdir()
    mounts = RecordingMounts()
    mounts.bind_noexec(str(source), target)
    assert mounts.calls == [
        (str(source), str(target), None, MS_BIND),
        (None, str(target), None, MS_REMOUNT | MS_BIND | MS_NOEXEC | MS_NOSUID | MS_NODEV | MS_RELATIME),
    ]
    # Only the directory itself is bound: nothing mounted beneath it comes along.
    assert not mounts.calls[0][3] & MS_REC


def test_the_noexec_remount_repeats_the_source_s_locked_flags(tmp_path: Path) -> None:
    source, target = tmp_path / "downloads", tmp_path / "inside"
    source.mkdir()
    target.mkdir()
    mounts = RecordingMounts()
    mounts.bind_noexec(str(source), target)
    locked = confine._locked_flags(str(source))
    assert mounts.calls[1][3] == MS_REMOUNT | MS_BIND | MS_NOEXEC | MS_NOSUID | MS_NODEV | locked


def test_a_refused_noexec_remount_fails_closed(tmp_path: Path) -> None:
    source, target = tmp_path / "downloads", tmp_path / "inside"
    source.mkdir()
    target.mkdir()
    mounts = RecordingMounts(refuse=lambda call: bool(call[3] & MS_REMOUNT))
    with pytest.raises(ConfinementError, match=r"noexec, nosuid, nodev.*Operation not permitted"):
        mounts.bind_noexec(str(source), target)
    # The bind was made, but no remount without the flags was tried in its place.
    assert mounts.calls == [(str(source), str(target), None, MS_BIND)]


def test_build_private_root_places_a_noexec_bind_after_its_parent_and_stops_when_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused remount ends ``build_private_root`` before the pivot, so no command can run with the bind."""
    worker = tmp_path / "worker"
    downloads = worker / "downloads"
    downloads.mkdir(parents=True)
    new_root = tmp_path / "new-root"
    new_root.mkdir()
    monkeypatch.setattr(confine, "NEW_ROOT", new_root)
    monkeypatch.setattr(confine, "LINKED_TOP_LEVEL", ())
    monkeypatch.setattr(confine, "TMPFS_SIZES", ())
    monkeypatch.setattr(confine, "DEVICES", ())
    monkeypatch.setattr(confine, "DEVICE_LINKS", ())
    monkeypatch.setattr(confine, "_mask_proc", lambda _mounts, _proc: None)
    noexec_target = str(new_root / str(downloads).lstrip("/"))
    recorder = RecordingMounts(refuse=lambda call: call[1] == noexec_target and bool(call[3] & MS_REMOUNT))
    monkeypatch.setattr(confine, "_Mounts", lambda: recorder)
    pivots: list[str] = []
    monkeypatch.setattr(RecordingMounts, "pivot_root", lambda _self, new, _old: pivots.append(new))
    with pytest.raises(ConfinementError, match="noexec"):
        confine.build_private_root([], [str(worker)], [], rw_noexec=[str(downloads)])
    targets = [call[1] for call in recorder.calls]
    parent_target = str(new_root / str(worker).lstrip("/"))
    assert targets.index(parent_target) < targets.index(noexec_target)
    assert pivots == []


def test_bind_rw_noexec_requires_private_root(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    arguments = ["--relay-port", "3128", "--egress-socket", str(tmp_path / "none")]
    with pytest.raises(SystemExit) as exited:
        confine.main([*arguments, "--bind-rw-noexec", str(tmp_path), "--", "true"])
    assert exited.value.code == 2
    assert "--bind-rw-noexec" in capsys.readouterr().err
