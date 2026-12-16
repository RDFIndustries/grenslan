"""Upload format detection through the confined worker (D-G06)."""

from __future__ import annotations

import subprocess
import sys
import time

import binary_fixtures as fixtures
import pytest
from retrieval_fixtures import Cancel

from grenslan.extraction.replies import Detected, HostFailure
from grenslan.service.uploads import UploadSettings, detector
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

pytestmark = pytest.mark.gate("D-G06")


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


async def detect(data: bytes, media_type: str = "text/plain") -> Detected | HostFailure:
    run = detector(UploadSettings())
    return await run(data, media_type, deadline_monotonic=time.monotonic() + 30, cancellation=Cancel())


@pytest.mark.parametrize(
    ("data", "media_type", "format"),
    [
        (b"a,b\n1,2\n", "text/csv", "csv"),
        (b"<!doctype html><p>x</p>", "text/csv", "html"),
        (fixtures.pdf(1), "text/plain", "pdf"),
        (fixtures.xlsx_file(1), "text/plain", "xlsx"),
        (fixtures.image("PNG"), "text/plain", "png"),
    ],
)
async def test_the_confined_worker_detects_the_format(data: bytes, media_type: str, format: str) -> None:
    assert await detect(data, media_type) == Detected(format)


async def test_the_confined_worker_refuses_an_executable() -> None:
    found = await detect(b"\x7fELF\x02\x01\x01" + b"\x00" * 64)
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"
