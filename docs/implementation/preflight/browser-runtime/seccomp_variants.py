"""Write the seccomp profiles the browser-runtime spikes run under.

Not Grenslan service code or conformance evidence. Every profile is derived
from Grenslan's shipped profile (docker/seccomp.py, itself Docker's default
plus exact-flag confinement of bundled SearXNG):

- shipped.json: docker/seccomp.json as generated.
- no-userns.json: Docker's default alone, so no user namespace can be made.
- diagnostic.json: shipped plus clone and unshare with any flags and
  unconditional chroot. Used only to trace which calls Chromium makes; never
  proposed.
- candidate.json: shipped plus CANDIDATE_RULES.
- without-<id>.json: candidate minus one rule, for each rule.
- private-root.json: candidate plus PRIVATE_ROOT_RULES, for a launcher that
  also gives the worker its own mount namespace and a pivoted root
  (private_root_spike.py).

Usage: python3 seccomp_variants.py OUT_DIR
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location("grenslan_seccomp", ROOT / "docker" / "seccomp.py")
assert _spec is not None and _spec.loader is not None
shipped = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shipped)

CLONE_NEWUSER = 0x10000000
CLONE_NEWPID = 0x20000000
CLONE_NEWNET = 0x40000000
CLONE_NEWNS = 0x00020000
SIGCHLD = 17


def _exact(syscall: str, flags: int, rule_id: str, why: str) -> dict[str, Any]:
    return {"id": rule_id, "names": [syscall], "action": "SCMP_ACT_ALLOW",
            "args": [{"index": 0, "value": flags, "op": "SCMP_CMP_EQ"}], "comment": f"Grenslan browser sandbox: {why}"}


# The namespace calls Chromium's sandbox made under the diagnostic profile
# (seccomp_spike.py --trace, Chrome Headless Shell 159.0.8154.6): each rule
# allows one exact flag value. clone3 was also called, for threads; Docker's
# default answers it with ENOSYS and glibc falls back to clone, so no rule.
CANDIDATE_RULES: list[dict[str, Any]] = [
    _exact("clone", CLONE_NEWUSER | SIGCHLD, "clone-userns-probe", "probe for user namespace support"),
    _exact("clone", CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNET | SIGCHLD, "clone-sandbox",
           "zygote in new user, PID and network namespaces"),
    _exact("clone", CLONE_NEWPID | SIGCHLD, "clone-newpid", "nested PID namespace inside the sandbox"),
    _exact("unshare", CLONE_NEWUSER, "unshare-newuser", "new user namespace for a sandboxed process"),
    {"id": "chroot", "names": ["chroot"], "action": "SCMP_ACT_ALLOW",
     "comment": "Grenslan browser sandbox: chroot into an empty directory (/proc/self/fdinfo/)"},
]

# The private-root launcher's calls: one unshare for its user, network and
# mount namespaces together, then mount, umount2 and pivot_root to build and
# enter the worker's root. Docker's default allows these three only with
# CAP_SYS_ADMIN, which the container does not have; inside the new user
# namespace the kernel checks them against that namespace instead.
PRIVATE_ROOT_RULES: list[dict[str, Any]] = [
    _exact("unshare", CLONE_NEWUSER | CLONE_NEWNET | CLONE_NEWNS, "unshare-private-root",
           "worker launcher's user, network and mount namespaces"),
    {"id": "private-root-mounts", "names": ["mount", "umount2", "pivot_root"], "action": "SCMP_ACT_ALLOW",
     "comment": "Grenslan browser worker: build and enter a private root in the worker's own mount namespace"},
]

DIAGNOSTIC_RULES: list[dict[str, Any]] = [
    {"names": ["clone", "unshare", "chroot"], "action": "SCMP_ACT_ALLOW", "comment": "diagnostic only"},
]


def _with(base: dict[str, Any], rules: list[dict[str, Any]]) -> dict[str, Any]:
    derived = copy.deepcopy(base)
    derived["syscalls"] = [*derived["syscalls"], *({k: v for k, v in r.items() if k != "id"} for r in rules)]
    return derived


def profiles() -> dict[str, dict[str, Any]]:
    default = json.loads(shipped.DEFAULT.read_text(encoding="utf-8"))
    base = shipped.profile(default)
    result = {"shipped": base, "no-userns": default, "diagnostic": _with(base, DIAGNOSTIC_RULES),
              "candidate": _with(base, CANDIDATE_RULES),
              "private-root": _with(base, [*CANDIDATE_RULES, *PRIVATE_ROOT_RULES])}
    for rule in CANDIDATE_RULES:
        result[f"without-{rule['id']}"] = _with(base, [r for r in CANDIDATE_RULES if r is not rule])
    return result


def main(out: Path) -> None:
    for name, content in profiles().items():
        (out / f"{name}.json").write_text(json.dumps(content, indent="\t") + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
