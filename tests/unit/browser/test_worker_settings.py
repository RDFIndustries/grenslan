"""A browser worker's launcher options keep what its browser and pages write in sized places.

The home and temporary directories become owner-only tmpfs mounts inside the
confinement, sharing ``local_data_bytes``; only the NSS store the worker
builds outside is bound into the home mount. The downloads directory is an
owner-only directory on disk, bound ``noexec``, ``nosuid`` and ``nodev``.
These tests need no browser.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from outbound_fixtures import StaticResolver

from grenslan.browser import worker as worker_module
from grenslan.browser.sandbox import BROWSER_EXECUTABLE
from grenslan.browser.worker import (
    DEFAULT_EXECUTABLE,
    BrowserWorker,
    BrowserWorkerUnavailable,
    WorkerSettings,
)
from grenslan.network.policy import NetworkPolicy

pytestmark = pytest.mark.gate("R-G15")

POLICY = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": False, "allow_outbound_http": False}, retrieval=True
)


def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local_data_bytes: int = 256 * 1024**2) -> BrowserWorker:
    browsers = tmp_path / "browsers"
    browsers.mkdir(exist_ok=True)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    # A stand-in for the browser, which this host does not install.
    shell = browsers / "chromium"
    shell.write_bytes(b"")
    monkeypatch.setattr(worker_module, "DEFAULT_EXECUTABLE", shell)
    return BrowserWorker(
        WorkerSettings(trust_anchors=(), runtime_parent=tmp_path, local_data_bytes=local_data_bytes),
        POLICY,
        resolver=StaticResolver({}),
    )


def options(arguments: list[str], name: str) -> list[str]:
    return [arguments[index + 1] for index, argument in enumerate(arguments) if argument == name]


def test_a_processor_limit_reaches_the_confinement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subject = worker(tmp_path, monkeypatch)
    assert options(subject.confinement_arguments(), "--cpu-count") == []
    limited = BrowserWorker(
        WorkerSettings(trust_anchors=(), runtime_parent=tmp_path, cpu_count=8), POLICY, resolver=StaticResolver({})
    )
    assert options(limited.confinement_arguments(), "--cpu-count") == ["8"]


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


FIXED_ARGUMENTS = [
    "--proxy-server=http://127.0.0.1:3128",
    "--proxy-bypass-list=<-loopback>",
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
    "--js-flags=--max-old-space-size=512",
    # The component updater is pointed at an address where nothing answers.
    "--component-updater=url-source=http://127.0.0.1:9/none",
    "--disable-site-isolation-trials",
]


def alternative(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **settings: object) -> BrowserWorker:
    browsers = tmp_path / "browsers"
    browsers.mkdir(exist_ok=True)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    return BrowserWorker(
        WorkerSettings(trust_anchors=(), runtime_parent=tmp_path, **settings),  # type: ignore[arg-type]
        POLICY,
        resolver=StaticResolver({}),
    )


def launch_options(subject: BrowserWorker) -> dict[str, object]:
    return subject._launch_options(time.monotonic() + 30)


def test_default_settings_launch_the_manifest_s_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    options_ = launch_options(alternative(tmp_path, monkeypatch))
    assert options_["executablePath"] == "/usr/lib/chromium/chromium"
    assert options_["args"] == FIXED_ARGUMENTS


def test_without_a_configured_executable_the_manifest_s_is_launched() -> None:
    settings = WorkerSettings(trust_anchors=())
    assert settings.launch_executable() == DEFAULT_EXECUTABLE == Path("/usr/lib/chromium/chromium")
    assert settings.browser_executable_name() == "chromium"


def test_an_executable_is_passed_and_its_directory_bound_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "alt" / "browser" / "brave"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"")
    subject = alternative(tmp_path, monkeypatch, executable=executable)
    assert launch_options(subject)["executablePath"] == str(executable)
    arguments = subject.confinement_arguments()
    assert options(arguments, "--bind-ro").count(str(executable.parent)) == 1
    assert str(executable.parent) not in options(arguments, "--bind-rw")


def test_extra_arguments_follow_the_fixed_ones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subject = alternative(tmp_path, monkeypatch, extra_arguments=("--fingerprint=7",))
    assert launch_options(subject)["args"] == [*FIXED_ARGUMENTS, "--fingerprint=7"]


@pytest.mark.parametrize(
    "argument",
    [
        "--no-sandbox",
        "-no-sandbox",
        "-proxy-bypass-list=<local>",
        "-remote-debugging-port=9222",
        "--proxy-server=http://elsewhere:8080",
        "--no-proxy-server",
        "--proxy-auto-detect",
        "--host-resolver-rules=MAP * 10.0.0.5",
        "--ignore-certificate-errors",
        "--allow-insecure-localhost",
        "--disable-site-isolation-trials",
        "--disable-features=IsolateOrigins,site-per-process",
        "--renderer-cmd-prefix=/bin/sh",
        "--browser-subprocess-path=/bin/sh",
        "--js-flags=--max-old-space-size=99999",
        "--load-extension=/tmp/x",
        "--log-file=/tmp/log",
        "--fingerprint-tls-profile=native",
        "--fingerprinting-canvas-image-data-noise",
        "--fingerprint",
        "fingerprint=7",
    ],
)
def test_an_extra_argument_outside_the_persona_switches_is_refused(argument: str) -> None:
    with pytest.raises(ValueError, match="extra_arguments"):
        WorkerSettings(trust_anchors=(), extra_arguments=("--fingerprint=7", argument))


@pytest.mark.parametrize(
    "argument",
    [
        "--fingerprint=1001",
        "--fingerprint-platform=windows",
        "--fingerprint-hardware-concurrency=8",
        "--timezone=America/New_York",
        "--accept-lang=de-DE",
    ],
)
def test_a_persona_switch_is_accepted(argument: str) -> None:
    assert WorkerSettings(trust_anchors=(), extra_arguments=(argument,)).extra_arguments == (argument,)


def test_a_relative_executable_is_refused() -> None:
    with pytest.raises(ValueError, match="executable"):
        WorkerSettings(trust_anchors=(), executable=Path("bin/brave"))


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_a_missing_or_directory_executable_is_refused_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    executable = tmp_path / "alt" / "brave"
    if kind == "directory":
        executable.mkdir(parents=True)
    subject = alternative(tmp_path, monkeypatch, executable=executable)
    with pytest.raises(BrowserWorkerUnavailable, match="executable"):
        subject.confinement_arguments()


def test_the_browser_executable_name_follows_the_executable() -> None:
    assert WorkerSettings(trust_anchors=()).browser_executable_name() == BROWSER_EXECUTABLE
    assert WorkerSettings(trust_anchors=(), executable=Path("/opt/b/brave")).browser_executable_name() == "brave"
