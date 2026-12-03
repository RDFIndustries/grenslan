# Grenslan development setup

This describes the local development workflow for the v0.1 foundation milestone. It does not describe a deployment. Grenslan does not yet provide a running service.

## Requirements

- Linux (the foundation reference environment is Ubuntu 24.04, x86_64).
- Python 3.15.2 with OpenSSL 3.5.9 or later. `pyproject.toml` declares `requires-python = ">=3.15,<3.16"`, and the repository's `.python-version` file selects 3.15.2. uv's managed CPython carries its own OpenSSL, so `uv python install 3.15.2` provides both without changing the system Python or OpenSSL. Check them with `.venv/bin/python -c "import ssl, sys; print(sys.version.split()[0], ssl.OPENSSL_VERSION)"`.
- uv 0.13.10 or a later 0.13 release. `pyproject.toml` enforces this through `[tool.uv] required-version`, so an older uv refuses to operate on the project. Upgrade a standalone uv installation with `uv self update`.
- OpenSSL command-line tool, only for the preflight scripts that create throwaway test certificates.

## Install

```shell
uv sync --locked
```

`uv.lock` pins every transitive dependency with SHA-256 hashes. `--locked` fails rather than silently re-resolving if `pyproject.toml` and `uv.lock` disagree. After one online install, the same environment can be recreated without network access:

```shell
uv sync --frozen --offline
```

Direct dependencies are pinned exactly in `pyproject.toml`. To change one, edit the pin, run `uv lock`, and record the new version, licence and reason in `docs/implementation/DEPENDENCIES.md` before committing.

## Checks

Run all checks before committing:

```shell
scripts/check.sh
```

It verifies the lock (`uv sync --locked`), then runs `ruff check`, `ruff format --check`, `mypy` and `pytest`, stopping at the first failure. Extra arguments are passed to pytest, for example `scripts/check.sh -k registry`. The repository has no hosted CI workflow; any CI system can run the same script.

Tests marked `integration` start a real Uvicorn server over HTTPS on a loopback port, using a throwaway private CA generated per test. They need no network access beyond loopback and run as part of `pytest`; `scripts/check.sh -m "not integration"` runs only the unit tests.

Ruff and mypy cover `src/` and `tests/`. `docs/` is excluded from linting because it holds the adopted declaration file `docs/contracts/PROVIDER_INTERFACES.py` and disposable preflight scripts, which are not package code.

### Gate evidence

`scripts/gate-evidence.sh` runs a milestone's gates and writes a dated report to `docs/implementation/evidence/`:

```shell
scripts/gate-evidence.sh                         # foundation gates F-G01 to F-G20 (PRP-001 §8)
scripts/gate-evidence.sh --milestone retrieval   # retrieval gates R-G01 to R-G25 (PRP-002 §7)
scripts/gate-evidence.sh --gate F-G05            # one gate; the report is marked -partial
```

Tests are tied to gates with `@pytest.mark.gate("F-G05")` or `@pytest.mark.gate("R-G02")`. The manifests are `tests/gates.toml` and `tests/retrieval-gates.toml`.

An existing report is never overwritten. A second run on the same date writes `...-2.md`, then `-3`, and so on. A retrieval gate with no evidence yet is reported NOT RUN. Once it has tests, it must list a negative assertion, or it fails. By default the script exits 1 only if a gate failed. `--require-demonstrated` makes it exit 1 unless every selected gate passed, so a BLOCKED or NOT RUN gate is not mistaken for success.

## Bundled SearXNG for development

Integration tests of the bundled SearXNG process need SearXNG installed in a separate environment, and unprivileged user and network namespaces:

```sh
packaging/searxng/install.sh local/searxng python3.15   # fetches the pinned commit and locked dependencies
unshare -rn true && echo "namespaces available"
```

`local/` is ignored by git. The tests look for `local/searxng`, or for `GRENSLAN_TEST_SEARXNG_PREFIX`, and are skipped when neither is present. A skipped test means that behaviour is unverified in that environment. They make no internet connections.

## Container

```sh
docker build -f docker/Dockerfile -t grenslan:dev .
docker/smoke-test.sh grenslan:dev
```

`docker/README.md` explains how to run the image with Grenslan's seccomp profile. On a host whose default Docker bridge is unavailable, build with `--network host`. The smoke test uses its own internal network.

When a package with compiled code changes, refresh the notices from a runtime-only environment for each of Grenslan and SearXNG, and review the diff. The image build fails until they match:

```sh
python3 -I packaging/notices/notices.py collect --cache ~/.cache/grenslan-notices \
  --site-packages RUNTIME_VENV/lib/python3.15/site-packages local/searxng/venv/lib/python3.15/site-packages
```

