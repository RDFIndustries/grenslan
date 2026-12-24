"""The browser manifest names the Chromium the release image installs from Debian."""

from __future__ import annotations

import json
import re

import pytest

from grenslan.browser.provider import MANIFEST
from grenslan.browser.worker import DEFAULT_EXECUTABLE

pytestmark = pytest.mark.gate("R-G23")


def test_the_manifest_pins_debian_s_chromium() -> None:
    manifest = json.loads(MANIFEST.read_text())
    (binary,) = [entry for entry in manifest["files"] if entry["role"] == "binary"]
    assert binary["path"] == "/usr/lib/chromium/chromium"
    assert binary["sha256"] == "f1095b76c1ccb0e86021b751d456295a130683c273bc48819021c454fc79d55d"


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
    assert "LicenseRef-Debian-chromium-copyright" in tokens
