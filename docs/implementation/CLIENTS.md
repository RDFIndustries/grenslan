# Python SDK and consumer CLI

Implementation specification for the clients the `grenslan` distribution ships: the Python SDK (`grenslan.client`) and the consumer commands of the `grenslan` command. Authority: AD-367 and AD-428 (SDK and CLI are clients of the authorized public interfaces), TC-002 (one typed contract; REST, SDK and CLI preserve identical semantics), T-385, T-483 and T-502. Both are in the distribution and the image; there is no separate client package (maintainer ruling 2026-12-19).

## 1. Boundary

The SDK speaks only the public REST interface over HTTPS:

| Use | Route |
|---|---|
| Any tool | `POST /api/v1/tools/{tool_name}` with the tool's JSON arguments |
| Upload | `POST /api/v1/uploads`, `application/octet-stream`, optional `Grenslan-File-Name` |
| Artifact bytes | the `download_url` that `artifact_get` with `delivery: download` returns |

It imports nothing from the service: no store, provider, dispatcher or configuration module. A test checks that `grenslan.client` and the consumer commands import no other `grenslan` package. Authorization is the service's: the SDK sends the bearer credential and, when the profile names them, the `Grenslan-User-Id`, `Grenslan-Agent-Id` and `Grenslan-Instance-Id` delegation headers, and reports whatever the service answers.

## 2. Transport

- The URL must be `https`; any other scheme is refused before a connection is made.
- Certificates are always verified, against the profile's `ca_file` when it names one, otherwise against the system trust store. There is no option to turn verification off and no fallback to plaintext or to an unverified connection (T-502).
- The client offers TLS 1.3 only, with the hybrid post-quantum group first (`X25519MLKEM768`), as Grenslan's endpoint requires.
- Redirects are not followed, and proxy settings from the environment (`HTTPS_PROXY`, `.netrc`) are not used, so the credential goes only to the profile's URL.
- Artifact downloads go only to a `download_url` on the profile's own origin; any other is refused before the credential is sent.

## 3. Profiles

A profile says where the service is and who is calling. It comes from, in order:

1. the arguments given to `Client` (`url`, `token`, `ca_file`, identity);
2. the named profile in the client file: `--profile NAME` or `GRENSLAN_PROFILE`, else `default`;
3. the variables `GRENSLAN_URL`, `GRENSLAN_TOKEN`, `GRENSLAN_TOKEN_FILE` and `GRENSLAN_CA_FILE`.

The client file is TOML, at `GRENSLAN_CLIENT_CONFIG` or `~/.config/grenslan/client.toml`:

```toml
[profiles.default]
url = "https://grenslan.internal:8443"
ca_file = "/etc/grenslan-client/ca.pem"   # omitted: the system trust store
token_file = "/run/secrets/grenslan_token" # or token_env = "NAME"; a token is never written in this file
user_id = "alice"                          # optional, needs a delegating credential
agent_id = "researcher"
instance_id = "run-42"
```

A token file is one line; its trailing line break is removed. A file readable by other users is refused, as the service refuses its secrets. The service ignores these client variables, so they can be set where the service also runs.

## 4. SDK

```python
from grenslan.client import Client

with Client.from_profile() as grenslan:
    outcome = grenslan.call("web_search", {"query": "graphene thermal conductivity"})
    outcome.raise_for_failure()
    for item in outcome.result["results"]:
        ...
```

- `Client` is synchronous; `AsyncClient` has the same methods as coroutines.
- `call(tool, arguments, *, mode=None, timeout_ms=None) -> Outcome` posts one tool call. `mode` and `timeout_ms` fill the call's `execution` object when given.
- `Outcome` holds the envelope as the service sent it (`status`, `issues`, `result`, `operation`, `request_id`, `effective_mode`) and `raw`, the decoded JSON. `ok` is true for `completed`; `partial` is not failure but carries issues. `raise_for_failure()` raises `ToolFailed` for `failed`, `cancelled`, `timed_out` and `interrupted`.
- `wait(outcome_or_operation_id, *, poll_interval=1.0, timeout=None) -> Outcome` polls `operation_status` until the operation leaves `queued` or `running`, then returns `operation_results`. `cancel(operation_id)` calls `operation_cancel`.
- `upload(source, *, file_name=None) -> Outcome` sends a file path, bytes or a binary file object; the outcome's `artifact` is the stored artifact.
- `download(artifact_uri, destination) -> Path` asks `artifact_get` for a download, streams the bytes into a temporary file beside `destination`, owner-only (mode 0600), and moves it into place only when the byte count matches `Content-Length` and the SHA-256 matches both the `Repr-Digest` header and the artifact's descriptor. Otherwise the file is removed and `IntegrityError` is raised. An existing destination is never replaced unless `overwrite=True`.
- `release(artifact_uri) -> Outcome` calls `artifact_release`.

Errors outside the envelope are exceptions: `TransportError` (connection, TLS verification), `AuthenticationError` (401), `Refused` (any other HTTP refusal answered with `{"error": code}`, carrying the status and code), `ProtocolError` (an answer that is not a Grenslan envelope). All derive from `GrenslanError`. An envelope is never turned into an exception except by `raise_for_failure()`.

## 5. Consumer CLI

The consumer commands are built on the SDK and take `--profile NAME`:

| Command | Does |
|---|---|
| `grenslan call TOOL [ARGUMENTS_JSON \| --arguments-file FILE] [--async] [--wait]` | Calls a tool and prints the envelope as JSON. `--async` asks for asynchronous execution; `--wait` then waits for the result. |
| `grenslan tools` | Prints the tools the credential may use, with their status (`capabilities_get`). |
| `grenslan upload FILE [--name LABEL]` | Uploads a file and prints the envelope. |
| `grenslan artifact get URI --output FILE [--overwrite]` | Downloads and verifies an artifact. |
| `grenslan artifact release URI` | Releases an artifact. |
| `grenslan operation status\|results\|cancel\|wait ID` | Operation control. |

The exit status is 0 for `completed` and `partial`, 1 for any other outcome, 2 for a usage error and 3 for a transport, authentication or protocol failure. Output is the envelope as JSON on standard output; diagnostics go to standard error and never include the token.

## 6. Limits

- Large artifacts are never returned inline by the SDK; `download` streams them to a file.
- The SDK does not retry. A `retryable` issue or a 429 or 503 refusal is the caller's to retry.
- MCP is not wrapped: an MCP host uses its own MCP client (`examples/clients/model_direct.py`).
