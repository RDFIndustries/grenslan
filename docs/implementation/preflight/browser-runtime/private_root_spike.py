"""Disposable preflight spike B7: the confined worker in a private mount namespace and root.

Not Grenslan service code or conformance evidence. The other spikes' worker
shares the container's filesystem view, so the browser could read anything
user 10001 can. Here the launcher (this file, run with ``--launch``) makes
its user, network and mount namespaces in one ``unshare``, then builds a
root holding only what the browser needs and ``pivot_root``s into it:

- ``/`` made private (``MS_REC | MS_PRIVATE``), so nothing propagates out;
- a tmpfs at ``/mnt`` as the new root;
- read-only binds of ``/usr``, ``/opt/grenslan/venv``, ``/opt/ms-playwright``
  and the ``ETC_ALLOWLIST`` entries of ``/etc``; ``/bin``, ``/sbin``,
  ``/lib`` and ``/lib64`` recreated as the image's symlinks into ``/usr``;
- the worker directory read-write at its own path;
- ``/proc`` (a fresh procfs is tried first; without a PID namespace of its
  own the kernel refuses it, so ``/proc`` is bound recursively);
- tmpfs ``/tmp`` and ``/dev/shm``; ``/dev/{null,zero,urandom,random}`` bound;
- ``pivot_root(".", ".")``, the old root detached, the new root's own tmpfs
  remounted read-only.

Every call and its result is written to ``view.json`` in the worker
directory, with what a Node probe sees inside: ``/run/secrets``, the decoy
``/run/docker.sock`` and another directory's ``.sock`` must be absent, and
the spike checks from outside that they exist there. The browser then
starts as in the other spikes; the spike runs the B2 sandbox check
(renderer seccomp filter count and ``NSpid`` depth, from ``/proc`` outside)
and loads a page through the browser egress proxy, whose socket is in the
worker directory.

run.sh runs it under ``private-root.json`` and, as a control, under
``candidate.json``, which lacks the mount rules, so the launcher must fail.

Usage (through run.sh): python private_root_spike.py
"""

from __future__ import annotations

import ctypes
import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
NEW_ROOT = Path("/mnt")
PRIVATE_ROOT_FAILED = 71

# The /etc entries bound into the root. localtime is a symlink into /usr in
# this image and is recreated as one. Overridable for minimisation runs with
# SPIKE_ETC (comma-separated; "," for none). Launch, the sandbox and the page
# load also succeeded with none of them; fonts is kept for text rendering
# and passwd, group and nsswitch.conf for user lookups, which those runs did
# not exercise.
ETC_ALLOWLIST = ("ld.so.cache", "fonts", "passwd", "group", "nsswitch.conf", "localtime")
READ_ONLY_DIRECTORIES = ("/usr", "/opt/grenslan/venv", "/opt/ms-playwright")
DEVICES = ("null", "zero", "urandom", "random")

MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC = 0x1, 0x2, 0x4, 0x8
MS_REMOUNT, MS_BIND, MS_REC, MS_PRIVATE = 0x20, 0x1000, 0x4000, 0x40000
MS_NOATIME, MS_NODIRATIME, MS_RELATIME = 0x400, 0x800, 0x200000
MNT_DETACH = 0x2
SYS_PIVOT_ROOT = 155  # x86-64
CLONE_NEWNS = 0x00020000
_FLAG_NAMES = {MS_RDONLY: "MS_RDONLY", MS_NOSUID: "MS_NOSUID", MS_NODEV: "MS_NODEV", MS_NOEXEC: "MS_NOEXEC",
               MS_REMOUNT: "MS_REMOUNT", MS_BIND: "MS_BIND", MS_REC: "MS_REC", MS_PRIVATE: "MS_PRIVATE",
               MS_NOATIME: "MS_NOATIME", MS_NODIRATIME: "MS_NODIRATIME", MS_RELATIME: "MS_RELATIME"}

