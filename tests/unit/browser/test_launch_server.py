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


def test_a_launch_failure_reports_the_browsers_fatal_line(tmp_path: Path) -> None:
    browser = tmp_path / "browser"
    browser.write_text(f"#!/bin/sh\necho '{FATAL}' >&2\nexit 1\n", encoding="ascii")
    browser.chmod(0o700)
    completed = launch({"chromiumSandbox": True, "headless": True, "executablePath": str(browser), "timeout": 30000})
    assert completed.returncode == 65, completed.stderr
    error = json.loads(completed.stdout.strip().splitlines()[-1])["error"]
    assert FATAL in error
    assert "\n" not in error
