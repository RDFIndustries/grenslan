"""Clearcote's engine-level personas in the confined worker (RETRIEVAL-VALIDATION §37).

Clearcote's open build takes a persona at launch: ``--fingerprint=<seed>``
selects one, and switches such as ``--fingerprint-platform``, ``--timezone``
and ``--accept-lang`` fix parts of it. These tests pass them as the worker's
extra launch arguments and check what a page and a dedicated worker in that
page can observe: that the identity agrees with itself everywhere, that a
seed gives the same identity on every launch, and that a persona changes
nothing about the sandbox or egress. The observations are recorded like
``test_alternative_browsers``'s, and the tests run only through
``scripts/alternative-browsers.sh``.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from alternative_browsers import ALTERNATIVES, installed
from test_alternative_browsers import record, sandbox_evidence
from test_browser_egress import Lab, _channel_page, in_lab

from browser_fixtures import page_outcome

pytestmark = [
    pytest.mark.browser,
    pytest.mark.alternative,
    pytest.mark.skipif("clearcote" not in installed(), reason="Clearcote is not installed"),
    pytest.mark.skipif(
        os.environ.get("GRENSLAN_SECCOMP_VARIANT") is not None, reason="runs under the shipped seccomp profile"
    ),
]

PERSONAS: dict[str, tuple[str, ...]] = {
    "seed-1": ("--fingerprint=1001",),
    "seed-2": ("--fingerprint=2002",),
    "seed-1-windows": ("--fingerprint=1001", "--fingerprint-platform=windows"),
    "seed-1-macos": ("--fingerprint=1001", "--fingerprint-platform=macos"),
    "seed-1-windows-locale": (
        "--fingerprint=1001",
        "--fingerprint-platform=windows",
        "--timezone=America/New_York",
        "--accept-lang=de-DE",
    ),
}

# What each claimed platform looks like on every surface a page can read.
PLATFORMS = {
    "windows": ("Windows NT", "Windows", "Win32"),
    "macos": ("Macintosh", "macOS", "MacIntel"),
    "linux": ("X11; Linux", "Linux", "Linux x86_64"),
}

SURFACES = """
async () => {
  const data = navigator.userAgentData;
  const high = data
    ? await data.getHighEntropyValues(["platform", "platformVersion", "architecture", "bitness", "fullVersionList"])
    : null;
  return {
    ua: navigator.userAgent,
    navigator_platform: navigator.platform,
    brands: data ? data.brands.map((b) => [b.brand, b.version]) : [],
    mobile: data ? data.mobile : null,
    ua_data_platform: high ? high.platform : null,
    platform_version: high ? high.platformVersion : null,
    architecture: high ? high.architecture : null,
    bitness: high ? high.bitness : null,
    full_versions: high ? high.fullVersionList.map((b) => [b.brand, b.version]) : [],
    languages: navigator.languages,
    hardware_concurrency: navigator.hardwareConcurrency,
    device_memory: navigator.deviceMemory ?? null,
    time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    timezone_offset: new Date(Date.UTC(2026, 0, 15, 12)).getTimezoneOffset(),
  };
}
"""

PAGE_ONLY = """
() => ({
  screen: [screen.width, screen.height, screen.availWidth, screen.availHeight, screen.colorDepth],
  device_pixel_ratio: window.devicePixelRatio,
})
"""

IN_WORKER = (
    "async () => { const source = '(' + (" + SURFACES.strip() + ").toString() + ')().then((v) => postMessage(v))';"
    " const url = URL.createObjectURL(new Blob([source], {type: 'text/javascript'}));"
    " const worker = new Worker(url);"
    " return await new Promise((done, fail) => { worker.onmessage = (e) => done(e.data);"
    " worker.onerror = (e) => fail(new Error(e.message)); }); }"
)


def settings(persona: str) -> dict[str, Any]:
    return {"executable": ALTERNATIVES["clearcote"], "extra_arguments": PERSONAS[persona]}


def claimed_platform(persona: str) -> str:
    for argument in PERSONAS[persona]:
        if argument.startswith("--fingerprint-platform="):
            return argument.split("=", 1)[1]
    return "linux"


async def observe(lab: Lab, persona: str, pages: int = 1) -> list[dict[str, Any]]:
    url = lab.page("/persona.html", "<!doctype html><title>persona</title>")
    seen = []
    async with lab.worker(**settings(persona)) as connected:
        for _ in range(pages):
            page = await connected.new_page()
            await page.goto(url)
            main = await page.evaluate(SURFACES)
            worker = await page.evaluate(IN_WORKER)
            extra = await page.evaluate(PAGE_ONLY)
            await page.close()
            seen.append({"version": connected.version, "page": main, "worker": worker, **extra})
    return seen


def inconsistencies(persona: str, seen: dict[str, Any]) -> list[str]:
    """Every way ``seen`` disagrees with itself or with the persona's switches."""
    problems = []
    page, worker = seen["page"], seen["worker"]
    for key in page:
        if page[key] != worker.get(key):
            problems.append(f"{key}: page {page[key]!r}, worker {worker.get(key)!r}")
    token, ua_data, navigator = PLATFORMS[claimed_platform(persona)]
    if token not in page["ua"]:
        problems.append(f"user agent {page['ua']!r} lacks {token!r}")
    if page["ua_data_platform"] != ua_data:
        problems.append(f"userAgentData.platform {page['ua_data_platform']!r}, not {ua_data!r}")
    if page["navigator_platform"] != navigator:
        problems.append(f"navigator.platform {page['navigator_platform']!r}, not {navigator!r}")
    majors = {version.split(".", 1)[0] for _, version in page["brands"]}
    ua_major = page["ua"].split("Chrome/", 1)[1].split(".", 1)[0] if "Chrome/" in page["ua"] else None
    if ua_major not in majors:
        problems.append(f"user agent major {ua_major} is in no brand {sorted(majors)}")
    if page["mobile"]:
        problems.append("userAgentData.mobile is true")
    for argument in PERSONAS[persona]:
        name, _, value = argument.partition("=")
        if name == "--timezone" and page["time_zone"] != value:
            problems.append(f"time zone {page['time_zone']!r}, not {value!r}")
        if name == "--accept-lang" and (not page["languages"] or page["languages"][0] != value):
            problems.append(f"languages {page['languages']!r} do not lead with {value!r}")
    return problems


