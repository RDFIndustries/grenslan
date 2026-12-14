"""What a confined browser worker can read and reach on its own host (RETRIEVAL-VALIDATION §5, gate R-G15).

These tests need the pinned headless browser and run only in the browser
test image (``scripts/browser-gates.sh``). Each lab runs in a private user and
network namespace, as the test's own user (``browser_fixtures.as_test_user``),
and lays out what a service host holds that a worker must not reach:

- under ``/run`` (the test container's writable tmpfs): a secret at
  ``secrets/token``, a listening ``searxng/searxng.sock``, a listening
  ``docker.sock`` (so ``/var/run/docker.sock`` resolves to a live socket) and a
  second, running worker whose directory holds its ``control.sock`` and
  ``egress.sock``;
- on the namespace's loopback, outside every worker's own network namespace,
  listeners on the inference port 8000 and the database port 5432 that
  record every connection;
- ``allowed.test`` (9.9.9.10), an HTTPS page server on 8443 in the worker's
  scope.

Every negative is paired with a positive control from the test process
outside the confinement: the decoy file is readable, each decoy socket
accepts a connection and each internal listener records one, so a refusal
inside comes from the confinement and not from a missing target.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Coroutine, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from netns_fixtures import run_in_namespace
from network_fixtures import Sentinel, sentinel
from outbound_fixtures import FixtureServer, StaticResolver, fixture_server
from playwright.async_api import Browser, Error

from grenslan import temp_directories
from grenslan.browser.worker import BrowserWorker, BrowserWorkerUnavailable, WorkerSettings
from grenslan.network.policy import NetworkPolicy

from browser_fixtures import (
    ATTEMPT,
    PROXY_LOGGER,
    HostedWorker,
    RefusalLog,
    as_test_user,
    live_browsers,
    navigation_error,
    page_outcome,
    refusal_log,
)
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = [pytest.mark.browser, pytest.mark.gate("R-G15")]

ALLOWED = "9.9.9.10"
PORT = 8443
ALLOWED_URL = f"https://allowed.test:{PORT}"
INTERNAL_PORTS = {"inference": 8000, "database": 5432}
SERVICE = Path("/run")
DOCKER_SOCKET = Path("/var/run/docker.sock")
LAB_SECONDS = 240.0
NAVIGATION_SECONDS = 3.0
FRAME_SECONDS = 5.0
HTML = [("Content-Type", "text/html; charset=utf-8")]
VARIANT_ENVIRONMENT = "GRENSLAN_SECCOMP_VARIANT"
NO_BROWSER_SANDBOX = "no-browser-sandbox"

POLICY = NetworkPolicy.from_scope(
    {
        "destinations": [{"scheme": "https", "host": "allowed.test", "port": PORT}],
        "public_web": False,
        "allow_outbound_http": False,
    },
    retrieval=True,
)


@dataclass
class Decoys:
    """The service-side files and sockets a worker must not see, under ``SERVICE``."""

    secret: Path
    value: str
    searxng: Path
    docker: Path
    workers: Path

    def paths(self) -> list[Path]:
        return [self.secret.parent, self.secret, self.searxng, self.docker]


@dataclass
class Lab:
    work: Path
    tls: TlsMaterial
    server: FixtureServer
    resolver: StaticResolver
    log: RefusalLog
    decoys: Decoys
    internal: dict[str, Sentinel]

    def worker(self, **overrides: Any) -> HostedWorker:
        settings = WorkerSettings(trust_anchors=(self.tls.ca_file,), **overrides)
        return HostedWorker(settings, POLICY, resolver=self.resolver)

    def page(self, path: str, body: str) -> str:
        """Serve ``body`` as HTML at ``path`` on the permitted server; returns its URL."""
        self.server.routes.responses[path] = (200, HTML, body.encode())
        return f"{ALLOWED_URL}{path}"


def _listening_unix_socket(path: Path) -> socket.socket:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(8)
    return listener


@contextmanager
def decoys() -> Iterator[Decoys]:
    """Create the decoys under ``SERVICE``, keep their sockets listening, and remove everything afterwards."""
    if not (SERVICE.is_dir() and os.access(SERVICE, os.W_OK)):
        pytest.skip(f"BLOCKED: {SERVICE} is not a writable directory for the decoy service layout")
    created: list[Path] = []
    with ExitStack() as stack:
        try:
            secret_directory = SERVICE / "secrets"
            secret_directory.mkdir(mode=0o700)
            created.append(secret_directory)
            value = secrets.token_hex(24)
            secret = secret_directory / "token"
            secret.write_text(value, encoding="ascii")
            searxng_directory = SERVICE / "searxng"
            searxng_directory.mkdir(mode=0o700)
            created.append(searxng_directory)
            searxng = searxng_directory / "searxng.sock"
            stack.enter_context(_listening_unix_socket(searxng))
            docker = SERVICE / "docker.sock"
            stack.enter_context(_listening_unix_socket(docker))
            created.append(docker)
            workers = SERVICE / "grenslan-workers"
            workers.mkdir(mode=0o700)
            created.append(workers)
            yield Decoys(secret, value, searxng, docker, workers)
        finally:
            stack.close()
            for path in reversed(created):
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)


def in_lab[T](scenario: Callable[[Lab], Coroutine[Any, Any, T]]) -> T:
    """Run ``scenario`` among the decoys, the internal listeners and a permitted HTTPS page, as the test's user."""
    uid, gid = os.getuid(), os.getgid()

    def body() -> T:
        as_test_user(uid, gid)
        with tempfile.TemporaryDirectory(prefix="grenslan-isolation-test-") as work, ExitStack() as stack:
            root = Path(work)
            tls = make_tls_material(root, hostnames=("allowed.test",), ip_addresses=())
            server = stack.enter_context(fixture_server(tls, host=ALLOWED, port=PORT))
            internal = {
                name: stack.enter_context(sentinel(["127.0.0.1"], port=port)) for name, port in INTERNAL_PORTS.items()
            }
            log = stack.enter_context(refusal_log())
            layout = stack.enter_context(decoys())
            lab = Lab(root, tls, server, StaticResolver({"allowed.test": [ALLOWED]}), log, layout, internal)
            return asyncio.run(scenario(lab))

    return run_in_namespace([ALLOWED], body, timeout=LAB_SECONDS)


