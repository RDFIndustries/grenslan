"""Detection of the pinned headless browser used by ``browser``-marked tests.

The browser exists only in the browser test image (``docker/Dockerfile.browser-test``,
built by ``scripts/browser-gates.sh``). A test run is allowed to launch it only
when Playwright is importable and the executable under ``PLAYWRIGHT_BROWSERS_PATH``
is byte-for-byte the build the maintainer approved.

``as_test_user`` serves the tests that start a worker inside a namespace from
``netns_fixtures``: Chromium refuses a sandboxed launch as user 0, so the body
first moves into a nested user namespace that maps the test's own user back.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path

# Playwright 1.65.2 pins Chromium revision 1255; the headless shell is the only
# browser the image installs.
CHROMIUM_REVISION = "1255"
CHROMIUM_SHA256 = "24eb0a14de64ab0c9c2e283a5512ca817db64af8fd853cdb4d818f19a8e23b9b"
DEFAULT_BROWSERS_PATH = "/opt/ms-playwright"


def browser_executable() -> Path:
    """The headless shell's expected path under ``PLAYWRIGHT_BROWSERS_PATH``."""
    root = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", DEFAULT_BROWSERS_PATH))
    shell = root / f"chromium_headless_shell-{CHROMIUM_REVISION}" / "chrome-headless-shell-linux64"
    return shell / "chrome-headless-shell"


def browser_runtime_available() -> bool:
    """True when Playwright is importable and the pinned browser executable is installed."""
    if importlib.util.find_spec("playwright") is None:
        return False
    executable = browser_executable()
    if not executable.is_file():
        return False
    digest = hashlib.sha256()
    with executable.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest() == CHROMIUM_SHA256


def as_test_user(uid: int, gid: int) -> None:
    """Enter a nested user namespace in which this process is ``uid``:``gid`` again, not user 0."""
    os.unshare(os.CLONE_NEWUSER)
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} 0 1"), ("gid_map", f"{gid} 0 1")):
        with open(f"/proc/self/{name}", "w") as handle:
            handle.write(text)
