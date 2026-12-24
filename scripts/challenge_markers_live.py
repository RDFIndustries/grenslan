"""Check the challenge markers against live, maintainer-approved pages.

Each target in ``scripts/challenge-targets.toml`` is requested at most once per
route, never retried:

- the direct HTTP(S) route, in this process, through Grenslan's
  ``DirectHttpProvider`` under a public-web retrieval scope, sending Grenslan's
  own user agent;
- the browser route (targets with ``browser = true``), through
  ``scripts/challenge_render.py`` in the ``grenslan:browser-test`` image, with
  the browser gates' confinement (``scripts/browser-gates.sh``) except that
  the network is allowed. Grenslan's browser provider, configured from
  ``examples/providers.yaml``, renders the page in its confined worker with
  Chromium's sandbox, which it confirms before any page is loaded, and its
  egress proxy refuses private destinations. The browser route reports the
  signal headers of the page's own document response (``browser-document``)
  and the DOM after a settle time (``browser-dom``).

The report is one row per target and route: status, expected markers, markers
found, and a verdict (``match``, ``missed``, ``not challenged``, ``unexpected``,
``failed`` or ``blocked``). The exit status is 0 only when every row is
``match`` or ``not challenged``. Page bodies are never printed.

``--capture DIR`` (outside the repository) also writes each raw page and, where
``scripts/challenge_fixtures.py`` accepts it, a stripped fixture pair for the
maintainer to review before anything is committed.

This is a maintainer tool. It is not run by CI or ``scripts/check.sh``, and it
adds no capability to the service.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import anyio
from challenge_fixtures import READ_LIMIT, FixtureRefused, make_fixture, write_fixture

from grenslan.network.backend import system_resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import Limits, ProviderExecutionContext, RetrievalRequest
from grenslan.retrieval.challenges import (
    CHALLENGE_SIGNAL_HEADERS,
    body_may_hold_markers,
    detect_challenge,
    signal_header_values,
)
from grenslan.retrieval.http import DirectHttpProvider
from grenslan.retrieval.staging import RequestStaging
from grenslan.service.execution import LEDGER, InvocationBudget

REPO = Path(__file__).resolve().parents[1]
TARGETS = REPO / "scripts" / "challenge-targets.toml"
IMAGE = "grenslan:browser-test"
ROUTES = ("http", "browser-document", "browser-dom")
BROWSER_ROUTES = ("browser-document", "browser-dom")
VERDICTS_PASSING = frozenset({"match", "not challenged"})
DIRECT_SECONDS = 30.0
# The renderer's time limit: the container's start and the browser's launch, then for each target its navigation
# (``challenge_render.NAVIGATION_TIMEOUT_MS``), its settle time and a margin for writing the results.
STARTUP_SECONDS = 60.0
NAVIGATION_SECONDS = 30.0
TARGET_MARGIN_SECONDS = 15.0
# The renderer's exit status when the browser sandbox could not be confirmed (``challenge_render.py``).
SANDBOX_UNCONFIRMED = 3
MIB = 1024 * 1024

# ``{chrome_version}`` is replaced inside the container by the pinned engine's version. Taken 2026-12-09; the
# Firefox and Safari versions are approximate and should be refreshed from a current browser before relying on them.
# A non-Chromium user agent on the Chromium engine is an inconsistency some vendors detect.
PRESETS: dict[str, str] = {
    "chrome-linux": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{chrome_version} Safari/537.36"
    ),
    "chrome-windows": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/{chrome_version} Safari/537.36"
    ),
    "chrome-macos": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/{chrome_version} Safari/537.36"
    ),
    "edge-windows": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/{chrome_version} Safari/537.36 Edg/{chrome_version}"
    ),
    "firefox-linux": "Mozilla/5.0 (X11; Linux x86_64; rv:158.0) Gecko/20100101 Firefox/158.0",
    "firefox-windows": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:158.0) Gecko/20100101 Firefox/158.0",
    "safari-macos": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/27.1 Safari/605.1.15"
    ),
}
ENGINE_DEFAULT = "engine-default"


@dataclass(frozen=True)
class Target:
    name: str
    url: str
    vendor: str
    kind: str
    expected: dict[str, tuple[str, ...]]
    user_agent: str | None
    browser: bool = False


@dataclass(frozen=True)
class Observation:
    target: str
    route: str
    status: int | None
    found: tuple[str, ...]
    error: str | None
    blocked: str | None
    body: bytes | None = field(default=None, repr=False)
    content_type: str | None = None
    signal_headers: tuple[tuple[str, str], ...] = ()
    user_agent: str = "grenslan"


def load_targets(path: Path) -> list[Target]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    targets = []
    for entry in data["target"]:
        expected = {route: tuple(markers) for route, markers in entry.get("expected", {}).items()}
        unknown = set(expected) - set(ROUTES)
        if unknown or entry["kind"] not in ("challenge", "ordinary"):
            raise SystemExit(f"{path}: target {entry['name']!r} has an unknown route or kind")
        # A challenge target names the markers of every route it runs, and of no other; an ordinary one names none.
        browser = bool(entry.get("browser", False))
        runs = {"http", *BROWSER_ROUTES} if browser else {"http"}
        wanted = runs if entry["kind"] == "challenge" else set()
        if set(expected) != wanted or not all(expected.values()):
            raise SystemExit(
                f"{path}: target {entry['name']!r} must name expected markers for exactly {sorted(wanted)}"
            )
        targets.append(
            Target(
                entry["name"],
                entry["url"],
                entry["vendor"],
                entry["kind"],
                expected,
                entry.get("user_agent"),
                browser,
            )
        )
    return targets


def resolve_user_agent(value: str) -> str | None:
    """The user agent for ``value``: a preset name, ``engine-default`` (None) or a literal user agent string."""
    if value == ENGINE_DEFAULT:
        return None
    if value in PRESETS:
        return PRESETS[value]
    if "/" in value:
        return value
    raise SystemExit(f"unknown user agent preset {value!r}; presets: {', '.join([ENGINE_DEFAULT, *PRESETS])}")


def verdict(target: Target, seen: Observation) -> str:
    if seen.blocked is not None:
        return "blocked"
    if seen.error is not None:
        return "failed"
    if target.kind == "ordinary":
        return "unexpected" if seen.found else "match"
    expected = set(target.expected.get(seen.route, ()))
    if expected <= set(seen.found):
        return "match"
    if not seen.found and seen.status is not None and 200 <= seen.status < 300:
        return "not challenged"
    return "missed"


def exit_code(verdicts: Iterable[str]) -> int:
    return 0 if all(found in VERDICTS_PASSING for found in verdicts) else 1


def refuse_inside(path: Path, repo: Path = REPO) -> None:
    if path.resolve().is_relative_to(repo.resolve()):
        raise SystemExit(f"--capture must be outside the repository: {path}")


def _markers(headers: dict[str, str], body: bytes | None, content_type: str | None) -> tuple[str, ...]:
    shown = body if body is not None and body_may_hold_markers(content_type) else None
    return detect_challenge(headers, shown, limit=READ_LIMIT)


class _Never:
    """A cancellation that is never requested."""

    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await anyio.sleep_forever()


def _limits() -> Limits:
    return Limits(
        max_input_bytes=64 * MIB,
        max_download_bytes=64 * MIB,
        max_output_bytes=MIB,
        max_temp_bytes=128 * MIB,
        max_memory_bytes=256 * MIB,
        max_cpu_ms=10_000,
        max_pixels=100_000_000,
        max_expansion_bytes=64 * MIB,
        max_recursion=8,
        max_items=100,
        max_redirects=5,
        max_retries=0,
    )


async def _direct_one(provider: DirectHttpProvider, target: Target) -> Observation:
    with tempfile.TemporaryDirectory(prefix="grenslan-challenge-") as root:
        async with RequestStaging(max_temp_bytes=128 * MIB, root=Path(root)) as staging:
            handle = LEDGER.open(
                InvocationBudget(deadline=time.monotonic() + DIRECT_SECONDS, download_bytes=64 * MIB, output_bytes=1)
            )
            try:
                context = ProviderExecutionContext(
                    request_id="challenge-check",
                    operation_id=None,
                    provider_id="direct",
                    deadline_monotonic=time.monotonic() + DIRECT_SECONDS,
                    limits=_limits(),
                    budget_handle=handle,
                    resource_scope=(),
                    resources=staging,
                    cancellation=_Never(),
                    network_scope_id="retrieval_sources",
                    disclosure_scope_id="retrieval_requests",
                )
                request = RetrievalRequest(url=target.url, freshness="default", inspect_refused_bytes=READ_LIMIT)
                result = await provider.retrieve(request, context)
            finally:
                LEDGER.close(handle)
            staged = sorted(Path(root).rglob("original-*"))
            body = staged[0].read_bytes() if staged else None
    value = result.value
    if value is None:
        message = result.issues[0].code if result.issues else result.outcome
        return Observation(target.name, "http", None, (), str(message), None)
    body = body if body is not None else value.inspection_prefix
    reported = {name: item for name, item in value.safe_metadata if isinstance(item, str)}
    signal = tuple(
        sorted(
            (header, reported[key])
            for header in CHALLENGE_SIGNAL_HEADERS
            if (key := header.replace("-", "_")) in reported
        )
    )
    content_type = value.reported_media_type
    found = _markers(dict(signal), body, content_type)
    return Observation(target.name, "http", value.http_status, found, None, None, body, content_type, signal)


def fetch_direct(targets: list[Target]) -> list[Observation]:
    """One request per target over the direct HTTP(S) route."""
    policy = NetworkPolicy.from_scope(
        {"destinations": [], "public_web": True, "allow_outbound_http": False}, retrieval=True
    )

    async def run() -> list[Observation]:
        provider = DirectHttpProvider(policy, resolver=system_resolver)
        return [await _direct_one(provider, target) for target in targets]

    return anyio.run(run)


def render_seconds(count: int, *, settle_ms: int) -> float:
    """How long the renderer may take for ``count`` targets before it is stopped."""
    return STARTUP_SECONDS + count * (NAVIGATION_SECONDS + settle_ms / 1000 + TARGET_MARGIN_SECONDS)


def docker_command(
    out: Path,
    targets: Sequence[str],
    *,
    user_agent: str | None,
    settle_ms: int,
    docker: str = "docker",
    name: str | None = None,
) -> list[str]:
    """The confined renderer's ``docker run``: the browser gates' lockdown, with the network allowed.

    The container user also joins the caller's group, so ``out`` needs no write access for anyone else.
    """
    command = [
        docker, "run", "--rm", *(["--name", name] if name else []), "--network", "bridge", "--read-only",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g", "--shm-size=256m",  # noqa: S108 - a tmpfs inside the container
        "--tmpfs", "/run:rw,nosuid,nodev,size=16m,mode=1777", "-e", "HOME=/run",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "10001:10001", "--group-add", str(os.getgid()),
        "--security-opt", f"seccomp={REPO / 'docker' / 'seccomp.json'}",
        "-v", f"{REPO / 'scripts'}:/s:ro", "-v", f"{REPO / 'examples'}:/e:ro", "-v", f"{out}:/out",
        IMAGE, "/opt/grenslan/venv/bin/python", "-I", "/s/challenge_render.py",
        "--out", "/out", "--settle-ms", str(settle_ms),
    ]  # fmt: skip
    for header in sorted(CHALLENGE_SIGNAL_HEADERS):
        command += ["--signal-header", header]
    if user_agent is not None:
        command += ["--user-agent", user_agent]
    return [*command, *targets]


def _blocked(targets: list[Target], reason: str) -> list[Observation]:
    return [Observation(target.name, route, None, (), None, reason) for target in targets for route in BROWSER_ROUTES]


def render_browser(
    targets: list[Target], *, user_agent: str | None, label: str, settle_ms: int, out: Path | None
) -> list[Observation]:
    """One render per target in the confined browser; ``out``, when given, receives a copy of this run's files."""
    if not targets:
        return []
    docker = shutil.which("docker")
    if docker is None:
        return _blocked(targets, "docker is not installed")
    inspected = subprocess.run([docker, "image", "inspect", IMAGE], capture_output=True, check=False)  # noqa: S603
    if inspected.returncode != 0:
        message = _last_line(inspected.stderr)
        if "no such image" in message.lower():
            return _blocked(targets, f"image {IMAGE} not found; build it with scripts/browser-gates.sh")
        return _blocked(targets, f"docker could not inspect {IMAGE}: {message}")
    # Every run renders into a directory of its own, so files from an earlier run can never be read as this one's.
    # The container writes as uid 10001 through the caller's group (``docker_command``).
    directory = Path(tempfile.mkdtemp(prefix="grenslan-challenge-render-"))
    os.chmod(directory, 0o770)  # noqa: S103 - owner and group only; the container joins the group
    container = f"grenslan-challenge-{uuid.uuid4().hex[:12]}"
    limit = render_seconds(len(targets), settle_ms=settle_ms)
    try:
        names = [f"{target.name}={target.url}" for target in targets]
        command = docker_command(
            directory, names, user_agent=user_agent, settle_ms=settle_ms, docker=docker, name=container
        )
        try:
            finished = subprocess.run(  # noqa: S603 - a fixed command; targets come from the committed target list
                command, capture_output=True, check=False, timeout=limit
            )
        except subprocess.TimeoutExpired:
            # Stopping the client leaves the container running, so it is killed by name.
            subprocess.run([docker, "kill", container], capture_output=True, check=False)  # noqa: S603
            return _blocked(targets, f"the renderer timed out after {limit:.0f} s and was stopped")
        if finished.returncode not in (0, SANDBOX_UNCONFIRMED):
            message = _last_line(finished.stderr)
            return _blocked(targets, f"the renderer exited with status {finished.returncode}: {message}")
        sandbox_file = directory / "sandbox.json"
        if not sandbox_file.exists():
            return _blocked(targets, "the renderer did not start")
        sandbox = json.loads(sandbox_file.read_text(encoding="utf-8"))
        if not sandbox["confirmed"]:
            return _blocked(targets, "the browser sandbox could not be confirmed: " + "; ".join(sandbox["problems"]))
        return [seen for target in targets for seen in _read_render(directory, target, label)]
    finally:
        if out is not None:
            shutil.copytree(directory, out, dirs_exist_ok=True)
        shutil.rmtree(directory, ignore_errors=True)


