"""The browser manifest names the headless shell the release image installs from Debian."""

from __future__ import annotations

import json
import re

import pytest

from grenslan.browser.provider import MANIFEST
from grenslan.browser.worker import DEFAULT_EXECUTABLE

pytestmark = pytest.mark.gate("R-G23")


def test_the_manifest_pins_debian_s_headless_shell() -> None:
    manifest = json.loads(MANIFEST.read_text())
    (binary,) = [entry for entry in manifest["files"] if entry["role"] == "binary"]
    assert binary["path"] == "/usr/lib/chromium/chromium-headless-shell"
    assert binary["sha256"] == "fc1b1029f02f013697f519fe9b525dd97bda3114cceecabc955191223f30cd11"


def test_the_default_executable_is_the_manifest_s_binary() -> None:
    manifest = json.loads(MANIFEST.read_text())
    (binary,) = [entry for entry in manifest["files"] if entry["role"] == "binary"]
    assert str(DEFAULT_EXECUTABLE) == binary["path"]


def test_the_binary_s_license_is_an_spdx_expression_naming_debian_s_copyright_file() -> None:
    manifest = json.loads(MANIFEST.read_text())
    (binary,) = [entry for entry in manifest["files"] if entry["role"] == "binary"]
    tokens = binary["license"].replace("(", " ").replace(")", " ").split()
    operators = {"AND", "OR", "WITH"}
    assert all(token in operators or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", token) for token in tokens), tokens
    assert "BSD-3-Clause" in tokens
    assert "LicenseRef-Debian-chromium-headless-shell-copyright" in tokens
