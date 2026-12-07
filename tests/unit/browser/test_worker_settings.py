"""A browser worker's launcher options keep what its browser and pages write in sized places.

The home and temporary directories become owner-only tmpfs mounts inside the
confinement, sharing ``local_data_bytes``; only the NSS store the worker
builds outside is bound into the home mount. The downloads directory is an
owner-only directory on disk, bound ``noexec``, ``nosuid`` and ``nodev``.
These tests need no browser.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from outbound_fixtures import StaticResolver

from grenslan.browser.worker import BrowserWorker, WorkerSettings
from grenslan.network.policy import NetworkPolicy

pytestmark = pytest.mark.gate("R-G15")

POLICY = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": False, "allow_outbound_http": False}, retrieval=True
)


def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local_data_bytes: int = 256 * 1024**2) -> BrowserWorker:
    browsers = tmp_path / "browsers"
    browsers.mkdir(exist_ok=True)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    return BrowserWorker(
        WorkerSettings(trust_anchors=(), runtime_parent=tmp_path, local_data_bytes=local_data_bytes),
        POLICY,
        resolver=StaticResolver({}),
    )


def options(arguments: list[str], name: str) -> list[str]:
    return [arguments[index + 1] for index, argument in enumerate(arguments) if argument == name]


def test_local_data_directories_are_sized_tmpfs_mounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subject = worker(tmp_path, monkeypatch, local_data_bytes=64 * 1024**2)
    arguments = subject.confinement_arguments()
    mounts = dict(option.rsplit(":", 1) for option in options(arguments, "--tmpfs"))
    directory = subject.directory
    assert mounts == {
        str(directory / "home"): str(32 * 1024**2),
        str(directory / "tmp"): str(32 * 1024**2),
    }
    assert options(arguments, "--bind-rw") == [str(directory), str(directory / "home" / ".pki" / "nssdb")]
    assert not any(option.startswith(str(directory)) for option in options(arguments, "--bind-ro"))


def test_local_data_sizes_add_up_to_the_setting() -> None:
    sizes = WorkerSettings(trust_anchors=(), local_data_bytes=1001).local_data_sizes()
    assert sum(sizes.values()) == 1001
    assert min(sizes.values()) > 0


def test_a_local_data_cap_too_small_to_split_is_refused() -> None:
    with pytest.raises(ValueError, match="local_data_bytes"):
        WorkerSettings(trust_anchors=(), local_data_bytes=1).local_data_sizes()


def test_create_directory_makes_the_mount_points_and_nss_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subject = worker(tmp_path, monkeypatch)
    subject.create_directory()
    for name in ("home", "tmp", "downloads", "home/.pki/nssdb"):
        assert (subject.directory / name).is_dir(), name
    assert subject.directory.stat().st_mode & 0o777 == 0o700


def test_downloads_is_an_owner_only_noexec_bind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subject = worker(tmp_path, monkeypatch)
    arguments = subject.confinement_arguments()
    downloads = subject.directory / "downloads"
    assert subject.downloads_directory == downloads
    assert options(arguments, "--bind-rw-noexec") == [str(downloads)]
    own_bind = arguments.index("--bind-rw")
    assert arguments[own_bind + 1] == str(subject.directory)
    assert arguments.index("--bind-rw-noexec") > own_bind
    assert not any(option.startswith(str(downloads)) for option in options(arguments, "--tmpfs"))
    subject.create_directory()
    assert downloads.is_dir()
    assert not downloads.is_symlink()
    assert downloads.stat().st_mode & 0o777 == 0o700


def test_renew_egress_renews_the_proxy_s_allowance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subject = worker(tmp_path, monkeypatch)
    subject.renew_egress(12345)
    assert subject._proxy.bytes_remaining == 12345
    assert subject.egress_remaining == 12345
    with pytest.raises(ValueError, match="allowance"):
        subject.renew_egress(-1)
