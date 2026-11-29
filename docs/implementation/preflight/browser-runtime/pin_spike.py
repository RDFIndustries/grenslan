"""Disposable preflight spike B1: the pinned Playwright and headless Chromium shell.

Not Grenslan service code or conformance evidence. Run inside the spike
container (Dockerfile.spike) with no network. Records the installed
Playwright, its Node driver and browser build, SHA-256 of the browser files,
their licence files, the Debian packages Playwright's dependency installer
added, and shows that launching never downloads anything: a missing browser
fails with Playwright's error instead.

Usage (through run.sh): python pin_spike.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import tempfile
from importlib.metadata import distribution
from pathlib import Path
from typing import Any

from playwright.async_api import async_playwright

BROWSERS = Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
SPIKE = Path("/opt/spike")
LICENCE = re.compile(r"licen[cs]e|copying|notice|credits|third.?party", re.I)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def packages(name: str) -> dict[str, str]:
    lines = (SPIKE / name).read_text().splitlines()
    return dict(line.split("\t", 1) for line in lines if "\t" in line)


def copyright_licences(package: str) -> list[str]:
    path = Path("/usr/share/doc") / package / "copyright"
    if not path.exists():
        return ["no copyright file"]
    text = path.read_text(errors="replace")
    found = sorted({m.strip() for m in re.findall(r"^License:\s*(.+)$", text, re.M)})
    return found or [f"unparsed: {text[:200]!r}"]


def browser_record() -> dict[str, Any]:
    record: dict[str, Any] = {"directories": sorted(p.name for p in BROWSERS.iterdir())}
    large, licences = {}, {}
    for path in sorted(BROWSERS.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = str(path.relative_to(BROWSERS))
        if path.stat().st_size > 1 << 20:
            large[relative] = sha256(path)
        if LICENCE.search(path.name):
            licences[relative] = {"bytes": path.stat().st_size, "start": path.read_text(errors="replace")[:400]}
    record["sha256_over_1_mib"] = large
    record["licence_files"] = licences
    return record


def package_record() -> dict[str, Any]:
    dist = distribution("playwright")
    files = [f for f in dist.files or [] if LICENCE.search(str(f))]
    driver = Path(str(dist.locate_file("playwright/driver")))
    node = subprocess.run([str(driver / "node"), "--version"], capture_output=True, text=True, check=True)
    driver_package = json.loads((driver / "package" / "package.json").read_text())
    return {
        "version": dist.version,
        "requires": dist.requires,
        "licence_expression": dist.metadata.get("License-Expression"),
        "classifiers": [c for c in dist.metadata.get_all("Classifier") or [] if c.startswith("License")],
        "licence_files": {str(f): Path(str(dist.locate_file(f))).read_text(errors="replace")[:400] for f in files},
        "node_version": node.stdout.strip(),
        "node_sha256": sha256(driver / "node"),
        "driver_package": {k: driver_package.get(k) for k in ("name", "version", "license")},
    }


async def launch(browsers_path: Path | None = None) -> str:
    if browsers_path is not None:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_path)
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(chromium_sandbox=True, timeout=30000)
            await browser.close()
            return "launched"
    except Exception as error:  # the spike records whatever Playwright reports
        return f"{type(error).__name__}: {str(error).splitlines()[0][:300]}"
    finally:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)


def main() -> dict[str, Any]:
    before, after, tools = packages("dpkg-before.txt"), packages("dpkg-after.txt"), packages("dpkg-tools.txt")
    install_log = (SPIKE / "install.log").read_text(errors="replace")
    results: dict[str, Any] = {
        "playwright": package_record(),
        "install_log_urls": sorted(set(re.findall(r"https?://\S+", install_log))),
        "install_log_tail": install_log.strip().splitlines()[-8:],
        "browser": browser_record(),
        "debian_packages_added": {
            name: {"version": after[name], "licences": copyright_licences(name)}
            for name in sorted(set(after) - set(before))
        },
        "debian_tool_packages_added": {
            name: {"version": tools[name], "licences": copyright_licences(name)}
            for name in sorted(set(tools) - set(after))
        },
    }
    results["offline_launch_shipped_profile"] = asyncio.run(launch())
    with tempfile.TemporaryDirectory() as empty:
        results["missing_browser"] = asyncio.run(launch(Path(empty)))
    return results


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