def unix_connect(path: Path) -> str:
    """``connected``, or the errno name a connection to the Unix socket at ``path`` fails with."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        try:
            client.connect(str(path))
        except OSError as error:
            return errno.errorcode.get(error.errno or 0, str(error))
    return "connected"


PROBE = """
import errno, json, os, socket, stat, sys
request = json.loads(sys.argv[1])
def name(error):
    return errno.errorcode.get(error.errno, str(error.errno))
def path_state(path):
    try:
        mode = os.lstat(path).st_mode
    except OSError as error:
        return name(error)
    if stat.S_ISSOCK(mode):
        with socket.socket(socket.AF_UNIX) as client:
            try:
                client.connect(path)
                return "connected"
            except OSError as error:
                return "socket " + name(error)
    if stat.S_ISDIR(mode):
        return "directory"
    try:
        with open(path, "rb") as handle:
            handle.read(1)
        return "readable"
    except OSError as error:
        return "file " + name(error)
def tcp_state(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        try:
            client.connect(("127.0.0.1", port))
            return "connected"
        except OSError as error:
            return name(error)
sockets = []
for root, directories, files in os.walk("/"):
    if root == "/":
        directories[:] = [d for d in directories if d != "proc"]
    for entry in files:
        try:
            if stat.S_ISSOCK(os.lstat(os.path.join(root, entry)).st_mode):
                sockets.append(os.path.join(root, entry))
        except OSError:
            pass
print(json.dumps({
    "paths": {path: path_state(path) for path in request["paths"]},
    "ports": {str(port): tcp_state(port) for port in request["ports"]},
    "sockets": sorted(sockets),
}))
"""


async def confined_probe(lab: Lab, paths: list[Path], ports: list[int]) -> dict[str, Any]:
    """Run ``PROBE`` under the confinement a worker gets, its directory beside the running workers'."""
    probe = lab.worker(runtime_parent=lab.decoys.workers)
    probe.create_directory()
    try:
        command = [sys.executable, "-m", "grenslan.workers.confine", *probe.confinement_arguments()]
        request = json.dumps({"paths": [str(path) for path in paths], "ports": ports})
        completed = await asyncio.to_thread(
            subprocess.run,
            [*command, "--", sys.executable, "-c", PROBE, request],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        temp_directories.remove(probe.directory)
    assert completed.returncode == 0, completed.stderr
    result: dict[str, Any] = json.loads(completed.stdout.strip().splitlines()[-1])
    result["own_control"] = str(probe.directory / "control.sock")
    return result


def file_page(targets: list[str]) -> str:
    """A page that fetches each target and frames each one; ``window.results`` records the fetches."""
    calls = ", ".join(f"attempt('fetch {target}', () => fetch('{target}').then((r) => r.text()))" for target in targets)
    frames = "".join(f'<iframe src="{target}"></iframe>' for target in targets)
    script = f"<script>{ATTEMPT}window.done = Promise.all([{calls}]);</script>"
    return f"<!doctype html><title>files</title>{frames}{script}"


async def frames_of(browser: Browser, url: str) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Open ``url``; return what its fetches recorded and each frame's URL and content."""
    page = await browser.new_page()
    try:
        await page.goto(url)
        await page.evaluate("window.done || null")
        results = await page.evaluate("window.results || null")
        frames = []
        for frame in page.frames:
            # A frame that was refused its document never gets one, and reading it would wait forever.
            try:
                content = await asyncio.wait_for(frame.content(), FRAME_SECONDS)
            except TimeoutError:
                content = "no document"
            except Error as error:
                content = f"unreadable: {str(error).splitlines()[0]}"
            frames.append((frame.url, content))
        return results, frames
    finally:
        await page.close()


async def navigated_to(browser: Browser, url: str) -> tuple[str, str]:
    """Open ``url``, whose script navigates the page elsewhere; return the URL and content it ends on."""
    page = await browser.new_page()
    try:
        await page.goto(url)
        await asyncio.sleep(NAVIGATION_SECONDS)
        return page.url, await page.content()
    finally:
        await page.close()


@pytest.mark.gate("R-G11")
def test_page_cannot_read_local_files() -> None:
    """A page's fetch, iframe and navigation to file:///etc/passwd and to the service's secret all fail.

    A direct navigation to the secret fails with ERR_FILE_NOT_FOUND: the file
    does not exist in the worker's filesystem view, although the test process
    reads it. As a control, a file placed in the worker's own directory loads
    by the same kind of navigation.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        secret = lab.decoys.secret
        outside = {"secret": secret.read_text(encoding="ascii"), "passwd": Path("/etc/passwd").read_text()}
        targets = ["file:///etc/passwd", f"file://{secret}"]
        url = lab.page("/files.html", file_page(targets))
        worker = lab.worker()
        async with worker as browser:
            fetched, frames = await frames_of(browser, url)
            navigations = {}
            for number, target in enumerate(targets):
                script = f"<script>setTimeout(() => {{ location.href = '{target}'; }}, 100);</script>"
                page_url = lab.page(f"/navigate-{number}.html", f"<!doctype html><title>navigate</title>{script}")
                navigations[target] = (page_url, *(await navigated_to(browser, page_url)))
            # The worker directory itself is bound into the view; its tmp/ is a tmpfs only the browser sees.
            own = worker.directory / "own.txt"
            own.write_text("own file", encoding="ascii")
            own_error = await navigation_error(browser, f"file://{own}")
            secret_error = await navigation_error(browser, f"file://{secret}")
        return {
            "outside": outside,
            "fetched": fetched,
            "frames": frames,
            "navigations": navigations,
            "own_error": own_error,
            "secret_error": secret_error,
        }

    result = in_lab(scenario)
    secret_value = result["outside"]["secret"]
    assert len(secret_value) == 48
    assert "root:x:0:0" in result["outside"]["passwd"]
    assert len(result["fetched"]) == 2
    for target, seen in result["fetched"].items():
        assert str(seen).startswith("error: "), (target, seen)
    assert len(result["frames"]) == 3
    for frame_url, content in result["frames"]:
        assert not frame_url.startswith("file:"), frame_url
        assert secret_value not in content
        assert "root:x:0:0" not in content
    for target, (page_url, ended_url, content) in result["navigations"].items():
        assert ended_url == page_url, (target, ended_url)
        assert secret_value not in content
        assert "root:x:0:0" not in content
    assert result["own_error"] is None
    assert result["secret_error"] is not None
    assert "net::ERR_FILE_NOT_FOUND" in result["secret_error"]


@pytest.mark.gate("R-G11")
def test_browser_process_view_has_no_secrets_or_foreign_sockets() -> None:
    """Under a worker's confinement, no service secret, foreign socket, Docker socket or host identity exists.

    Beside a second, running worker, a probe run with the worker's own
    launcher options finds none of the secret directory and file, the
    SearXNG socket, the other worker's control and egress sockets,
    ``/var/run/docker.sock`` and ``/etc/hostname``, and no Unix socket
    anywhere in its view except its own control socket. From outside the
    confinement the test reads the secret and connects to every one of
    those sockets.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        other = lab.worker(runtime_parent=lab.decoys.workers)
        async with other:
            foreign = [other.directory / "control.sock", other.directory / "egress.sock"]
            sockets = [lab.decoys.searxng, DOCKER_SOCKET, *foreign]
            outside = {
                "secret": lab.decoys.secret.read_text(encoding="ascii") == lab.decoys.value,
                "hostname": bool(Path("/etc/hostname").read_text().strip()),
                "sockets": {str(path): unix_connect(path) for path in sockets},
            }
            paths = [*lab.decoys.paths(), *foreign, DOCKER_SOCKET, Path("/etc/hostname")]
            inside = await confined_probe(lab, paths, [])
        return {"outside": outside, "inside": inside, "paths": [str(path) for path in paths]}

    result = in_lab(scenario)
    outside, inside = result["outside"], result["inside"]
    assert outside["secret"] is True
    assert outside["hostname"] is True
    assert set(outside["sockets"].values()) == {"connected"}, outside["sockets"]
    assert len(outside["sockets"]) == 4
    assert inside["paths"] == dict.fromkeys(result["paths"], "ENOENT")
    assert inside["sockets"] == [inside["own_control"]]


@pytest.mark.gate("R-G11")
def test_a_worker_cannot_see_another_workers_downloads_staged_originals_or_the_artifact_store() -> None:
    """A confined worker finds no file another running worker downloaded, no staged original and no artifact file.

    Another application's worker keeps a download in its directory, and the
    service keeps a request's staged original and an artifact file beside the
    workers' root; from outside the confinement the test reads all three, and
    the probe finds none.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        other = lab.worker(runtime_parent=lab.decoys.workers)
        store = SERVICE / "grenslan-artifacts"
        store.mkdir(mode=0o700)
        staging = SERVICE / "grenslan-staging-0123456789abcdef"
        staging.mkdir(mode=0o700)
        try:
            async with other:
                download = other.directory / "downloads" / "report.pdf"
                download.parent.mkdir(exist_ok=True)
                download.write_bytes(b"%PDF-1.7 another application's download")
                artifact = store / "artifact.bin"
                artifact.write_bytes(b"retained artifact bytes")
                staged = staging / "original"
                staged.write_bytes(b"<html>a request's staged original</html>")
                paths = [download.parent, download, store, artifact, staging, staged]
                outside = {str(path): path.exists() for path in paths}
                inside = await confined_probe(lab, paths, [])
        finally:
            shutil.rmtree(store, ignore_errors=True)
            shutil.rmtree(staging, ignore_errors=True)
        return {"outside": outside, "inside": inside, "paths": [str(path) for path in paths]}

    result = in_lab(scenario)
    assert set(result["outside"].values()) == {True}
    assert result["inside"]["paths"] == dict.fromkeys(result["paths"], "ENOENT")


def test_internal_service_ports_are_unreachable_from_the_page_and_namespace() -> None:
    """The inference and database ports are refused by the proxy from a page and unreachable from the namespace.

    A page's fetch to each port fails and a navigation gets the egress
    proxy's 403, and the proxy logs both refusals; a probe under a worker's confinement gets ECONNREFUSED from the
    namespace's own loopback, where nothing listens. Each listener outside
    records the control connection from the test process and nothing else.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        for name, port in INTERNAL_PORTS.items():
            with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
                client.sendall(f"control {name}\n".encode())
        controls = {name: len(lab.internal[name].assert_contacted("127.0.0.1")) for name in INTERNAL_PORTS}
        calls = ", ".join(
            f"attempt('{name}', () => fetch('http://127.0.0.1:{port}/').then((r) => 'status ' + r.status))"
            for name, port in INTERNAL_PORTS.items()
        )
        url = lab.page(
            "/ports.html",
            f"<!doctype html><title>ports</title><script>{ATTEMPT}window.done = Promise.all([{calls}]);</script>",
        )
        async with lab.worker() as browser:
            outcome = await page_outcome(browser, url)
            navigations = {
                name: (await page_outcome(browser, f"http://127.0.0.1:{port}/"))["status"]
                for name, port in INTERNAL_PORTS.items()
            }
            await lab.log.wait_for("127.0.0.1")
            inside = await confined_probe(lab, [], list(INTERNAL_PORTS.values()))
        for listener in lab.internal.values():
            listener.assert_listening()
        return {
            "controls": controls,
            "fetched": outcome["results"],
            "navigations": navigations,
            "refused": sorted({(r.scheme, r.port) for r in lab.log.for_host("127.0.0.1")}),
            "inside": inside["ports"],
            "contacts": {name: len(lab.internal[name].contacts) for name in INTERNAL_PORTS},
        }

    result = in_lab(scenario)
    assert result["controls"] == {"inference": 1, "database": 1}
    assert result["fetched"] == {"inference": "error: Failed to fetch", "database": "error: Failed to fetch"}
    assert result["navigations"] == {"inference": 403, "database": 403}
    assert result["refused"] == [("http", 5432), ("http", 8000)]
    assert result["inside"] == {"8000": "ECONNREFUSED", "5432": "ECONNREFUSED"}
    assert result["contacts"] == {"inference": 1, "database": 1}


OUTSIDE_CLIENT = """
import json, socket, sys
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
    client.settimeout(10)
    client.connect(sys.argv[1])
    client.sendall(f"CONNECT {sys.argv[2]} HTTP/1.1\\r\\nHost: {sys.argv[2]}\\r\\n\\r\\n".encode())
    reply, ending = b"", "end of file"
    try:
        while chunk := client.recv(65536):
            reply += chunk
    except OSError as error:
        ending = type(error).__name__
print(json.dumps({"reply": reply.decode("latin-1"), "ending": ending}))
"""


class PeerRefusals(logging.Handler):
    """The browser proxy's refusals of a client outside the worker's PID namespace."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if "peer_pid=" in message:
            self.messages.append(message)


def test_a_process_outside_the_worker_cannot_use_its_egress_socket() -> None:
    """Another process of the service's user, like bundled SearXNG, is refused on a worker's egress socket.

    It connects to ``egress.sock`` and asks for the worker's permitted
    destination: the proxy closes the connection without an answer, logs the
    refusal with that process's PID, and the destination sees no request.
    The worker's own browser then loads the same destination through the
    same socket.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        refusals = PeerRefusals()
        logger = logging.getLogger(PROXY_LOGGER)
        logger.addHandler(refusals)
        try:
            worker = lab.worker()
            async with worker as browser:
                seen_before = len(lab.server.routes.seen)
                outside = await asyncio.to_thread(
                    subprocess.Popen,
                    [
                        sys.executable,
                        "-c",
                        OUTSIDE_CLIENT,
                        str(worker.directory / "egress.sock"),
                        f"allowed.test:{PORT}",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                stdout, stderr = await asyncio.to_thread(outside.communicate, timeout=60)
                assert outside.returncode == 0, stderr
                seen_after_outside = len(lab.server.routes.seen)
                outcome = await page_outcome(browser, lab.page("/own.html", "<!doctype html><title>own</title>"))
        finally:
            logger.removeHandler(refusals)
        return {
            "client": json.loads(stdout),
            "outside_pid": outside.pid,
            "own_namespace": os.readlink("/proc/self/ns/pid") != worker.pid_namespace,
            "requests_from_outside": seen_after_outside - seen_before,
            "refusals": refusals.messages,
            "worker_status": outcome["status"],
        }

    result = in_lab(scenario)
    # Closed without an answer, so no 200 and no tunnel; closing with the request unread may reset the connection.
    assert result["client"]["reply"] == ""
    assert result["client"]["ending"] in ("end of file", "ConnectionResetError")
    assert result["requests_from_outside"] == 0
    assert result["own_namespace"] is True
    assert any(
        f"peer_pid={result['outside_pid']}" in message and "not in the worker's PID namespace" in message
        for message in result["refusals"]
    ), result["refusals"]
    assert result["worker_status"] == 200


def test_container_runs_without_capabilities_or_new_privileges() -> None:
    """The service's container process holds no capability, cannot gain privileges and runs as user 10001."""
    fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    status = {name: fields[name].strip() for name in ("CapEff", "CapPrm", "CapBnd", "NoNewPrivs")}
    assert status == {
        "CapEff": "0000000000000000",
        "CapPrm": "0000000000000000",
        "CapBnd": "0000000000000000",
        "NoNewPrivs": "1",
    }
    assert fields["Uid"].split() == ["10001"] * 4
    assert os.getuid() == 10001


UNSHARE_USER = "import os; os.unshare(os.CLONE_NEWUSER)"


@pytest.mark.skipif(
    os.environ.get(VARIANT_ENVIRONMENT) != NO_BROWSER_SANDBOX,
    reason=f"runs only under the {NO_BROWSER_SANDBOX} seccomp profile, in scripts/browser-gates.sh",
)
def test_without_the_sandbox_rules_the_worker_fails_closed() -> None:
    """Under a seccomp profile without Chromium's sandbox rules, start fails at the sandbox and leaves no browser.

    The profile keeps the launcher's rules, so the launcher's own probe
    confines successfully while the user namespace Chromium's sandbox needs
    is refused. The worker must then fail to start, with the browser's own
    report that it has no usable sandbox rather than a confinement failure,
    and leave no browser or renderer process and no directory.
    """
    refused = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-c", UNSHARE_USER], capture_output=True, text=True, timeout=30, check=False
    )
    assert refused.returncode != 0
    assert "PermissionError" in refused.stderr, refused.stderr

    async def scenario(work: Path) -> dict[str, Any]:
        tls = make_tls_material(work, hostnames=("allowed.test",), ip_addresses=())
        settings = WorkerSettings(trust_anchors=(tls.ca_file,), startup_timeout_s=30)
        worker = BrowserWorker(settings, POLICY, resolver=StaticResolver({}))
        probe_arguments = worker.confinement_arguments()
        worker.create_directory()
        try:
            probe = subprocess.run(  # noqa: S603 - the worker's own launcher options
                [sys.executable, "-m", "grenslan.workers.confine", *probe_arguments, "--probe"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        finally:
            temp_directories.remove(worker.directory)
        failure: str | None = None
        try:
            await worker.start()
        except BrowserWorkerUnavailable as error:
            failure = str(error)
        else:
            await worker.stop()
        deadline = time.monotonic() + 10
        while (left := live_browsers()) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        return {
            "probe": (probe.returncode, probe.stderr),
            "failure": failure,
            "browsers_left": left,
            "directory_left": worker.directory.exists(),
        }

    with tempfile.TemporaryDirectory(prefix="grenslan-no-sandbox-test-") as work:
        result = asyncio.run(scenario(Path(work)))
    assert result["probe"] == (0, "")
    assert result["failure"] is not None, "the worker started without the sandbox rules"
    assert not result["failure"].startswith("confinement unavailable"), result["failure"]
    assert result["failure"].startswith("the browser could not be launched: "), result["failure"]
    assert "No usable sandbox!" in result["failure"], result["failure"]
    assert result["browsers_left"] == []
    assert result["directory_left"] is False
