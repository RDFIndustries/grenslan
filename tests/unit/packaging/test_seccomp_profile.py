"""docker/seccomp.json is Docker's default profile plus exactly the confinement rules."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((ROOT / "docker" / name).read_text(encoding="utf-8"))
    return data


NEWUSER, NEWNET, NEWNS, NEWPID, SIGCHLD = 0x10000000, 0x40000000, 0x00020000, 0x20000000, 17


def flag_rule(name: str, flags: int) -> tuple[list[str], list[dict[str, Any]] | None]:
    return [name], [{"index": 0, "value": flags, "op": "SCMP_CMP_EQ"}]


EXPECTED_RULES = [
    flag_rule("unshare", NEWUSER | NEWNET),
    flag_rule("unshare", NEWUSER | NEWNET | NEWNS | NEWPID),
    flag_rule("clone", NEWUSER | SIGCHLD),
    flag_rule("clone", NEWUSER | NEWPID | NEWNET | SIGCHLD),
    flag_rule("clone", NEWPID | SIGCHLD),
    flag_rule("unshare", NEWUSER),
    (["chroot"], None),
    (["mount", "umount2", "pivot_root"], None),
]


def added_rules() -> list[dict[str, Any]]:
    default, grenslan = load("seccomp-docker-default.json"), load("seccomp.json")
    assert grenslan["syscalls"][: len(default["syscalls"])] == default["syscalls"]
    added: list[dict[str, Any]] = grenslan["syscalls"][len(default["syscalls"]) :]
    return added


def test_the_profile_is_dockers_default_plus_the_confinement_rules() -> None:
    default, grenslan = load("seccomp-docker-default.json"), load("seccomp.json")
    assert {k: v for k, v in grenslan.items() if k != "syscalls"} == {
        k: v for k, v in default.items() if k != "syscalls"
    }
    added = added_rules()
    assert [(r["names"], r.get("args")) for r in added] == EXPECTED_RULES
    for rule in added:
        assert rule["action"] == "SCMP_ACT_ALLOW"
        assert rule["comment"]
        assert "includes" not in rule
        assert "excludes" not in rule


def test_no_flag_rule_accepts_other_flags() -> None:
    for rule in added_rules():
        for arg in rule.get("args", []):
            assert arg["op"] == "SCMP_CMP_EQ"
            assert arg["index"] == 0


def test_the_namespace_flag_values_match_the_kernel() -> None:
    assert (NEWUSER, NEWNET, NEWNS, NEWPID) == (
        os.CLONE_NEWUSER,
        os.CLONE_NEWNET,
        os.CLONE_NEWNS,
        os.CLONE_NEWPID,
    )


def test_the_default_still_denies_everything_unlisted() -> None:
    grenslan = load("seccomp.json")
    assert grenslan["defaultAction"] == "SCMP_ACT_ERRNO"
    unconditional = {
        name
        for rule in grenslan["syscalls"]
        if rule["action"] == "SCMP_ACT_ALLOW" and not rule.get("args") and not rule.get("includes")
        for name in rule["names"]
    }
    assert not unconditional & {"unshare", "clone", "setns", "clone3", "bpf", "ptrace"}
    assert {"chroot", "mount", "umount2", "pivot_root"} <= unconditional


def test_the_committed_profile_is_current() -> None:
    import subprocess
    import sys

    result = subprocess.run([sys.executable, str(ROOT / "docker" / "seccomp.py"), "--check"], capture_output=True)  # noqa: S603
    assert result.returncode == 0, result.stderr


def test_the_no_browser_sandbox_variant_keeps_only_the_launcher_rules(tmp_path: Path) -> None:
    import subprocess
    import sys

    output = tmp_path / "variant.json"
    command = [sys.executable, str(ROOT / "docker" / "seccomp.py"), "--variant", "no-browser-sandbox"]
    result = subprocess.run([*command, "--output", str(output)], capture_output=True)  # noqa: S603
    assert result.returncode == 0, result.stderr
    default, variant = load("seccomp-docker-default.json"), json.loads(output.read_text(encoding="utf-8"))
    assert {k: v for k, v in variant.items() if k != "syscalls"} == {
        k: v for k, v in default.items() if k != "syscalls"
    }
    assert variant["syscalls"][: len(default["syscalls"])] == default["syscalls"]
    added = variant["syscalls"][len(default["syscalls"]) :]
    assert [(r["names"], r.get("args")) for r in added] == [
        flag_rule("unshare", NEWUSER | NEWNET),
        flag_rule("unshare", NEWUSER | NEWNET | NEWNS | NEWPID),
        (["mount", "umount2", "pivot_root"], None),
    ]
    assert added == [rule for rule in added_rules() if rule in added]
