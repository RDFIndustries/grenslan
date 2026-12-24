"""packaging/notices/notices.py: coverage checks for third-party notices, and license copying."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import tarfile
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.gate("F-G19")

ROOT = Path(__file__).resolve().parents[3]
SHA = "a" * 64


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("notices", ROOT / "packaging" / "notices" / "notices.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["notices"] = module
    spec.loader.exec_module(module)
    return module


notices = _load()


def dist(
    site: Path,
    name: str,
    version: str,
    *,
    compiled: bool = False,
    license: bool = True,
    crates: list[dict[str, object]] | None = None,
) -> Path:
    info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    records = [f"{name}/__init__.py,,"]
    if compiled:
        records.append(f"{name}/_core.cpython-312-x86_64-linux-gnu.so,,")
    (info / "RECORD").write_text("\n".join(records) + "\n", encoding="utf-8")
    if license:
        (info / "licenses").mkdir()
        (info / "licenses" / "LICENSE").write_text(f"{name} license\n", encoding="utf-8")
    if crates is not None:
        (info / "sboms").mkdir()
        (info / "sboms" / "x.cyclonedx.json").write_text(json.dumps({"components": crates}), encoding="utf-8")
    return info


def crate(name: str, version: str, qualifiers: str = "") -> dict[str, object]:
    return {
        "name": name,
        "version": version,
        "purl": f"pkg:cargo/{name}@{version}{qualifiers}",
        "licenses": [{"expression": "MIT"}],
    }


def notices_dir(
    tmp: Path, lock: str, crates_txt: str | None = None, members: dict[str, list[str]] | None = None
) -> Path:
    directory = tmp / "notices"
    directory.mkdir()
    (directory / "native.lock").write_text(lock, encoding="utf-8")
    if crates_txt is not None:
        (directory / "crates.txt").write_text(crates_txt, encoding="utf-8")
    for archive, files in (members or {}).items():
        for file in files:
            (directory / "native" / archive / file).parent.mkdir(parents=True, exist_ok=True)
            (directory / "native" / archive / file).write_text("text\n", encoding="utf-8")
    return directory


NATIVE = f"native  libz-1.0.tar.gz  {SHA}  https://example.org/libz-1.0.tar.gz  LICENSE  wrapz==2.0\n"


def crate_entry(name: str, version: str, used_by: str) -> str:
    return f"\n{'=' * 78}\ncrate: {name} {version}\ndeclared license: MIT\nused by: {used_by}\n"


@pytest.fixture
def site(tmp_path: Path) -> Path:
    return tmp_path / "site"


def test_a_complete_set_of_notices_has_no_problems(tmp_path: Path, site: Path) -> None:
    dist(site, "wrapz", "2.0", compiled=True)
    dist(site, "fastthing", "1.0", compiled=True)
    dist(
        site,
        "rusty",
        "3.0",
        compiled=True,
        crates=[crate("serde", "1.0.0"), crate("rusty-core", "3.0.0", "?download_url=file://core")],
    )
    dist(site, "pure", "1.0")
    directory = notices_dir(
        tmp_path,
        NATIVE + "own-code  fastthing==1.0\n",
        crate_entry("serde", "1.0.0", "rusty==3.0"),
        {"libz-1.0.tar.gz": ["LICENSE"]},
    )
    assert notices.check([site], directory) == []


def test_compiled_code_not_listed_anywhere_is_reported(tmp_path: Path, site: Path) -> None:
    dist(site, "mystery", "1.0", compiled=True)
    assert notices.check([site], notices_dir(tmp_path, "")) == [
        "mystery==1.0: compiled code not accounted for in native.lock or an SBOM"
    ]


def test_an_elf_executable_makes_a_wheel_compiled(tmp_path: Path, site: Path) -> None:
    info = dist(site, "driven", "1.0")
    (site / "driven" / "driver").mkdir(parents=True)
    (site / "driven" / "driver" / "node").write_bytes(b"\x7fELF\x02\x01\x01" + bytes(64))
    (site / "driven" / "driver" / "cli.js").write_text("// script\n", encoding="utf-8")
    with (info / "RECORD").open("a", encoding="utf-8") as record:
        record.write("driven/driver/node,,\ndriven/driver/cli.js,,\n")
    assert notices.check([site], notices_dir(tmp_path, "")) == [
        "driven==1.0: compiled code not accounted for in native.lock or an SBOM"
    ]


def test_license_files_inside_a_wheel_s_package_are_copied(tmp_path: Path, site: Path) -> None:
    info = dist(site, "driven", "1.0")
    driver = site / "driven" / "driver"
    (driver / "package" / "lib").mkdir(parents=True)
    (driver / "LICENSE").write_text("node\n", encoding="utf-8")
    (driver / "package" / "ThirdPartyNotices.txt").write_text("notices\n", encoding="utf-8")
    (driver / "package" / "lib" / "bundle.js.LICENSE").write_text("bundle\n", encoding="utf-8")
    (driver / "package" / "lib" / "bundle.js").write_text("// code\n", encoding="utf-8")
    with (info / "RECORD").open("a", encoding="utf-8") as record:
        for path in (
            "LICENSE",
            "package/ThirdPartyNotices.txt",
            "package/lib/bundle.js.LICENSE",
            "package/lib/bundle.js",
        ):
            record.write(f"driven/driver/{path},,\n")
    notices.copy_python(site, tmp_path / "out")
    copied = sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file())
    assert copied == [
        "driven-1.0/driven/driver/LICENSE",
        "driven-1.0/driven/driver/package/ThirdPartyNotices.txt",
        "driven-1.0/driven/driver/package/lib/bundle.js.LICENSE",
        "driven-1.0/licenses/LICENSE",
    ]


def test_a_version_change_of_an_embedding_wheel_is_reported(tmp_path: Path, site: Path) -> None:
    dist(site, "wrapz", "2.1", compiled=True)
    problems = notices.check([site], notices_dir(tmp_path, NATIVE, members={"libz-1.0.tar.gz": ["LICENSE"]}))
    assert "wrapz==2.1: compiled code not accounted for in native.lock or an SBOM" in problems
    assert "native.lock: libz-1.0.tar.gz names wrapz==2.0, which is not installed" in problems


def test_a_missing_native_license_file_is_reported(tmp_path: Path, site: Path) -> None:
    dist(site, "wrapz", "2.0", compiled=True)
    assert notices.check([site], notices_dir(tmp_path, NATIVE)) == ["native/libz-1.0.tar.gz/LICENSE is missing"]


def test_crates_need_a_notice_naming_the_wheel_that_uses_them(tmp_path: Path, site: Path) -> None:
    dist(site, "rusty", "3.0", compiled=True, crates=[crate("serde", "1.0.0"), crate("log", "0.4.0")])
    problems = notices.check([site], notices_dir(tmp_path, "", crate_entry("serde", "1.0.0", "other==1.0")))
    assert "rusty==3.0: crate serde 1.0.0 has no notice" in problems
    assert "rusty==3.0: crate log 0.4.0 has no notice" in problems
    assert "crates.txt: serde 1.0.0 names other==1.0, which is not installed" in problems


def test_local_crates_are_covered_by_the_package_itself(tmp_path: Path, site: Path) -> None:
    dist(site, "rusty", "3.0", compiled=True, crates=[crate("rusty-core", "3.0.0", "?download_url=file://core")])
    assert notices.check([site], notices_dir(tmp_path, "own-code  rusty==3.0\n")) == []


def test_stale_own_code_entries_are_reported(tmp_path: Path, site: Path) -> None:
    site.mkdir()
    assert notices.check([site], notices_dir(tmp_path, "own-code  gone==1.0\n")) == [
        "native.lock: own-code gone==1.0 is not installed"
    ]


def test_self_noticed_wheels_are_accounted_for(tmp_path: Path, site: Path) -> None:
    dist(site, "numeric", "2.0", compiled=True)
    assert notices.check([site], notices_dir(tmp_path, "self-noticed  numeric==2.0\n")) == []


def test_stale_self_noticed_entries_are_reported(tmp_path: Path, site: Path) -> None:
    dist(site, "numeric", "2.1", compiled=True)
    assert notices.check([site], notices_dir(tmp_path, "self-noticed  numeric==2.0\n")) == [
        "numeric==2.1: compiled code not accounted for in native.lock or an SBOM",
        "native.lock: self-noticed numeric==2.0 is not installed",
    ]


LICENSE_LINE = f"license  bare-1.0.tar.gz  {SHA}  https://example.org/bare-1.0.tar.gz  LICENSE,docs/NOTICE  bare==1.0\n"


def test_a_license_line_supplies_the_license_files_a_wheel_lacks(tmp_path: Path, site: Path) -> None:
    dist(site, "bare", "1.0", license=False)
    directory = notices_dir(tmp_path, LICENSE_LINE, members={"bare-1.0.tar.gz": ["LICENSE", "docs/NOTICE"]})
    assert notices.check([site], directory) == []
    assert notices.copy_python(site, tmp_path / "out", directory) == 1
    copied = sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file())
    assert copied == ["bare-1.0/LICENSE", "bare-1.0/docs/NOTICE"]


def test_a_license_line_does_not_account_for_compiled_code(tmp_path: Path, site: Path) -> None:
    dist(site, "bare", "1.0", compiled=True, license=False)
    directory = notices_dir(tmp_path, LICENSE_LINE, members={"bare-1.0.tar.gz": ["LICENSE", "docs/NOTICE"]})
    assert notices.check([site], directory) == ["bare==1.0: compiled code not accounted for in native.lock or an SBOM"]


def test_stale_license_lines_and_missing_members_are_reported(tmp_path: Path, site: Path) -> None:
    dist(site, "bare", "1.1", license=False)
    directory = notices_dir(tmp_path, LICENSE_LINE, members={"bare-1.0.tar.gz": ["LICENSE"]})
    assert notices.check([site], directory) == [
        "bare==1.1: no license file in bare-1.1.dist-info",
        "native.lock: bare-1.0.tar.gz names bare==1.0, which is not installed",
        "native/bare-1.0.tar.gz/docs/NOTICE is missing",
    ]


def test_copy_python_refuses_a_license_line_whose_members_are_missing(tmp_path: Path, site: Path) -> None:
    dist(site, "bare", "1.0", license=False)
    directory = notices_dir(tmp_path, LICENSE_LINE, members={"bare-1.0.tar.gz": ["LICENSE"]})
    with pytest.raises(notices.NoticeError, match=r"docs/NOTICE"):
        notices.copy_python(site, tmp_path / "out", directory)


def test_collect_extracts_license_line_members(tmp_path: Path, site: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in (("bare-1.0/LICENSE", b"MIT\n"), ("bare-1.0/docs/NOTICE", b"notice\n")):
            info = tarfile.TarInfo(name)
            info.size = len(text)
            archive.addfile(info, io.BytesIO(text))
    data = buffer.getvalue()
    url = "https://example.org/bare-1.0.tar.gz"
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / hashlib.sha256(url.encode()).hexdigest()).write_bytes(data)
    lock = LICENSE_LINE.replace(SHA, hashlib.sha256(data).hexdigest())
    directory = notices_dir(tmp_path, lock)
    site.mkdir()
    notices.collect([site], cache, directory)
    assert (directory / "native" / "bare-1.0.tar.gz" / "docs" / "NOTICE").read_text(encoding="utf-8") == "notice\n"


def test_wheel_archives_keep_their_full_member_paths() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("lib-1.0.dist-info/LICENSE.txt", "license\n")
        archive.writestr("lib-1.0.data/data/share/doc/notices.txt", "notices\n")
    files = dict(notices._archive_files(buffer.getvalue(), "lib-1.0-py3-none-any.whl"))
    assert sorted(path.as_posix() for path in files) == [
        "lib-1.0.data/data/share/doc/notices.txt",
        "lib-1.0.dist-info/LICENSE.txt",
    ]


def test_packages_without_license_files_are_reported(tmp_path: Path, site: Path) -> None:
    dist(site, "bare", "1.0", license=False)
    assert notices.check([site], notices_dir(tmp_path, "")) == ["bare==1.0: no license file in bare-1.0.dist-info"]
    with pytest.raises(notices.NoticeError, match=r"bare==1\.0"):
        notices.copy_python(site, tmp_path / "out")


def test_copy_python_keeps_each_packages_license_files(tmp_path: Path, site: Path) -> None:
    info = dist(site, "Some_Package", "1.2")
    (info / "licenses" / "NOTICE").write_text("notice\n", encoding="utf-8")
    (info / "AUTHORS.rst").write_text("authors\n", encoding="utf-8")
    assert notices.copy_python(site, tmp_path / "out") == 1
    copied = sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file())
    assert copied == ["some-package-1.2/licenses/LICENSE", "some-package-1.2/licenses/NOTICE"]


@pytest.mark.parametrize(
    "line",
    [
        "native  libz.tar.gz  short  https://example.org/x  LICENSE  wrapz==2.0",
        "native  libz.tar.gz  " + SHA + "  http://example.org/x  LICENSE  wrapz==2.0",
        "native  dir/libz.tar.gz  " + SHA + "  https://example.org/x  LICENSE  wrapz==2.0",
        "native  libz.tar.gz  " + SHA + "  https://example.org/x  LICENSE  wrapz",
        "own-code  thing",
        "self-noticed  thing",
        "license  bare.tar.gz  " + SHA + "  http://example.org/x  LICENSE  bare==1.0",
        "license  bare.tar.gz  " + SHA + "  https://example.org/x  LICENSE  bare==1.0,other==2.0",
        "license  bare.tar.gz  short  https://example.org/x  LICENSE  bare==1.0",
        "something  else",
    ],
)
def test_malformed_lock_lines_are_refused(tmp_path: Path, line: str) -> None:
    (tmp_path / "native.lock").write_text(line + "\n", encoding="utf-8")
    with pytest.raises(notices.NoticeError):
        notices.read_lock(tmp_path / "native.lock")


def test_sbom_purls_are_classified() -> None:
    registry = notices._crate(crate("serde", "1.0.0") | {"hashes": [{"alg": "SHA-256", "content": SHA}]})
    assert (registry.kind, registry.sha256, registry.license) == ("registry", SHA, "MIT")
    commit = "0123456789abcdef0123456789abcdef01234567"
    git = notices._crate(crate("tls", "0.1.0", f"?vcs_url=git%2Bhttps://github.com/owner/tls.git%40{commit}"))
    assert (git.kind, git.git) == ("git", ("owner", "tls", commit))
    assert notices._crate({"purl": "pkg:pypi/thing@1.0"}) is None
    with pytest.raises(notices.NoticeError, match="unsupported download_url"):
        notices._crate(crate("odd", "1.0.0", "?download_url=https://example.org/odd.crate"))
    with pytest.raises(notices.NoticeError, match="unsupported vcs_url"):
        notices._crate(crate("odd", "1.0.0", "?vcs_url=git%2Bhttps://gitlab.com/o/r%40abc"))
