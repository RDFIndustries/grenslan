"""The live challenge marker check (``scripts/challenge_markers_live.py``), without network or Docker."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import subprocess
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

import challenge_markers_live as live
import challenge_render
import pytest
from challenge_markers_live import Observation, Target, exit_code, load_targets, resolve_user_agent, verdict
from challenge_render import fill_user_agent

from grenslan.providers import contract as pc
from grenslan.retrieval.staging import RequestStaging

REPO = Path(__file__).resolve().parents[2]
SENTINEL = b"BODY-SENTINEL-7f3a"


def _target(kind: str = "challenge", expected: dict[str, tuple[str, ...]] | None = None) -> Target:
    return Target("t", "https://t.example/", "vendor", kind, expected or {}, None)


def _seen(
    route: str, status: int | None, *found: str, error: str | None = None, blocked: str | None = None
) -> Observation:
    return Observation("t", route, status, tuple(found), error, blocked)


def test_loads_the_committed_targets() -> None:
    targets = load_targets(REPO / "scripts" / "challenge-targets.toml")
    assert len(targets) == 9
    assert len({target.name for target in targets}) == 9
    for target in targets:
        assert set(target.expected) <= set(live.ROUTES)
        assert target.kind in ("challenge", "ordinary")
        assert target.url.startswith("https://")


def test_verdicts() -> None:
    px = _target(expected={"browser-dom": ("perimeterx.captcha", "perimeterx.header")})
    assert verdict(px, _seen("browser-dom", 403, "perimeterx.captcha", "perimeterx.header")) == "match"
    assert verdict(px, _seen("browser-dom", 403, "perimeterx.header")) == "missed"
    assert verdict(px, _seen("browser-dom", 403)) == "missed"
    assert verdict(px, _seen("browser-dom", 200)) == "not challenged"
    assert verdict(_target("ordinary"), _seen("http", 200, "cloudflare.header")) == "unexpected"
    assert verdict(_target("ordinary"), _seen("http", 200)) == "match"
    assert verdict(px, _seen("browser-dom", None, error="ConnectError")) == "failed"
    assert verdict(px, _seen("browser-dom", None, blocked="no sandbox")) == "blocked"


def test_exit_code() -> None:
    assert exit_code(["match", "not challenged"]) == 0
    for bad in ("missed", "unexpected", "failed", "blocked"):
        assert exit_code(["match", bad]) == 1


def test_presets() -> None:
    chrome = resolve_user_agent("chrome-linux")
    assert chrome is not None
    assert "{chrome_version}" in chrome
    assert "Headless" not in chrome
    assert resolve_user_agent("engine-default") is None
    assert resolve_user_agent("Mozilla/5.0 Custom/1.0") == "Mozilla/5.0 Custom/1.0"
    with pytest.raises(SystemExit):
        resolve_user_agent("chrome-linx")
    for name in live.PRESETS:
        assert resolve_user_agent(name)


def test_the_renderer_fills_the_engine_version() -> None:
    template = resolve_user_agent("chrome-linux")
    assert template is not None
    filled = fill_user_agent(template, "159.0.0.0")
    assert "Chrome/159.0.0.0" in filled
    assert "Headless" not in filled
    assert fill_user_agent("Literal/1.0", "159.0.0.0") == "Literal/1.0"


def test_capture_inside_the_repository_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def called(*args: object, **kwargs: object) -> list[Observation]:
        calls.append("fetch")
        return []

    monkeypatch.setattr(live, "fetch_direct", called)
    monkeypatch.setattr(live, "render_browser", called)
    link = tmp_path / "into-repo"
    link.symlink_to(REPO / "tests")
    for inside in (REPO / "tests" / "captures", link / "captures"):
        with pytest.raises(SystemExit):
            live.main(["--capture", str(inside)])
    assert calls == []


def test_a_blocked_browser_route_reports_and_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def direct(targets: list[Target]) -> list[Observation]:
        return [Observation(t.name, "http", 200, (), None, None) for t in targets]

    def browser(targets: list[Target], **options: object) -> list[Observation]:
        reason = "the browser sandbox could not be confirmed"
        return [Observation(t.name, r, None, (), None, reason) for t in targets for r in live.BROWSER_ROUTES]

    monkeypatch.setattr(live, "fetch_direct", direct)
    monkeypatch.setattr(live, "render_browser", browser)
    status = live.main(["--target", "perimeterx-zillow", "--route", "both"])
    out = capsys.readouterr().out
    assert status == 1
    assert "blocked" in out
    assert "not challenged" in out


def test_raw_bodies_are_never_printed(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def direct(targets: list[Target]) -> list[Observation]:
        return [Observation(t.name, "http", 403, (), None, None, body=SENTINEL) for t in targets]

    monkeypatch.setattr(live, "fetch_direct", direct)
    live.main(["--target", "datadome-leboncoin", "--route", "http"])
    assert SENTINEL.decode() not in capsys.readouterr().out


def test_the_browser_runs_under_the_gate_lockdown(tmp_path: Path) -> None:
    command = live.docker_command(tmp_path, ["a=https://a.example/"], user_agent=None, settle_ms=8000)
    joined = " ".join(command)
    for flag in ("--read-only", "--cap-drop ALL", "no-new-privileges", "--user 10001:10001", "seccomp="):
        assert flag in joined
    assert "--privileged" not in joined
    assert "--no-sandbox" not in joined
    assert "--signal-header x-px-blocked" in joined
    assert "--signal-header cf-mitigated" in joined


def test_a_reused_capture_directory_never_replays_an_earlier_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = tmp_path / "browser"
    earlier.mkdir()
    (earlier / "sandbox.json").write_text('{"confirmed": true, "problems": []}')
    facts = {"url": "u", "final_url": "u", "status": 403, "content_type": "text/html", "error": None}
    facts.update(signal_headers=[["x-px-blocked", "1"]], user_agent="ua")
    (earlier / "t.json").write_text(json.dumps(facts))
    (earlier / "t.doc.html").write_text("<p></p>")
    (earlier / "t.dom.html").write_text('<div id="px-captcha"></div>')

    def docker_fails(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if "inspect" in command:
            return subprocess.CompletedProcess(command, 0, b"", b"")
        return subprocess.CompletedProcess(command, 125, b"", b"docker: error response from daemon\n")

    monkeypatch.setattr("challenge_markers_live.shutil.which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr("challenge_markers_live.subprocess.run", docker_fails)
    target = Target(
        "t", "https://t.example/", "perimeterx", "challenge", {"browser-dom": ("perimeterx.captcha",)}, None, True
    )
    rows = live.render_browser([target], user_agent=None, label="engine-default", settle_ms=10, out=earlier)
    assert [row.route for row in rows] == list(live.BROWSER_ROUTES)
    for row in rows:
        assert verdict(target, row) == "blocked"
        assert row.blocked is not None
        assert "error response from daemon" in row.blocked


def _write_targets(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


_HEAD = '[[target]]\nname = "a"\nurl = "https://a.example/"\nvendor = "v"\n'


@pytest.mark.parametrize(
    "body",
    [
        _HEAD + 'kind = "challenge"\n',
        _HEAD + 'kind = "challenge"\nbrowser = true\n[target.expected]\nhttp = ["x.y"]\nbrowser-document = ["x.y"]\n',
        _HEAD + 'kind = "challenge"\n[target.expected]\nhttp = ["x.y"]\nbrowser-dom = ["x.y"]\n',
        _HEAD + 'kind = "ordinary"\n[target.expected]\nhttp = ["x.y"]\n',
    ],
    ids=["challenge-without-expected", "browser-route-missing", "browser-route-not-run", "ordinary-with-expected"],
)
def test_expected_markers_must_match_the_routes_run(tmp_path: Path, body: str) -> None:
    with pytest.raises(SystemExit):
        load_targets(_write_targets(tmp_path / "targets.toml", body))


def _docker(
    responses: dict[str, subprocess.CompletedProcess[bytes] | Exception], calls: list[list[str]]
) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        reply = responses.get(command[1], subprocess.CompletedProcess(command, 0, b"", b""))
        if isinstance(reply, Exception):
            raise reply
        return reply

    return run


_BROWSER_TARGET = Target("t", "https://t.example/", "perimeterx", "challenge", {}, None, True)


def test_a_hung_renderer_is_stopped_and_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    hung = subprocess.TimeoutExpired(["docker", "run"], 1)
    monkeypatch.setattr("challenge_markers_live.shutil.which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr("challenge_markers_live.subprocess.run", _docker({"run": hung}, calls))
    rows = live.render_browser([_BROWSER_TARGET], user_agent=None, label="engine-default", settle_ms=10, out=None)
    assert all(row.blocked is not None and "timed out" in row.blocked for row in rows)
    run = next(command for command in calls if command[1] == "run")
    name = run[run.index("--name") + 1]
    assert ["/usr/bin/docker", "kill", name] in [command[:3] for command in calls]


def test_the_renderer_time_limit_grows_with_the_targets() -> None:
    one = live.render_seconds(1, settle_ms=8000)
    assert one > live.NAVIGATION_SECONDS + 8
    assert live.render_seconds(3, settle_ms=8000) > 2 * one - live.STARTUP_SECONDS


def test_an_unreachable_docker_daemon_is_not_reported_as_a_missing_image(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    down = subprocess.CompletedProcess(
        ["docker"], 1, b"", b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock.\n"
    )
    monkeypatch.setattr("challenge_markers_live.shutil.which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr("challenge_markers_live.subprocess.run", _docker({"image": down}, calls))
    rows = live.render_browser([_BROWSER_TARGET], user_agent=None, label="engine-default", settle_ms=10, out=None)
    for row in rows:
        assert row.blocked is not None
        assert "Cannot connect to the Docker daemon" in row.blocked
        assert "not found" not in row.blocked


def test_the_render_directory_is_not_world_writable(monkeypatch: pytest.MonkeyPatch) -> None:
    modes: list[int] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if command[1] == "run":
            mount = next(part for part in command if part.endswith(":/out"))
            modes.append(Path(mount.removesuffix(":/out")).stat().st_mode)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr("challenge_markers_live.shutil.which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr("challenge_markers_live.subprocess.run", run)
    live.render_browser([_BROWSER_TARGET], user_agent=None, label="engine-default", settle_ms=10, out=None)
    assert modes
    assert modes[0] & 0o007 == 0


def test_the_container_writes_through_the_callers_group(tmp_path: Path) -> None:
    command = live.docker_command(tmp_path, ["a=https://a.example/"], user_agent=None, settle_ms=10)
    assert command[command.index("--group-add") + 1] == str(os.getgid())


class _Provider:
    """A browser provider whose page answered 403 with a PerimeterX signal header."""

    def __init__(self, staging: RequestStaging) -> None:
        self.staging = staging
        self.closed: list[str] = []

    def profile_selection(self, requested: str | None) -> pc.BrowserProfile:
        return pc.BrowserProfile("live", "chromium", (1280, 800))

    async def create_session(self, request: object, context: object) -> pc.ProviderResult[pc.BrowserSession]:
        return pc.ProviderResult("completed", pc.BrowserSession("s1", "open", "live"))

    def _page(self) -> pc.BrowserPage:
        return pc.BrowserPage(
            "s1", "p1", "https://t.example/", "2026-12-19T00:00:00.000Z", True,
            http_status=403, signal_headers=(("x-px-blocked", "1"),),
        )  # fmt: skip

    async def navigate(self, request: object, context: object) -> pc.ProviderResult[pc.BrowserPage]:
        return pc.ProviderResult("completed", self._page())

    async def observe(self, request: object, context: object) -> pc.ProviderResult[pc.Observation]:
        async def dom() -> AsyncIterator[bytes]:
            yield b"<div id='px-captcha'></div>"

        staged = await self.staging.stage(dom(), "text/html")
        return pc.ProviderResult(
            "completed", pc.Observation(self._page(), staged=(pc.BrowserRepresentation("html", staged),))
        )

    async def close_session(self, session: str, context: object) -> None:
        self.closed.append(session)


class _Providers:
    def __init__(self, provider: _Provider) -> None:
        self._provider = provider

    def provider(self, provider_id: str) -> _Provider:
        return self._provider

    def limits(self, provider_id: str) -> dict[str, int]:
        return {field.name: 1 for field in dataclasses.fields(pc.Limits)}


def test_the_renderer_reports_the_providers_signal_headers_and_dom(tmp_path: Path) -> None:
    options = argparse.Namespace(out=tmp_path, settle_ms=0, user_agent=None, signal_headers=["x-px-blocked"])

    async def render() -> list[str]:
        async with RequestStaging(max_temp_bytes=1_000_000, root=tmp_path / "staging") as staging:
            provider = _Provider(staging)
            await challenge_render._render(cast(Any, _Providers(provider)), "t", "https://t.example/", options, staging)
            return provider.closed

    (tmp_path / "staging").mkdir()
    assert asyncio.run(render()) == ["s1"]
    facts = json.loads((tmp_path / "t.json").read_text())
    assert facts["signal_headers"] == [["x-px-blocked", "1"]]
    assert facts["status"] == 403
    assert facts["error"] is None
    target = Target(
        "t",
        "https://t.example/",
        "perimeterx",
        "challenge",
        {"browser-document": ("perimeterx.header",), "browser-dom": ("perimeterx.captcha", "perimeterx.header")},
        None,
        True,
    )
    rows = live._read_render(tmp_path, target, "engine-default")
    assert rows[0].found == ("perimeterx.header",)
    assert rows[1].found == ("perimeterx.captcha", "perimeterx.header")


def test_help_warns_about_non_chromium_presets(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        live.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "Chromium" in out
    assert "approximate" in out
