"""The live challenge marker check (``scripts/challenge_markers_live.py``), without network or Docker."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import challenge_markers_live as live
import pytest
from challenge_markers_live import Observation, Target, exit_code, load_targets, resolve_user_agent, verdict
from challenge_render import fill_user_agent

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
    assert len(targets) == 7
    assert len({target.name for target in targets}) == 7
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
    template = resolve_user_agent("chrome-windows")
    assert template is not None
    filled = fill_user_agent(template, "HeadlessChrome/159.0.8154.6")
    assert "Chrome/159.0.8154.6" in filled
    assert "Headless" not in filled
    assert fill_user_agent("Literal/1.0", "HeadlessChrome/159.0.8154.6") == "Literal/1.0"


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
