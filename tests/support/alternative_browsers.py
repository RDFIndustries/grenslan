"""Alternative Chromium-family browsers the local browser image installs on request.

``docker/Dockerfile.browser-test`` installs Clearcote's open build with
``INSTALL_CLEARCOTE=1`` and Brave Origin with ``INSTALL_BRAVE_ORIGIN=1``.
Tests that evaluate them run only for those actually installed.
"""

from __future__ import annotations

from pathlib import Path

ALTERNATIVES: dict[str, Path] = {
    "clearcote": Path("/opt/alternative-browsers/clearcote/chrome"),
    "brave-origin": Path("/opt/brave.com/brave-origin/brave"),
}


def installed() -> list[str]:
    """The names of the alternatives whose executable is present, in ``ALTERNATIVES`` order."""
    return [name for name, executable in ALTERNATIVES.items() if executable.is_file()]
