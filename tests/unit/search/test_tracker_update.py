"""``grenslan tracker-rules update`` (SEARXNG-EGRESS.md T3)."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

from grenslan import cli
from grenslan.search import tracker_update
from grenslan.search.tracker_update import UpdateFailed, outbound_fetch, update_rules

SOURCE = "https://rules.test/data.json"
HASH = "https://rules.test/data.hash"
RULES = json.dumps({"providers": {"all": {"urlPattern": ".*", "rules": ["utm_[a-z]+"]}}}).encode()


def serving(responses: dict[str, bytes]) -> tracker_update.Fetch:
    async def fetch(url: str) -> bytes:
        if url not in responses:
            raise UpdateFailed(f"{url}: not reachable")
        return responses[url]

    return fetch


def digest(content: bytes) -> bytes:
    return hashlib.sha256(content).hexdigest().upper().encode() + b"\n"


async def test_verified_valid_rules_replace_the_output(tmp_path: Path) -> None:
    output = tmp_path / "rules.json"
    output.write_bytes(b"previous")
    rules = await update_rules(output, serving({SOURCE: RULES, HASH: digest(RULES)}), source=SOURCE, hash_source=HASH)
    assert output.read_bytes() == RULES
    assert len(rules.providers) == 1
    assert output.stat().st_mode & 0o777 == 0o644
    assert sorted(path.name for path in tmp_path.iterdir()) == ["rules.json"]


@pytest.mark.parametrize(
    ("responses", "reason"),
    [
        ({SOURCE: RULES, HASH: b"0" * 64}, "do not match their published SHA-256"),
        ({SOURCE: b"{}", HASH: digest(b"{}")}, "not valid"),
        ({SOURCE: RULES}, "not reachable"),
        ({HASH: digest(RULES)}, "not reachable"),
    ],
)
async def test_a_failed_update_leaves_the_output_unchanged(
    tmp_path: Path, responses: dict[str, bytes], reason: str
) -> None:
    output = tmp_path / "rules.json"
    output.write_bytes(b"previous")
    with pytest.raises(UpdateFailed, match=reason):
        await update_rules(output, serving(responses), source=SOURCE, hash_source=HASH)
    assert output.read_bytes() == b"previous"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["rules.json"]


async def test_the_output_directory_must_exist(tmp_path: Path) -> None:
    with pytest.raises(UpdateFailed, match="does not exist"):
        await update_rules(tmp_path / "absent" / "r.json", serving({}), source=SOURCE, hash_source=HASH)


@pytest.mark.parametrize(
    "url", ["http://rules.test/data.json", "https://user@rules.test/data.json", "file:///etc/passwd", "https:///x"]
)
def test_only_https_sources_without_user_information_are_accepted(url: str) -> None:
    with pytest.raises(UpdateFailed, match="only https URLs"):
        outbound_fetch(url, HASH)


def test_the_command_reports_failure_without_writing(tmp_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    status = cli.tracker_rules_update(tmp_path / "r.json", "http://rules.test/x", HASH, out, err)
    assert status == 1
    assert "only https URLs" in err.getvalue()
    assert not (tmp_path / "r.json").exists()


def test_the_command_writes_and_tells_the_operator_how_to_apply_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "outbound_fetch", lambda *_urls: serving({SOURCE: RULES, HASH: digest(RULES)}))
    out, err = io.StringIO(), io.StringIO()
    assert cli.tracker_rules_update(tmp_path / "r.json", SOURCE, HASH, out, err) == 0
    assert hashlib.sha256(RULES).hexdigest() in out.getvalue()
    assert "SIGHUP" in err.getvalue()
    assert (tmp_path / "r.json").read_bytes() == RULES