## Running the service

```sh
uv run grenslan credential new          # a consumer token and its token_sha256
uv run grenslan tls new --name grenslan --name localhost --days 397 --ca-days 3650 --output-dir ./tls
GRENSLAN_SERVICE_CONFIG=examples/service.yaml GRENSLAN_PROVIDER_CONFIG=path/to/providers.yaml \
  uv run grenslan check-config
uv run grenslan serve                    # same environment; SIGHUP reloads credentials and issuers
```

The configuration is specified in `SERVICE-CONFIGURATION.md`. Provider registration and extensions are specified in `PROVIDER-REGISTRATION.md`; `EXTENSIONS.md` is the operator guide.

## Layout

| Path | Contents |
|---|---|
| `src/grenslan/` | The `grenslan` package. Components are added as their work packages are implemented; there are no placeholder modules. |
| `src/grenslan/search/` | Normalized discovery: URL comparison, normalization of provider results, merging and ordering, cursors and retention, and the `web_search` and `image_search` tools. |
| `src/grenslan/discovery/` | The specialized discovery providers over hosted APIs (arXiv, Crossref, PubMed, OpenAlex, GitHub), their shared request, pacing and refusal handling (`api.py`), manifests and provider notices. |
| `src/grenslan/retrieval/` | Retrieval of original artifacts: request-local staging (`staging.py`), the direct HTTP(S) retrieval provider and its manifest (`http.py`), and the core's call to a retrieval provider with verification of what it staged (`invoke.py`). |
| `src/grenslan/config/secrets.py` | Provider secrets read from files in the secrets directory. |
| `src/grenslan/network/resolver_settings.py`, `resolver.py`, `dns_transports.py` | The service-wide resolver (AD-434): the validated `resolver` section, the hosts step, domain routes, alias route boundaries and answer cache, and the DNS-over-TLS, DNS-over-HTTPS and plain-DNS transports, each pinned to its configured server. |
| `tests/unit/` | Unit tests, grouped by package area. `contracts/test_adopted_contract_files.py` checks the integrity of the adopted contract files. |
| `tests/integration/` | Tests against a running HTTPS server (`ingress/` covers REST and MCP; `service/` runs the configured service, including `SIGHUP` reload) or a real bundled SearXNG process (`searxng/`). |
| `examples/` | Reviewed configuration samples; tests validate them. |
| `tests/support/` | Shared, sanitized test fixtures (`minimal_requests.py`, `config_fixtures.py`, `tls_fixtures.py` for a throwaway CA and server certificate, `ingress_fixtures.py` for a running server with test credentials, `jwt_fixtures.py` for throwaway signing keys and access tokens, `fixture_providers.py` for controllable fixture search and retrieval providers registered only by tests, `retrieval_fixtures.py` for retrieval execution contexts with real staging and budgets, `search_fixtures.py` for a `web_search` and `image_search` harness over the real dispatcher and providers, `discovery_fixtures.py` for a scripted transport and settings for the specialized adapters, `outbound_fixtures.py` for loopback HTTP(S) servers, `dns_fixtures.py` for in-memory DNS zones and loopback plain, DoT and DoH servers that record every name asked, `service_fixtures.py` for service configurations with throwaway consumer tokens, `manifests/` for the fixtures' dependency manifests, `example_launcher.py` for the extension launcher pattern), importable from any test. |
| `packaging/searxng/` | The pinned SearXNG source reference, its hash-locked requirements, its install script, and the source locks with `fetch-sources.sh` and `lock-sources.py`. |
| `packaging/notices/` | Third-party notices for compiled code: `native.lock`, the committed `native/` and `crates.txt`, and `notices.py` (`collect`, `check`, `copy-python`). |
| `docker/` | The foundation image, Grenslan's seccomp profile and the container smoke test; see `docker/README.md`. |
| `scripts/` | `check.sh` (all checks) and `sync-contracts.sh` (copies the adopted tool registry and provider configuration schema into the package). |
| `docs/contracts/` | Authoritative adopted contracts and schemas. Runtime code reads or derives from these. The one packaged copy, `src/grenslan/contracts/TOOL_SCHEMAS.json`, must stay byte-identical; a test fails if it diverges, and `scripts/sync-contracts.sh` refreshes it. |
| `docs/implementation/` | Validation record, dependency inventory, this file, and reproducible preflight scripts under `preflight/`. |

## Secrets and test material

Never commit real credentials, private keys, tokens or production data. Tests and preflight scripts generate throwaway certificates and keys in temporary directories and delete them afterwards. `.gitignore` excludes `.env` files and `/secrets/`.
