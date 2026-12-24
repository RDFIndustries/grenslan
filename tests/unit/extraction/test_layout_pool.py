"""The ``layout`` profile's pool and fork server, run confined with a stand-in converter (D-G05, D-G08)."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import anyio
import pytest

from grenslan.extraction.layout_models import verify
from grenslan.extraction.layout_pool import LayoutPool, LayoutSettings, layout_settings
from grenslan.extraction.replies import Document, HostFailure, parse_frame
from grenslan.extraction.worker import ExtractionFailed, ExtractionUnavailable, WorkerLimits
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

ROOT = Path(__file__).parents[3]
MODELS = ROOT / ".cache" / "grenslan-models"
SUPPORT = str(ROOT / "tests" / "support")
LIMITS = WorkerLimits(
    memory_bytes=1 << 30,
    cpu_seconds=20,
    output_bytes=1 << 20,
    input_bytes=1 << 20,
    recursion=100,
    items=1000,
)


class Never:
    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await asyncio.Event().wait()


class Soon(Never):
    def __init__(self, seconds: float) -> None:
        self._seconds = seconds

    async def wait(self) -> None:
        await asyncio.sleep(self._seconds)


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


@pytest.fixture(scope="module")
def models() -> str:
    if not MODELS.is_dir() or verify(MODELS):
        pytest.skip("the pinned models are not fetched: scripts/fetch_layout_models.py .cache/grenslan-models")
    return str(MODELS)


def pool(models: str, **settings: Any) -> LayoutPool:
    return LayoutPool(
        LayoutSettings(models_path=models, **settings),
        LIMITS,
        template_module="layout_standin",
        python_path=[SUPPORT],
        first_backoff=0.05,
    )


async def converted(
    target: LayoutPool, *, owner: str = "", deadline: float = 60, cancellation: Never | None = None, **header: object
) -> Document | HostFailure:
    frame = await target.convert(
        b"text",
        {"pages": [1], "max_items": 100, **header},
        deadline_monotonic=time.monotonic() + deadline,
        cancellation=cancellation or Never(),
        owner=owner,
    )
    found = parse_frame(frame, max_items=100)
    assert isinstance(found, Document | HostFailure), found
    return found


def facts(found: Document | HostFailure) -> dict[str, Any]:
    assert isinstance(found, Document), found
    return dict(json.loads(found.metadata["title"]))


async def test_the_template_never_converts(models: str) -> None:
    target = pool(models)
    try:
        first, second = facts(await converted(target)), facts(await converted(target))
        assert target.template_pid is not None
        assert target.template_pid not in (first["pid"], second["pid"])
        assert first["pid"] != second["pid"]
        assert first["token"] == second["token"]
    finally:
        await target.close()


@pytest.mark.gate("D-G08")
async def test_children_are_undumpable_and_limited(models: str) -> None:
    target = pool(models)
    try:
        found = facts(await converted(target))
        assert found["dumpable"] == 0
        assert found["data_limit"] == LIMITS.memory_bytes
        assert found["cpu_limit"] == LIMITS.cpu_seconds
    finally:
        await target.close()


@pytest.mark.gate("D-G08")
async def test_a_child_memory_blowup_fails_one_request(models: str) -> None:
    target = pool(models)
    try:
        failed = await converted(target, action="blowup")
        assert isinstance(failed, HostFailure)
        assert failed.code == "limit"
        assert facts(await converted(target))["dumpable"] == 0
    finally:
        await target.close()


@pytest.mark.gate("D-G08")
async def test_a_crashed_child_fails_one_request(models: str) -> None:
    target = pool(models)
    try:
        with pytest.raises(ExtractionFailed) as raised:
            await converted(target, action="crash")
        assert raised.value.code == "crashed"
        facts(await converted(target))
    finally:
        await target.close()


async def test_a_crashed_template_is_restarted(models: str) -> None:
    target = pool(models)
    try:
        before = facts(await converted(target))["token"]
        with pytest.raises(ExtractionUnavailable):
            await converted(target, action="kill-template")
        after = facts(await converted(target))["token"]
        assert after != before
    finally:
        await target.close()


@pytest.mark.gate("D-G08")
async def test_concurrent_requests_fork_separate_children(models: str) -> None:
    target = pool(models)
    try:
        await converted(target)
        started = time.monotonic()
        found = await asyncio.gather(*(converted(target, action="sleep", seconds=1) for _ in range(3)))
        elapsed = time.monotonic() - started
        assert len({facts(item)["pid"] for item in found}) == 3
        assert elapsed < 2.5
    finally:
        await target.close()


async def test_a_conversion_past_its_deadline_is_ended(models: str) -> None:
    target = pool(models)
    try:
        await converted(target)
        with pytest.raises(ExtractionFailed) as raised:
            await converted(target, action="sleep", seconds=30, deadline=1)
        assert raised.value.code == "timeout"
        with pytest.raises(ExtractionFailed) as cancelled:
            await converted(target, action="sleep", seconds=30, cancellation=Soon(0.5))
        assert cancelled.value.code == "cancelled"
        facts(await converted(target))
    finally:
        await target.close()


async def test_missing_models_make_the_profile_unavailable(tmp_path: Path) -> None:
    target = LayoutPool(LayoutSettings(models_path=str(tmp_path)), LIMITS)
    try:
        with pytest.raises(ExtractionUnavailable) as raised:
            await target.convert(b"x", {"pages": [1]}, deadline_monotonic=time.monotonic() + 30, cancellation=Never())
        assert "the file is missing" in str(raised.value)
    finally:
        await target.close()


async def test_gpu_mode_serves_one_owner_at_a_time(models: str) -> None:
    target = pool(models, device="cuda", recycle_after=3)
    try:
        first = facts(await converted(target, owner="app/alice"))
        again = facts(await converted(target, owner="app/alice"))
        assert first["token"] == again["token"]
        assert first["pid"] == again["pid"] == target.template_pid
        other = facts(await converted(target, owner="app/bob"))
        assert other["token"] != first["token"]
        tokens = [facts(await converted(target, owner="app/bob"))["token"] for _ in range(3)]
        assert tokens[:2] == [other["token"]] * 2
        assert tokens[2] != other["token"]
    finally:
        await target.close()


def test_layout_settings_take_only_their_own_keys() -> None:
    settings = layout_settings({"device": "cpu", "recycle_after": 5, "models_path": "/opt/m"})
    assert settings == LayoutSettings(device="cpu", recycle_after=5, models_path="/opt/m")


def _descriptors() -> int:
    return len(os.listdir("/proc/self/fd"))


async def test_a_slow_start_outlives_the_request_that_began_it(models: str, tmp_path: Path) -> None:
    """A template still loading when its first request's deadline passes keeps loading for the next request."""
    slow = tmp_path / "models"
    slow.mkdir()
    (slow / "load-seconds").write_text("4")
    target = pool(str(slow))
    try:
        began = time.monotonic()
        with pytest.raises(ExtractionUnavailable, match="starting"):
            await converted(target, deadline=2)
        assert time.monotonic() - began < 3
        facts(await converted(target, deadline=30))
        # Started again, the template would have taken 2 + 4 seconds.
        assert time.monotonic() - began < 5.2
    finally:
        await target.close()


