"""Whether a confined browser's renderers are in Chromium's own sandbox (RETRIEVAL-VALIDATION §5.4).

The evidence is read from ``/proc`` outside the worker's namespaces, so it
does not depend on anything the browser reports about itself. Every process
in a container already carries the container's seccomp filter, so a filter
alone proves nothing. A renderer counts as sandboxed only if it has more
seccomp filters than the browser process (Chromium's own BPF policy stacked
on top) and sits in a deeper PID namespace (more ``NSpid`` entries) than it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

BROWSER_EXECUTABLE = "chromium-headless-shell"
NO_SANDBOX = "--no-sandbox"


@dataclass(frozen=True)
class ProcessInfo:
    """One Chromium process: its kind (``browser`` or the ``--type=`` value) and its sandbox evidence."""

    pid: int
    kind: str
    seccomp_filters: int
    nspid_depth: int
    no_sandbox: bool


def _arguments(raw: bytes) -> list[str]:
    arguments = [argument.decode(errors="replace") for argument in raw.split(b"\0") if argument]
    if len(arguments) == 1:
        # Chromium rewrites some children's command lines into one space-joined string.
        arguments = arguments[0].split(" ")
    return arguments


def _kind(arguments: Sequence[str], executable_name: str) -> str | None:
    for argument in arguments:
        if argument.startswith("--type="):
            return argument.removeprefix("--type=")
    if arguments and Path(arguments[0]).name == executable_name:
        return "browser"
    return None


def _fields(status: str) -> dict[str, str]:
    return dict(line.split(":", 1) for line in status.splitlines() if ":" in line)


def read_processes(
    group: int, *, proc: Path = Path("/proc"), executable_name: str = BROWSER_EXECUTABLE
) -> list[ProcessInfo]:
    """The Chromium processes in process group ``group``, by PID.

    ``executable_name`` is the file name of the browser executable the worker
    runs, which identifies the browser process itself.

    A process belongs to the group when the first ``NSpgid`` entry (its group
    as seen from ``proc``'s PID namespace) is ``group``. It is a Chromium
    process when it carries a ``--type=`` argument or runs the browser
    executable. Processes that exit or cannot be read while the tree is
    scanned are left out, so a missing renderer reads as no renderer.
    """
    found: list[ProcessInfo] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = _fields((entry / "status").read_text())
            raw = (entry / "cmdline").read_bytes()
            pgids = fields["NSpgid"].split()
            if not pgids or int(pgids[0]) != group:
                continue
            arguments = _arguments(raw)
            kind = _kind(arguments, executable_name)
            if kind is None:
                continue
            found.append(
                ProcessInfo(
                    pid=int(entry.name),
                    kind=kind,
                    seccomp_filters=int(fields.get("Seccomp_filters", "0").strip() or 0),
                    nspid_depth=len(fields.get("NSpid", "").split()),
                    no_sandbox=any(a == NO_SANDBOX or a.startswith(NO_SANDBOX + "=") for a in arguments),
                )
            )
        except OSError, KeyError, ValueError:
            continue
    return sorted(found, key=lambda process: process.pid)


def browser_group(
    launcher: int, *, proc: Path = Path("/proc"), executable_name: str = BROWSER_EXECUTABLE
) -> int | None:
    """The process group of the browser process descended from ``launcher``, or None if there is none.

    Playwright starts Chromium detached, in a process group of its own, so the
    launcher's group does not reach it. The browser process is found by
    following each browser process's ``PPid`` chain up to ``launcher``.
    """
    parents: dict[int, int] = {}
    groups: dict[int, int] = {}
    browsers: list[int] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = _fields((entry / "status").read_text())
            raw = (entry / "cmdline").read_bytes()
            pid = int(entry.name)
            parents[pid] = int(fields["PPid"])
            groups[pid] = int(fields["NSpgid"].split()[0])
        except OSError, KeyError, ValueError, IndexError:
            continue
        if _kind(_arguments(raw), executable_name) == "browser":
            browsers.append(pid)
    for pid in sorted(browsers):
        current, seen = pid, set()
        while current in parents and current not in seen:
            if current == launcher:
                return groups[pid]
            seen.add(current)
            current = parents[current]
    return None


def sandbox_problems(processes: Sequence[ProcessInfo]) -> list[str]:
    """Why ``processes`` do not show a sandboxed browser; empty means they do.

    Requires exactly one browser process, at least one renderer, every
    renderer with more seccomp filters and a deeper PID namespace than the
    browser process, and no process carrying ``--no-sandbox``.
    """
    problems: list[str] = []
    browsers = [process for process in processes if process.kind == "browser"]
    renderers = [process for process in processes if process.kind == "renderer"]
    if len(browsers) != 1:
        problems.append(f"expected one browser process, found {len(browsers)}")
    if not renderers:
        problems.append("no renderer process")
    problems += [f"process {process.pid} has {NO_SANDBOX}" for process in processes if process.no_sandbox]
    if len(browsers) == 1:
        browser = browsers[0]
        for renderer in renderers:
            if renderer.seccomp_filters <= browser.seccomp_filters:
                problems.append(f"renderer {renderer.pid} has no seccomp filter beyond the browser process's")
            if renderer.nspid_depth <= browser.nspid_depth:
                problems.append(f"renderer {renderer.pid} is not in a deeper PID namespace than the browser process")
    return problems