def _last_line(stderr: bytes) -> str:
    lines = stderr.decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else "no message"


def _read_render(directory: Path, target: Target, label: str) -> list[Observation]:
    facts_file = directory / f"{target.name}.json"
    if not facts_file.exists():
        return [Observation(target.name, route, None, (), "no result", None) for route in BROWSER_ROUTES]
    facts = json.loads(facts_file.read_text(encoding="utf-8"))
    # Of a repeated header, the value Grenslan's own browser route would read.
    signal = signal_header_values([(str(name), str(value)) for name, value in facts["signal_headers"]])
    content_type = facts["content_type"]
    observations = []
    for route, suffix in zip(BROWSER_ROUTES, ("doc", "dom"), strict=True):
        path = directory / f"{target.name}.{suffix}.html"
        body = path.read_bytes() if path.exists() else None
        if facts["error"] is not None and body is None:
            observations.append(Observation(target.name, route, facts["status"], (), facts["error"], None))
            continue
        found = _markers(dict(signal), body, content_type)
        observations.append(
            Observation(target.name, route, facts["status"], found, None, None, body, content_type, signal, label)
        )
    return observations


def _capture(directory: Path, targets: dict[str, Target], observations: list[Observation]) -> None:
    fixtures = directory / "fixtures"
    for seen in observations:
        if seen.body is None:
            continue
        target = targets[seen.target]
        (directory / f"{seen.target}.{seen.route}.raw").write_bytes(seen.body)
        parts = urlsplit(target.url)
        fields: dict[str, object] = {
            "vendor": target.vendor,
            "site": parts.hostname or "",
            "path": parts.path or "/",
            "route": seen.route,
            "captured_on": datetime.now(UTC).date().isoformat(),
            "http_status": seen.status,
            "content_type": seen.content_type,
            "signal_headers": seen.signal_headers,
            "headers_captured": True,
            "user_agent": seen.user_agent,
            "kind": target.kind,
        }
        try:
            body, sidecar = make_fixture(seen.body, fields, headers=dict(seen.signal_headers))
        except FixtureRefused as refused:
            print(f"fixture {seen.target} {seen.route} refused: {refused}")
            continue
        write_fixture(fixtures, f"{seen.target}-{seen.route}", body, sidecar)


