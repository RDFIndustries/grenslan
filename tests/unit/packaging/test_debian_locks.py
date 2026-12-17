"""packaging/debian: the release image's Debian packages and their source, pinned and checked."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.gate("R-G23")

ROOT = Path(__file__).resolve().parents[3]
DEBIAN = ROOT / "packaging" / "debian"
BASH = shutil.which("bash") or "/bin/bash"
SHELL_ROW = "chromium-headless-shell 156.0.8078.149-1~deb13u1 chromium 156.0.8078.149-1~deb13u1"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("debian_lock", DEBIAN / "lock.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["debian_lock"] = module
    spec.loader.exec_module(module)
    return module


lock = _load()


def rows(path: Path) -> list[list[str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.split() for line in lines if line.strip() and not line.startswith("#")]


def test_the_lock_pins_the_headless_shell() -> None:
    assert SHELL_ROW.split() in rows(DEBIAN / "packages.lock")


def test_every_locked_package_s_source_is_locked() -> None:
    sources = {(row[0], row[1]) for row in rows(DEBIAN / "sources.lock")}
    dscs = {(row[0], row[1]) for row in rows(DEBIAN / "sources.lock") if row[2].endswith(".dsc")}
    needed = {(row[2], row[3]) for row in rows(DEBIAN / "packages.lock")}
    assert needed == sources == dscs


def test_every_source_file_is_pinned_by_sha256_from_snapshot() -> None:
    for source, _version, name, sha256, url in rows(DEBIAN / "sources.lock"):
        assert re.fullmatch(r"[0-9a-f]{64}", sha256), name
        assert url.startswith("https://snapshot.debian.org/file/"), name
        assert name.startswith(f"{source}_"), name


def test_an_added_package_is_listed() -> None:
    before = "dash 0.5.12-12 dash 0.5.12-12\n"
    after = "dash 0.5.12-12 dash 0.5.12-12\nlibnss3 2:3.110-1 nss 2:3.110-1\n"
    assert lock.added(before, after) == ["libnss3 2:3.110-1 nss 2:3.110-1"]


def test_a_changed_version_is_listed_as_added() -> None:
    before = "libc6 2.41-12 glibc 2.41-12\n"
    after = "libc6 2.41-12+deb13u1 glibc 2.41-12+deb13u1\n"
    assert lock.added(before, after) == ["libc6 2.41-12+deb13u1 glibc 2.41-12+deb13u1"]


def test_dsc_checksums_are_read() -> None:
    dsc = (
        "Format: 3.0 (quilt)\nSource: nss\n"
        "Checksums-Sha1:\n 1111 10 nss_3.110.orig.tar.gz\n"
        "Checksums-Sha256:\n"
        f" {'a' * 64} 10 nss_3.110.orig.tar.gz\n"
        f" {'b' * 64} 20 nss_3.110-1.debian.tar.xz\n"
        "Files:\n 2222 10 nss_3.110.orig.tar.gz\n"
    )
    assert lock.dsc_sha256(dsc) == {"nss_3.110.orig.tar.gz": "a" * 64, "nss_3.110-1.debian.tar.xz": "b" * 64}


@pytest.fixture
def installed(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A fake dpkg-query answering with ``installed``'s text, and documentation under ``doc``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    answer = tmp_path / "installed"
    query = bin_dir / "dpkg-query"
    query.write_text(f'#!/bin/sh\ncat "{answer}"\n')
    query.chmod(0o755)
    environment = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", DEBIAN_DOC_ROOT=str(tmp_path / "doc"))
    return tmp_path, environment


def check(
    tmp_path: Path, environment: dict[str, str], before: str, now: str, locked: str
) -> subprocess.CompletedProcess[str]:
    (tmp_path / "before").write_text(before)
    (tmp_path / "installed").write_text(now)
    (tmp_path / "packages.lock").write_text(locked)
    return subprocess.run(  # noqa: S603
        [BASH, str(DEBIAN / "check-packages.sh"), str(tmp_path / "before"), str(tmp_path / "packages.lock")],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def documented(tmp_path: Path, *packages: str) -> None:
    for package in packages:
        (tmp_path / "doc" / package).mkdir(parents=True)
        (tmp_path / "doc" / package / "copyright").write_text("Copyright\n")


BEFORE = "dash 0.5.12-12 dash 0.5.12-12\n"
ADDED = "libnss3 2:3.110-1 nss 2:3.110-1\nlibnss3-tools 2:3.110-1 nss 2:3.110-1\n"


def test_check_packages_accepts_the_locked_set(installed: tuple[Path, dict[str, str]]) -> None:
    tmp_path, environment = installed
    documented(tmp_path, "libnss3", "libnss3-tools")
    result = check(tmp_path, environment, BEFORE, BEFORE + ADDED, "# header\n" + ADDED)
    assert result.returncode == 0, result.stderr


def test_check_packages_names_a_package_whose_version_differs(installed: tuple[Path, dict[str, str]]) -> None:
    tmp_path, environment = installed
    documented(tmp_path, "libnss3", "libnss3-tools")
    newer = ADDED.replace("libnss3 2:3.110-1", "libnss3 2:3.110-1+deb13u1")
    result = check(tmp_path, environment, BEFORE, BEFORE + newer, ADDED)
    assert result.returncode == 1
    assert "libnss3 2:3.110-1+deb13u1" in result.stderr


def test_check_packages_names_a_missing_copyright_file(installed: tuple[Path, dict[str, str]]) -> None:
    tmp_path, environment = installed
    documented(tmp_path, "libnss3")
    result = check(tmp_path, environment, BEFORE, BEFORE + ADDED, ADDED)
    assert result.returncode == 1
    assert "libnss3-tools" in result.stderr
    assert "copyright" in result.stderr


def test_check_packages_names_a_base_package_the_install_removed(installed: tuple[Path, dict[str, str]]) -> None:
    tmp_path, environment = installed
    documented(tmp_path, "libnss3", "libnss3-tools")
    (first, *rest) = BEFORE.splitlines(keepends=True)
    result = check(tmp_path, environment, BEFORE, "".join(rest) + ADDED, ADDED)
    assert result.returncode == 1
    assert f"removed by the install: {first.split()[0]}" in result.stderr


def test_fetch_sources_removes_a_file_that_fails_its_hash(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    # Writes the wrong bytes to the file named by --output, as a changed archive would arrive.
    curl.write_text('#!/bin/sh\nwhile [ "$1" != --output ]; do shift; done\nprintf changed > "$2"\n')
    curl.chmod(0o755)
    locked = tmp_path / "sources.lock"
    url = "https://snapshot.debian.org/file/0000000000000000000000000000000000000000"
    locked.write_text(f"nss 2:3.110-1 nss_3.110.orig.tar.gz {'a' * 64} {url}\n")
    out = tmp_path / "out"
    result = subprocess.run(  # noqa: S603
        [BASH, str(DEBIAN / "fetch-sources.sh"), str(out), str(locked)],
        env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "hash mismatch" in result.stderr
    assert list(out.iterdir()) == []


def test_fetch_sources_leaves_nothing_unverified_when_a_refetch_fails(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text("#!/bin/sh\necho 'curl: (22) The requested URL returned error: 404' >&2\nexit 22\n")
    curl.chmod(0o755)
    locked = tmp_path / "sources.lock"
    url = "https://snapshot.debian.org/file/0000000000000000000000000000000000000000"
    locked.write_text(f"nss 2:3.110-1 nss_3.110.orig.tar.gz {'a' * 64} {url}\n")
    out = tmp_path / "out"
    out.mkdir()
    # A file from an earlier run whose hash no longer matches, and that run's checksum list.
    (out / "nss_3.110.orig.tar.gz").write_text("stale")
    (out / "SHA256SUMS").write_text(f"{'a' * 64}  nss_3.110.orig.tar.gz\n")
    result = subprocess.run(  # noqa: S603
        [BASH, str(DEBIAN / "fetch-sources.sh"), str(out), str(locked)],
        env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert list(out.iterdir()) == []


def test_the_release_image_installs_the_locked_shell() -> None:
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    (version,) = [
        line.split("=", 1)[1]
        for line in dockerfile.splitlines()
        if line.startswith("ARG CHROMIUM_HEADLESS_SHELL_VERSION=")
    ]
    assert SHELL_ROW.split()[1] == version
    assert "check-packages.sh /tmp/browser/before /tmp/browser/packages.lock" in dockerfile