PROBE_JS = r"""
const fs = require('fs');
const net = require('net');
const [absent, reachable] = JSON.parse(process.argv[1]);
const exists = p => {
  try { fs.lstatSync(p); return true; } catch (e) { return e.code === 'ENOENT' ? false : e.code; }
};
const list = p => { try { return fs.readdirSync(p).sort(); } catch (e) { return e.code; } };
const connect = p => new Promise(done => {
  const s = net.connect(p); s.setTimeout(2000);
  s.on('connect', () => { s.destroy(); done('connected'); });
  s.on('error', e => done(e.code)); s.on('timeout', () => { s.destroy(); done('timeout'); });
});
(async () => {
  const out = { exists: {}, connect: {}, listing: {} };
  for (const p of absent) { out.exists[p] = exists(p); out.connect[p] = await connect(p); }
  for (const p of reachable) out.exists[p] = exists(p);
  for (const p of ['/', '/etc', '/tmp', '/dev', '/opt', '/run']) out.listing[p] = list(p);
  // /proc is the container's: through another process's /proc/<pid>/root and
  // environ the old root and other processes' environments may still be reachable.
  out.via_proc = {};
  for (const pid of fs.readdirSync('/proc').filter(n => /^[0-9]+$/.test(n))) {
    const r = {};
    try { r.comm = fs.readFileSync(`/proc/${pid}/comm`, 'utf8').trim(); } catch (e) { r.comm = e.code; }
    const token = `/proc/${pid}/root/run/secrets/token`;
    try { r.token = fs.readFileSync(token, 'utf8').trim(); } catch (e) { r.token = e.code; }
    try { r.root_listing = fs.readdirSync(`/proc/${pid}/root`).length; } catch (e) { r.root_listing = e.code; }
    try { r.environ = fs.readFileSync(`/proc/${pid}/environ`).length; } catch (e) { r.environ = e.code; }
    out.via_proc[pid] = r;
  }
  try { fs.writeFileSync('/usr/probe-write', 'x'); out.usr_write = 'written'; } catch (e) { out.usr_write = e.code; }
  try { fs.writeFileSync('/probe-write', 'x'); out.root_write = 'written'; } catch (e) { out.root_write = e.code; }
  console.log(JSON.stringify(out));
})();
"""


def _flags(value: int) -> str:
    return "|".join(name for bit, name in _FLAG_NAMES.items() if value & bit) or "0"


class _Root:
    """Records each mount-related call and its result."""

    def __init__(self) -> None:
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.calls: list[dict[str, Any]] = []

    def _record(self, call: dict[str, Any], status: int) -> bool:
        if status == 0:
            call["result"] = "ok"
        else:
            number = ctypes.get_errno()
            call["result"] = f"{errno.errorcode.get(number, number)}: {os.strerror(number)}"
        self.calls.append(call)
        return status == 0

    def mount(self, source: str | None, target: str, fstype: str | None, flags: int, data: str | None = None) -> bool:
        status = self.libc.mount(source.encode() if source else None, target.encode(),
                                 fstype.encode() if fstype else None, ctypes.c_ulong(flags),
                                 data.encode() if data else None)
        return self._record({"call": "mount", "source": source, "target": target, "fstype": fstype,
                             "flags": _flags(flags), "data": data}, status)

    def umount2(self, target: str, flags: int) -> bool:
        status = self.libc.umount2(target.encode(), ctypes.c_int(flags))
        shown = "MNT_DETACH" if flags == MNT_DETACH else flags
        return self._record({"call": "umount2", "target": target, "flags": shown}, status)

    def pivot_root(self, new_root: str, put_old: str) -> bool:
        status = self.libc.syscall(ctypes.c_long(SYS_PIVOT_ROOT), new_root.encode(), put_old.encode())
        return self._record({"call": "pivot_root", "new_root": new_root, "put_old": put_old}, status)

    def note(self, what: str, **detail: Any) -> None:
        self.calls.append({"call": what, **detail})

    def bind_read_only(self, source: str, target: Path) -> bool:
        """Bind ``source`` at ``target``, then make that bind read-only.

        In a user namespace a remount must keep the flags the source mount
        already has (nosuid, nodev, noexec, atime), or the kernel refuses it.
        """
        if not self.mount(source, str(target), None, MS_BIND | MS_REC):
            return False
        kept = os.statvfs(source).f_flag
        locked = 0
        for st, ms in ((os.ST_NOSUID, MS_NOSUID), (os.ST_NODEV, MS_NODEV), (os.ST_NOEXEC, MS_NOEXEC),
                       (os.ST_NOATIME, MS_NOATIME), (os.ST_NODIRATIME, MS_NODIRATIME), (os.ST_RELATIME, MS_RELATIME)):
            if kept & st:
                locked |= ms
        return self.mount(None, str(target), None, MS_REMOUNT | MS_BIND | MS_RDONLY | locked)


