"""Write the component inventory of a built Grenslan image.

Usage: python -I inventory.py OUTPUT

Run at the end of the image build, as root, with the image's own Python. It lists what the image actually holds:
every Python distribution in Grenslan's and SearXNG's environments with its version and declared license, every
Debian package with its version and source package, the bundled SearXNG's commit, and each model file with its
origin, revision, SHA-256 and license. Each model file is hashed and must match its pin, and each Debian package
must carry its copyright file, or nothing is written and the build fails.

The inventory names components; their license texts and notices are beside it in /usr/share/doc/grenslan (Python
packages, compiled-in libraries, SearXNG) and in /usr/share/doc/PACKAGE/copyright (Debian packages).
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from importlib.metadata import Distribution, distributions
from pathlib import Path

ENVIRONMENTS = {
    "Grenslan": Path("/opt/grenslan/venv/lib/python3.15/site-packages"),
    "SearXNG": Path("/opt/grenslan/searxng/venv/lib/python3.15/site-packages"),
}
MODELS = Path("/opt/grenslan/models")
SEARXNG_SOURCE = Path("/opt/grenslan/searxng/SOURCE")


def license_of(dist: Distribution) -> str:
    """The license a distribution declares: its SPDX expression, else its License field, else its classifiers."""
    metadata = dist.metadata
    expression = metadata.get("License-Expression")
    if expression:
        return str(expression)
    field = (metadata.get("License") or "").strip()
    if field and "\n" not in field and len(field) <= 80:
        return field
    classifiers = [
        value.split(" :: ")[-1]
        for value in metadata.get_all("Classifier") or []
        if value.startswith("License :: ") and value != "License :: OSI Approved"
    ]
    return ", ".join(classifiers) or "see its license files"


def cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def python_rows(site: Path) -> list[str]:
    found = {}
    for dist in distributions(path=[str(site)]):
        name = dist.metadata["Name"]
        found[name.lower()] = f"| {cell(name)} | {cell(dist.version)} | {cell(license_of(dist))} |"
    if not found:
        raise SystemExit(f"no Python distributions in {site}")
    return [found[key] for key in sorted(found)]


def debian_rows() -> list[str]:
    listing = subprocess.run(
        ["/usr/bin/dpkg-query", "-W", "-f", "${Package}\t${Version}\t${source:Package}\t${db:Status-Abbrev}\n"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    rows, missing = [], []
    for line in sorted(listing.splitlines()):
        package, version, source, status = line.split("\t")
        if not status.startswith("ii"):
            continue
        if not Path(f"/usr/share/doc/{package}/copyright").is_file():
            missing.append(package)
        rows.append(f"| {package} | {version} | {source} |")
    if missing:
        raise SystemExit(f"Debian packages without a copyright file: {', '.join(missing)}")
    return rows


def model_rows(pins: Path) -> list[str]:
    rows = []
    for entry in json.loads(pins.read_text(encoding="utf-8"))["files"]:
        path = MODELS / entry["repo"].replace("/", "--") / entry["path"]
        digest = hashlib.sha256()
        with path.open("rb") as file:
            while chunk := file.read(1 << 20):
                digest.update(chunk)
        if digest.hexdigest() != entry["sha256"]:
            raise SystemExit(f"{path}: SHA-256 does not match its pin")
        pinned = f"`{entry['path']}` | `{entry['revision']}` | `{entry['sha256']}`"
        rows.append(f"| {entry['repo']} | {pinned} | {entry['license']} |")
    return rows


def main(output: Path) -> None:
    import grenslan

    pins = Path(grenslan.__file__).parent / "extraction" / "layout_models.json"
    searxng = dict(
        line.split("=", 1) for line in SEARXNG_SOURCE.read_text(encoding="utf-8").splitlines() if "=" in line
    )
    lines = [
        "# Component inventory",
        "",
        "What this image holds, written when it was built. License texts and notices: `NOTICE.md` in this directory,"
        " `python/` (each Python package's own license files), `native/` and `crates.txt` (code compiled into"
        " wheels), `searxng/` (SearXNG's license; its complete source is in `/opt/grenslan/searxng/src`), and"
        " `/usr/share/doc/PACKAGE/copyright` for each Debian package. `NOTICE.md` says how to obtain the"
        " corresponding source of every component.",
        "",
        "## SearXNG",
        "",
        f"{searxng['repository']} at commit `{searxng['commit']}` (version {searxng['version']}), AGPL-3.0-or-later.",
    ]
    for name, site in ENVIRONMENTS.items():
        lines += ["", f"## Python packages: {name} environment", "", "| Package | Version | License |", "|---|---|---|"]
        lines += python_rows(site)
    lines += ["", "## Models", "", "| Repository | File | Revision | SHA-256 | License |", "|---|---|---|---|---|"]
    lines += model_rows(pins)
    lines += ["", "## Debian packages", "", "| Package | Version | Source package |", "|---|---|---|"]
    lines += debian_rows()
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