def _report(targets: dict[str, Target], observations: list[Observation]) -> list[str]:
    verdicts = []
    print(f"{'target':28} {'route':17} {'status':6} {'verdict':15} expected -> found")
    for seen in observations:
        found = verdict(targets[seen.target], seen)
        verdicts.append(found)
        expected = ",".join(targets[seen.target].expected.get(seen.route, ())) or "-"
        detail = seen.blocked or seen.error or (",".join(seen.found) or "-")
        print(f"{seen.target:28} {seen.route:17} {seen.status or '-'!s:6} {found:15} {expected} -> {detail}")
    tally = {name: verdicts.count(name) for name in sorted(set(verdicts))}
    print("summary: " + ", ".join(f"{count} {name}" for name, count in tally.items()))
    return verdicts


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--targets", type=Path, default=TARGETS)
    parser.add_argument("--target", action="append", default=[], dest="names", help="run only these targets")
    parser.add_argument("--route", choices=("http", "browser", "both"), default="both")
    parser.add_argument(
        "--user-agent",
        default=ENGINE_DEFAULT,
        help=(
            f"browser route only: a preset ({', '.join([ENGINE_DEFAULT, *PRESETS])}) or a literal user agent. "
            "The engine is always Chromium, so a Firefox or Safari user agent is an inconsistency some vendors "
            "detect; their preset versions are approximate."
        ),
    )
    parser.add_argument("--settle-ms", type=int, default=8000)
    parser.add_argument("--capture", type=Path, help="a directory outside the repository for raw pages and fixtures")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    options = _arguments(argv)
    if options.capture is not None:
        refuse_inside(options.capture)
    user_agent = resolve_user_agent(options.user_agent)
    targets = load_targets(options.targets)
    if options.names:
        unknown = set(options.names) - {target.name for target in targets}
        if unknown:
            raise SystemExit(f"unknown targets: {', '.join(sorted(unknown))}")
        targets = [target for target in targets if target.name in options.names]
    by_name = {target.name: target for target in targets}
    observations: list[Observation] = []
    if options.route in ("http", "both"):
        observations += fetch_direct(targets)
    if options.route in ("browser", "both"):
        rendered = [target for target in targets if target.browser]
        out = None if options.capture is None else options.capture / "browser"
        label = options.user_agent if options.user_agent in PRESETS or user_agent is None else "literal"
        observations += render_browser(
            rendered, user_agent=user_agent, label=label, settle_ms=options.settle_ms, out=out
        )
    if options.capture is not None:
        options.capture.mkdir(parents=True, exist_ok=True)
        _capture(options.capture, by_name, observations)
    return exit_code(_report(by_name, observations))


if __name__ == "__main__":
    sys.exit(main())
