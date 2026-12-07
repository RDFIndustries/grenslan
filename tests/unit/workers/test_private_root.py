"""The launcher's private filesystem view (RETRIEVAL-VALIDATION §5.9, gate R-G15).

With ``--private-root`` the launcher also enters mount and PID namespaces and
pivots into a root that holds only the paths it was told to bind, with a fresh
procfs that shows only the namespace's own processes. These tests start real
namespaces; a host that refuses them to an unprivileged user reports them as
blocked rather than passing them.
"""

from __future__ import annotations

import errno
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest

from grenslan.workers.confine import ETC_ALLOWLIST, NAMESPACE_UNAVAILABLE

pytestmark = pytest.mark.gate("R-G15")


def launch(
    tmp_path: Path, *command: str, extra: Sequence[str] = (), probe: bool = False, private: bool = True
) -> subprocess.CompletedProcess[str]:
    arguments = [sys.executable, "-m", "grenslan.workers.confine", "--relay-port", "3128"]
    arguments += ["--egress-socket", str(tmp_path / "none")]
    arguments += ["--private-root", *extra] if private else []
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
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


@pytest.fixture
def worker(tmp_path: Path) -> Path:
    directory = tmp_path / "worker"
    directory.mkdir()
    return directory


@pytest.fixture
def outside() -> Iterator[Path]:
    """A directory outside /tmp, so the view's own /tmp mount cannot be what hides it."""
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix=".grenslan-private-root-") as directory:
        yield Path(directory)


@pytest.fixture
def secret(outside: Path) -> Path:
    token = outside / "secrets" / "token"
    token.parent.mkdir()
    token.write_text("secret")
    token.chmod(0o600)
    return token


@pytest.fixture
def other_socket(outside: Path) -> Iterator[Path]:
    path = outside / "other" / "searxng.sock"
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


def test_private_root_hides_everything_not_bound(
    tmp_path: Path, worker: Path, secret: Path, other_socket: Path
) -> None:
    command = [sys.executable, "-c", PROBE, str(secret), str(other_socket), str(other_socket)]
    shared = launch(tmp_path, *command, private=False)
    assert shared.returncode == 0, shared.stderr
    assert shared.stdout.splitlines() == ["[true, true]", "connected"]

    probes = [str(secret), str(other_socket), "/var/run/docker.sock", "/run/secrets"]
    extra = [*runtime_binds(), "--bind-rw", str(worker)]
    result = launch(tmp_path, sys.executable, "-c", PROBE, *probes, str(other_socket), extra=extra)
    assert result.returncode == 0, result.stderr
    existence, connection = result.stdout.splitlines()
    assert existence == "[false, false, false, false]"
    assert connection == "FileNotFoundError"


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


PROC = """
import json, os, sys
results = []
for path in sys.argv[1:]:
    for attempt in (os.listdir, os.readlink, os.stat):
        try:
            attempt(path)
            results.append(f"{attempt.__name__} {path}: allowed")
        except (PermissionError, FileNotFoundError):
            results.append("unreachable")
        except OSError as error:
            results.append(f"{attempt.__name__} {path}: {type(error).__name__}")
print(json.dumps(results))
"""


def test_outside_processes_roots_are_unreachable_through_proc(tmp_path: Path, worker: Path, secret: Path) -> None:
    sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        root, cwd = f"/proc/{sibling.pid}/root", f"/proc/{sibling.pid}/cwd"
        through_root = f"{root}{secret}"
        assert os.readlink(root) == "/"
        assert Path(through_root).read_text() == "secret"

        extra = [*runtime_binds(), "--bind-rw", str(worker)]
        result = launch(tmp_path, sys.executable, "-c", PROC, root, cwd, through_root, extra=extra)
        assert result.returncode == 0, result.stderr
        outcomes = json.loads(result.stdout)
        assert outcomes == ["unreachable"] * len(outcomes)
        assert len(outcomes) == 9
    finally:
        sibling.kill()
        sibling.wait()


def _is_running(pid: int) -> bool:
    """False once the process is gone or is a zombie (an orphan can stay one under a PID 1 that never reaps)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError, ProcessLookupError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _running_with(marker: bytes) -> list[int]:
    """PIDs of running processes, as seen here, whose command line contains ``marker``."""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and marker in (entry / "cmdline").read_bytes() and _is_running(int(entry.name)):
                found.append(int(entry.name))
        except OSError:
            continue
    return found


def _wait_until(condition: Callable[[], object], seconds: float = 10) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def _kill_all(marker: bytes) -> None:
    for pid in _running_with(marker):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            continue


NAMESPACE_VIEW = """
import json, os
pids = sorted(int(name) for name in os.listdir("/proc") if name.isdigit())
lines = {}
for pid in pids:
    try:
        lines[pid] = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\\0", b" ").decode(errors="replace")
    except OSError:
        lines[pid] = None
