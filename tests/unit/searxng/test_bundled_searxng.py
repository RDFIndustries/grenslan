"""Supervisor failure paths: bundled SearXNG fails closed (SEARXNG-EGRESS.md S1)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
from pathlib import Path

import pytest

from grenslan.network.backend import system_resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.searxng.bundled import BundledSearxng, BundledSettings, SearxngUnavailable

pytestmark = pytest.mark.gate("F-G06", "F-G17")

POLICY = NetworkPolicy.from_scope({"destinations": [], "public_web": False, "allow_outbound_http": False})


def settings(prefix: Path, runtime_parent: Path) -> BundledSettings:
    return BundledSettings(
        install_prefix=prefix, engines=("duckduckgo",), request_timeout=2.0, max_request_timeout=4.0, threads=4,
        startup_timeout=30.0, tunnel_connect_timeout=2.0, tunnel_idle_timeout=5.0, max_tunnels=4,
        runtime_parent=runtime_parent,
    )  # fmt: skip


def fake_install(prefix: Path) -> Path:
    (prefix / "venv" / "bin").mkdir(parents=True)
    (prefix / "venv" / "bin" / "granian").write_text("")
    (prefix / "src" / "searx").mkdir(parents=True)
    (prefix / "src" / "searx" / "webapp.py").write_text("")
    return prefix


async def test_a_missing_installation_is_unavailable(tmp_path: Path) -> None:
    (tmp_path / "run").mkdir()
    with pytest.raises(SearxngUnavailable, match="not installed"):
        await BundledSearxng(settings(tmp_path / "absent", tmp_path / "run"), POLICY, resolver=system_resolver).start()
    assert list((tmp_path / "run").iterdir()) == []


async def test_without_confinement_searxng_is_not_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "run").mkdir()
    started = tmp_path / "started"
    failing_probe = [sys.executable, "-c", "import sys; sys.stderr.write('confinement failed: refused'); sys.exit(70)"]
    monkeypatch.setattr(BundledSearxng, "_confine", lambda self, runtime, *extra: failing_probe)
    bundled = BundledSearxng(
        settings(fake_install(tmp_path / "install"), tmp_path / "run"), POLICY, resolver=system_resolver
    )
    expected = "cannot be confined on this host: confinement failed: refused"
    with pytest.raises(SearxngUnavailable, match=expected) as raised:
        await bundled.start()
    assert "seccomp profile" in str(raised.value)
    assert not started.exists()
    assert list((tmp_path / "run").iterdir()) == []


async def test_a_process_that_exits_during_startup_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "run").mkdir()

    def command(self: BundledSearxng, runtime: Path, *extra: str) -> list[str]:
        if "--probe" in extra:
            return [sys.executable, "-c", "pass"]
        return [sys.executable, "-c", "print('startup problem'); raise SystemExit(3)"]

    monkeypatch.setattr(BundledSearxng, "_confine", command)
    bundled = BundledSearxng(
        settings(fake_install(tmp_path / "install"), tmp_path / "run"), POLICY, resolver=system_resolver
    )
    with pytest.raises(SearxngUnavailable, match="status 3: startup problem"):
        await bundled.start()
    assert list((tmp_path / "run").iterdir()) == []


async def test_the_child_receives_only_a_minimal_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "run").mkdir()
    seen = tmp_path / "environment.json"
    monkeypatch.setenv("GRENSLAN_FIXTURE_SECRET", "must-not-reach-searxng")
    dump = f"import json, os; open({str(seen)!r}, 'w').write(json.dumps(dict(os.environ))); raise SystemExit(1)"

    def command(self: BundledSearxng, runtime: Path, *extra: str) -> list[str]:
        return [sys.executable, "-c", "pass" if "--probe" in extra else dump]

    monkeypatch.setattr(BundledSearxng, "_confine", command)
    with pytest.raises(SearxngUnavailable):
        await BundledSearxng(
            settings(fake_install(tmp_path / "install"), tmp_path / "run"), POLICY, resolver=system_resolver
        ).start()
    environment = json.loads(seen.read_text())
    environment.pop("LC_CTYPE", None)  # may be added by the interpreter itself
    assert sorted(environment) == ["HOME", "LANG", "PATH", "PYTHONDONTWRITEBYTECODE", "SEARXNG_SETTINGS_PATH", "TMPDIR"]
    # SearXNG's caches and other temporary files stay in the private runtime directory, removed on stop.
    runtime = Path(environment["SEARXNG_SETTINGS_PATH"]).parent
    assert environment["TMPDIR"] == environment["HOME"] == str(runtime)
    assert runtime.parent == tmp_path / "run"


@pytest.mark.parametrize("recorded", ["commit=0000000000000000000000000000000000000000\n", None])
@pytest.mark.gate("F-G19")
async def test_an_installation_of_another_build_is_refused(tmp_path: Path, recorded: str | None) -> None:
    (tmp_path / "run").mkdir()
    prefix = fake_install(tmp_path / "install")
    if recorded is not None:
        (prefix / "SOURCE").write_text(recorded)
    expected = dataclasses.replace(settings(prefix, tmp_path / "run"), expected_commit="df67eb6c" + "0" * 32)
    with pytest.raises(SearxngUnavailable, match="not the expected build"):
        await BundledSearxng(expected, POLICY, resolver=system_resolver).start()
    assert list((tmp_path / "run").iterdir()) == []


async def test_output_after_startup_is_discarded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SearXNG's diagnostics can contain query text, so nothing it writes once healthy is kept."""
    (tmp_path / "run").mkdir()
    ready = tmp_path / "ready"
    child = (
        "import pathlib, sys, time\n"
        "print('starting up', flush=True)\n"
        f"pathlib.Path({str(ready)!r}).touch()\n"
        "time.sleep(0.5)\n"
        "for _ in range(20):\n"
        "    print('query text: private research topic', flush=True)\n"
        "time.sleep(30)\n"
    )

    def command(self: BundledSearxng, runtime: Path, *extra: str) -> list[str]:
        return [sys.executable, "-c", "pass" if "--probe" in extra else child]

    async def healthy(self: BundledSearxng) -> bool:
        return ready.exists()

    monkeypatch.setattr(BundledSearxng, "_confine", command)
    monkeypatch.setattr(BundledSearxng, "healthy", healthy)
    bundled = BundledSearxng(
        settings(fake_install(tmp_path / "install"), tmp_path / "run"), POLICY, resolver=system_resolver
    )
    await bundled.start()
    try:
        await asyncio.sleep(1.5)
        assert bytes(bundled._startup_output) == b""
    finally:
        await bundled.stop()
    assert list((tmp_path / "run").iterdir()) == []


