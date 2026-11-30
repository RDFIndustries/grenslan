"""The launcher's private filesystem view (RETRIEVAL-VALIDATION §5.9, gate R-G15).

With ``--private-root`` the launcher also enters a mount namespace and pivots
into a root that holds only the paths it was told to bind. These tests start
real namespaces; a host that refuses mount namespaces to an unprivileged user
reports them as blocked rather than passing them.
"""

from __future__ import annotations

import errno
import os
import socket
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from grenslan.workers.confine import ETC_ALLOWLIST, NAMESPACE_UNAVAILABLE

pytestmark = pytest.mark.gate("R-G15")


def launch(
    tmp_path: Path, *command: str, extra: Sequence[str] = (), probe: bool = False
) -> subprocess.CompletedProcess[str]:
    arguments = [sys.executable, "-m", "grenslan.workers.confine", "--relay-port", "3128"]
    arguments += ["--egress-socket", str(tmp_path / "none"), "--private-root", *extra]
    arguments += ["--probe"] if probe else ["--", *command]
    return subprocess.run(arguments, capture_output=True, text=True, timeout=30, check=False)  # noqa: S603


def runtime_binds() -> list[str]:
    """The read-only paths the test interpreter needs inside the view."""
    paths = ["--bind-ro", "/usr", "--bind-ro", sys.prefix]
    if not sys.base_prefix.startswith("/usr"):
        paths += ["--bind-ro", sys.base_prefix]
    return paths


@pytest.fixture(autouse=True)
def mount_namespaces_available(tmp_path: Path) -> None:
    if launch(tmp_path, probe=True).returncode == NAMESPACE_UNAVAILABLE:
        pytest.skip("BLOCKED: mount namespaces unavailable here")


@pytest.fixture
def worker(tmp_path: Path) -> Path:
    directory = tmp_path / "worker"
    directory.mkdir()
    return directory


@pytest.fixture
def other_socket(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "other" / "searxng.sock"
    path.parent.mkdir()
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen()
        yield path


PROBE = """
import json, socket, sys
paths = sys.argv[1:-1]
print(json.dumps([__import__("os").path.exists(path) for path in paths]))
try:
    socket.socket(socket.AF_UNIX).connect(sys.argv[-1])
    print("connected")
except FileNotFoundError:
    print("FileNotFoundError")
except OSError as error:
    print(type(error).__name__)
"""


def test_private_root_hides_everything_not_bound(tmp_path: Path, worker: Path, other_socket: Path) -> None:
    token = tmp_path / "secrets" / "token"
    token.parent.mkdir()
    token.write_text("secret")
    token.chmod(0o600)
    probes = [str(token), str(other_socket), "/var/run/docker.sock", "/run/secrets"]
    extra = [*runtime_binds(), "--bind-rw", str(worker)]
    result = launch(tmp_path, sys.executable, "-c", PROBE, *probes, str(other_socket), extra=extra)
    assert result.returncode == 0, result.stderr
    existence, connection = result.stdout.splitlines()
    assert existence == "[false, false, false, false]"
    assert connection == "FileNotFoundError"
    assert token.exists()
    assert other_socket.exists()


WRITE = """
import errno, sys
try:
    open(sys.argv[1], "w").write("x")
    print("written")
except OSError as error:
    print(errno.errorcode[error.errno])
open(sys.argv[2], "w").write("from inside")
"""


def test_bound_paths_are_read_only_unless_rw(tmp_path: Path, worker: Path) -> None:
    read_only = tmp_path / "read-only"
    read_only.mkdir()
    extra = [*runtime_binds(), "--bind-ro", str(read_only), "--bind-rw", str(worker)]
    inside = worker / "written.txt"
    result = launch(tmp_path, sys.executable, "-c", WRITE, str(read_only / "x"), str(inside), extra=extra)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == errno.errorcode[errno.EROFS]
    assert not (read_only / "x").exists()
    assert inside.read_text() == "from inside"


def test_unlisted_etc_files_are_absent(tmp_path: Path, worker: Path) -> None:
    etc = [option for name in ETC_ALLOWLIST for option in ("--etc", name)]
    names = ["hostname", *ETC_ALLOWLIST]
    child = "import os, sys; print(' '.join(str(os.path.exists('/etc/' + n)) for n in sys.argv[1:]))"
    result = launch(tmp_path, sys.executable, "-c", child, *names, extra=[*runtime_binds(), *etc])
    assert result.returncode == 0, result.stderr
    seen = dict(zip(names, result.stdout.split(), strict=True))
    assert seen["hostname"] == "False"
    for name in ETC_ALLOWLIST:
        assert seen[name] == str(os.path.exists(f"/etc/{name}")), name


def test_a_bind_of_a_missing_path_fails_closed(tmp_path: Path, worker: Path) -> None:
    marker = worker / "ran"
    extra = [*runtime_binds(), "--bind-rw", str(worker), "--bind-ro", "/does/not/exist"]
    result = launch(tmp_path, sys.executable, "-c", f"open({str(marker)!r}, 'w')", extra=extra)
    assert result.returncode == NAMESPACE_UNAVAILABLE
    assert "/does/not/exist" in result.stderr
    assert not marker.exists()