print(json.dumps({"pid": os.getpid(), "ppid": os.getppid(), "pids": pids, "lines": lines,
                  "namespace": os.readlink("/proc/self/ns/pid")}))
"""


def test_private_root_runs_the_command_in_its_own_pid_namespace(tmp_path: Path, worker: Path) -> None:
    marker = f"grenslan-outside-{secrets.token_hex(8)}"
    outside = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", marker])  # noqa: S603
    try:
        assert _wait_until(lambda: _running_with(marker.encode()))
        extra = [*runtime_binds(), "--bind-rw", str(worker)]
        result = launch(tmp_path, sys.executable, "-c", NAMESPACE_VIEW, extra=extra)
    finally:
        outside.kill()
        outside.wait()
    assert result.returncode == 0, result.stderr
    view = json.loads(result.stdout)
    assert view["namespace"] != os.readlink("/proc/self/ns/pid")
    assert view["ppid"] == 1
    assert view["pids"] == sorted({1, view["pid"]})
    assert "grenslan.workers.confine" in view["lines"]["1"]
    assert not any(marker in (line or "") for line in view["lines"].values())


DETACHED = """
import os, subprocess, sys, time
marker, ready = sys.argv[1], sys.argv[2]
subprocess.Popen([sys.executable, "-c", "import os, time; os.setsid(); time.sleep(60)", marker + "-detached"])
open(ready, "w").write("started")
time.sleep(60)
"""


def _start_launcher(tmp_path: Path, worker: Path, child: str, *arguments: str) -> subprocess.Popen[bytes]:
    command = [sys.executable, "-m", "grenslan.workers.confine", "--relay-port", "3128"]
    command += ["--egress-socket", str(tmp_path / "none"), "--private-root", *runtime_binds()]
    command += ["--bind-rw", str(worker), "--", sys.executable, "-c", child, *arguments]
    return subprocess.Popen(command, start_new_session=True)  # noqa: S603


def test_killing_the_launcher_kills_a_process_that_left_its_group(tmp_path: Path, worker: Path) -> None:
    marker = f"grenslan-{secrets.token_hex(8)}"
    detached_marker = f"{marker}-detached".encode()
    ready = worker / "ready"
    launcher = _start_launcher(tmp_path, worker, DETACHED, marker, str(ready))
    try:
        assert _wait_until(lambda: ready.exists() and len(_running_with(detached_marker)) == 1), "never started"
        (detached,) = _running_with(detached_marker)
        assert _wait_until(lambda: os.getpgid(detached) != launcher.pid), "the process never left the group"
        os.killpg(launcher.pid, signal.SIGKILL)
        launcher.wait(timeout=10)
        assert _wait_until(lambda: not _is_running(detached), 5), "a process that left the group survived"
    finally:
        if launcher.poll() is None:
            os.killpg(launcher.pid, signal.SIGKILL)
            launcher.wait()
        _kill_all(marker.encode())


def _children(parent: int) -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and (entry / "stat").read_text().rsplit(")", 1)[1].split()[1] == str(parent):
                found.append(int(entry.name))
        except OSError, IndexError:
            continue
    return found


def test_namespace_init_dies_with_the_launcher(tmp_path: Path, worker: Path) -> None:
    marker = f"grenslan-command-{secrets.token_hex(8)}"
    ready = worker / "ready"
    child = "import sys, time; open(sys.argv[2], 'w').write('started'); time.sleep(60)"
    launcher = _start_launcher(tmp_path, worker, child, marker, str(ready))
    try:
        assert _wait_until(ready.exists), "the command never started"
        (init,) = _children(launcher.pid)
        (command,) = _children(init)
        os.kill(launcher.pid, signal.SIGKILL)
        launcher.wait(timeout=10)
        assert _wait_until(lambda: not _is_running(init) and not _is_running(command), 5), (
            "the namespace outlived its launcher"
        )
    finally:
        if launcher.poll() is None:
            os.killpg(launcher.pid, signal.SIGKILL)
            launcher.wait()
        _kill_all(marker.encode())


# Docker's default masked and read-only /proc paths (moby oci/defaults.go), as in docker 29.
DOCKER_MASKED_FILES = ("interrupts", "kcore", "keys", "latency_stats", "timer_list", "timer_stats", "sched_debug")
DOCKER_MASKED_DIRECTORIES = ("acpi", "asound", "scsi")
DOCKER_READ_ONLY = ("bus", "fs", "irq", "sys", "sysrq-trigger")

MASKS = """
import errno, json, os, sys
files, directories, read_only = (names.split(",") for names in sys.argv[1:4])
mounts = {}
for line in open("/proc/self/mountinfo"):
    fields = line.split()
    mounts[fields[4]] = fields[5].split(",")