async def test_a_start_after_an_earlier_one_replaces_its_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An instance is initialized again after its process died, or while a process it left is still running."""
    (tmp_path / "run").mkdir()

    def command(self: BundledSearxng, runtime: Path, *extra: str) -> list[str]:
        return [sys.executable, "-c", "pass" if "--probe" in extra else "import time; time.sleep(60)"]

    async def healthy(self: BundledSearxng) -> bool:
        return self._process is not None and self._process.returncode is None

    monkeypatch.setattr(BundledSearxng, "_confine", command)
    monkeypatch.setattr(BundledSearxng, "healthy", healthy)
    bundled = BundledSearxng(
        settings(fake_install(tmp_path / "install"), tmp_path / "run"), POLICY, resolver=system_resolver
    )
    await bundled.start()
    try:
        first = bundled._process
        assert first is not None
        first.kill()
        await first.wait()
        assert not await bundled.healthy()
        await bundled.start()
        second = bundled._process
        assert second is not None
        assert second is not first
        assert await bundled.healthy()
        await bundled.start()
        assert second.returncode is not None
        assert await bundled.healthy()
        assert len([path for path in (tmp_path / "run").iterdir() if path.is_dir()]) == 1
    finally:
        await bundled.stop()
    assert list((tmp_path / "run").iterdir()) == []


# A stand-in for SearXNG that answers /healthz and /config on the runtime socket.
STAND_IN = """
import http.server, json, os, socketserver, sys
engines = json.loads(sys.argv[2])

class Handler(http.server.BaseHTTPRequestHandler):
    def address_string(self):
        return "local"

    def do_GET(self):
        if self.path == "/healthz":
            body = b"OK"
        elif self.path == "/config" and engines is not None:
            body = json.dumps({"engines": [{"name": name, "enabled": True} for name in engines]}).encode()
        else:
            body = b"<html>not json</html>"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

Server(sys.argv[1], Handler).serve_forever()
"""


def stand_in(monkeypatch: pytest.MonkeyPatch, engines: list[str] | None) -> None:
    def command(self: BundledSearxng, runtime: Path, *extra: str) -> list[str]:
        if "--probe" in extra:
            return [sys.executable, "-c", "pass"]
        return [sys.executable, "-c", STAND_IN, str(runtime / "searxng.sock"), json.dumps(engines)]

    monkeypatch.setattr(BundledSearxng, "_confine", command)


async def test_the_loaded_engines_are_read_from_the_instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "run").mkdir()
    stand_in(monkeypatch, ["duckduckgo", "brave"])
    bundled = BundledSearxng(
        settings(fake_install(tmp_path / "install"), tmp_path / "run"), POLICY, resolver=system_resolver
    )
    await bundled.start()
    try:
        assert await bundled.loaded_engines() == frozenset({"duckduckgo", "brave"})
    finally:
        await bundled.stop()


async def test_an_unreadable_engine_list_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "run").mkdir()
    stand_in(monkeypatch, None)
    bundled = BundledSearxng(
        settings(fake_install(tmp_path / "install"), tmp_path / "run"), POLICY, resolver=system_resolver
    )
    await bundled.start()
    try:
        with pytest.raises(SearxngUnavailable, match="loaded engines"):
            await bundled.loaded_engines()
    finally:
        await bundled.stop()


@pytest.mark.parametrize("contact", ["mailto:operations@example.org", None])
async def test_the_generated_settings_carry_only_the_configured_contact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, contact: str | None
) -> None:
    (tmp_path / "run").mkdir()
    stand_in(monkeypatch, ["duckduckgo"])
    configured = dataclasses.replace(
        settings(fake_install(tmp_path / "install"), tmp_path / "run"), contact_url=contact
    )
    bundled = BundledSearxng(configured, POLICY, resolver=system_resolver)
    await bundled.start()
    try:
        general = json.loads((bundled.socket_path.parent / "settings.yml").read_text())["general"]
    finally:
        await bundled.stop()
    assert general.get("contact_url") == contact
