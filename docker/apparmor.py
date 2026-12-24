"""Generate Grenslan's AppArmor profile (docker/grenslan.apparmor) from Docker's default.

``apparmor-template.go`` is ``apparmor/template.go`` from github.com/moby/profiles
tag ``apparmor/v0.2.2`` (Apache-2.0, Copyright The Moby Authors), the version
Docker Engine 29.8.2 vendors, kept unchanged. Its ``baseTemplate`` is Docker's
default container profile. This script refuses a template whose SHA-256 differs
from ``TEMPLATE_SHA256`` and renders it with the values Docker uses for its own
default profile (``#include <tunables/global>``, ``#include <abstractions/base>``,
daemon profile ``unconfined``), with these changes:

- the profile is named ``grenslan``;
- ``abi <abi/4.0>,`` instead of the template's 3.0. ABI 4.0 is the first that
  mediates user namespace creation, so the ``userns`` rule below is enforced
  rather than silently granted, and it still includes Unix sockets in
  ``network,`` (higher ABIs do not), which the SearXNG and worker relays use;
- ``userns,`` allows creating user namespaces, which the confinement of bundled
  SearXNG and of workers, and Chromium's own sandbox, need;
- the template's ``deny mount,`` is replaced by allow rules for exactly the
  mounts that ``grenslan.workers.confine --private-root`` makes while it builds
  a worker's private root (a deny rule would override any allow rule):

  - ``rprivate`` on ``/``, so nothing propagates to or from the container;
  - ``tmpfs`` read-write with ``nosuid, nodev`` (the new root, ``/tmp`` and
    ``/dev/shm``), read-write with ``nosuid, nodev, noexec`` (the sized
    ``--tmpfs`` mounts, such as a browser worker's home and temporary
    directories), and read-only with ``nosuid, nodev, noexec`` (the
    directories Docker masks in ``/proc``);
  - a fresh ``proc`` with ``nosuid, nodev, noexec``;
  - recursive binds (bound paths, and ``/proc`` paths Docker makes read-only,
    bound onto themselves) and plain binds (``/dev/null`` over the files
    Docker masks in ``/proc``, the ``/dev`` nodes and ``--bind-rw-noexec``
    paths, such as a browser worker's downloads directory);
  - read-only bind remounts, which also repeat whichever of ``nosuid, nodev,
    noexec, noatime, nodiratime, relatime`` the source mount carries, because a
    user namespace refuses a remount that would clear them;
  - read-write bind remounts with ``nosuid, nodev, noexec`` (a
    ``--bind-rw-noexec`` path), which likewise repeat whichever of
    ``noatime, nodiratime, relatime`` the source mount carries;
- ``pivot_root,`` lets the launcher enter the private root. The template's own
  ``umount,`` already allows detaching the old root.

The kernel still allows these mounts only to a process holding
``CAP_SYS_ADMIN`` in the user namespace that owns its mount namespace, which a
container process has only inside a user namespace it created itself.
``mqueue,`` is not added: nothing in Grenslan uses POSIX message queues.

    python3 docker/apparmor.py          # write grenslan.apparmor
    python3 docker/apparmor.py --check  # fail if grenslan.apparmor is out of date
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "apparmor-template.go"
TEMPLATE_SHA256 = "cce1c730656ad73cb04b19bf25caa2351732a00e04a06eeaf3010105e1ba6a57"
PROFILE = HERE / "grenslan.apparmor"
NAME = "grenslan"
ABI = "abi/4.0"
IMPORTS = ["#include <tunables/global>"]
INNER_IMPORTS = ["#include <abstractions/base>"]
DAEMON_PROFILE = "unconfined"
USERNS_RULES = [
    "# Grenslan: user namespaces for confined SearXNG, workers and Chromium's sandbox.",
    "userns,",
]
LAUNCHER_RULES = [
    "# Grenslan: the mounts with which grenslan.workers.confine --private-root builds and enters",
    "# a worker's private root, inside a user namespace the worker created.",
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
]


class TemplateError(Exception):
    pass


def base_template(path: Path = TEMPLATE) -> str:
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != TEMPLATE_SHA256:
        raise TemplateError(f"{path.name}: SHA-256 {digest} is not the vendored {TEMPLATE_SHA256}")
    match = re.search(r"^const baseTemplate = `(.*?)`$", data.decode("utf-8"), re.DOTALL | re.MULTILINE)
    if match is None:
        raise TemplateError(f"{path.name}: no baseTemplate constant")
    return match.group(1)


def _replace(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise TemplateError(f"template changed: expected one {old!r}")
    return text.replace(old, new)


def _indented(lines: list[str]) -> str:
    return "".join(f"  {line}\n" for line in lines)


def render(path: Path = TEMPLATE) -> str:
    text = base_template(path)
    # "{{-" trims the whitespace before it, as Go's text/template does.
    text = _replace(text, "{{if .Abi}}abi <{{.Abi}}>,\n{{- end}}", f"abi <{ABI}>,")
    text = _replace(
        text, "{{range $value := .Imports}}\n{{$value}}\n{{- end}}", "".join(f"\n{line}" for line in IMPORTS)
    )
    text = _replace(
        text,
        "\n{{- range $value := .InnerImports}}\n  {{$value}}\n{{- end}}{{if .InnerImports}}\n{{end}}",
        "".join(f"\n  {line}" for line in INNER_IMPORTS) + "\n",
    )
    text = text.replace("{{.Name}}", NAME).replace("{{.DaemonProfile}}", DAEMON_PROFILE)
    text = _replace(text, "  network,\n", "  network,\n" + _indented(USERNS_RULES))
    text = _replace(text, "  deny mount,\n", _indented(LAUNCHER_RULES))
    if "{{" in text:
        raise TemplateError("unrendered template field")
    return text


def main(argv: list[str]) -> int:
    template = TEMPLATE
    if argv[:1] == ["--template"] and len(argv) >= 2:
        template, argv = Path(argv[1]), argv[2:]
    if argv not in ([], ["--check"]):
        print("usage: apparmor.py [--template PATH] [--check]", file=sys.stderr)
        return 2
    try:
        expected = render(template)
    except TemplateError as error:
        print(error, file=sys.stderr)
        return 1
    if argv == ["--check"]:
        if not PROFILE.exists() or PROFILE.read_text(encoding="utf-8") != expected:
            print(f"{PROFILE.name} is out of date; run python3 docker/apparmor.py", file=sys.stderr)
            return 1
        return 0
    PROFILE.write_text(expected, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
