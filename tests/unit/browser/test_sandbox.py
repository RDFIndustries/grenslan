"""The browser worker's sandbox self-test reads Chromium's processes from /proc (RETRIEVAL-VALIDATION §5.4).

Every process in the container already carries the container's seccomp
filter, so a filter alone proves nothing. A renderer is counted as sandboxed
only if it has more seccomp filters than the browser process (Chromium's own
policy on top) and sits in a deeper PID namespace (more ``NSpid`` entries).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from grenslan.browser.sandbox import ProcessInfo, browser_group, read_processes, sandbox_problems

pytestmark = pytest.mark.gate("R-G15")

BROWSER = ProcessInfo(pid=10, kind="browser", seccomp_filters=1, nspid_depth=1, no_sandbox=False)
ZYGOTE = ProcessInfo(pid=11, kind="zygote", seccomp_filters=1, nspid_depth=2, no_sandbox=False)


def renderer(*, filters: int = 2, depth: int = 3, no_sandbox: bool = False, pid: int = 20) -> ProcessInfo:
    return ProcessInfo(pid=pid, kind="renderer", seccomp_filters=filters, nspid_depth=depth, no_sandbox=no_sandbox)


def test_renderer_with_more_filters_and_deeper_pid_namespace_is_sandboxed() -> None:
    assert sandbox_problems([BROWSER, ZYGOTE, renderer(), renderer(pid=21)]) == []


def test_no_renderer_is_a_problem() -> None:
    problems = sandbox_problems([BROWSER, ZYGOTE])
    assert problems == ["no renderer process"]


def test_no_browser_process_is_a_problem() -> None:
    assert sandbox_problems([renderer()]) == ["expected one browser process, found 0"]


def test_two_browser_processes_are_a_problem() -> None:
    second = ProcessInfo(pid=12, kind="browser", seccomp_filters=1, nspid_depth=1, no_sandbox=False)
    assert sandbox_problems([BROWSER, second, renderer()]) == ["expected one browser process, found 2"]


def test_renderer_with_equal_filters_is_a_problem() -> None:
    problems = sandbox_problems([BROWSER, renderer(filters=1)])
    assert problems == ["renderer 20 has no seccomp filter beyond the browser process's"]


def test_renderer_in_the_browsers_pid_namespace_is_a_problem() -> None:
    problems = sandbox_problems([BROWSER, renderer(depth=1)])
    assert problems == ["renderer 20 is not in a deeper PID namespace than the browser process"]


def test_no_sandbox_flag_anywhere_is_a_problem() -> None:
    flagged = ProcessInfo(pid=13, kind="gpu-process", seccomp_filters=1, nspid_depth=1, no_sandbox=True)
    assert sandbox_problems([BROWSER, flagged, renderer()]) == ["process 13 has --no-sandbox"]


def test_every_problem_is_reported() -> None:
    flagged_browser = ProcessInfo(pid=10, kind="browser", seccomp_filters=1, nspid_depth=1, no_sandbox=True)
    problems = sandbox_problems([flagged_browser, renderer(filters=0, depth=1)])
    assert problems == [
        "process 10 has --no-sandbox",
        "renderer 20 has no seccomp filter beyond the browser process's",
        "renderer 20 is not in a deeper PID namespace than the browser process",
    ]


SHELL = "/opt/ms-playwright/chromium_headless_shell-1255/chrome-headless-shell-linux64/chrome-headless-shell"


def add_process(proc: Path, pid: int, arguments: list[str], *, group: int, nspid: str, filters: int) -> None:
    entry = proc / str(pid)
    entry.mkdir()
    (entry / "cmdline").write_bytes(b"".join(argument.encode() + b"\0" for argument in arguments))
    (entry / "status").write_text(
        f"Name:\tx\nPid:\t{pid}\nNSpid:\t{nspid}\nNSpgid:\t{group}\t1\nSeccomp:\t2\nSeccomp_filters:\t{filters}\n"
    )


def test_read_processes_finds_the_groups_browser_processes(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "self").mkdir()
    (proc / "meminfo").write_text("")
    add_process(proc, 100, ["/venv/bin/python", "-m", "grenslan.workers.confine"], group=100, nspid="100", filters=1)
    add_process(proc, 101, ["/driver/node", "/pkg/launch_server.js"], group=100, nspid="101", filters=1)
    add_process(
        proc, 102, [SHELL, "--headless", "--js-flags=--max-old-space-size=512"], group=100, nspid="102", filters=1
    )
    add_process(proc, 103, [SHELL, "--type=zygote", "--no-zygote-sandbox"], group=100, nspid="103\t1", filters=1)
    # Chromium rewrites some children's command lines into one space-joined string.
    add_process(proc, 104, [f"{SHELL} --type=renderer --lang=en-US"], group=100, nspid="104\t2\t1", filters=2)
    add_process(proc, 105, [SHELL, "--type=utility", "--no-sandbox"], group=100, nspid="105", filters=1)
    add_process(proc, 200, [SHELL, "--type=renderer"], group=200, nspid="200\t2\t1", filters=2)
    found = read_processes(100, proc=proc)
    assert found == [
        ProcessInfo(pid=102, kind="browser", seccomp_filters=1, nspid_depth=1, no_sandbox=False),
        ProcessInfo(pid=103, kind="zygote", seccomp_filters=1, nspid_depth=2, no_sandbox=False),
        ProcessInfo(pid=104, kind="renderer", seccomp_filters=2, nspid_depth=3, no_sandbox=False),
        ProcessInfo(pid=105, kind="utility", seccomp_filters=1, nspid_depth=1, no_sandbox=True),
    ]


def test_read_processes_skips_unreadable_and_vanished_processes(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "300").mkdir()  # exited between listing and reading: no files
    add_process(proc, 301, [], group=300, nspid="301", filters=1)  # a kernel thread has an empty command line
    add_process(proc, 302, [SHELL], group=300, nspid="302", filters=1)
    assert read_processes(300, proc=proc) == [
        ProcessInfo(pid=302, kind="browser", seccomp_filters=1, nspid_depth=1, no_sandbox=False)
    ]


def add_child(proc: Path, pid: int, parent: int, arguments: list[str], *, group: int) -> None:
    add_process(proc, pid, arguments, group=group, nspid=str(pid), filters=1)
    status = proc / str(pid) / "status"
    status.write_text(status.read_text() + f"PPid:\t{parent}\n")


def test_browser_group_follows_the_launchers_descendants(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    add_child(proc, 9, 1, ["/venv/bin/python", "-m", "grenslan.workers.confine"], group=9)
    add_child(proc, 10, 9, ["/driver/node", "/pkg/launch_server.js"], group=9)
    add_child(proc, 22, 10, [SHELL, "--headless"], group=22)
    add_child(proc, 25, 22, [SHELL, "--type=zygote"], group=22)
    # Another worker's browser, not descended from this launcher.
    add_child(proc, 40, 1, [SHELL, "--headless"], group=40)
    assert browser_group(9, proc=proc) == 22
    assert browser_group(10, proc=proc) == 22
    assert browser_group(77, proc=proc) is None


def test_a_browser_process_is_found_by_the_configured_executable_name(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    add_child(proc, 9, 1, ["/venv/bin/python", "-m", "grenslan.workers.confine"], group=9)
    add_child(proc, 10, 9, ["/driver/node", "/pkg/launch_server.js"], group=9)
    add_child(proc, 22, 10, ["/opt/brave.com/brave-origin/brave", "--headless"], group=22)
    browser = ProcessInfo(pid=22, kind="browser", seccomp_filters=1, nspid_depth=1, no_sandbox=False)
    assert read_processes(22, proc=proc, executable_name="brave") == [browser]
    assert browser_group(9, proc=proc, executable_name="brave") == 22
    assert read_processes(22, proc=proc) == []
    assert browser_group(9, proc=proc) is None