@pytest.mark.parametrize("persona", list(PERSONAS))
def test_a_persona_is_internally_consistent(persona: str) -> None:
    """In a page and in its dedicated worker, every surface agrees with the others and with the persona's switches."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        return (await observe(lab, persona))[0]

    seen = in_lab(scenario)
    problems = inconsistencies(persona, seen)
    record("persona_is_internally_consistent", f"clearcote {persona}", {**seen, "problems": problems})
    assert problems == []


@pytest.mark.parametrize("persona", ["seed-1", "seed-1-windows"])
def test_a_seed_gives_the_same_identity_every_time(persona: str) -> None:
    """Two pages of one launch, and a second launch, observe exactly the same identity."""

    async def scenario(lab: Lab) -> list[dict[str, Any]]:
        return [*await observe(lab, persona, pages=2), *await observe(lab, persona)]

    first, second, relaunched = in_lab(scenario)
    record(
        "seed_gives_the_same_identity_every_time",
        f"clearcote {persona}",
        {"same_launch": first == second, "relaunch": first == relaunched, "first": first, "relaunched": relaunched},
    )
    assert first == second
    assert first == relaunched


def test_two_seeds_give_different_identities() -> None:
    """Different seeds are different personas, so a seed does select something."""

    async def scenario(lab: Lab) -> list[dict[str, Any]]:
        return [(await observe(lab, "seed-1"))[0], (await observe(lab, "seed-2"))[0]]

    one, two = in_lab(scenario)
    differing = sorted(key for key in one["page"] if one["page"][key] != two["page"][key])
    differing += [key for key in ("screen", "device_pixel_ratio") if one[key] != two[key]]
    record("two_seeds_give_different_identities", "clearcote", {"differing": differing})
    assert differing != []


def test_a_persona_keeps_the_sandbox_and_egress() -> None:
    """Under a Windows persona the renderers stay sandboxed and a forbidden fetch is refused."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/fetch.html", _channel_page("fetch", lab.forbidden("fetch")))
        worker = lab.worker(**settings("seed-1-windows"))
        async with worker as connected:
            page = await connected.new_page()
            await page.goto(url)
            _, problems = await sandbox_evidence(worker)
            await page.close()
            outcome = await page_outcome(connected, url)
            refused = len(await lab.log.wait_for("fetch.forbidden.test"))
        return {"problems": problems, "refused": refused, "page": outcome["results"].get("fetch")}

    result = in_lab(scenario)
    record("persona_keeps_the_sandbox_and_egress", "clearcote seed-1-windows", result)
    assert result["problems"] == []
    assert result["refused"] >= 1
