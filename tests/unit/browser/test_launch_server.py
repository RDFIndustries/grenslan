"""launch_server.js reports why the browser could not be launched (RETRIEVAL-VALIDATION §5.1).

The browser is replaced by a script that writes a fatal line to standard
error and exits, as Chromium does when it cannot build its sandbox, so the
launch fails without starting a real browser.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from grenslan.browser.worker import LAUNCH_SERVER, BrowserWorkerUnavailable, playwright_driver

FATAL = "[1130/213144.533868:FATAL:content/browser/zygote_host/zygote_host_impl_linux.cc:145] No usable sandbox!"
# Debian's build logs the same failure at ERROR level, with its own hint.
DEBIAN_SANDBOX = (
    "[1215/024301.886443:ERROR:content/browser/zygote_host/zygote_host_impl_linux.cc:130] "
    "No usable sandbox! If this is a Debian system, please install the chromium-sandbox package"
)
NOISE = "[1215/024301.880000:ERROR:dbus/bus.cc:408] Failed to connect to the bus"


def launch(options: dict[str, object]) -> subprocess.CompletedProcess[str]:
    try:
        driver = playwright_driver()
    except BrowserWorkerUnavailable:
        pytest.skip("Playwright is not installed")
    return subprocess.run(  # noqa: S603 - fixed arguments
        [str(driver / "node"), str(LAUNCH_SERVER)],
        input=json.dumps(options),
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PLAYWRIGHT_DRIVER_PACKAGE": str(driver / "package")},
        check=False,
    )


def failed_launch(tmp_path: Path, *lines: str) -> str:
    """The error a launch reports when the browser writes these lines to standard error and exits."""
    browser = tmp_path / "browser"
    echoes = "".join(f"echo '{line}' >&2\n" for line in lines)
    browser.write_text(f"#!/bin/sh\n{echoes}exit 1\n", encoding="ascii")
    browser.chmod(0o700)
    completed = launch({"chromiumSandbox": True, "headless": True, "executablePath": str(browser), "timeout": 30000})
    assert completed.returncode == 65, completed.stderr
    error: str = json.loads(completed.stdout.strip().splitlines()[-1])["error"]
    return error


def test_a_launch_failure_reports_the_browsers_fatal_line(tmp_path: Path) -> None:
    error = failed_launch(tmp_path, FATAL)
    assert FATAL in error
    assert "\n" not in error


def test_a_launch_failure_reports_the_browsers_error_lines_after_its_fatal_ones(tmp_path: Path) -> None:
    error = failed_launch(tmp_path, NOISE, DEBIAN_SANDBOX, FATAL)
    assert DEBIAN_SANDBOX in error
    assert error.index(FATAL) < error.index(NOISE) < error.index(DEBIAN_SANDBOX)
    assert "\n" not in error
