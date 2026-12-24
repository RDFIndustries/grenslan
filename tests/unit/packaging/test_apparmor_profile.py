"""docker/grenslan.apparmor is Docker's default container profile plus exactly the confinement rules."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DOCKER = ROOT / "docker"
TEMPLATE_SHA256 = "cce1c730656ad73cb04b19bf25caa2351732a00e04a06eeaf3010105e1ba6a57"

LAUNCHER_RULES = [
    "userns,",
    "mount options=(rprivate) -> /,",
    "mount fstype=tmpfs options=(rw, nosuid, nodev) tmpfs,",
    "mount fstype=tmpfs options=(rw, nosuid, nodev, noexec) tmpfs,",
    "mount fstype=tmpfs options=(ro, nosuid, nodev, noexec) tmpfs,",
    "mount fstype=proc options=(rw, nosuid, nodev, noexec) proc,",
    "mount options=(rw, rbind),",
    "mount options=(rw, bind),",
    "mount options=(ro, remount, bind) options in (nosuid, nodev, noexec, noatime, nodiratime, relatime),",
    "mount options=(rw, remount, bind, nosuid, nodev, noexec) options in (noatime, nodiratime, relatime),",
    "pivot_root,",
    "umount,",
]


def profile_lines() -> list[str]:
    return [line.strip() for line in (DOCKER / "grenslan.apparmor").read_text(encoding="utf-8").splitlines()]


def test_vendored_template_hash() -> None:
    digest = hashlib.sha256((DOCKER / "apparmor-template.go").read_bytes()).hexdigest()
    assert digest == TEMPLATE_SHA256


def test_profile_is_rendered_from_the_vendored_template() -> None:
    result = subprocess.run([sys.executable, str(DOCKER / "apparmor.py"), "--check"], capture_output=True)  # noqa: S603
    assert result.returncode == 0, result.stderr


def test_profile_adds_userns_and_the_launcher_mount_rules() -> None:
    lines = profile_lines()
    assert lines[1] == "abi <abi/4.0>,"
    assert 'profile "grenslan" flags=(attach_disconnected,mediate_deleted) {' in lines
    for rule in LAUNCHER_RULES:
        assert lines.count(rule) == 1, rule
    # Only the template's signal rules name the unconfined host processes; the profile itself is enforcing.
    assert [line for line in lines if "unconfined" in line] == [
        "signal (receive) peer=unconfined,",
        'signal (receive) peer="unconfined",',
    ]
    assert "complain" not in "\n".join(lines)
    assert "{{" not in "\n".join(lines)


def test_profile_keeps_no_blanket_mount_rule() -> None:
    lines = profile_lines()
    # A deny rule would override every allow rule above, and a bare rule would allow any mount.
    assert "deny mount," not in lines
    assert "mount," not in lines
    mount_rules = [line for line in lines if line.startswith("mount ")]
    assert mount_rules == [rule for rule in LAUNCHER_RULES if rule.startswith("mount ")]


def test_profile_keeps_the_template_denials() -> None:
    lines = profile_lines()
    for rule in (
        "deny network alg,",
        "deny network vsock,",
        "deny @{PROC}/sysrq-trigger rwklx,",
        "deny @{PROC}/kcore rwklx,",
        "deny /sys/kernel/security/** rwklx,",
    ):
        assert rule in lines


def test_a_changed_template_is_refused(tmp_path: Path) -> None:
    changed = tmp_path / "apparmor-template.go"
    changed.write_bytes((DOCKER / "apparmor-template.go").read_bytes() + b"\n")
    command = [sys.executable, str(DOCKER / "apparmor.py"), "--template", str(changed), "--check"]
    result = subprocess.run(command, capture_output=True, text=True)  # noqa: S603
    assert result.returncode == 1
    assert "SHA-256" in result.stderr
