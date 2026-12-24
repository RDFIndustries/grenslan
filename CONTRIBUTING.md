# Contributing to Grenslan

Thank you for your interest. Grenslan is a security-sensitive service with an adopted architecture, so a change is judged first against that architecture and its tests.

## Before you start

- **Bugs and questions:** open an issue. Say which commit or tag you ran, how you built and ran the image, and what you saw. Remove tokens, keys and private host names.
- **Vulnerabilities:** do not open an issue. Follow [`SECURITY.md`](SECURITY.md).
- **Features and design changes:** open an issue before writing code. The architecture ([`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)), the decision register ([`docs/DECISION_REGISTER.md`](docs/DECISION_REGISTER.md)) and the two contracts under [`docs/contracts/`](docs/contracts/) are normative. A change that alters a requirement, a wire schema or a security default needs the maintainers' agreement first, and a pull request that makes one without it will not be merged.

Grenslan is deliberately limited to discovering, retrieving, processing and delivering attributable information. Research planning, agent orchestration, memory, a permanent archive, a vector index and source-trust scoring are out of scope.

## Setting up

[`docs/implementation/DEVELOPMENT.md`](docs/implementation/DEVELOPMENT.md) describes the environment: Linux, Python 3.15 and uv.

```sh
uv sync --locked
scripts/check.sh
```

`scripts/check.sh` verifies the lock and runs `ruff check`, `ruff format --check`, `mypy` and `pytest`. The full run takes about 25 minutes; pass pytest arguments to narrow it while you work, for example `scripts/check.sh -k health`. Some tests need Docker and are skipped without it. There is no hosted CI, so say in the pull request which checks you ran and what they reported.

## What a change needs

- **Tests.** Add or update tests with the change, and include the paths that must fail: wrong credential, another user's object, a refused destination, malformed or hostile input. Do not remove or weaken an assertion to get a passing run.
- **Fixtures.** Use controlled, reproducible fixtures. Never commit real secrets, private keys, tokens, session data, customer documents or production logs.
- **Documentation.** Update the operator or client documentation the change affects. Do not edit the architecture, the decision register or the contracts to fit an implementation.
- **Dependencies.** A new or changed dependency is pinned in `pyproject.toml` and `uv.lock` and recorded with its license in [`docs/implementation/DEPENDENCIES.md`](docs/implementation/DEPENDENCIES.md). Its license, and the licenses of what it bundles, must allow redistribution in the image. No dependency may download code or data at run time, send telemetry or need a hosted service.
- **Scope.** Keep a change small and on one subject. Leave unrelated code as it is.

## Style

- Typed Python, formatted and linted by ruff, checked by mypy.
- US English in code, comments and documentation.
- Comments, docstrings and test names describe what the code does and why, in terms that make sense without the pull request in hand. Do not refer to tasks, review rounds or what the code used to do.
- Errors are handled explicitly. Diagnostics never contain secrets.

## Commits and licensing

Write commit messages that say what changed and why. Do not include machine-specific paths, internal host names or personal data in commits or files.

Grenslan's own code is licensed under the [Apache License, Version 2.0](LICENSE). By submitting a contribution you agree that it is licensed under the same terms, as section 5 of the license describes, and that you have the right to submit it.