def _placeholder(target: Path, like: Path) -> None:
    if like.is_dir():
        target.mkdir(parents=True, exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()


def build_private_root(worker_directory: Path, etc_allowlist: tuple[str, ...]) -> tuple[bool, list[dict[str, Any]]]:
    root = _Root()
    if not root.mount(None, "/", None, MS_REC | MS_PRIVATE):
        return False, root.calls
    if not root.mount("tmpfs", str(NEW_ROOT), "tmpfs", MS_NOSUID | MS_NODEV, "mode=0755,size=16m"):
        return False, root.calls
    new = NEW_ROOT
    for name in ("bin", "sbin", "lib", "lib64"):
        link = Path("/") / name
        if link.is_symlink():
            os.symlink(os.readlink(link), new / name)
            root.note("symlink", target=f"/{name}", to=os.readlink(link))
        elif link.is_dir():
            (new / name).mkdir()
            if not root.bind_read_only(str(link), new / name):
                return False, root.calls
    for directory in READ_ONLY_DIRECTORIES:
        (new / directory.lstrip("/")).mkdir(parents=True)
        if not root.bind_read_only(directory, new / directory.lstrip("/")):
            return False, root.calls
    (new / "etc").mkdir()
    for entry in etc_allowlist:
        source = Path("/etc") / entry
        if source.is_symlink() and os.readlink(source).startswith("/usr/"):
            os.symlink(os.readlink(source), new / "etc" / entry)
            root.note("symlink", target=str(source), to=os.readlink(source))
            continue
        if not source.exists():
            root.note("skipped", target=str(source), reason="absent in the image")
            continue
        _placeholder(new / "etc" / entry, source)
        if not root.bind_read_only(str(source), new / "etc" / entry):
            return False, root.calls
    (new / "proc").mkdir()
    if not root.mount("proc", str(new / "proc"), "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC):
        if not root.mount("/proc", str(new / "proc"), None, MS_BIND | MS_REC):
            return False, root.calls
    for place, size in (("tmp", "512m"), ("dev/shm", "256m")):
        (new / place).mkdir(parents=True)
        if not root.mount("tmpfs", str(new / place), "tmpfs", MS_NOSUID | MS_NODEV, f"mode=1777,size={size}"):
            return False, root.calls
    # After the /tmp tmpfs, which would otherwise hide a worker directory under /tmp.
    (new / worker_directory.relative_to("/")).mkdir(parents=True)
    if not root.mount(str(worker_directory), str(new / worker_directory.relative_to("/")), None, MS_BIND | MS_REC):
        return False, root.calls
    for device in DEVICES:
        (new / "dev" / device).touch()
        if not root.mount(f"/dev/{device}", str(new / "dev" / device), None, MS_BIND):
            return False, root.calls
    for name, to in (("fd", "/proc/self/fd"), ("stdin", "/proc/self/fd/0"), ("stdout", "/proc/self/fd/1"),
                     ("stderr", "/proc/self/fd/2")):
        os.symlink(to, new / "dev" / name)
    os.chdir(new)
    if not root.pivot_root(".", "."):
        return False, root.calls
    if not root.umount2(".", MNT_DETACH):
        return False, root.calls
    os.chdir("/")
    # The root tmpfs was made by this namespace, so it carries no locked flags.
    if not root.mount(None, "/", None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | MS_NODEV):
        return False, root.calls
    return True, root.calls


def launch(argv: list[str]) -> int:
    """The private-root launcher: confine, build and enter the root, probe it, then run the command."""
    import argparse
    import asyncio  # noqa: F401  everything the launcher runs is imported before the old root goes

    import confine_browser
    from grenslan.searxng.confine import ConfinementError, bring_up_loopback, require_loopback_only

    parser = argparse.ArgumentParser(prog="private_root_spike.py --launch")
    parser.add_argument("--worker-directory", required=True)
    parser.add_argument("--relay-port", type=int, required=True)
    parser.add_argument("--egress-socket", required=True)
    parser.add_argument("--control-socket", required=True)
    parser.add_argument("--control-port", type=int, required=True)
    parser.add_argument("--probe", required=True, help="JSON [absent paths, present paths] for the Node probe")
    parser.add_argument("command", nargs="+")
    arguments = parser.parse_args(argv)
    worker_directory = Path(arguments.worker_directory)
    etc = tuple(e for e in os.environ.get("SPIKE_ETC", ",".join(ETC_ALLOWLIST)).split(",") if e)
    view: dict[str, Any] = {"etc_allowlist": list(etc)}

    # Opened before the root changes, so the result can be written whatever happens to the view.
    view_file = open(worker_directory / "view.json", "w", encoding="utf-8")  # noqa: SIM115

    def report(status: int) -> int:
        view_file.write(json.dumps(view))
        view_file.close()
        return status

    uid, gid = os.getuid(), os.getgid()
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET | CLONE_NEWNS)
        view["unshare"] = "CLONE_NEWUSER|CLONE_NEWNET|CLONE_NEWNS: ok"
        Path("/proc/self/setgroups").write_text("deny")
        Path("/proc/self/uid_map").write_text(f"{uid} {uid} 1")
        Path("/proc/self/gid_map").write_text(f"{gid} {gid} 1")
        bring_up_loopback()
        require_loopback_only()
    except (ConfinementError, OSError) as error:
        view["unshare"] = f"failed: {error}"
        print(f"confinement failed: {error}", file=sys.stderr)
        return report(70)
    try:
        ok, view["calls"] = build_private_root(worker_directory, etc)
    except OSError as error:
        ok, view["calls"] = False, [{"call": "build", "result": f"{type(error).__name__}: {error}"}]
    if not ok:
        print("private root failed", file=sys.stderr)
        return report(PRIVATE_ROOT_FAILED)
    node = arguments.command[0]
    probe = subprocess.run([node, "-e", PROBE_JS, arguments.probe], capture_output=True, text=True, timeout=30)
    try:
        view["probe"] = json.loads(probe.stdout)
    except json.JSONDecodeError:
        view["probe"] = {"exit": probe.returncode, "stdout": probe.stdout[:500], "stderr": probe.stderr[:500]}
    report(0)
    status = asyncio.run(confine_browser._run(arguments.command, arguments.relay_port, arguments.egress_socket,
                                              arguments.control_socket, arguments.control_port, None))
    return status if status >= 0 else 128 - status


# ---- the spike, outside the worker ----------------------------------------


def _listening_socket(path: Path) -> socket.socket:
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(path))
    listener.listen()
    return listener


