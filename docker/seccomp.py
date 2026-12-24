"""Generate Grenslan's seccomp profile (docker/seccomp.json) from Docker's default.

Docker's default profile allows ``clone`` with namespace flags, ``unshare``,
``chroot``, ``mount``, ``umount2`` and ``pivot_root`` only to processes with
``CAP_SYS_ADMIN``. Grenslan's containers run with no added capabilities, so
the profile is Docker's default plus the rules below, appended in this order.
Nothing else changes, and the container still runs non-root.

Flag rules compare argument 0 with ``SCMP_CMP_EQ`` against one exact value, so
any other flag combination (either flag alone, or extra namespaces) is still
refused.

Bundled SearXNG (SEARXNG-EGRESS.md S1, S2):

- ``unshare(CLONE_NEWUSER | CLONE_NEWNET)``: its confinement, a new user and
  network namespace containing only loopback.

Private worker root (``grenslan.workers.confine --private-root``):

- ``unshare(CLONE_NEWUSER | CLONE_NEWNET | CLONE_NEWNS | CLONE_NEWPID)``: the
  launcher's user, network, mount and PID namespaces in one call.
- ``mount``, ``umount2``, ``pivot_root``: the PID namespace's init builds a
  private root, with a fresh procfs, in its own mount namespace and enters it.

Chromium's own sandbox (RETRIEVAL-VALIDATION.md S5.3 lists the calls
measured from Chromium's headless shell and unchanged for the full browser):

- ``clone(CLONE_NEWUSER | SIGCHLD)``: probe for user namespace support.
- ``clone(CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNET | SIGCHLD)``: the zygote
  in new user, PID and network namespaces.
- ``clone(CLONE_NEWPID | SIGCHLD)``: a nested PID namespace inside the sandbox.
- ``unshare(CLONE_NEWUSER)``: a new user namespace for a sandboxed process.
- ``chroot``: into an empty directory.
- ``clone3`` needs no rule. Docker's default answers it ``ENOSYS`` and glibc
  falls back to ``clone``.

``mount``, ``umount2``, ``pivot_root`` and ``chroot`` take pointer arguments,
which seccomp cannot inspect, so they cannot be usefully argument-filtered
and are allowed unconditionally. The kernel still refuses ``mount``,
``umount2`` and ``pivot_root`` to a process without ``CAP_SYS_ADMIN`` in the
user namespace that owns its mount namespace, and ``chroot`` without
``CAP_SYS_CHROOT`` in its user namespace. In the container's own namespaces
the process has neither, so they stay refused. They succeed only inside a
user namespace that the process created itself, where it holds those
capabilities over that namespace's own mounts and nothing else.

The profile therefore allows these calls, and the namespace-creating flag
combinations above, for every process in the container, not only the workers.
That wider kernel surface is accepted so that workers can have a private root.

``seccomp-docker-default.json`` is Docker's default profile from
github.com/moby/profiles tag ``seccomp/v0.2.3`` (Apache-2.0), as vendored
in Docker Engine 29.8.2.

The ``no-browser-sandbox`` variant is the same profile without Chromium's
sandbox rules: Docker's default plus only the launcher's rules (the two
``unshare`` rules and ``mount``, ``umount2``, ``pivot_root``). It is never
deployed. ``scripts/browser-gates.sh`` generates it at run time to show that
a worker which cannot build Chromium's sandbox fails closed.

    python3 docker/seccomp.py          # write seccomp.json
    python3 docker/seccomp.py --check  # fail if seccomp.json is out of date
    python3 docker/seccomp.py --variant no-browser-sandbox --output PATH
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT = HERE / "seccomp-docker-default.json"
PROFILE = HERE / "seccomp.json"
CLONE_NEWNS = 0x00020000
CLONE_NEWUSER = 0x10000000
CLONE_NEWPID = 0x20000000
CLONE_NEWNET = 0x40000000
SIGCHLD = 17


def _flags(syscall: str, flags: int, comment: str) -> dict[str, Any]:
    return {
        "names": [syscall],
        "action": "SCMP_ACT_ALLOW",
        "args": [{"index": 0, "value": flags, "op": "SCMP_CMP_EQ"}],
        "comment": comment,
    }


def _unconditional(names: list[str], comment: str) -> dict[str, Any]:
    return {"names": names, "action": "SCMP_ACT_ALLOW", "comment": comment}


SEARXNG_UNSHARE = _flags(
    "unshare",
    CLONE_NEWUSER | CLONE_NEWNET,
    "Grenslan: confinement of bundled SearXNG (new user and network namespace only)",
)
LAUNCHER_UNSHARE = _flags(
    "unshare",
    CLONE_NEWUSER | CLONE_NEWNET | CLONE_NEWNS | CLONE_NEWPID,
    "Grenslan: worker launcher's user, network, mount and PID namespaces",
)
LAUNCHER_MOUNTS = _unconditional(
    ["mount", "umount2", "pivot_root"],
    "Grenslan: worker launcher builds and enters a private root; refused without CAP_SYS_ADMIN "
    "in the owning user namespace",
)
BROWSER_SANDBOX_RULES: list[dict[str, Any]] = [
    _flags("clone", CLONE_NEWUSER | SIGCHLD, "Grenslan: Chromium sandbox probe for user namespace support"),
    _flags(
        "clone",
        CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNET | SIGCHLD,
        "Grenslan: Chromium sandbox zygote in new user, PID and network namespaces",
    ),
    _flags("clone", CLONE_NEWPID | SIGCHLD, "Grenslan: Chromium sandbox nested PID namespace"),
    _flags("unshare", CLONE_NEWUSER, "Grenslan: Chromium sandbox new user namespace"),
    _unconditional(["chroot"], "Grenslan: Chromium sandbox chroot into an empty directory"),
]
CONFINEMENT_RULES: list[dict[str, Any]] = [SEARXNG_UNSHARE, LAUNCHER_UNSHARE, *BROWSER_SANDBOX_RULES, LAUNCHER_MOUNTS]
VARIANTS: dict[str, list[dict[str, Any]]] = {
    "no-browser-sandbox": [rule for rule in CONFINEMENT_RULES if rule not in BROWSER_SANDBOX_RULES],
}


def profile(default: dict[str, Any], rules: list[dict[str, Any]] = CONFINEMENT_RULES) -> dict[str, Any]:
    derived = dict(default)
    derived["syscalls"] = [*default["syscalls"], *rules]
    return derived


def render(rules: list[dict[str, Any]] = CONFINEMENT_RULES) -> str:
    return json.dumps(profile(json.loads(DEFAULT.read_text(encoding="utf-8")), rules), indent="\t") + "\n"


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[0] == "--variant" and argv[2] == "--output" and argv[1] in VARIANTS:
        Path(argv[3]).write_text(render(VARIANTS[argv[1]]), encoding="utf-8")
        return 0
    expected = render()
    if argv == ["--check"]:
        if not PROFILE.exists() or PROFILE.read_text(encoding="utf-8") != expected:
            print(f"{PROFILE.name} is out of date; run python3 docker/seccomp.py", file=sys.stderr)
            return 1
        return 0
    if argv:
        print(f"usage: seccomp.py [--check | --variant {{{','.join(VARIANTS)}}} --output PATH]", file=sys.stderr)
        return 2
    PROFILE.write_text(expected, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