async def test_ended_conversions_close_their_pipes(models: str) -> None:
    target = pool(models)
    try:
        await converted(target)
        before = _descriptors()
        for _ in range(3):
            with pytest.raises(ExtractionFailed):
                await converted(target, action="sleep", seconds=30, deadline=0.5)
        for _ in range(3):
            # The caller's own deadline ending the wait, as the service's does, at the conversion's deadline.
            with anyio.move_on_after(0.5) as scope:
                await converted(target, action="sleep", seconds=30, deadline=0.5)
            assert scope.cancelled_caught
        await asyncio.sleep(0.5)
        assert _descriptors() == before
    finally:
        await target.close()


async def test_gpu_mode_ends_a_conversion_at_its_deadline(models: str) -> None:
    target = pool(models, device="cuda")
    try:
        first = facts(await converted(target, owner="app/alice"))
        began = time.monotonic()
        with pytest.raises(ExtractionFailed) as raised:
            await converted(target, owner="app/alice", action="sleep", seconds=30, deadline=1)
        assert raised.value.code == "timeout"
        assert time.monotonic() - began < 3
        assert facts(await converted(target, owner="app/alice"))["token"] != first["token"]
    finally:
        await target.close()


async def test_gpu_mode_limits_a_conversions_cpu(models: str) -> None:
    target = pool(models, device="cuda")
    try:
        assert facts(await converted(target, owner="app/alice"))["cpu_limit"] <= LIMITS.cpu_seconds + 60
    finally:
        await target.close()


async def test_a_child_that_cannot_be_told_to_stop_ends_its_template(
    models: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = pool(models)
    try:
        await converted(target)
        before = target.template_pid

        def refused(self: socket.socket, data: bytes, *args: Any) -> int:
            raise BlockingIOError

        monkeypatch.setattr(socket.socket, "send", refused)
        with pytest.raises(ExtractionFailed):
            await converted(target, action="sleep", seconds=30, deadline=0.5)
        monkeypatch.undo()
        await asyncio.sleep(0.5)
        assert target.template_pid is None or target.template_pid != before
    finally:
        await target.close()


async def test_a_timeout_after_a_cold_start_is_not_the_pages(models: str, tmp_path: Path) -> None:
    """A conversion that runs out of time because its request also waited for the template is unavailable, not a
    timeout of its pages, so the pages are not remembered as ones layout cannot read."""
    slow = tmp_path / "models"
    slow.mkdir()
    (slow / "load-seconds").write_text("2")
    target = pool(str(slow))
    try:
        with pytest.raises(ExtractionUnavailable, match="started"):
            await converted(target, action="sleep", seconds=5, deadline=3)
        with pytest.raises(ExtractionFailed) as warm:
            await converted(target, action="sleep", seconds=5, deadline=1)
        assert warm.value.code == "timeout"
    finally:
        await target.close()


@pytest.mark.gate("D-G08")
async def test_a_layout_child_has_no_network_files_or_sockets(models: str) -> None:
    import tempfile

    with tempfile.TemporaryDirectory(dir=Path.home(), prefix=".grenslan-layout-probe-") as directory:
        outside = Path(directory)
        (outside / "secret").write_text("secret")
        with socket.socket(socket.AF_UNIX) as listener, socket.socket(socket.AF_INET) as loopback:
            listener.bind(str(outside / "service.sock"))
            listener.listen()
            loopback.bind(("127.0.0.1", 0))
            loopback.listen()
            # a port listening on the host's loopback, and an address reserved for documentation (TEST-NET-1)
            tcp = [["127.0.0.1", loopback.getsockname()[1]], ["192.0.2.1", 443]]
            paths = [
                str(outside / "secret"),
                str(outside / "service.sock"),
                str(ROOT / "pyproject.toml"),
                "/var/run/docker.sock",
                "/run/secrets",
                "/etc/shadow",
                str(Path.home() / ".ssh"),
            ]
            target = pool(models)
            try:
                found = facts(await converted(target, action="probe", paths=paths, sockets=[paths[1]], tcp=tcp))
            finally:
                await target.close()
    assert found["tcp"] == ["ConnectionRefusedError", "OSError"]  # an empty network namespace, as the parser worker
    assert found["unix"] == ["FileNotFoundError"]
    assert found["visible"] == []
