"""Licensing and inventory checks for docker/notices-test.sh, run inside the built image as root, with no network.

Usage: /opt/grenslan/venv/bin/python -I notices_check.py

Checks what the image itself holds against its notices and inventory in /usr/share/doc/grenslan: every Python
package of both environments has its license files and an inventory row at its installed version; every Debian
package has its copyright file and an inventory row; every model file is pinned, matches its SHA-256 and is listed
with its license, which NOTICE.md names; SearXNG's complete source is present at the inventory's commit; and
NOTICE.md says where the source of every component is. Prints one line per check and exits nonzero at the first
failure.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from importlib.metadata import distributions
from pathlib import Path

DOC = Path("/usr/share/doc/grenslan")
ENVIRONMENTS = {
    "grenslan": ("Grenslan", Path("/opt/grenslan/venv/lib/python3.15/site-packages")),
    "searxng": ("SearXNG", Path("/opt/grenslan/searxng/venv/lib/python3.15/site-packages")),
}
MODELS = Path("/opt/grenslan/models")
SEARXNG = Path("/opt/grenslan/searxng")


def check(condition: bool, message: str, detail: object = "") -> None:
    if not condition:
        raise SystemExit(f"failed: {message}: {json.dumps(detail, default=str)[:1500] if detail != '' else ''}")
    print(f"ok: {message}", flush=True)


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def section(inventory: str, title: str) -> dict[str, list[str]]:
    """The rows of one inventory table, keyed by their first cell."""
    rows: dict[str, list[str]] = {}
    match = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", inventory, re.MULTILINE | re.DOTALL)
    for line in (match.group(1) if match else "").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split(" | ")]
        if line.startswith("| ") and cells[0] not in ("Package", "Repository", "---"):
            rows[cells[0]] = cells
    return rows


def main() -> None:
    for name in ("LICENSE", "NOTICE.md", "INVENTORY.md", "crates.txt", "searxng/LICENSE", "searxng/SOURCE"):
        check((DOC / name).is_file() and (DOC / name).stat().st_size > 0, f"{name} is in the image")
    check(any((DOC / "native").iterdir()), "the native libraries' license files are in the image")
    check(Path("/usr/local/lib/python3.15/LICENSE.txt").is_file(), "Python's own license is in the image")
    inventory = (DOC / "INVENTORY.md").read_text(encoding="utf-8")
    notice = (DOC / "NOTICE.md").read_text(encoding="utf-8")

    for key, (title, site) in ENVIRONMENTS.items():
        listed = {
            canonical(name): cells
            for name, cells in section(inventory, f"Python packages: {title} environment").items()
        }
        noticed = {canonical(path.name.rsplit("-", 1)[0]): path for path in (DOC / "python" / key).iterdir()}
        installed = {canonical(dist.metadata["Name"]): dist.version for dist in distributions(path=[str(site)])}
        check(len(installed) > 10, f"{title}'s environment has its packages", len(installed))
        unlisted = sorted(name for name, version in installed.items() if listed.get(name, [None, None])[1] != version)
        check(not unlisted, f"every {title} package is in the inventory at its installed version", unlisted)
        missing = sorted(
            name for name in installed if name not in noticed or not any(p.is_file() for p in noticed[name].rglob("*"))
        )
        check(not missing, f"every {title} package's license files are in python/{key}/", missing)
        check(set(listed) <= set(installed), f"the inventory lists no {title} package that is not installed")

    listing = subprocess.run(
        ["/usr/bin/dpkg-query", "-W", "-f", "${Package}\t${Version}\t${db:Status-Abbrev}\n"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    packages = {line.split("\t")[0]: line.split("\t")[1] for line in listing.splitlines() if "\tii" in line}
    debian = section(inventory, "Debian packages")
    check(
        all(debian.get(name, [None, None])[1] == version for name, version in packages.items()),
        f"all {len(packages)} Debian packages are in the inventory at their installed versions",
    )
    uncopyrighted = sorted(name for name in packages if not Path(f"/usr/share/doc/{name}/copyright").is_file())
    check(not uncopyrighted, "every Debian package carries its copyright file", uncopyrighted)
    for name in ("chromium-headless-shell", "tesseract-ocr-eng"):
        check(name in packages, f"{name} is installed and noticed")

    import grenslan

    pins = json.loads((Path(grenslan.__file__).parent / "extraction" / "layout_models.json").read_text())["files"]
    pinned = {MODELS / entry["repo"].replace("/", "--") / entry["path"]: entry for entry in pins}
    present = {path for path in MODELS.rglob("*") if path.is_file()}
    check(present == set(pinned), "every model file in the image is pinned, and every pinned file is present")
    models = section(inventory, "Models")
    for path, entry in sorted(pinned.items()):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        check(digest == entry["sha256"], f"{entry['repo']}/{entry['path']} matches its pinned SHA-256")
        check(
            entry["sha256"] in inventory and entry["revision"] in inventory and entry["repo"] in models,
            f"{entry['repo']}/{entry['path']} is in the inventory with its revision and digest",
        )
        check(
            entry["repo"] in notice and entry["revision"] in notice, f"NOTICE.md names {entry['repo']} at its revision"
        )
    check("cdla.dev/permissive-2-0" in notice, "NOTICE.md gives the CDLA-Permissive-2.0 text's location")

    source = dict(line.split("=", 1) for line in (SEARXNG / "SOURCE").read_text().splitlines() if "=" in line)
    check((SEARXNG / "src" / "LICENSE").is_file(), "SearXNG's license is with its source")
    check((SEARXNG / "src" / "searx" / "webapp.py").is_file(), "SearXNG's complete source is in the image")
    check(source["commit"] in inventory, "the inventory records SearXNG's commit")
    for text in (
        "/opt/grenslan/searxng/src",
        "packaging/searxng/fetch-sources.sh",
        "packaging/debian/fetch-sources.sh",
    ):
        check(text in notice, f"NOTICE.md says where the source is: {text}")


if __name__ == "__main__":
    main()
    sys.exit(0)