def make_decoys() -> tuple[dict[str, Path], list[socket.socket]]:
    """Things the browser must not see: a secret, a Docker-socket stand-in and another directory's socket.

    No Docker socket is ever mounted; ``/run`` is a tmpfs in the spike
    container and the stand-in is an ordinary listening Unix socket.
    """
    secrets_dir = Path("/run/secrets")
    secrets_dir.mkdir(mode=0o700, exist_ok=True)
    (secrets_dir / "token").write_text("decoy secret\n")
    other = Path(tempfile.mkdtemp(prefix="grenslan-other-", dir="/tmp"))
    paths = {"run_secrets": secrets_dir, "run_secrets_token": secrets_dir / "token",
             "docker_sock": Path("/var/run/docker.sock"), "other_sock": other / "control.sock"}
    listeners = [_listening_socket(Path("/run/docker.sock")), _listening_socket(paths["other_sock"])]
    return paths, listeners


def main() -> dict[str, Any]:
    import anyio
    from boundary_fixtures import destination, policy
    from outbound_fixtures import StaticResolver, fixture_server
    from playwright.async_api import async_playwright
    from tls_fixtures import make_tls_material

    from browser_proxy import BrowserProxy
    from worker import (
        CONTROL_PORT,
        DRIVER,
        RELAY_PORT,
        RendererWatch,
        Worker,
        _OutsideRelay,
        assert_clean,
        assert_sandboxed,
        browser_processes,
        build_nss_db,
        scratch_entries,
        secret_in_command_lines,
        stop_worker,
        worker_directory,
    )

    result: dict[str, Any] = {"profile": os.environ.get("SPIKE_PROFILE")}
    decoys, listeners = make_decoys()
    result["decoys_outside"] = {name: path.exists() for name, path in decoys.items()}

    def start(directory: Path, egress: Path, chromium_args: list[str], anchors: list[Path]) -> Worker:
        import secrets

        baseline = scratch_entries() - {str(directory)}
        home, downloads = directory / "home", directory / "downloads"
        home.mkdir(mode=0o700)
        downloads.mkdir(mode=0o700)
        build_nss_db(home, anchors)
        shutil.copy(HERE / "launch_server.js", directory / "launch_server.js")
        ws_path = "/" + secrets.token_urlsafe(24)
        options = {"chromiumSandbox": True, "headless": True, "host": "127.0.0.1", "port": CONTROL_PORT,
                   "wsPath": ws_path, "args": chromium_args, "downloadsPath": str(downloads), "timeout": 30000}
        control = directory / "control.sock"
        probe = json.dumps([[str(p) for p in decoys.values()] + ["/spike", "/support", "/docker", "/etc/shadow",
                                                                  "/etc/hosts", "/sys", "/home", "/root"],
                            [str(directory), str(egress), "/opt/ms-playwright", "/etc/passwd"]])
        argv = [sys.executable, str(HERE / "private_root_spike.py"), "--launch", "--worker-directory", str(directory),
                "--relay-port", str(RELAY_PORT), "--egress-socket", str(egress), "--control-socket", str(control),
                "--control-port", str(CONTROL_PORT), "--probe", probe, "--",
                str(DRIVER / "node"), str(directory / "launch_server.js")]
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stdin=subprocess.PIPE, start_new_session=True,
                                   env={**os.environ, "HOME": str(home),
                                        "PLAYWRIGHT_DRIVER_PACKAGE": str(DRIVER / "package")})
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps(options).encode())
        process.stdin.close()
        worker = Worker(directory, process, control, baseline, home=home, downloads=downloads, ws_path=ws_path)
        line = process.stdout.readline().decode().strip()
        reply = json.loads(line) if line.startswith("{") else {"error": line or f"exit {process.wait(timeout=30)}"}
        if "wsEndpoint" not in reply:
            worker.launch_error = reply.get("error", "no endpoint")
            return worker
        deadline = time.monotonic() + 10
        while not control.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        worker.relay = _OutsideRelay(control)
        worker.ws_endpoint = f"ws://127.0.0.1:{worker.relay.port}{ws_path}"
        return worker

    async def measure(work: Path) -> None:
        tls = make_tls_material(work, hostnames=("allowed.test",), ip_addresses=("127.0.0.1",))
        with fixture_server(tls) as allowed:
            allowed.routes.responses["/"] = (200, [("Content-Type", "text/html; charset=utf-8")],
                                             b"<p id='generated'></p><script>document.getElementById('generated')"
                                             b".textContent = 'generated by script'</script>")
            proxy = BrowserProxy(policy(destination("allowed.test", allowed.port, private=True)),
                                 StaticResolver({"allowed.test": ["127.0.0.1"]}), max_bytes=16 * 1024 * 1024)
            directory = worker_directory()
            egress = directory / "egress.sock"
            args = [f"--proxy-server=http://127.0.0.1:{RELAY_PORT}", "--proxy-bypass-list=<-loopback>",
                    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"]
            async with anyio.create_task_group() as tasks:
                await tasks.start(proxy.serve, egress)
                worker = await anyio.to_thread.run_sync(lambda: start(directory, egress, args, [tls.ca_file]))
                watch = RendererWatch().__enter__()
                try:
                    view_file = directory / "view.json"
                    result["view"] = json.loads(view_file.read_text()) if view_file.exists() else None
                    result["launch"] = worker.launch_error or "ok"
                    if not worker.launch_error:
                        try:
                            async with async_playwright() as playwright:
                                browser = await playwright.chromium.connect(worker.ws_endpoint, timeout=30000)
                                page = await browser.new_page()
                                response = await page.goto(f"https://allowed.test:{allowed.port}/", timeout=20000)
                                result["page"] = {"status": response.status if response else None,
                                                  "generated": await page.inner_text("#generated")}
                                await page.goto("data:text/html,<iframe srcdoc='<p>x</p>'></iframe>")
                                await page.wait_for_timeout(500)
                                try:
                                    evidence = assert_sandboxed(browser_processes())
                                    result["sandboxed"] = True
                                except AssertionError as failure:
                                    evidence = json.loads(str(failure))
                                    result["sandboxed"] = False
                                result["sandbox"] = {"problems": evidence["problems"],
                                                     "processes": [{k: p[k] for k in ("pid", "kind", "seccomp_filters",
                                                                                       "nspid")}
                                                                   for p in evidence["processes"]],
                                                     "no_sandbox_flag": evidence["no_sandbox_flag"]}
                                result["ws_path_in_command_lines"] = secret_in_command_lines(worker.ws_path)
                                await browser.close()
                        except Exception as error:  # the spike records whatever went wrong
                            result["error"] = f"{type(error).__name__}: {str(error)[:400]}"
                finally:
                    watch.__exit__()
                    result["renderers_over_lifetime"] = watch.summary()
                    await anyio.to_thread.run_sync(lambda: stop_worker(worker))
                    tasks.cancel_scope.cancel()
            result["proxy_log"] = [vars(e) for e in proxy.log]
            try:
                result["clean"] = assert_clean(worker)
            except AssertionError as failure:
                result["clean"] = json.loads(str(failure))

    try:
        with tempfile.TemporaryDirectory(prefix="grenslan-b7-") as work:
            anyio.run(measure, Path(work))
    finally:
        for listener in listeners:
            listener.close()
    return result


if __name__ == "__main__":
    if sys.argv[1:2] == ["--launch"]:
        sys.exit(launch(sys.argv[2:]))
    print(json.dumps(main(), indent=2, default=str))
