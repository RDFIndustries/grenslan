"""``grenslan tracker-rules update`` (SEARXNG-EGRESS.md T3)."""

from __future__ import annotations

import hashlib
import io
import json
import ssl
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

from grenslan import cli
from grenslan.network.backend import system_resolver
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
        outbound_fetch(url, HASH, resolver=system_resolver)


def test_the_command_reports_failure_without_writing(tmp_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    status = cli.tracker_rules_update(
        tmp_path / "r.json", "http://rules.test/x", HASH, out, err, environ=unconfigured(tmp_path)
    )
    assert status == 1
    assert "only https URLs" in err.getvalue()
    assert not (tmp_path / "r.json").exists()


def test_the_command_writes_and_tells_the_operator_how_to_apply_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "outbound_fetch", lambda *_urls, **_: serving({SOURCE: RULES, HASH: digest(RULES)}))
    out, err = io.StringIO(), io.StringIO()
    assert cli.tracker_rules_update(tmp_path / "r.json", SOURCE, HASH, out, err, environ=unconfigured(tmp_path)) == 0
    assert hashlib.sha256(RULES).hexdigest() in out.getvalue()
    assert "SIGHUP" in err.getvalue()
    assert (tmp_path / "r.json").read_bytes() == RULES


# The resolver the command uses (AD-434)


def unconfigured(tmp_path: Path) -> dict[str, str]:
    """An environment whose service configuration file does not exist, as in the offline preparation workflow."""
    return {"GRENSLAN_SERVICE_CONFIG": str(tmp_path / "absent-service.yaml")}


class ResolvingFetch:
    """Stands in for outbound_fetch: records the resolver it was given and resolves the rules host with it."""

    def __init__(self) -> None:
        self.resolver: Any = None
        self.answers: list[str] = []

    def __call__(self, *urls: str, resolver: Any) -> Any:
        self.resolver = resolver
        served = serving({SOURCE: RULES, HASH: digest(RULES)})

        async def fetch(url: str) -> bytes:
            self.answers = await resolver(urlsplit(SOURCE).hostname, 443)
            return await served(url)

        return fetch


def test_tracker_update_without_a_service_file_uses_the_system_resolver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = ResolvingFetch()
    monkeypatch.setattr(cli, "outbound_fetch", fetch)
    out, err = io.StringIO(), io.StringIO()
    assert cli.tracker_rules_update(tmp_path / "r.json", SOURCE, HASH, out, err, environ=unconfigured(tmp_path)) == 0
    assert fetch.resolver is system_resolver


def test_tracker_update_uses_the_configured_resolver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_text(f"10.20.30.40 {urlsplit(SOURCE).hostname}\n", encoding="utf-8")
    service = tmp_path / "service.yaml"
    resolver = {"timeout_ms": 2000, "cache": {"max_entries": 0, "max_ttl_seconds": 0}, "hosts_file": str(hosts)}
    service.write_text(yaml.safe_dump({"resolver": resolver}), encoding="utf-8")
    fetch = ResolvingFetch()
    monkeypatch.setattr(cli, "outbound_fetch", fetch)
    out, err = io.StringIO(), io.StringIO()
    environ = {"GRENSLAN_SERVICE_CONFIG": str(service)}
    assert cli.tracker_rules_update(tmp_path / "r.json", SOURCE, HASH, out, err, environ=environ) == 0
    assert fetch.resolver is not system_resolver
    assert fetch.answers == ["10.20.30.40"]


def test_tracker_update_fails_on_an_invalid_resolver_section(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = tmp_path / "service.yaml"
    route = {"domain": "corp.example.com", "protocol": "plain", "address": "9.9.9.9", "port": 53}
    resolver = {"timeout_ms": 2000, "cache": {"max_entries": 0, "max_ttl_seconds": 0}, "routes": [route]}
    service.write_text(yaml.safe_dump({"resolver": resolver}), encoding="utf-8")
    fetch = ResolvingFetch()
    monkeypatch.setattr(cli, "outbound_fetch", fetch)
    out, err = io.StringIO(), io.StringIO()
    environ = {"GRENSLAN_SERVICE_CONFIG": str(service)}
    assert cli.tracker_rules_update(tmp_path / "r.json", SOURCE, HASH, out, err, environ=environ) == 1
    assert "/resolver/routes/0/address" in err.getvalue()
    assert fetch.resolver is None
    assert not (tmp_path / "r.json").exists()


@pytest.mark.gate("F-G03")
def test_the_command_reports_a_runtime_without_hybrid_groups_on_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: ssl.SSLContext, groups: str) -> None:
        raise ssl.SSLError("no such group")

    monkeypatch.setattr(ssl.SSLContext, "set_groups", refuse)
    out, err = io.StringIO(), io.StringIO()
    status = cli.tracker_rules_update(tmp_path / "r.json", SOURCE, HASH, out, err, environ=unconfigured(tmp_path))
    assert status == 1
    report = err.getvalue()
    assert ssl.OPENSSL_VERSION in report
    assert len(report.strip().splitlines()) == 1
    assert "Traceback" not in report
    assert not (tmp_path / "r.json").exists()
