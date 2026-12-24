"""The grenslan command (SERVICE-CONFIGURATION.md D2, D6)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import ssl
from pathlib import Path

import pytest
import uvicorn
import yaml

from grenslan.cli import check_config, credential_new, main, serve
from grenslan.network.resolver import MAX_HOSTS_BYTES

from fixture_providers import fixture_config
from service_fixtures import QOR_TOKEN, service_data, write_service_file
from tls_fixtures import make_tls_material


def test_credential_new_prints_a_token_and_its_digest() -> None:
    out, err = io.StringIO(), io.StringIO()
    assert credential_new(out, err) == 0
    token_line, digest_line = out.getvalue().splitlines()
    token = token_line.removeprefix("token: ")
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    assert digest_line == f"token_sha256: {hashlib.sha256(token.encode()).hexdigest()}"
    assert token not in err.getvalue()


@pytest.mark.gate("I-G03")
def test_credential_new_as_json_prints_one_object_and_nothing_else() -> None:
    out, err = io.StringIO(), io.StringIO()
    assert main_output(["credential", "new", "--json"], out, err) == 0
    printed = json.loads(out.getvalue())
    assert set(printed) == {"token", "token_sha256"}
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", printed["token"])
    assert printed["token_sha256"] == hashlib.sha256(printed["token"].encode()).hexdigest()
    assert out.getvalue().count("\n") == 1
    assert err.getvalue() == ""


@pytest.mark.gate("I-G03")
def test_credential_new_refuses_an_unknown_option_on_standard_error() -> None:
    out, err = io.StringIO(), io.StringIO()
    with pytest.raises(SystemExit) as stopped:
        main_output(["credential", "new", "--yaml"], out, err)
    assert stopped.value.code != 0
    assert out.getvalue() == ""
    assert "--yaml" in err.getvalue()


def main_output(argv: list[str], out: io.StringIO, err: io.StringIO) -> int:
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        return main(argv)


def test_credential_new_tokens_differ() -> None:
    outputs = set()
    for _ in range(2):
        out = io.StringIO()
        credential_new(out, io.StringIO())
        outputs.add(out.getvalue())
    assert len(outputs) == 2


def environment(tmp_path: Path, data: dict[str, object] | None = None) -> dict[str, str]:
    material = make_tls_material(tmp_path)
    service = write_service_file(tmp_path / "service.yaml", data or service_data(), material)
    providers = tmp_path / "providers.yaml"
    providers.write_text(yaml.safe_dump(fixture_config()), encoding="utf-8")
    return {"GRENSLAN_SERVICE_CONFIG": str(service), "GRENSLAN_PROVIDER_CONFIG": str(providers)}


def test_check_config_accepts_a_valid_deployment(tmp_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    assert check_config(environment(tmp_path), out, err) == 0
    assert "valid" in out.getvalue()
    assert err.getvalue() == ""


@pytest.mark.gate("F-G14", "F-G15")
def test_check_config_reports_every_problem_without_values(tmp_path: Path) -> None:
    data = service_data()
    data["credentials"]["qor"]["permissions"] = [QOR_TOKEN.replace("-", "_")]
    data["tools"]["profile"] = "absent"
    environ = environment(tmp_path, data) | {"GRENSLAN_LISTEN_PROT": "1"}
    out, err = io.StringIO(), io.StringIO()
    assert check_config(environ, out, err) == 1
    report = err.getvalue()
    assert f"{environ['GRENSLAN_SERVICE_CONFIG']}: GRENSLAN_LISTEN_PROT" in report
    assert "/credentials/qor/permissions/0" in report
    assert "/tools/profile" in report
    assert QOR_TOKEN.replace("-", "_") not in report
    assert data["credentials"]["qor"]["token_sha256"] not in report


def test_check_config_loads_the_tls_pair(tmp_path: Path) -> None:
    environ = environment(tmp_path)
    (tmp_path / "server.key").write_text("not a key", encoding="utf-8")
    service = yaml.safe_load(Path(environ["GRENSLAN_SERVICE_CONFIG"]).read_text())
    service["tls"]["private_key_file"] = str(tmp_path / "server.key")
    Path(environ["GRENSLAN_SERVICE_CONFIG"]).write_text(yaml.safe_dump(service), encoding="utf-8")
    err = io.StringIO()
    assert check_config(environ, io.StringIO(), err) == 1
    assert "TLS" in err.getvalue()


@pytest.mark.gate("F-G03")
def test_check_config_reports_a_runtime_without_hybrid_groups(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: ssl.SSLContext, groups: str) -> None:
        raise ssl.SSLError("no such group")

    environ = environment(tmp_path)
    monkeypatch.setattr(ssl.SSLContext, "set_groups", refuse)
    out, err = io.StringIO(), io.StringIO()
    assert check_config(environ, out, err) == 1
    report = err.getvalue()
    assert ssl.OPENSSL_VERSION in report
    assert len(report.strip().splitlines()) == 1
    assert "Traceback" not in report


@pytest.mark.gate("F-G03")
def test_serve_refuses_to_start_on_a_runtime_without_hybrid_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: ssl.SSLContext, groups: str) -> None:
        raise ssl.SSLError("no such group")

    async def never_listen(self: uvicorn.Server, sockets: object = None) -> None:
        raise AssertionError("the server started listening")

    monkeypatch.setattr(ssl.SSLContext, "set_groups", refuse)
    monkeypatch.setattr(uvicorn.Server, "startup", never_listen)
    err = io.StringIO()
    assert serve(environment(tmp_path), err) == 1
    report = err.getvalue()
    assert ssl.OPENSSL_VERSION in report
    assert len(report.strip().splitlines()) == 1
    assert "Traceback" not in report


@pytest.mark.gate("F-G15")
def test_check_config_rejects_unregistered_provider_implementations(tmp_path: Path) -> None:
    environ = environment(tmp_path)
    Path(environ["GRENSLAN_PROVIDER_CONFIG"]).write_text(yaml.safe_dump(fixture_config("primary")), encoding="utf-8")
    err = io.StringIO()
    assert check_config(environ, io.StringIO(), err) == 1
    assert f"{environ['GRENSLAN_PROVIDER_CONFIG']}: /providers/primary" in err.getvalue()


def test_main_requires_a_command() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main([])
    assert excinfo.value.code == 2


@pytest.mark.gate("F-G15")
def test_extension_launcher_registers_the_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from example_launcher import run

    environ = environment(tmp_path)
    Path(environ["GRENSLAN_PROVIDER_CONFIG"]).write_text(yaml.safe_dump(fixture_config("primary")), encoding="utf-8")
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    assert run(["check-config"]) == 0
    assert main(["check-config"]) == 1
    assert "/providers/primary" in capsys.readouterr().err


@pytest.mark.gate("F-G15")
def test_check_config_verifies_the_extension_manifest(tmp_path: Path) -> None:
    import json

    from grenslan.providers.registry import ImplementationRegistry

    from fixture_providers import FIXTURE_MANIFEST, FixtureSet

    environ = environment(tmp_path)
    Path(environ["GRENSLAN_PROVIDER_CONFIG"]).write_text(yaml.safe_dump(fixture_config("primary")), encoding="utf-8")
    manifest = tmp_path / "fixture.json"
    data = json.loads(FIXTURE_MANIFEST.read_text(encoding="utf-8"))
    manifest.write_text(json.dumps(data | {"supported_platforms": ["linux-aarch64"]}), encoding="utf-8")
    err = io.StringIO()
    registry = ImplementationRegistry([FixtureSet(manifest=manifest).implementation()])
    assert check_config(environ, io.StringIO(), err, registry) == 1
    assert "provider 'primary'" in err.getvalue()


def _resolver_section(**fields: object) -> dict[str, object]:
    return {"timeout_ms": 2000, "cache": {"max_entries": 0, "max_ttl_seconds": 0}, **fields}


def test_check_config_reports_an_unreadable_resolver_ca(tmp_path: Path) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o700)
    default = {"protocol": "dot", "address": "9.9.9.9", "port": 853, "ca_ref": "dns-ca.pem"}
    data = service_data(resolver=_resolver_section(default=default), secrets={"directory": str(secrets)})
    out, err = io.StringIO(), io.StringIO()
    assert check_config(environment(tmp_path, data), out, err) == 1
    assert "/resolver/default/ca_ref" in err.getvalue()


def test_oversize_hosts_file_prevents_admission(tmp_path: Path) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_bytes(b"#" * (MAX_HOSTS_BYTES + 1))
    data = service_data(resolver=_resolver_section(hosts_file=str(hosts)))
    out, err = io.StringIO(), io.StringIO()
    assert check_config(environment(tmp_path, data), out, err) == 1
    assert "/resolver/hosts_file" in err.getvalue()


def test_check_config_accepts_a_resolver_section(tmp_path: Path) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_text("10.9.9.9 build.lan\n", encoding="utf-8")
    routes = [{"domain": "searxng", "protocol": "plain", "address": "127.0.0.11", "port": 53}]
    data = service_data(resolver=_resolver_section(hosts_file=str(hosts), routes=routes))
    out, err = io.StringIO(), io.StringIO()
    assert check_config(environment(tmp_path, data), out, err) == 0, err.getvalue()


@pytest.mark.gate("I-G03")
def test_check_config_names_each_files_unsupported_version_and_the_version_it_reads(tmp_path: Path) -> None:
    """The upgrade check: a new release's ``check-config`` tells which file needs upgrading before any other
    problem, for both files at once (AD-414, T-447)."""
    data = service_data()
    data["config_version"] = "0.9"
    environ = environment(tmp_path, data)
    providers = Path(environ["GRENSLAN_PROVIDER_CONFIG"])
    provider_data = fixture_config()
    provider_data["config_version"] = "2.0"
    providers.write_text(yaml.safe_dump(provider_data), encoding="utf-8")
    err = io.StringIO()
    assert check_config(environ, io.StringIO(), err) == 1
    report = err.getvalue().splitlines()
    assert report == [
        f"error: {environ['GRENSLAN_SERVICE_CONFIG']}: /config_version: "
        "version 0.9 is not one this release reads (1.0); upgrade the file as the release notes describe",
        f"error: {providers}: /config_version: "
        "version 2.0 is not one this release reads (1.0); upgrade the file as the release notes describe",
    ]