report = {"files": {}, "directories": {}, "read_only": {}, "writes": {}}
for name in files:
    path = "/proc/" + name
    try:
        report["files"][name] = open(path, "rb").read(4096).decode(errors="replace")
    except FileNotFoundError:
        report["files"][name] = None
    except OSError as error:
        report["files"][name] = errno.errorcode[error.errno]
for name in directories:
    path = "/proc/" + name
    report["directories"][name] = os.listdir(path) if os.path.lexists(path) else None
for name in read_only:
    path = "/proc/" + name
    report["read_only"][name] = "ro" in mounts.get(path, []) if os.path.lexists(path) else None
for path in ("/proc/sys/kernel/hostname", "/proc/sysrq-trigger"):
    if not os.path.lexists(path):
        report["writes"][path] = None
        continue
    try:
        open(path, "w").write("x")
        report["writes"][path] = "written"
    except OSError as error:
        report["writes"][path] = errno.errorcode[error.errno]
print(json.dumps(report))
"""


def test_private_proc_masks_the_paths_docker_masks(tmp_path: Path, worker: Path) -> None:
    extra = [*runtime_binds(), "--bind-rw", str(worker)]
    names = [",".join(DOCKER_MASKED_FILES), ",".join(DOCKER_MASKED_DIRECTORIES), ",".join(DOCKER_READ_ONLY)]
    result = launch(tmp_path, sys.executable, "-c", MASKS, *names, extra=extra)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    # A masked file is /dev/null: it reads empty, rather than being refused.
    assert {name: text for name, text in report["files"].items() if text not in (None, "")} == {}
    assert {name: entries for name, entries in report["directories"].items() if entries} == {}
    assert {name: ro for name, ro in report["read_only"].items() if ro is False} == {}
    assert report["read_only"]["sys"] is True
    assert report["writes"]["/proc/sys/kernel/hostname"] == "EROFS"
    assert report["writes"]["/proc/sysrq-trigger"] in (None, "EROFS")


# Runs the launcher from a mount namespace of its own in which a tmpfs is mounted at argv[1], so the
# launcher inherits that mount as a submount of a path it binds. The namespaces are entered with the one
# flag combination the container's seccomp profile admits for this (the launcher's own).
WITH_SUBMOUNT = """
import os, sys
from grenslan.workers.confine import MS_NODEV, MS_NOSUID, MS_PRIVATE, MS_REC, _Mounts
uid, gid = os.getuid(), os.getgid()
os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET | os.CLONE_NEWNS | os.CLONE_NEWPID)
for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"), ("gid_map", f"{gid} {gid} 1")):
    with open(f"/proc/self/{name}", "w") as handle:
        handle.write(text)
mounts = _Mounts()
mounts.mount(None, "/", None, MS_REC | MS_PRIVATE)
mounts.mount("tmpfs", sys.argv[1], "tmpfs", MS_NOSUID | MS_NODEV, "size=1m")
# The new PID namespace holds the next child, so the launcher runs as that child.
child = os.fork()
if child == 0:
    os.execv(sys.executable, [sys.executable, "-m", "grenslan.workers.confine", *sys.argv[2:]])
sys.exit(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]))
"""


def test_a_submount_of_a_read_only_bind_is_read_only_too(tmp_path: Path, worker: Path) -> None:
    read_only = tmp_path / "read-only"
    submount = read_only / "nested"
    submount.mkdir(parents=True)
    inside = worker / "written.txt"
    arguments = ["--relay-port", "3128", "--egress-socket", str(tmp_path / "none"), "--private-root"]
    arguments += [*runtime_binds(), "--bind-ro", str(read_only), "--bind-rw", str(worker)]
    arguments += ["--", sys.executable, "-c", WRITE, str(submount / "x"), str(inside)]
    result = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-c", WITH_SUBMOUNT, str(submount), *arguments],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == errno.errorcode[errno.EROFS]
    assert inside.read_text() == "from inside"


FILL = """
import errno, sys
try:
    with open(sys.argv[1], "wb") as handle:
        for _ in range(int(sys.argv[2])):
            handle.write(b"x" * 65536)
            handle.flush()
    print("written")
