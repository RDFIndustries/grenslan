"""Detection of the pinned headless browser used by ``browser``-marked tests.

The browser exists only in the browser test image (``docker/Dockerfile.browser-test``,
built by ``scripts/browser-gates.sh``). A test run is allowed to launch it only
when Playwright is importable and the executable under ``PLAYWRIGHT_BROWSERS_PATH``
is byte-for-byte the build the maintainer approved.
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