except OSError as error:
    print(errno.errorcode[error.errno])
"""


def test_a_sized_tmpfs_stops_writes_at_its_cap_and_leaves_the_bound_directory_unchanged(
    tmp_path: Path, worker: Path
) -> None:
    data = worker / "data"
    extra = [*runtime_binds(), "--bind-rw", str(worker), "--tmpfs", f"{data}:{1024 * 1024}"]
    # 32 chunks of 64 KiB is 2 MiB, twice the cap.
    result = launch(tmp_path, sys.executable, "-c", FILL, str(data / "fill"), "32", extra=extra)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == errno.errorcode[errno.ENOSPC]
    assert data.is_dir()
    assert list(data.iterdir()) == []


def test_a_sized_tmpfs_is_not_executable(tmp_path: Path, worker: Path) -> None:
    data = worker / "data"
    child = (
        "import errno, os, shutil, subprocess, sys\n"
        "target = os.path.join(sys.argv[1], 'true')\n"
        "shutil.copy('/usr/bin/true', target)\n"
        "try:\n"
        "    subprocess.run([target], check=True)\n"
        "    print('ran')\n"
        "except OSError as error:\n"
        "    print(errno.errorcode[error.errno])\n"
    )
    extra = [*runtime_binds(), "--bind-rw", str(worker), "--tmpfs", f"{data}:{1024 * 1024}"]
    result = launch(tmp_path, sys.executable, "-c", child, str(data), extra=extra)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == errno.errorcode[errno.EACCES]


@pytest.mark.parametrize("value", ["relative/path:1024", "/absolute:0", "/absolute:-1", "/absolute:big", "/absolute"])
def test_a_malformed_tmpfs_option_is_refused(tmp_path: Path, worker: Path, value: str) -> None:
    marker = worker / "ran"
    extra = [*runtime_binds(), "--bind-rw", str(worker), "--tmpfs", value]
    result = launch(tmp_path, sys.executable, "-c", f"open({str(marker)!r}, 'w')", extra=extra)
    assert result.returncode != 0
    assert not marker.exists()


NOEXEC_BIND = """
import errno, os, shutil, subprocess, sys
target = os.path.join(sys.argv[1], 'true')
shutil.copy('/usr/bin/true', target)
os.chmod(target, 0o700)
try:
    subprocess.run([target], check=True)
    print('ran')
except OSError as error:
    print(errno.errorcode[error.errno])
mounts = {}
for line in open('/proc/self/mountinfo'):
    fields = line.split()
    mounts[fields[4]] = fields[5].split(',')
print(','.join(sorted(mounts[sys.argv[1]])))
"""


def test_a_noexec_bind_is_written_through_to_disk_and_is_not_executable(tmp_path: Path, worker: Path) -> None:
    downloads = worker / "downloads"
    downloads.mkdir(mode=0o700)
    extra = [*runtime_binds(), "--bind-rw", str(worker), "--bind-rw-noexec", str(downloads)]
    result = launch(tmp_path, sys.executable, "-c", NOEXEC_BIND, str(downloads), extra=extra)
    assert result.returncode == 0, result.stderr
    executed, options = result.stdout.splitlines()
    assert executed == errno.errorcode[errno.EACCES]
    assert {"rw", "noexec", "nosuid", "nodev"} <= set(options.split(","))
    # The bind is the directory itself, not a tmpfs over it: what is written inside is on the outside's disk.
    assert (downloads / "true").read_bytes() == Path("/usr/bin/true").read_bytes()


def test_a_noexec_bind_of_a_missing_path_fails_closed(tmp_path: Path, worker: Path) -> None:
    marker = worker / "ran"
    extra = [*runtime_binds(), "--bind-rw", str(worker), "--bind-rw-noexec", str(worker / "missing")]
    result = launch(tmp_path, sys.executable, "-c", f"open({str(marker)!r}, 'w')", extra=extra)
    assert result.returncode == NAMESPACE_UNAVAILABLE
    assert str(worker / "missing") in result.stderr
    assert not marker.exists()
