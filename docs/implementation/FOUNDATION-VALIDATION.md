# Grenslan Foundation Technical Preflight

| Attribute | Value |
|---|---|
| Date | 2026-11-26 (Pacific) |
| Scope | PRP-001 F01 preflight: initial documentation-workspace checks and development-workspace rerun |
| Architecture | v0.1, Revision 12, Checkpoint 011 |
| Public contract | 1.0, TC-001–057 |
| Provider contract | 1.0, PC-001–066 |
| PRP-001 | Adopted by maintainer, 2026-11-26 |
| Preflight status | Complete except two items. Complete: repository, contracts, resolver and lock, MCP ingress gate, in-process egress mechanism, provider interfaces, package bootstrap, MCP authorization profile and cancellation (Section 6.2), configuration parser (Section 6.3), SearXNG build pin, application server and egress design, and the container (Section 6.4). Open: security advisory review of the pinned versions; ARM64 |
| Runtime acceptance | 12 verified, 58 partial (foundation portion), 50 unverified, of 120 ([`ACCEPTANCE-STATUS.md`](ACCEPTANCE-STATUS.md)) |

## 1. What has been verified

The initial preflight was executed in a transient Linux documentation workspace, not the maintainer's VS Code clone or target Docker deployment. No source repository was modified. No service code was generated.

| Item | Observed result | Status |
|---|---|---|
| Python | 3.12.14 | Available for preliminary checks |
| OpenSSL | 3.5.8 (25 Aug 2026) | Available for preliminary checks |
| Python server SSL context | Minimum TLS 1.2 in this environment | Observed default; require explicit production configuration |
| jsonschema | 4.26.0 | Available |
| MCP Python package | 1.29.0 | Does not meet modern-protocol target; do not pin it |
| FastAPI | 0.141.1 | Observed local version only; not approved release pin |
| Uvicorn | 0.52.1 | Observed local version only |
| HTTPX | 0.28.1 | Observed local version only |
| Pydantic | 2.13.4 | Observed local version only |
| PyYAML | 6.0.3 | Observed local version only |
| mcp-types, httpx2, pytest, pytest-asyncio | Not installed | Resolve in target development lock |
| Docker/Podman | Not found | Container and process isolation proof blocked here |
| Git checkout | None for Grenslan in this workspace | Repository bootstrap blocked here |

Versions shown are environment observations, not project requirements or final dependency pins.

## 2. Protocol finding: modern MCP only

Official sources checked on 2026-11-26 identify **2026-07-28** as the current MCP revision. The official Python SDK release page lists **2.3.0** as the latest stable release observed. Candidate for local locked preflight: mcp==2.3.0 and compatible mcp-types as specified by that release; verify actual dependency resolution and release security information before pinning. Recheck the current revision and release at implementation/release.

The current protocol's Streamable HTTP is stateless at protocol level. Each request declares its own protocol version. The legacy initialization handshake, separately opened GET stream, session ID lifecycle and legacy HTTP+SSE transport are not the intended behavior. Discovery is via server/discover; ordinary request-scoped SSE is a permissible response transport within HTTPS.

**Important implementation risk:** the Python SDK's documented server behavior accepts the modern and earlier protocol families by default through a single application. Merely mounting the SDK's Streamable HTTP endpoint or selecting stateless_http does not enforce Grenslan's current-only policy. The SDK's published documentation reports no ordinary server-era allowlist knob. Grenslan must prevent older-version requests from reaching the legacy handler and must not advertise older revisions as supported.

Required F03 preflight spike and acceptance evidence:

1. Install the selected current SDK in a clean project environment. Inspect the exact pinned release API; do not rely on a different version's docs or private SDK internals.
2. Use a bounded, secure ingress wrapper or supported SDK integration mechanism to enforce the single current protocol revision before dispatch. Validate required headers, per-request protocol metadata and header/body match according to the current specification, including method/name where applicable. Deny duplicate/invalid fields. Do not create a legacy endpoint.
3. For a supported modern request, return correct discovery metadata listing only the supported Grenslan revision. Verify actual tool invocation by a pinned modern client, including canonical input/output schema projection.
4. Verify unsupported declared protocol revisions produce the specification's unsupported-version error and HTTP status, including the supported-version list; missing or inconsistent header/body information produces the specified validation failure. Do not pass legacy initialize requests into the generic SDK. Verify legacy GET/DELETE /mcp and old HTTP+SSE routes cannot invoke capabilities, and no protocol session ID is issued.
5. Pin Grenslan-provided clients to the supported revision rather than SDK automatic fallback. Verify Origin/security checks, HTTPS, request-scoped cancellation, and the two approved authorization profiles. Do not require optional MCP Tasks extension: Grenslan operations are explicit application resources.
6. Confirm that any SDK observability defaults do not result in mandatory telemetry or unauthorized outbound content/metadata disclosure. Disable unapproved export and verify actual outbound connections.
7. If no compatible supported integration can meet these requirements, stop the affected MCP implementation, document the conflict and propose a compatible solution. Do not relax current-only or HTTPS requirements.

These are implementation constraints derived from already adopted AD-428, AD-431, TC-001, TC-048 and the foundation PRP. This is not a new architectural decision or a transport test result.

### Primary sources

- MCP versioning and negotiation: https://modelcontextprotocol.io/specification/versioning
- Stable revision 2026-07-28: https://modelcontextprotocol.io/specification/2026-07-28
- Streamable HTTP, metadata, cancellation and backwards-compatibility behavior: https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http
- Official Python SDK releases: https://github.com/modelcontextprotocol/python-sdk/releases (v2.3.0 was the latest stable release displayed)
- Official Python SDK server-era behavior: https://py.sdk.modelcontextprotocol.io/run/legacy-clients/
- Official SDK protocol/version documentation: https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/protocol-versions.md

## 3. Executed reproducible checks

Run after installing a compatible jsonschema in the isolated development environment. These are design/primitive checks only, not architecture conformance tests.

Repository-layout command:

```shell
python docs/implementation/FOUNDATION-PREFLIGHT.py --tls-smoke
```

Actual command in the documentation workspace:

```shell
python grenslan-starter/FOUNDATION-PREFLIGHT.py --contracts grenslan-starter --tls-smoke
```

| Check | Outcome |
|---|---|
| Canonical registry tool count | PASS, 32 |
| Independent projection of input and output schemas with reachable local definitions | PASS, all 64 object-root schemas validated against Draft 2020-12 |
| Eight representative valid and invalid request/result assertions, including forged identity and TC-057 | PASS |
| Provider configuration schema meta-schema validation | PASS |
| Six provider family and two browser component protocol declarations loaded | PASS |
| Standard-library TLS loopback test with generated ephemeral certificate explicitly trusted by client | PASS, negotiated TLS 1.3 |
| Untrusted certificate and wrong server hostname rejected | PASS |

TLS smoke uses an ephemeral loopback socket and temporary certificate, not an ASGI server, real MCP/REST endpoint, deployment certificate or container. It does not alter system trust. It does not establish F-G03 or T-429/501/502/503 compliance. No runtime provider/security or application tests were executed.

Baseline SHA-256 of unchanged contract files checked:

```text
19d95e6b4887a36e4e49a40f8e85d5c0cb9c279e50ce0c17418631daf566b5fc TOOL_CONTRACT.md
b50ca06c75bcdad9e1b2ccfbbcc2c5cd6704c73d29fd767fd40656deca6db1eb TOOL_SCHEMAS.json
f71431422cc88344fa7fef4ded79f5816ba3d61d4f26460fcba6258ab0ea92f9 PROVIDER_CONTRACT.md
cdb0328820d2ab844d7057c702429665628d3157348046f71907548b616a6802 PROVIDER_INTERFACES.py
6729ae1c98c73389f19ff7668f6ca903c92b56e8d3a2b3bd288c4cc7dc7d9505 PROVIDER_CONFIG_SCHEMA.json
```

The companion script is a preflight test, not service implementation.

## 4. Development workspace preflight

### 4.1 Environment and repository

| Item | Observed result (2026-11-26, Pacific) |
|---|---|
| Host | Ubuntu 24.04.5 LTS on WSL2 (kernel 5.15.167.4-microsoft-standard-WSL2), x86_64 |
| Python | 3.12.3 (system `/usr/bin/python3.12`) |
| OpenSSL | 3.0.13 (30 Jan 2024), system and Python `ssl` module |
| Resolver | uv 0.8.8 installed locally; PyPI lists 0.13.10 as current. Lock tooling not yet selected or pinned |
| Docker | Docker 29.8.2 available; container and egress proof not yet executed |
| Repository | Git repository initialized on branch `main`; baseline commit `1e704995327bbb699beb22e538e2961d24946c01`; remotes `origin` (`https://github.com/RDFIndustries/grenslan`, public) and a private mirror on the maintainer's network |

Document placement was reconciled before the baseline commit. The adopted contract set, PRP-000 and PRP-001 were moved to the locations named in `AGENTS.md`. Superseded working revisions were moved to the ignored local `docs/archive/` directory and are not active requirements. The contract hashes in Section 3 match the files now in `docs/contracts/` exactly.

Baseline SHA-256 of the remaining authoritative documents at the baseline commit, after recording PRP-001 adoption:

```text
4d4c56390abe0c5368af8a1ecf6abf02c8e14d1e6ddfec11c336c7d9891dbbea docs/ARCHITECTURE.md
33783ebc18db093291f84e7f458136fe99fca7424552b41f738338d0d91f4c79 docs/DECISION_REGISTER.md
903b96bf1e33324f50405a4809dddf27a8a922bd0b3d975756d1023f831589a5 docs/prp/PRP-000-MASTER.md
30eaefa0595dc50a17712a6e9cde2ac8c627a25e3df60b8251d28247fa3741ef docs/prp/PRP-001-FOUNDATION.md
```

### 4.2 Contract and TLS primitive checks rerun

Command, from the repository root, using an isolated throwaway virtual environment with jsonschema 4.26.0:

```shell
uv venv -p 3.12 <scratch>/preflight-venv
uv pip install -p <scratch>/preflight-venv/bin/python jsonschema 'jsonschema[format]'
<scratch>/preflight-venv/bin/python -I docs/implementation/FOUNDATION-PREFLIGHT.py --tls-smoke
```

Executed 2026-11-26T21:59:30-08:00. Exit status 0.

| Check | Outcome |
|---|---|
| 64 projected tool schemas, 8 representative assertions, configuration meta-schema, 8 protocol declarations | PASS |
| Contract file SHA-256 | PASS, identical to Section 3 |
| Loopback TLS with explicitly trusted ephemeral certificate | PASS, negotiated TLSv1.3 |
| Untrusted certificate and wrong hostname rejected | PASS |

The scope limits stated in Section 3 still apply: these are primitive checks, not F-G03 or architecture acceptance evidence.

### 4.3 Candidate package versions observed on PyPI

Queried from `https://pypi.org/pypi/<name>/json` on 2026-11-26. These are observations, not pins.

| Package | Latest observed | Declared license | Requires-Python |
|---|---|---|---|
| mcp | 2.3.0 | MIT | >=3.10 |
| mcp-types | 2.3.0 | MIT | >=3.10 |
| fastapi | 0.165.0 | MIT | >=3.11 |
| uvicorn | 0.54.0 | BSD-3-Clause | >=3.10 |
| hypercorn | 0.18.0 | MIT | >=3.10 |
| httpx | 0.29.0 | BSD-3-Clause | >=3.10 |
| pydantic | 2.14.4 | MIT | >=3.10 |
| pyyaml | 6.0.4 | MIT | >=3.10 |
| jsonschema | 4.26.0 | MIT | >=3.10 |
| pytest | 9.2.0 | MIT | >=3.10 |
| pytest-asyncio | 1.5.0 | Apache-2.0 | >=3.10 |
| ruff | 0.17.6 | MIT | >=3.7 |
| mypy | 2.4.1 | MIT | >=3.10 |

Declared package metadata licenses are not a substitute for the dependency license review required by AGENTS.md Section 8; transitive review remains open.

### 4.4 MCP SDK 2.3.0 inspection

`mcp==2.3.0` was installed into an isolated throwaway environment and its installed source was inspected. It resolved these runtime dependencies: anyio 4.16.0, cryptography 50.0.2, httpx2 2.16.2, httpcore2 2.16.2, jsonschema 4.26.0, mcp-types 2.3.0, opentelemetry-api 1.45.2, pydantic 2.14.4, pyjwt 2.15.1, python-multipart 0.0.34, sse-starlette 3.7.1, starlette 1.10.0, truststore 0.10.5 and uvicorn 0.54.0, plus their support packages.

Findings:

1. `mcp_types.version` declares `MODERN_PROTOCOL_VERSIONS = ("2026-07-28",)` and `HANDSHAKE_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")`. The deprecated `SUPPORTED_PROTOCOL_VERSIONS` is the union of both.
2. `StreamableHTTPSessionManager._handle_request` routes by the `MCP-Protocol-Version` header only. A request whose header is present and not a handshake version goes to the modern handler. A request with **no header**, or with a handshake version, is served by the legacy stateful or stateless handshake path. This confirms the Section 2 risk: mounting the session manager unwrapped would accept legacy clients.
3. The modern path rejects `initialize` with error `-32022` (unsupported protocol version) and data listing the supported modern versions. `mcp.shared.inbound.classify_inbound_request` validates the per-request `_meta` envelope, header and body consistency (`MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name`) and the supported version. `find_duplicated_routing_header` detects duplicate routing headers. Both are in a public, non-underscored module.
4. The modern HTTP entry point `handle_modern_request` lives in the private module `mcp.server._streamable_http_modern`. Section 2 forbids relying on private SDK internals.
5. OpenTelemetry is used only through `opentelemetry-api`. No OpenTelemetry SDK or exporter is installed as a dependency, and a source comment in `mcp/server/lowlevel/server.py` states that its spans are no-ops until an exporter is configured. The SDK's OpenTelemetry page (https://py.sdk.modelcontextprotocol.io/run/opentelemetry/, read 2026-11-26) states the same: with no OpenTelemetry SDK and no exporter installed, span creation is a no-op. A limited runtime observation is in Section 4.5.
6. The SDK depends on `httpx2` and `httpcore2` 2.16.2 (BSD-3-Clause; PyPI metadata names Tom Christie as author and https://github.com/pydantic/httpx2 as source). They are a separately published fork of `httpx`/`httpcore`, not the `httpx` 0.29.0 package. See Section 4.7.
7. The SDK's "Serving legacy clients" page (https://py.sdk.modelcontextprotocol.io/run/legacy-clients/, read 2026-11-26) states that both protocol eras are always served and that there is no option, allowlist or setting on `streamable_http_app()`, `run()` or the session manager to reject or disable an era. Current-only enforcement therefore has to be implemented in front of the SDK.
8. The SDK client's default `mode="auto"` performs discovery and falls back to the `initialize` handshake. Passing `mode="2026-07-28"` adopts that revision directly with no fallback. Grenslan-provided clients must use the explicit revision.
9. The high-level `MCPServer` derives tool schemas from Python type annotations. The low-level `mcp.server.Server` publishes the `Tool.input_schema` and `Tool.output_schema` given to it unchanged and returns `CallToolResult.structured_content` as built, but does not validate arguments against the advertised schema (https://py.sdk.modelcontextprotocol.io/advanced/low-level-server/, read 2026-11-26). TC-047 requires publishing the canonical projected schemas, so the low-level server with Grenslan-side validation is the fitting integration.

Candidate approach (validated by the spike in Section 4.5): a Grenslan ASGI gate in front of the public session manager that admits only `POST /mcp` with exactly one `MCP-Protocol-Version: 2026-07-28` header. It rejects absent, duplicate, handshake-era and unknown versions with the specified unsupported-version or validation response before the request reaches the SDK, so the legacy handler is unreachable. It also rejects GET and DELETE on `/mcp`, and no session ID is issued. Request-scoped cancellation and the standards-compatible MCP authorization profile remain to be validated in F03.

### 4.5 MCP ingress spike

A disposable spike is kept for reproduction in `docs/implementation/preflight/mcp-ingress/`. `spike_server.py` builds a low-level `mcp.server.Server` that publishes the canonical `web_search` input and output schemas projected from `docs/contracts/TOOL_SCHEMAS.json`. It mounts the SDK's public `streamable_http_app(stateless_http=True, transport_security=...)` behind a `ModernOnlyGate` ASGI wrapper, served by uvicorn 0.54.0 with direct TLS (`ssl_context_factory` setting `minimum_version = TLSv1_2`). The gate:

- answers anything other than `POST /mcp` with 405 and `Allow: POST`;
- rejects a present `Origin` not on the allowlist with 403;
- requires exactly one valid `Authorization: Bearer` value (a fixed test-only token in the spike) and answers otherwise with 401;
- requires exactly one `MCP-Protocol-Version` header: absent or duplicated gives 400 with JSON-RPC `-32020` (HeaderMismatch), and any value other than `2026-07-28` gives 400 with `-32022` and `{"supported": ["2026-07-28"], "requested": ...}`;
- strips `Mcp-Session-Id` and `Last-Event-ID` before delegating, so the SDK never sees them.

`spike_check.py` drives it with the SDK client pinned to `mode="2026-07-28"` over an `httpx2.AsyncClient` that trusts only a throwaway private test CA, plus raw HTTP and socket probes. `run.sh` creates the test CA and server certificate in a temporary directory, runs both scripts and deletes everything on exit.

Command, from the repository root, with `mcp==2.3.0` installed in an isolated environment:

```shell
docs/implementation/preflight/mcp-ingress/run.sh <venv>/bin/python 18444
```

Executed 2026-11-26T22:38:59-08:00 on the host in Section 4.1. Exit status 0, 27 of 27 checks passed:

| Check | Observed |
|---|---|
| Pinned modern client `tools/list` | `["web_search"]` |
| Discovered input and output schemas equal the canonical projection | Equal |
| `tools/call` structuredContent validates against the canonical output schema (Draft 2020-12 with format checking) | Valid |
| Forged `application_id` argument | Tool error, not executed |
| Client protocol version | `2026-07-28` |
| `server/discover` `supportedVersions` | `["2026-07-28"]` only |
| `Mcp-Session-Id` on modern responses | Never present |
| Missing `MCP-Protocol-Version` | 400, `-32020` |
| Handshake-era `initialize` without the header | 400, `-32020`, no session |
| Declared `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05`, `2099-01-01` | Each 400, `-32022`, supported list `["2026-07-28"]` |
| Duplicate `MCP-Protocol-Version` | 400, `-32020` |
| `GET /mcp`, `DELETE /mcp` | 405 |
| Disallowed `Origin` | 403 |
| Invalid bearer | 401 |
| `Mcp-Name` not matching body tool name | 400, `-32020` (SDK validation after the gate) |
| Forged `Mcp-Session-Id` | Ignored, not echoed |
| SDK client in `mode="legacy"` | Connection fails |
| Untrusted CA; wrong hostname (`127.0.0.1` against a `localhost` certificate) | Both rejected |
| TLS 1.1-only client | Handshake refused |
| Plaintext HTTP to the TLS port | No HTTP response |
| Negotiated version, default client | TLSv1.3 |

Telemetry observation: during a further run, the server process's sockets were sampled eight times at 250 ms intervals. Only loopback connections were observed; no non-loopback peer was seen. The environment had only `opentelemetry-api` installed and no `OTEL_*` variables. This is a limited observation, not an egress proof; connection-level outbound evidence belongs with the container egress work.

Scope: the spike validates the protocol gate, schema projection and direct TLS on loopback with a test credential. It is not the Grenslan ingress implementation and does not establish F-G02, F-G03 or F-G04. Not covered: request-scoped cancellation on stream close, the standards-compatible MCP authorization profile (the low-level `streamable_http_app` accepts `token_verifier` and `auth` settings, not yet exercised), delegated identity headers, certificate replacement, and the REST route.

### 4.6 Resolver and lock

uv 0.13.10 was installed into an isolated environment (the host's global uv 0.8.8 was not changed) and exercised on a throwaway project with `requires-python = ">=3.12,<3.13"`, runtime dependencies `mcp==2.3.0`, `jsonschema==4.26.0`, `pyyaml==6.0.4`, a `dev` dependency group (`pytest==9.2.0`, `pytest-asyncio==1.5.0`, `ruff==0.17.6`, `mypy==2.4.1`) and the `uv_build>=0.13.10,<0.14` build backend.

| Step | Result |
|---|---|
| `uv lock` | `uv.lock` format `version = 1`, `revision = 5`, 262 SHA-256 artifact hashes |
| `uv sync --locked` | Installed; package and dependencies import |
| Delete `.venv`, then `uv sync --frozen --offline` | Reinstalled from the local cache with no network access |
| `uv export --frozen --format requirements-txt` | 124 requirement lines, for tooling that needs a requirements file |

uv and uv_build are dual-licensed MIT OR Apache-2.0 per PyPI metadata.

### 4.7 HTTP client stack

The MCP SDK brings `httpx2`/`httpcore2` 2.16.2. Adding `httpx` 0.29.0 for discovery would put two parallel HTTP client stacks in the runtime. `httpx2` is the leading candidate for discovery transport because it is already a required dependency. The deciding test is the outbound-enforcement spike: the transport must allow Grenslan to control and verify the actual connection target (resolved-address pinning, redirect and DNS-change handling, TLS verification and credential scoping). Until that test passes, neither stack is selected for discovery traffic.

### 4.8 Outbound enforcement spike

A disposable spike is kept in `docs/implementation/preflight/egress/`. `egress_spike.py` implements an `httpcore2.AsyncNetworkBackend` (`PolicyBackend`) that receives every outbound TCP connection the pool makes. For each one it:

1. resolves the hostname once through a substitutable resolver;
2. rejects the name if **any** resolved address is prohibited, so a mixed public/private answer cannot be used to reach a private address;
3. connects to the checked IP literal through the public `httpcore2.AnyIOBackend`, so no second resolution happens between check and connect;
4. reads the connected socket's peer address and closes the connection if it differs from the checked target.

The address policy denies multicast, every address for which Python's `ipaddress` `is_global` is false, and the cloud metadata addresses `169.254.169.254` and `fd00:ec2::254`. For IPv6 it also extracts IPv4 addresses embedded through IPv4-mapped, NAT64 (`64:ff9b::/96`), 6to4 and Teredo forms and applies the same policy to them. Since 2026-12-04 it also extracts them from IPv4-compatible (`::/96`) and IPv4-translated (`::ffff:0:0:0/96`) forms, and those two ranges and the site-local `fec0::/10` are never public, because Python's `is_global` accepts them (RETRIEVAL-VALIDATION §16). This is required: Python 3.12 classifies `64:ff9b::7f00:1`, which embeds `127.0.0.1`, as global. Approved non-global destinations are explicit `(address, port)` scoped exceptions. Redirects are not followed by the pool. A Grenslan-side loop re-applies scheme and destination checks on every hop and sends a credential only when the request origin equals the credential's origin.

Command, from the repository root:

```shell
docs/implementation/preflight/egress/run.sh <venv>/bin/python
```

Executed 2026-11-26T22:42:51-08:00. Exit status 0, 20 of 20 checks passed:

| Check | Observed |
|---|---|
| 21 hostile address classes (RFC 1918, CGNAT, loopback, link-local, metadata, unspecified, broadcast, multicast, IPv6 loopback/unspecified/link-local/ULA, IPv4-mapped loopback and metadata, NAT64-embedded loopback and metadata, 6to4- and Teredo-embedded addresses, AWS IPv6 metadata, benchmarking range) | All denied |
| Public example address | Permitted by policy (no connection made) |
| `127.1`, `2130706433`, `0x7f000001`, `0177.0.0.1`, `localhost` | Each denied on its resolved address `127.0.0.1` |
| Scoped loopback fixture exception | Reachable on the approved port only; another port on the same address denied |
| Resolver answering one public and one loopback address | Name rejected; no connection attempted |
| Resolver whose answer changes after the first lookup | One resolution; connection pinned to the checked address |
| Redirect from an allowed fixture to `169.254.169.254` | Denied before connecting |
| Cross-origin redirect from the HTTP fixture to the HTTPS fixture | Followed under policy; bearer credential sent on the first hop only, absent on the second (server-side observation) |
| Pinned connection with a certificate valid for the requested hostname | Accepted |
| Pinned connection where the certificate does not match the requested hostname | Rejected, `CERTIFICATE_VERIFY_FAILED: Hostname mismatch` |
| Default trust store against the private test CA | Rejected |
| `file://` URL | Denied before any connection |

Findings:

- `httpcore2` alone provides the needed control point through its public `network_backend` parameter. `httpx2.AsyncHTTPTransport` does not expose `network_backend`, so the discovery client should use `httpcore2` directly, or a Grenslan transport built on it, rather than `httpx2` or `httpx`. This resolves Section 4.7 in favor of not adding `httpx`.
- `httpcore2` does not read proxy environment variables, so an environment `HTTP_PROXY` cannot silently route traffic around the policy.
- **Open design gap:** this enforcement runs inside the Grenslan process. It cannot govern outbound traffic that SearXNG, a separately supervised process, makes to its upstream engines, which PRP-001 F05 and AD requirements on outbound destination enforcement require. Candidate designs, which need validation and maintainer review: (a) configure SearXNG's outgoing requests to use a Grenslan-operated local egress proxy that applies the same policy, combined with an operating-system or container-network rule that prevents the SearXNG process from connecting anywhere else; (b) a container network policy alone. SearXNG documents `outgoing.proxies` (https://docs.searxng.org/admin/settings/settings_outgoing.html, read 2026-11-26), with `all://` routing to HTTP, HTTPS, SOCKS4, SOCKS5 or `socks5h` proxies; with `socks5h` the proxy performs name resolution, so a Grenslan `socks5h` egress proxy could apply the same `PolicyBackend` checks. The same page shows SearXNG's outgoing client is based on `curl_cffi`. The maintainer directed on 2026-11-26 that SearXNG's actual outbound requests be examined first, to determine whether and how they are a problem, before an egress design is chosen. Proxy settings are cooperative, so option (a) would still need an enforced restriction on the SearXNG process's direct egress; a non-privileged way to apply one inside the primary container has not been verified. **Follow-up, 2026-11-27:** SearXNG's actual outbound requests were examined as directed; the results and a proposed design are in `docs/implementation/SEARXNG-EGRESS.md` (Option A and decisions S1–S6, approved by the maintainer on 2026-11-27 and implemented in Section 6.4).

Scope: loopback fixtures and substitute resolvers only; no external network traffic, browser or worker traffic. Not F-G13 or F-G14 evidence.

### 4.9 Discovery provider interfaces

Primary-source verification of SearXNG and the five specialized providers, performed 2026-11-26, is recorded in `docs/implementation/preflight/PROVIDER-APIS.md`, with each fact tagged as documented, read from published source, observed in one anonymous live call, or inferred, and with source URLs. No credential, email address or other identifying value was sent to any provider. Summary of facts that shape adapter design:

| Provider | Endpoint and version | Paging limits | Rate limits and credentials | Notice or license obligations |
|---|---|---|---|---|
| SearXNG | `/search?format=json`; images tagged `YYYY.MM.DD-<commit>`, no git tags or releases | `pageno` | JSON format disabled by default (403 until enabled in `search.formats`); limiter off by default and needs Valkey if enabled | AGPL-3.0; corresponding source at the image's commit |
| arXiv | `https://export.arxiv.org/api/query`, unversioned | 2000 per call, 30000 total | 1 request per 3 s, single connection, across all operator machines; no key | Metadata CC0; e-prints may not be stored and served without permission; acknowledgment statement requested |
| Crossref | `https://api.crossref.org/works`, live spec 4.11.3 | `rows` ≤ 1000, `offset` ≤ 10000, cursors expire after 5 min idle | Public lists 1/s, concurrency 1; polite (`mailto`) 3/s, concurrency 3 | Metadata largely uncopyrightable; abstracts may be copyrighted |
| PubMed (E-utilities) | `https://eutils.ncbi.nlm.nih.gov/entrez/eutils/` | ESearch returns only the first 10000 PubMed records per query | 3/s without key, 10/s with `api_key`; `tool` and `email` must be registered with NCBI | NCBI disclaimer must be evident to users; abstracts may be copyrighted |
| OpenAlex | `https://api.openalex.org/works`, unversioned path with tracked deprecations | `per_page` ≤ 100; page × per_page ≤ 10000; cursor beyond first page needs a key | Daily USD budget: $0.10 keyless, $1 with free key; search costs $0.001; 10/s keyless, 30/s with key; `Retry-After` on 429; polite pool and `mailto` withdrawn in 2026 | CC0 |
| GitHub | `https://api.github.com/search/*`, `X-GitHub-Api-Version: 2026-03-10` (requests without it default to `2022-11-28`) | 1000 results per search, `per_page` ≤ 100 | `User-Agent` required; search 30/min authenticated, 10/min unauthenticated; code search requires a token; `retry-after` / `x-ratelimit-reset` on secondary limits | Repository content licensed per repository; API terms not yet read |

Items needing maintainer review before the dependent adapter work:

1. SearXNG application server for a plain supervised process: Granian is described as the future replacement for uWSGI but is "only officially supported in the Installation container"; uWSGI remains the documented non-container path. Decided by the maintainer on 2026-11-27: Granian, as in the official image, on a Unix socket (SEARXNG-EGRESS.md S4).
2. OpenAlex `relevance_score` includes a capped citation-count boost, and `rerank=true` applies a model. Approved by the maintainer on 2026-11-26, the handling under AGENTS.md Section 2 ranking rules is to preserve and label the provider's own order, never enable `rerank`, and apply no Grenslan-side popularity weighting. SearXNG engine `weight` values are likewise left at their default of 1.
3. Operator-level provider identities and keys (Crossref `mailto`, NCBI `tool`/`email`/`api_key`, OpenAlex and GitHub keys) are optional configuration and never derived from consumer identity. OpenAlex without a key cannot follow cursors, and GitHub code search is unavailable without a token; both must be reported as limitations, not empty results.
4. Whether arXiv e-prints may be cached or delivered to consumers affects later retrieval and artifact milestones; it is a licensing question outside PRP-001 discovery scope.

Unverified items are listed at the end of `PROVIDER-APIS.md` and remain open.

### 4.10 Selected and proposed foundation choices

| Choice | Status | Basis |
|---|---|---|
| Python 3.12 (`>=3.12,<3.13`) | Selected | Host Python 3.12.3; all candidates declare `>=3.10` or lower except FastAPI `>=3.11`; uv lock and spike executed on 3.12 |
| uv 0.13.10, `uv.lock`, `uv_build` backend, `pyproject.toml` with src layout | Selected | Section 4.6 |
| MCP protocol revision 2026-07-28 | Selected | Current stable revision per primary specification (Section 2); TC-001 review reference |
| `mcp==2.3.0`, `mcp-types==2.3.0` | Selected for the foundation lock | Latest release on PyPI 2026-11-26; Sections 4.4–4.5. Release security advisories not yet reviewed |
| Low-level `mcp.server.Server` behind a Grenslan modern-only ingress gate | Selected | Sections 4.4–4.5 |
| uvicorn 0.54.0, direct TLS, minimum TLS 1.2 | Selected | Section 4.5; already a required SDK dependency |
| Starlette (required by the SDK) for the REST route instead of adding FastAPI | Selected; approved by maintainer 2026-11-26 | PRP-001 names FastAPI/ASGI as reference candidates. The foundation REST surface is one `POST /api/v1/tools/{tool_name}` route validated against the canonical registry with jsonschema; FastAPI's model-driven validation and OpenAPI generation would duplicate that and add a dependency. AGENTS.md Section 4 discourages frameworks added for anticipated features |
| jsonschema 4.26.0 with the `format-nongpl` extra as the wire validator | Selected | Sections 3 and 4.11; SDK already depends on jsonschema |
| Discovery HTTP client: `httpcore2` (already required by the SDK) with a Grenslan policy network backend; no `httpx` | Selected | Section 4.8. The approved SearXNG egress design keeps it: SearXNG reaches upstream only through Grenslan's egress proxy, which opens every tunnel through `PolicyBackend` (Section 6.4) |
| Configuration parser: PyYAML 6.0.4 safe loader, restricted to plain data | Selected | Section 6.3 (`config/yaml_loader.py`) |
| SearXNG build: commit `df67eb6c2608c5b2f909ed7c42b0a4bd3823f78f`, version `2026.9.21+df67eb6c2`, hash-locked environment | Selected; packaging route settled with the maintainer 2026-11-27 (SEARXNG-EGRESS.md S6) | `packaging/searxng/SOURCE`, `requirements.lock`; DEPENDENCIES.md |
| SearXNG application server: Granian 2.8.3 on a Unix socket, as in the official image; uWSGI not used | Selected; approved by maintainer 2026-11-27 (SEARXNG-EGRESS.md S4) | Section 6.4 |

### 4.11 Package bootstrap

The repository now has `pyproject.toml` (src layout, `uv_build` backend, exact direct pins, `[tool.uv] required-version = ">=0.13.10,<0.14"`), `uv.lock`, the `grenslan` package containing only its version, `tests/unit/test_contract_registry.py` (since moved to `tests/unit/contracts/test_adopted_contract_files.py`), `scripts/check.sh`, `docs/implementation/DEVELOPMENT.md` and `docs/implementation/DEPENDENCIES.md`.

Direct runtime pins: `mcp==2.3.0`, `mcp-types==2.3.0`, `starlette==1.10.0`, `uvicorn==0.54.0`, `httpcore2==2.16.2`, `anyio==4.16.0`, `jsonschema[format-nongpl]==4.26.0`. Dev pins: `pytest==9.2.0`, `pytest-asyncio==1.5.0`, `ruff==0.17.6`, `mypy==2.4.1`, `types-jsonschema==4.26.0.20261006`. These are the bootstrap pins. PyYAML 6.0.4, the configuration parser, was added in F04 (Section 6.3).

License finding: `jsonschema[format]` depends on `rfc3987`, declared GPL-3.0-or-later. The `format-nongpl` extra replaces it with MIT and Apache-2.0 validators and is used instead. The preflight script in Section 3 was run with the `format` extra in a throwaway environment only. The installed set contains no GPL-family license; `fqdn` (runtime) and `pathspec` (dev) are MPL-2.0. Details are in `DEPENDENCIES.md`.

Clean-environment reproduction, executed 2026-11-26T22:46:34-08:00: the files git would commit were copied into an empty directory and installed with uv 0.13.10 using an **empty** uv cache.

| Step | Command | Result |
|---|---|---|
| Install | `uv sync --locked` | PASS |
| Lint | `uv run --locked ruff check` | PASS |
| Format | `uv run --locked ruff format --check` | PASS |
| Type check | `uv run --locked mypy` | PASS, no issues in 2 source files |
| Tests | `uv run --locked pytest` | PASS, 69 passed |
| Offline reinstall | delete `.venv`; `uv sync --frozen --offline`; `uv run --frozen --offline pytest` | PASS, 69 passed |

The 69 tests check the adopted contract files: Draft 2020-12 dialect, 32 tools, 64 projected object schemas valid against the meta-schema, rejection of a caller-supplied `application_id`, `uri` format checking available without the GPL extra, and the provider configuration schema. They are not service tests. The maintainer chose not to use hosted CI workflows; `scripts/check.sh` runs the same checks locally and can be invoked by any CI system. The host's global uv was later upgraded to 0.13.10 by the maintainer.

### 4.12 Knowledge-base coverage

The local research knowledge base contains SearXNG, Crossref REST API and arXiv API documentation. Adding the MCP specification, the MCP Python SDK, PubMed E-utilities, OpenAlex and the GitHub REST search API was first attempted on 2026-11-26 and did not complete, because the knowledge-base service could not reach its local embedding provider; verification of those sources used the primary URLs directly. All five were crawled on 2026-11-28 and are now searchable there, with code examples extracted for the MCP specification, the MCP Python SDK, OpenAlex and the GitHub REST API (none for PubMed). Earlier verification against the primary URLs stands.

## 5. Remaining preflight in development workspace

| Work | Next evidence |
|---|---|
| Repository readiness | Complete (Section 4.1). |
| Python and resolver | Selected and bootstrapped (Sections 4.6, 4.10, 4.11). ARM64 compatibility and security advisory review remain open. |
| MCP SDK / ingress spike | Gate validated (Section 4.5); SDK and types selected (Section 4.8). Request cancellation and the MCP authorization profile are implemented in F03 (Section 6.2). Security advisories for the pinned versions remain to be reviewed before release. |
| TLS and identity | Direct TLS with private test CA validated for MCP (Section 4.5). REST, delegation headers and certificate replacement by restart are implemented and tested in F03 (Section 6.2). |
| Provider config | Complete: safe parser and cross-field scope and registry checks with sanitized fixtures (Section 6.3). |
| Outbound enforcement | Complete. In-process mechanism validated (Section 4.8). SearXNG upstream egress: Option A (namespace-confined process, egress proxy on a Unix socket) approved by the maintainer on 2026-11-27 and validated (Section 6.4, SEARXNG-EGRESS.md). |
| SearXNG | Complete for one host. Build pinned, Granian selected (Section 4.10) and process isolation and upstream egress control validated (Section 6.4). Open: the workaround for Ubuntu 23.10 and later (AppArmor user-namespace restriction), arm64 and rootless Docker (Section 6.4 limitations). |
| Specialized providers | Complete for review: five adapters with fixtures and approved live smoke queries (Section 6.5). Keyed behavior not checked live; unverified items listed in `PROVIDER-APIS.md`. |
| Execution and resource defaults | Bounded admission, operations and cancellation implemented (Section 6.6). The `execution` values are configuration without built-in defaults; measured recommendations remain open. No telemetry is added. |
| Container availability | Complete for one host (Docker Engine 29.8.2 on WSL2, x86_64): the nonprivileged image passed the smoke, certificate replacement and offline installation tests in the gate run (Section 6.7). Ubuntu 23.10 and later, arm64 and rootless Docker remain open. |

Complete applicable rows before the dependent code work. The approved PRP permits documentation, validation and independent work packages within scope; do not mark the preflight complete merely because initial checks pass. Architecture acceptance status is recorded in `ACCEPTANCE-STATUS.md` from executed tests only: 12 verified, 58 partial, 50 unverified, of 120.

## 6. Implementation progress

### 6.1 F02: canonical contracts and common dispatch

Implemented in `src/grenslan/contracts/` and `src/grenslan/service/`:

| Component | Behavior | Contract basis |
|---|---|---|
| `contracts/registry.py` | Loads the packaged registry, a byte-identical copy of `docs/contracts/TOOL_SCHEMAS.json` kept in sync by `scripts/sync-contracts.sh` and checked by a test. Projects each of the 32 tools' input and output schemas, plus `UploadResult`, into self-contained Draft 2020-12 schemas. Validates with format checking. Error reports give the JSON pointer and keyword but never the supplied value. | TC-047, TC-049 |
| `contracts/json_input.py` | Strict body decoding. Rejects duplicate keys, `NaN`/`Infinity`, non-object bodies, invalid UTF-8, a byte-order mark, trailing data, oversized bodies (checked before parsing) and nesting deeper than 64 (checked before the recursive parser runs). | TC-047, TC-049 |
| `contracts/envelope.py` | Typed `IssueCode`, `Status` and `Issue`. The `completed`/`partial`/`failed`/`accepted` builders enforce the envelope invariants. Tests check the enums against the schema vocabulary. | TC-005, TC-007, TC-008, TC-050 |
| `service/profiles.py` | The basic/technical/advanced/full/custom tool profiles. Capability and operation tools are always included. A profile limits exposure and never grants authority. | TC-043, TC-054, AD-429 |
| `service/context.py` | Trusted `InvocationContext`. The application namespace is required and no identity comes from tool arguments. | TC-048 |
| `service/dispatch.py` | The dispatcher shared by MCP and REST. Checks run in this order: registry → authorization policy → implemented and in profile → input schema → handler semantic checks → handler. It assigns the request ID, freezes the arguments, contains handler exceptions as an `internal_error` issue that carries no detail, lets cancellation propagate, and validates every returned envelope against the tool's output schema. Tools without a handler return an explicit `unsupported_capability` failure, not a stub. | TC-005, TC-042, TC-047–050, TC-054; PRP-001 §7 |

Validation on 2026-11-26 (WSL2 Linux x86-64, Python 3.12, uv 0.13.10, `uv run --locked`):

- `pytest`: 465 passed (unit tests only). This covers forged context fields (`application_id`, `user_id`, `agent_id`, `instance_id`, `permissions`, `request_id`) added to an otherwise valid request for all 32 tools, conflicting selectors, format validation, non-reflection of supplied values, and failure envelopes valid for all 32 tools.
- `ruff check`, `ruff format --check`, `mypy` (strict): clean.
- Mutation checks. When the closed-object rule is removed from projected schemas, all 192 forged-context tests fail. Skipping the authorization check, or skipping output validation, fails the corresponding dispatcher test. Each mutation was reverted.

Provider configuration, added in `src/grenslan/config/`:

| Component | Behavior | Contract basis |
|---|---|---|
| `config/yaml_loader.py` | PyYAML 6.0.4 safe loader, restricted to plain data. Rejects duplicate keys, every explicit tag (executable `!!python/*`, custom, `!!binary`, `!!set`, `!!str`), anchors, aliases, merge keys, unquoted timestamps, non-finite floats, non-string keys, a non-mapping root, multiple documents, oversized text and nesting deeper than 32. Structure is checked on the parser event stream before composition, so deep nesting cannot exhaust the stack. Errors give the line number but no content, including no source snippet. | PC-059; F-G15 (YAML portion) |
| `config/provider_config.py` | Validates against the packaged byte-identical copy of `PROVIDER_CONFIG_SCHEMA.json`, then runs the cross-field checks listed below and reports every problem together. Returns an immutable `ProviderConfig`. `routes(family)` gives the executable route order: enabled instances only, and no intelligence route while `optional_intelligence_enabled` is false. | PC-059, PC-060 |
| `config/loader.py` | Reads the file with a size bound, decodes strict UTF-8, then parses and validates. Every failure is a `ConfigLoadError` carrying a line or JSON-pointer location. | PC-059 |

Cross-field checks implemented:
- implementation IDs resolve in an explicit `ImplementationSpec` registry with a matching family;
- route entries exist and their family matches the route;
- network, disclosure and credential scope references exist;
- a credential's purpose matches the provider family, and its network scope matches the provider's;
- every enabled search, retrieval, browser or intelligence provider (including internal SearXNG) has network and disclosure scopes;
- `offline` and `internal_only` modes reject public-web scopes on enabled providers;
- endpoints carry no user information and no credential-like query parameters, match an approved scheme, host and port destination of their scope, and use plain HTTP only where the scope sets `allow_outbound_http`;
- provider limit overrides do not exceed global limits;
- `adapter_settings` is rejected unless the implementation has an approved closed settings schema, and is validated against it;
- model-assisted OCR references an existing, enabled intelligence provider that declares `model_ocr`, with the master switch on;
- a browser's default profile is in `allowed_profiles`, and each allowed profile exists and uses the provider's engine.

Validation on 2026-11-26 (same environment): `scripts/check.sh` passed, with 538 unit tests. Mutation checks: disabling the limit-override check, the endpoint-destination check or the isolated-mode check each fails its tests, and each mutation was reverted.

Interpretations, approved by the maintainer on 2026-11-27:
- (a) Credential-like query parameters are detected by name, using the markers key, token, secret, password, passwd, auth, signature, sig and credential. Any query parameter whose name contains one of these is rejected.
- (b) An enabled intelligence provider while `optional_intelligence_enabled` is false is not a configuration error. It simply never executes.
- (c) In `offline` and `internal_only` modes, destinations are not yet checked statically for private addresses. Runtime egress enforcement (Section 4.8) remains authoritative.

Typed records and argument bounds, added 2026-11-27:

| Component | Behavior | Contract basis |
|---|---|---|
| `providers/contract.py` | Runtime Provider Contract 1.0 types: common records and protocols, the search family, and the shared records it depends on (`Range`, `Region`, `Locator`, `Heading`, `Metadata`). A conformance test loads the adopted `PROVIDER_INTERFACES.py` and compares field names, order, annotations and defaults, protocol method signatures and every vocabulary alias. Construction enforces the PC-058 invariants: partial needs a value and an issue; failed, cancelled, timed_out and interrupted need an issue; issue codes are known and messages are 1–1000 characters; limits are positive (redirects and retries may be zero); a discovery has rank ≥ 1, carries a URL, image URL or source-page URL, and has unique `category_metadata` names; record tuples contain only their declared types. The other provider families are added with the milestones that implement them. | PC-055, PC-057, PC-058 |
| `contracts/requests.py` | Typed request records for `web_search`, `image_search`, `capabilities_get` and `operation_status`, `operation_results` and `operation_cancel`, built from schema-validated arguments. Omitted fields take the schema default, or `None` where the schema declares none. A test checks field names, required fields, defaults and enum vocabularies against the canonical schemas. Request-local semantic checks: `date_from` after `date_to`; a domain both included and excluded; `retrieve.max_sources` greater than `max_results`. | TC-047, TC-049 |
| `service/dispatch.py` (`ArgumentLimits`) | Operator bounds on string length (including property names), array size and nesting depth, checked breadth-first without recursion before schema validation, so decoded MCP arguments get the same protection as REST bodies. | TC-049 |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed, with 654 unit tests. Mutation checks: changing a provider record default, renaming a protocol parameter, removing an issue code, or reordering a request enum each fails the conformance tests. Each mutation was reverted.

F02 status: the work package's code is complete and its deliverables (schema conformance tests and the common authorized invocation boundary) exist, so the work package is in review.

Gate evidence:
- F-G01: the schema portion is satisfied: 32 tools, and packaged copies byte-identical to the adopted contracts. Installation and search startup remain.
- F-G16: dispatcher-level exposure and explicit `unsupported_capability` responses are evidenced. Capability-state projection (`capabilities_get`) belongs to F04, and search composition to F06.

Moved to later work packages by PRP-001:
- F04: ingress and authentication settings, environment overrides, and wiring the configured `ArgumentLimits` and request-size values.
- F03: the MCP and REST adapters on the dispatcher.

### 6.2 F03: secure ingress and trusted context

Implemented in `src/grenslan/server/`:

| Component | Behavior | Contract basis |
|---|---|---|
| `server/tls.py` | Server TLS context: TLS 1.2 minimum (1.3 negotiated when offered), compression and renegotiation disabled. Missing or unreadable certificate material fails with a generic error that does not echo file contents. | AD-428, TC-002 |
| `server/auth.py` | Operator-issued application credentials, held only as SHA-256 digests and compared in constant time. Exactly one `Authorization: Bearer` header of at most 4096 bytes is accepted; every failure carries the same message. A credential binds an application namespace, permitted tools and, only when delegation is allowed, the right to assert `Grenslan-User-Id`, `Grenslan-Agent-Id` and `Grenslan-Instance-Id`. Unknown `Grenslan-*` headers, duplicates, non-ASCII values and values outside the identity pattern get 400; delegation headers from a non-delegating credential get 403. The store is replaced as a whole for rotation and revocation and notifies watchers of revoked or changed records. | TC-003, TC-048 |
| `server/app.py` | When OAuth is configured, serves the protected resource metadata at `/.well-known/oauth-protected-resource` followed by the resource URI's path, without authentication. Request gate for every route: exactly one `Host` naming a configured host (else 400), and an `Origin`, when present, must be configured (else 403, before authentication). `Cache-Control: no-store` and `X-Content-Type-Options: nosniff` on every response. REST `POST /api/v1/tools/{tool}`: authentication, then `application/json` (UTF-8 only), then a body bounded by both the declared and the streamed length, then the common dispatcher. Statuses: 200, 202 for accepted, 400, 401 with a Bearer challenge, 403, 404, 405, 413. Artifact and upload routes are not registered until their milestones. | TC-048, TC-050 |
| `server/mcp_endpoint.py` | MCP Streamable HTTP on `POST /mcp`, revision 2026-07-28 only, using the SDK in stateless JSON-response mode behind a gate. Other methods get 405 with `Allow: POST`. A missing or duplicated `MCP-Protocol-Version` gets 400 with -32020; any other version, including every handshake-era version, gets 400 with -32022 and the supported list. Legacy session headers are stripped and no session is issued. Discovery lists only tools the trusted context may use, with the canonical projected schemas. Results carry the canonical envelope as `structuredContent`, with `isError` for failure statuses and a text copy bounded to 8 KiB. An unknown tool is a protocol error (-32602). | TC-001, TC-048, F-G02, F-G03 |
| `server/app_support.py` | Shared ingress pieces. `run_while_authorized` cancels in-flight work when its principal is revoked, changed or, for an access token, expires; REST then answers 401 and MCP a protocol error. | TC-048, AD-428 |
| `server/oauth.py` | MCP-compatible access tokens, validated locally as JWTs against operator-configured trusted issuers and public signing keys (RS256 or ES256 only; RSA at least 2048 bits, EC on P-256; private or symmetric key material refused at configuration). The token must name a configured issuer and a configured key whose algorithm matches its header. `iss`, `aud`, `exp` and `iat` are required, the audience must include the configured resource URI (RFC 8707), and the token must be current within the configured leeway and no longer-lived than the configured maximum. Headers that let a token choose its own key or alter processing (`jku`, `x5u`, `jwk`, `x5c`, `crit`, `b64`) and foreign `typ` values are refused. Each issuer maps to one application namespace; operator-mapped scopes give the tool permissions; an optional claim gives the user identity. Tokens never carry delegation. Every rejection has the same message. Replacing the issuer configuration revokes in-flight work admitted by a removed or changed issuer or key. Publishes the RFC 9728 protected resource metadata document. | TC-048 |
| `server/authenticator.py` | Looks up the bearer token among application credentials first, then, if OAuth is configured, validates it as an access token. The 401 challenge carries `resource_metadata` when OAuth is configured and `error="invalid_token"` when a token was presented and refused. | TC-048 |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 741 tests, of which 49 are integration tests against a real HTTPS server on loopback. They cover authentication failures, delegation and forged identity, unpermitted and unknown tools, content type and size limits, revocation of a pending request and of in-flight work on both interfaces, refusal of plaintext HTTP and of TLS below 1.2, rejection by a client that does not trust the test CA, TLS 1.3 negotiation, Host and Origin enforcement, protocol version rejection, the legacy `initialize` handshake and MCP discovery and calls through the SDK client in current-revision mode. Mutation checks: skipping the protocol version check (3 failures), the Origin check (2), the per-context tool filter (1), or the revocation watch (2) each fails the suite, and each mutation was reverted. The test server shuts down within two seconds, so a regression of this kind fails rather than hangs.

Authorization profile decision (maintainer, 2026-11-27): MCP-compatible access tokens are validated locally as signed JWTs against configured keys, not by token introspection. Operator-issued application credentials remain the primary profile. Basis: the intended consumers' existing identity infrastructure (one OIDC provider publishing RS256 keys, no introspection endpoints), no per-request call to an authorization server, and suitability for restricted networks. Trade-off: an access token cannot be revoked individually before it expires. Removing its issuer or key revokes it, and in-flight work stops at expiry.

Access-token validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 810 tests, 63 of them integration tests. Added: 55 validator unit tests (valid RSA and EC tokens; wrong audience, issuer, signing key or key ID; missing required claims; expired, not yet valid and over-long tokens; forbidden headers; unsigned and HMAC-with-public-key tokens; algorithm and key mismatch; malformed tokens; unsafe key configuration; revocation on issuer replacement) and 13 integration tests (metadata published only with OAuth configured, challenge parameters, token-authorized REST and MCP discovery and calls, scope enforcement, identity headers refused for tokens, cancellation at expiry and on issuer removal over both interfaces, static credentials unaffected), plus one confirming that an SDK client in `mode="auto"` settles on revision 2026-07-28. Mutation checks: disabling the audience check, the forbidden-header check, the expiry deadline, the token revocation watch or the metadata challenge each fails the suite, and each mutation was reverted.

Limitations of the access-token profile:
- Signing keys are configuration; key sets are not fetched from a JWKS URI at runtime. Key rotation means replacing the issuer configuration.
- An issuer maps to a single application namespace. Distinct namespaces for tenants of one authorization server need separate issuer entries.
- A token whose scopes grant no permitted tool is authenticated but sees no tools; the HTTP `insufficient_scope` step-up response is not used, consistent with tool-level authorization failures being tool results.
- Configuration is programmatic until F04 provides the operator configuration file and environment overrides.

Security diagnostics, revocation isolation and certificate handling, added 2026-11-27:

| Component | Behavior | Contract basis |
|---|---|---|
| `server/security_events.py` | One structured `WARNING` event on the `grenslan.security` logger per rejected or revoked request. The events are `authentication_failed`, `context_rejected`, `host_rejected`, `origin_rejected`, `authorization_denied`, `request_too_large` and `work_revoked`. Fields: interface, client address, application namespace and principal (`credential:<id>` or `token:<issuer>#<kid>`), a reason from a fixed vocabulary, and named details. Request-derived values (rejected `Origin` or `Host`) are reduced to printable ASCII and cut to 128 characters. Tokens, `Authorization` values, credential digests and rejected identity-header values are never recorded. Each event kind is limited per window; suppressed events are counted and reported with the next event of that kind. | PRP-001 F03; F-G14 (diagnostic redaction portion) |
| `server/auth.py`, `server/oauth.py` | Failures carry an internal reason (`missing`, `malformed`, `unknown_credential`; for tokens `expired`, `not_yet_valid`, `audience`, `issuer`, `unknown_issuer`, `unknown_key`, `signature`, `missing_claim`, `lifetime`, `header`, `scope`, `user_claim`, `malformed`) used only in the security event. The client still receives the same 401 and fixed message. | TC-048 |

Certificate replacement: AD-428 requires certificate material that is replaceable without rebuilding the container, and the architecture states that a controlled restart is sufficient. Certificate and key are read from the configured files at startup, so no live reload is implemented.

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 853 tests, 83 of them integration tests. Added:
- unit tests for event structure, attribution, sanitizing, bounding, rate limiting and failure reasons;
- 11 integration tests asserting the emitted events and that the sent token and rejected identity-header values do not appear in the log;
- revocation of one credential while another credential's request is in flight: the revoked request gets 401 and the other completes with 200;
- malformed MCP messages (invalid JSON, wrong JSON-RPC version, batch, non-object) and a `Mcp-Method` header that contradicts the body, all rejected with 400 before any handler runs;
- client rejection of an expired server certificate and of a wrong hostname;
- certificate files replaced at the same mounted paths and a restart: the new certificate is served, and a client trusting only the previous CA is rejected.

Mutation checks: logging the `Authorization` value, logging rejected identity-header values, dropping the MCP denial event, always reporting `expired` instead of `revoked`, removing the rate limit, and making credential replacement cancel all work each fail the suite. Each mutation was reverted.

F03 status: the work package's requirements are implemented and its deliverable is met: verified HTTPS MCP and REST calls against a real local TLS server with a private test CA, and no in-process transport shortcut. The work package is in review.

Gate evidence from F03 (foundation gates are assessed together at the milestone gate):
- F-G02: MCP 2026-07-28 discovery and invocation and REST equivalents over HTTPS; unsupported and handshake-era revisions, legacy `initialize`, other methods and plaintext rejected; no plaintext listener. Starting a foundation search with a deterministic fixture provider depends on F05 and F06.
- F-G03: trusted private CA accepted; untrusted CA, expired certificate and wrong hostname rejected; certificate replacement by restart without rebuild. Grenslan-provided clients (T-502) do not exist yet; they are checked when the SDK and CLI are built.
- F-G04: missing, invalid and revoked credentials denied; forged namespace and identity arguments rejected; unauthorized and duplicate delegation headers rejected; static credentials and access tokens go through the same dispatcher policy.
- F-G05: revoking one active credential does not cancel another credential's work. Isolation of cursors, caches and operations is shown with F06 and F07.
- F-G14: diagnostic output redaction for ingress. Source-credential and query-disclosure scoping belong to F05 and F06.

Limitations carried forward:
- Ingress settings, credentials, issuers, security-event limits and TLS file paths are constructed in code until F04 adds the operator configuration file. The security-event limits then become operator settings.
- Logging is the Python standard library's. Handler, format and destination are deployment configuration, to be documented with packaging.
- Queued work does not exist until F07; revocation of queued operations is verified there.

### 6.3 F04: configuration and provider registry (complete, for review)

Service configuration specification: `docs/implementation/SERVICE-CONFIGURATION.md`, decisions D1–D8 approved by the maintainer on 2026-11-27. Two clarifications were recorded while implementing it, both within D3: `oauth.leeway_seconds` and `oauth.max_token_lifetime_seconds` need a restart (they are not issuers); removing the `oauth` section revokes every access token immediately.

Provider registry and lifecycle:

| Component | Behavior | Contract basis |
|---|---|---|
| `providers/registry.py` | Implementations are registered explicitly in code by implementation ID and family. There is no package discovery and no loading by name from configuration. Configuration validation can select only registered implementations. Creating an instance checks its self-description against the registration: implementation ID, family, contract version 1.0, at least one capability, each capability unique and in the family, and a callable method for every lifecycle step and declared capability (`close_session` also for browsers). A mismatch, or a factory or `describe` failure, stops startup with a `ProviderRegistrationError` that names the provider but not the exception text. | PC-002, PC-004, PC-056 |
| `providers/runtime.py` | Disabled instances are never created and stay `disabled`. Enabled instances initialize concurrently, each within the lower of the global and instance `timeout_ms`, passing a `LifecycleContext` with that deadline and a cancellation signal. A failed result, an exception, an overrun or an invalid reported state makes that instance `unavailable` with a `provider_unavailable`, `internal_error` or `timeout` issue, without affecting the others or startup. Health refresh moves instances between `ready`, `degraded` and `unavailable` under the same deadline. Shutdown stops every created instance within its deadline and leaves it `stopped`, whatever it does. Eligibility for a capability follows the configured route order, keeping only `ready` or `degraded` instances that declare it; nothing is substituted when none qualifies. Provider exception text is never logged or reported. | PC-006, PC-010, PC-056; D8 |
| `tests/support/fixture_providers.py` | A controlled fixture search provider and configuration, registered only by tests through the same registry, so production cannot return test data or default to it. | PRP-001 F04 |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 879 tests; 26 cover registration and lifecycle. Mutation checks: skipping the method check, the family check or the state filter on eligibility, creating disabled instances, or removing the lifecycle deadline each fails the tests. Each mutation was reverted. Tests involving hung providers have an outer bound, so a missing deadline fails rather than hangs.

Service configuration and commands:

| Component | Behavior | Basis |
|---|---|---|
| `config/SERVICE_CONFIG_SCHEMA.json`, `config/service_config.py` | The service file is read with the restricted YAML loader, then checked against the schema (closed objects, no numeric defaults) and, if that passes, by cross-field checks reported together: listen host, allowed hosts (no port) and exact browser origins (no path, credentials or default port), all lowercased; permissions and scopes name registered tools; token digests unique; profiles exist, and custom profiles neither shadow built-in names nor list unknown tools; the OAuth resource is an `https` URL without query or fragment whose host is allowed; issuer values are `https` and unique. Problems give a location and reason, never the value. | D1, D2, AD-429, TC-043, TC-048, TC-049 |
| Environment overrides | Only the D5 allowlist applies, to a copy of the parsed file, before the same validation. A malformed value or any other `GRENSLAN_*` variable is a problem naming the variable, never its value. | D5 |
| `server/deployment.py` | Builds credentials (a credential profile narrows permissions and never adds to them), issuers from local JWKS files (strict JSON: no duplicate members or non-finite numbers; public RS256 or ES256 keys only), the authenticator, ingress settings, argument limits, the exposure profile and the security log. `AccessReloader` re-reads the service and key-set files: if everything is valid, credentials and issuers are replaced and only work whose grant was removed or changed is canceled; otherwise nothing changes and the problems are logged. Restart-only changes are logged and not applied. | D3, D4, F-G05 |
| `server/runner.py` | Validates both files, the TLS pair, the key sets and every provider declaration before binding the port; starts providers, serves HTTPS with forwarded headers ignored and no `Server` header, reloads on `SIGHUP` on the event loop, and shuts providers down on exit. | D6, D7, D8, AD-428 |
| `cli.py`, `grenslan` entry point | `check-config` (exit 1 with every problem), `serve`, and `credential new` (32 random bytes, URL-safe, printed once with its `token_sha256`). | D2, D6 |
| `providers/builtin.py` | The production implementation list. It contained no implementations at F04; F05 adds `searxng`. | PC-004 |
| `examples/service.yaml` | Reviewed sample. Its digests are placeholders that no token matches; a test validates it. | Section 2 |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 963 tests: 47 cover service configuration and overrides, 21 deployment and reload, 7 the commands, and 6 integration tests run the configured service over HTTPS. Those 6 cover authentication, a real `SIGHUP` revoking one credential while another keeps working, startup stopped before binding by invalid configuration, an unknown variable or a provider declaration mismatch, and a failed provider not stopping startup and still being shut down. Mutation checks: removing profile narrowing, the credential replacement on reload, strict key-set parsing, the unknown-variable check, the resource-host check, digest uniqueness, the default-port origin check or the profile-shadowing check each fails the tests. One mutation survived because a condition in the reload was redundant; it was removed. Each mutation was reverted.

Capability discovery:

| Component | Behavior | Basis |
|---|---|---|
| `service/capabilities.py` | `capabilities_get` lists each tool in the service profile and the caller's permissions: `unsupported` if not implemented; otherwise `enabled` when every provider capability it needs has a `ready` or `degraded` instance, `unavailable` when enabled instances declare it but none is serving, `disabled` when no enabled instance declares it. Enabled entries carry the serving declarations' formats and limitations, plus a fixed limitation when a serving instance is degraded. Tools the caller cannot see are omitted; requested by name they are `disabled` with no detail, and unknown names `unsupported`. The profile reported is the credential's profile if it has one, otherwise the service profile. Limits are the global output, download, timeout and concurrency limits. Provider identities, endpoints and health details are never reported. | TC-042, TC-043, PC-010, PC-064, AD-416 |
| `server/runner.py` | Every implemented tool declares the provider capabilities it needs in one table, which `capabilities_get` reports from; startup fails if a handler has no entry. | PC-064 |
| Credential and context | A credential's profile name is carried into the trusted invocation context; a change to it is a grant change, so reload treats it as revocation. | TC-043, D3 |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 979 tests; 15 unit tests and one integration test cover capability discovery. Mutation checks: dropping the permission or the profile filter, reporting hidden requested tools in full, collapsing `unavailable` into `disabled`, ignoring the credential profile, counting non-serving instances as eligible, or dropping the degraded limitation each fails the tests. Each mutation was reverted.

Limitations:
- The production service implements only `capabilities_get`; other permitted tools return `unsupported_capability` until search (F05, F06) and later work packages are wired in.
- Provider health is refreshed only on demand. The configuration defines no refresh interval, and none is invented.
- Reload reads small, size-bounded files on the event loop.

Registration verification and extensions (`PROVIDER-REGISTRATION.md`, decisions R1–R5 approved by the maintainer on 2026-11-27):

| Component | Behavior | Basis |
|---|---|---|
| `providers/MANIFEST_SCHEMA.json`, `providers/manifest.py` | Each implementation registers a dependency manifest: strict JSON, closed and bounded. Registration checks that its ID, implementation ID, version, family, contract version and platforms equal the self-description, and that the running platform (`linux-x86_64`, `linux-aarch64`, or `any`) is supported. Each listed distribution must be installed at its listed version, each listed file must match its SHA-256 digest (read in chunks), and each license notice must exist inside the manifest directory. Messages name the item, never file content. | R1–R3, PC-056, T-433 |
| `providers/registry.py` | Manifest verification is part of creating an enabled instance, so it runs before the port is bound. `ImplementationRegistry.check` registers every enabled instance without initializing it. Disabled providers are never verified. | R3, R5 |
| `cli.py`, `providers/builtin.py` | `check-config` performs registration. `main` and the built-in list accept an operator launcher's additional implementations; nothing is discovered from installed packages. | R4, R5, PC-004 |
| `docs/implementation/EXTENSIONS.md`, `tests/support/example_launcher.py` | Extension guide, with the fixture provider as a worked example that the tests run. | R4, PRP-001 F04 deliverable |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 1014 tests. 29 cover manifests, 4 registration with manifests, and 2 the launcher and `check-config` verification. The wheel contains the three packaged schemas. Mutation checks: skipping the digest, platform, distribution-version, license-notice or notice-path check, skipping manifest verification in the registry, registering disabled instances in `check`, or skipping registration in `check-config` each fails the tests. Each mutation was reverted.

Gate assessment for F04:
- **F-G15:** evidenced at the F04 level. Unknown, duplicate and unsafe YAML is rejected (F01 and the service file). A modified pinned executable fails verification. A failed optional provider leaves unrelated capabilities usable (`capabilities_get` stays `enabled`, and the service starts and serves). Unauthorized runtime installation, configuration or activation is denied by construction: registration exists only in code; configuration selects registered implementation IDs only; no tool's closed input schema accepts endpoints, modules or configuration. No dedicated test enumerates that last property across all 32 tools.
- **F-G16:** the capability-state and profile portions are evidenced. Search composition remains for F06.
- **F04 deliverables:** the validated configuration sample (`examples/service.yaml`), the extension documentation, and the provider capability and health tests are present.

Certificate issuance (`grenslan tls new`, added at the maintainer's request on 2026-11-27 because not every integration can issue certificates):

| Component | Behavior | Basis |
|---|---|---|
| `server/tls_issue.py`, `cli.py` | Creates an ECDSA P-256 server certificate (SAN host names and IP addresses, `serverAuth`, not a CA) signed by a new P-256 private CA (path length 0) or by an operator-supplied EC or RSA CA whose key must match it. Validity is required on the command line, bounded at 825 days for the server and 3650 for a CA, and the certificate cannot outlive its CA. All requests are validated before writing; existing files are never overwritten, including one that appears while writing; private keys are created with mode 0600 and a new directory with 0700. Output gives the configuration lines and CA path, never key material. Externally issued files remain fully supported. | AD-428 |
| `cryptography` | Now a direct runtime dependency, at the version already locked. | DEPENDENCIES.md |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 1035 tests; 21 cover certificate issuance, including real TLS handshakes through the issued CA (accepted for each name, rejected for another) and reissuing from an existing CA. Mutation checks: making the server key world-readable, dropping the overwrite check, opening without exclusive create, dropping the CA-lifetime check for a reused CA, the CA basic-constraints check, the key-match check or the name check each fails the tests. The first run left two mutations alive; tests for a file created during writing and for a reused CA expiring too soon were added. Each mutation was reverted.

F04 is complete for review. The SearXNG provider (F05) adds the first production implementation and manifest.


### 6.4 F05: outbound enforcement and SearXNG (complete for review)

SearXNG's outbound behavior was examined on 2026-11-27 as directed. The findings and the bundled-process design are in `docs/implementation/SEARXNG-EGRESS.md`. The maintainer approved option A and decisions S1–S6, and the tracker-rule decisions T1–T5, on 2026-11-27.

Connection-level outbound enforcement, used by every provider for external requests:

| Component | Behavior | Basis |
|---|---|---|
| `network/addresses.py` | Only globally routable unicast addresses are public. IPv6 forms carrying an IPv4 address (mapped, compatible, translated, NAT64, 6to4, Teredo) are also judged by the embedded address; the deprecated compatible, translated and site-local ranges are never public. Metadata (`169.254.169.254`, `fd00:ec2::254`), unspecified, multicast and broadcast addresses are never reachable, even for a destination that allows private addresses. | AD-400, PC-022 |
| `network/policy.py` | Applies a provider network scope. A URL must be absolute `http` or `https`, carry no user information, and match a listed `scheme://host:port` destination (host compared case-insensitively, without a trailing dot, IDNA-encoded, IP literals in canonical form) or, with `public_web`, any host over https on port 443. Other ports must be listed. Only a listed destination with `allow_private_address` may resolve to a private, loopback or link-local address. Plain `http` is for the local network only: it needs `allow_outbound_http` and a listed destination with `allow_private_address`, and at connection time every resolved address must be non-public. A host and port listed for http is held to non-public addresses whatever the scheme, because the connection layer does not see the scheme. The configuration check refuses an http destination without `allow_private_address`. | AD-400, AD-401, PC-022 |
| `network/backend.py` | The `httpcore2` network backend refuses a host and port the scope does not admit before resolving it. It resolves once per connection and refuses the name if any answer is prohibited. It connects to the checked address literal, not the name, and closes the connection if the peer is not that address. Unix sockets are refused. | AD-400, PC-022 |
| `network/client.py` | `OutboundClient` follows redirects itself, re-checking each hop, with a redirect limit. HTTP method and body follow 301/302/303/307/308 semantics. A `Credential` is bound to one origin and is attached only while the request stays there; after a redirect leaves it, it is never sent again. Credential headers cannot be passed as ordinary headers. TLS verification cannot be disabled, and TLS 1.2 is the minimum; a private CA bundle may be supplied. Proxy environment variables are ignored. The body size and the total time are bounded. Failures are classified as `denied`, `unresolved`, `connect`, `tls`, `timeout`, `redirect_limit`, `too_large` or `protocol`. | AD-398, AD-400, AD-401, PC-022, PC-023 |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 1115 tests; 80 in `tests/unit/network/test_outbound.py`. They run against loopback HTTP and HTTPS fixture servers and a substitutable resolver, with no external network access. Covered: hostile address classes; URL scope checks; names resolving to private, mixed or mapped addresses, which are refused without any connection; metadata addresses; single resolution per connection; proxy variables; redirects within and outside the scope, including an IP-literal redirect for an approved name and an https-to-http downgrade; redirect limits and method semantics; credential origin binding; certificate trust and name mismatch; refusing contexts with no verification or a TLS floor below 1.2; body size, timeout, and refused connections; and the backend's own refusal of unlisted targets and of a mismatched peer. Mutation checks: each of 16 weakenings was caught. They covered disabling the address check, the backend's target check, the peer check, connecting by name, per-hop URL checks, the metadata and embedded-IPv4 rules, the plain-HTTP rule, credential origin binding, credential-header refusal, the size bound, and the three standard-port rules for `public_web`.

Egress proxy for confined processes (S1, S3):

| Component | Behavior | Basis |
|---|---|---|
| `network/egress_proxy.py` | Listens on a new owner-only Unix socket; refuses to replace an existing file. Accepts only `CONNECT host:port HTTP/1.x`. Absolute-form requests get 405. Malformed lines, user information, path characters or bad ports get 400. A head over 8 KiB gets 431, even before it ends; an incomplete head gets 408 after the idle timeout. Each tunnel must be an approved https destination of the scope (403 otherwise), and is opened through `PolicyBackend`, so the resolution, address and peer checks are the same as Grenslan's own requests. Unresolvable or unreachable destinations get 502, a connect timeout 504, and tunnels beyond the limit 503. Bytes sent with the request are forwarded. Tunneled bytes are relayed unchanged, so TLS stays end to end and the confined process verifies the certificate. A tunnel closes when either side does, or after the idle timeout with no traffic in either direction. | AD-400, PC-022, S1, S3 |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 1139 tests; 24 cover the proxy against loopback upstreams, and were repeated 5 times without a failure. Mutation checks: each of 11 weakenings was caught. They covered the https scope check, the tunnel limit, activity tracking in each direction, the incremental head limit, forwarding early bytes, the socket mode, refusing an existing path, and the method, authority and version checks. SearXNG's observed proxy use (`CONNECT host:443 HTTP/1.1`, with no local name resolution) matches what the proxy accepts. A test with a real SearXNG process comes with the supervised bundled process.

Bundled SearXNG process (S1 to S4, S6):

| Component | Behavior | Basis |
|---|---|---|
| `packaging/searxng/` | `SOURCE` pins the repository, commit, version and reference image. `requirements.lock` is SearXNG's own runtime and server requirements, with indirect dependencies pinned to the official image's versions. It is hash-locked for Linux and identical for x86_64 and aarch64. `install.sh` fetches the commit, refuses any other commit, writes the version module so that git is not needed at run time, and installs the lock with `--require-hashes --no-deps` into a separate virtual environment. The full source tree stays installed. | AD-423, S6 |
| `searxng/settings.py` | Generates SearXNG's settings as JSON, so configured values cannot alter their structure. Only the configured engines are kept (`keep_only`), and the plugin list is empty. Only JSON is served. The limiter, image proxy and metrics are off. TLS verification is on, HTTP/2 is off, and every outgoing request goes to the relay. | S3 |
| `searxng/confine.py` | Enters new user and network namespaces, mapping only the caller's own user and group IDs. Brings up loopback, and refuses to continue (exit 70) if any other interface exists or a namespace cannot be created. Relays `127.0.0.1:3128` to the egress socket, runs the command as a child, passes on SIGTERM and SIGINT, and exits with the child's status. | S1 |
| `searxng/bundled.py` | Creates a 0700 runtime directory with the settings and two sockets, egress and SearXNG; SearXNG has no TCP listener. It starts the egress proxy and probes confinement: if confinement fails, SearXNG is not started and the error explains why. It then starts Granian (WSGI, one worker, a configured thread count) through the launcher in its own process group, with a five-variable environment and no inherited Grenslan configuration. It waits for `/healthz`. Output is kept, bounded, only until healthy, then discarded, because SearXNG's diagnostics can contain query text. `stop` terminates the process group, escalating to SIGKILL, and removes the runtime directory. | S1, S4, AD-423, F-G14 |

Validation on 2026-11-27 (same environment, unprivileged namespaces available): `scripts/check.sh` passed with 1161 tests. 23 cover settings, the launcher and the supervisor. One integration test runs the real pinned SearXNG under Granian, confined, with engines `wikipedia` and `duckduckgo` and a scope approving only `en.wikipedia.org:443`. The resolver maps that host to loopback, so nothing reaches the internet. The test confirmed the following:
- the runtime directory holds only the settings and the two sockets, at mode 0700;
- a JSON search over the socket returns 200, with both engines reported unresponsive;
- the proxy resolved the approved host, so its tunnel passed the policy;
- the unapproved engine's host was never resolved, and its tunnel was logged as denied;
- the runtime directory was removed on stop.

It passed 5 consecutive runs, and no processes or directories were left behind. Mutation checks: each of 10 weakenings was caught. They covered the network namespace, the identity mapping, the loopback-only check, the empty plugin list, the relay proxy setting, `keep_only`, engine-name validation, the confinement probe, runtime cleanup, and environment inheritance.

SearXNG search provider (`implementation: searxng`, built in):

| Component | Behavior | Basis |
|---|---|---|
| `providers/registry.py` | A factory receives the instance's resolved network and disclosure scopes and its effective limits (global limits with the instance's reductions). A factory may raise `ConfigurationProblem(location, reason)`; that message is reported, while any other factory failure is still reported only by type. | PC-004, PC-022 |
| `searxng/provider.py` | Bundled (`deployment: internal`) or external. `search.upstream_engines` is required, and each search names exactly those engines. Adapter settings (a closed schema) set the categories the engines serve and `engine_timeout_ms`, which must be below `timeout_ms`. Bundled mode also sets `install_prefix` and `startup_timeout_ms`, needs a scope listing https destinations without `public_web`, and checks the installed build's commit. The disclosure scope must allow queries to external destinations. The query goes by POST (`application/x-www-form-urlencoded`), never in a URL, with no user, agent or application context. The category is applied locally, by SearXNG's result category; language and safe search are applied by the provider, and optional operator defaults (`default_safe_search`, `default_language`, added at the maintainer's request on 2026-11-27) are sent when a request sets neither, with a request's own value taking precedence; region, date, domain, file-type and image-size constraints are reported as unsupported. Continuation and `cache_only` are refused without sending. Each result keeps its SearXNG rank and upstream engine, plus any merged engines and published date; results without an http(s) URL are dropped. Image results carry image, thumbnail, source page and size. Engines that did not respond become retryable `network_error` issues: the outcome is `partial` if any engine answered, `failed` if none did and there are no results, and a responsive empty result is `completed`. HTTP 429 (with `Retry-After`), 403, other statuses and malformed JSON are classified. The deadline and cancellation are honored. Response size is bounded by `max_download_bytes`. | AD-423, AD-401, PC-022, PC-023, F05 |
| External mode | Uses `OutboundClient` with the instance's scope (no redirects), and `GET /healthz` for health. `credential_ref` and `endpoint.private_ca_ref` are read from the secrets directory (D6) when the provider initializes and need an https endpoint. A credential also needs a disclosure scope that allows credentials. The credential is sent as a bearer token on search and health requests to the instance's origin only; the private CA bundle alone verifies the instance. An unreadable credential leaves the provider unavailable, naming the reference only (added in F08, `tests/unit/searxng/test_external_credentials.py`). Since Revision 35 an enabled instance's `endpoint.private_ca_ref` that cannot be read or holds no CA certificate fails configuration when it is loaded, naming `/providers/<id>/endpoint/private_ca_ref` (PC-036, `server/runner.py` `private_ca_problems`, `tests/unit/config/test_browser_private_ca_schema.py`). | S5, PC-022, PC-023, T-423 |
| `searxng/manifest.json`, `searxng/searxng-notice.txt` | The dependency manifest, plus the AGPL notice stating where the corresponding source is. | R1 to R3, S6 |
| `examples/providers.yaml` | Reviewed sample: bundled SearXNG with three engines and the hosts observed for them. A test loads it and runs the `check-config` registration. | F05 deliverable |

Validation on 2026-11-27 (same environment): `scripts/check.sh` passed with 1207 tests; 42 provider unit tests. External mode was tested against a loopback server through the real outbound client: search by POST, health, and refusal of an endpoint outside its scope. One integration test validates a bundled configuration against the built-in registry, starts the real pinned SearXNG through `ProviderSet`, finds it `ready` and eligible, searches, and shuts down. Its scope approves only an `.invalid` host, so no engine was contacted, and the search failed with both engines reported. Mutation checks: each of 13 weakenings was caught. They covered the engine list in the request, the disclosure check, the category filter, URL validation, the outcome for unresponsive engines, the bundled public-web refusal, `max_results`, the deadline, cancellation, POST, the engine-timeout bound, continuation refusal, and the installed-commit check.

Refinement of S3, accepted by the maintainer on 2026-11-27: S3 says that each allowed engine is mapped to the hosts it may contact, and that the proxy enforces the mapping. A CONNECT tunnel does not say which engine opened it, so the proxy enforces the scope as a whole: the union of the approved destinations. The mapping is therefore operator configuration (the scope lists exactly the hosts the configured engines need, as the sample does), not a per-engine check. Per-engine enforcement would need one relay port per engine, each with its own scope, and SearXNG's per-engine proxy settings.

Network-scope semantics (the schema defines the fields but not their meaning):
- `public_web` admits https on port 443 only, and never plain http. Any other port must be a listed destination. Decided by the maintainer, 2026-11-27: standard TLS port only, no plain http on the public web.
- Plain http is for local network use only. It needs `allow_outbound_http` and a listed destination with `allow_private_address`, and every address it resolves to must be non-public (private, loopback or link-local; never metadata). Decided by the maintainer, 2026-11-27. Amended for retrieval providers by the maintainer on 2026-11-29: a listed public `http://` destination is permitted in a retrieval provider's scope, without credentials (`RETRIEVAL-VALIDATION.md` §3.8).
- A listed destination without `allow_private_address` must resolve only to public addresses. `allow_private_address` admits private, loopback and link-local addresses, but never metadata, unspecified, multicast or broadcast addresses. Confirmed by the maintainer, 2026-11-27.
- A credential is never re-sent within a request once a redirect has left its origin, even if a later hop returns there. Confirmed by the maintainer, 2026-11-27.

Query operators, decided by the maintainer on 2026-11-27, for F06: Grenslan may add `site:` and `filetype:` operators to the query sent to engines, to apply domain and file-type constraints. Each such change is recorded with the results (AD-401), and local filtering checks the outcome where that is reliable.

Implementation of the plain-http decision, 2026-11-27:
- **Policy:** `NetworkPolicy.connection_rule` gives each connection one of three address rules: public only, any reachable address, or non-public only (local http).
- **Tests:** six new tests. Two existing tests were changed because they relied on plain http to a destination that was not local, or without `allow_outbound_http`; both now test the same peer and address checks with a valid scope.
- **Validation:** `scripts/check.sh` passed with 1244 tests at that point.
- **Mutation checks:** six weakenings were each caught: http to unlisted or non-local destinations, the local-address rule, the non-public address check, the connection-level `allow_outbound_http` requirement, and the configuration check. The connection-level requirement needed a test added during the check. One further weakening is equivalent code and cannot be caught: comparing public-web ports with `DEFAULT_PORTS[scheme]` where only https can reach that line.

Limitations:
- Disclosure scopes (`allow_query` and the rest) are enforced where requests are composed, by providers and the service core, not by this transport layer.
- The redirect limit (5) and body limit (16 MiB) are protective defaults; providers will pass the configured limits when they are wired in.
- HTTP/2 is not enabled for outbound requests.
- The proxy carries https tunnels only. A SearXNG engine needing plain http would need an explicit decision first.
- Proxy timeouts, the tunnel limit, SearXNG's thread count, request timeouts and startup timeout are constructor arguments. Their configured values come with the SearXNG provider's adapter settings.
- The real-process test shows that approved and unapproved tunnels are handled correctly. A completed upstream TLS exchange through the tunnel is not shown, because that would need the internet or a trusted fixture certificate for a real engine host.
- Running in the container needs Grenslan's seccomp profile (S2). See "Container, seccomp profile and notices" below.

#### Container, seccomp profile and notices

| Item | Implementation | Decisions |
|---|---|---|
| Seccomp profile | `docker/seccomp.json` is Docker's default profile (moby/profiles `seccomp/v0.2.3`, byte-identical to the copy vendored in Docker Engine 29.8.2) plus one rule. The rule allows `unshare` only when its flags equal `CLONE_NEWUSER \| CLONE_NEWNET`. `docker/seccomp.py` regenerates the profile; a test asserts it is exactly the default plus that rule, and that it is current. | S2 |
| Image | `docker/Dockerfile`, multi-stage:<br>- **Pinned inputs:** the base image `python:3.12-slim` (Debian 13.8, Python 3.12.16) and uv 0.13.10, both by digest.<br>- **Grenslan:** installed from `uv export --no-dev` with `--require-hashes`, in a venv without pip.<br>- **SearXNG:** installed with `packaging/searxng/install.sh`, after which pip is removed from its venv. pip is also removed from the runtime base.<br>- **Runtime:** uid and gid 10001, `ENTRYPOINT grenslan serve`, port 8443. | AD-423, S1, S4, S6 |
| Notices | `packaging/notices/` (see DEPENDENCIES.md) is checked during the build. License files of every Python package in both environments are copied, and all notices are installed under `/usr/share/doc/grenslan/`. SearXNG's complete source stays in `/opt/grenslan/searxng/src`. | AD-423, PRP-001 F05 |
| SearXNG temporary files | SearXNG puts its cache databases (`sxng_cache_*.db`) in `tempfile.gettempdir()`. The confined child now gets `TMPDIR` set to the private 0700 runtime directory. Before, they landed in the shared `/tmp`, readable by all and never removed. Earlier runs of the integration test had left six such files in the development host's `/tmp`; they were removed. | S1 |
| Operator diagnostics | A provider state transition now logs its first issue, for example `initializing -> unavailable (provider_unavailable: SearXNG cannot be confined on this host: ... In a container, run it with Grenslan's seccomp profile (docker/README.md).)`. Before, an operator saw only the state. Issue messages are required to be safe (PROVIDER_CONTRACT). The log line also escapes control characters and is bounded to 500 characters. | PC-010 |

Validation on 2026-11-27 (Docker Engine 29.8.2 on WSL2, Linux 5.15.167.4, x86_64, cgroup v1, no AppArmor):
- **Seccomp:** the profile was exercised directly, by a non-root process with no capabilities and `no-new-privileges`.
  - Under Docker's default, every namespace combination was refused (`EPERM`).
  - Under Grenslan's profile, only `CLONE_NEWUSER | CLONE_NEWNET` was allowed. Each flag alone, and the pair with `CLONE_NEWNS` or `CLONE_NEWPID` added, was still refused.
- **Image build:** `docker build --network host -f docker/Dockerfile -t grenslan:dev .` succeeded. The notices check passed inside the build, and license files were copied for 43 Grenslan and 32 SearXNG packages.
- **`scripts/check.sh`:** passed with 1237 tests. New tests:
  - 16 for the notices tool;
  - 4 for the seccomp profile;
  - 2 for logged reasons;
  - extended assertions for SearXNG's `TMPDIR`, in a unit test and in the real-process integration test.
- **Integration test against real SearXNG:** fails without the `TMPDIR` change and passes with it.
- **Mutation checks:** nine weakenings of `notices.py check`, and three of the logged-reason change, were each caught. A fourth logged-reason weakening survived and showed that its state filter was redundant, so the filter was removed.

Isolated-endpoint smoke test, `docker/smoke-test.sh grenslan:dev`: 13 checks passed in 77 s.

| # | Check | Result |
|---|---|---|
| 1 | Image user | 10001:10001 |
| 2 | Docker's default seccomp | bundled SearXNG `unavailable`; the service still starts |
| 3 | Grenslan's profile | bundled SearXNG `ready` |
| 4 | Probe container to HTTPS ingress with verified TLS | 401 without a token, 200 `completed` for `capabilities_get` with one |
| 5 | Full TCP scan (1–65535) of the server from the probe | only 8443 open |
| 6 | Listening sockets in the server's network namespace | only 8443, besides Docker's embedded DNS resolver on 127.0.0.11, which `dockerd` places in every container on a user-defined network |
| 7 | Another uid inside the container connects to `searxng.sock` and `egress.sock` | refused: the runtime directory is 0700 and the sockets are 0600 |
| 8 | A process started with `grenslan.searxng.confine` | sees only `lo`; connections to 1.1.1.1, 172.17.0.1 and 169.254.169.254 fail as unreachable |
| 9a | Search over SearXNG's socket | 200; all three engines unresponsive, since the internal network has no route out |
| 9b | CONNECT through the egress proxy | 403 for `example.com:443`, `169.254.169.254:443`, `127.0.0.1:8443`, `grenslan:8443` and `en.wikipedia.org:80`; 502 for the listed `en.wikipedia.org:443`, which passes policy and then has no route |
| 9c | Name resolution on the smoke network | external names do not resolve |
| 10 | Docker socket | absent |
| 11 | `docker stop -t 30` | `stopping -> stopped` without a shutdown warning; exit status 0 in 3 s |

The smoke test was also run with Docker's default profile substituted for Grenslan's. Checks 3, 7, 8, 9a and 9b failed, the script exited 1, and no network or container was left behind.

Limitations of the container work:
- **Bridge network on the development host:** Docker's default bridge (`docker0`) does not exist here. Repairing it would mean restarting the Docker daemon, which runs other services, so it was left alone. Builds use `--network host`, and the smoke test uses its own internal network. The image does not depend on either.
- **Open: Ubuntu 23.10 and later need a workaround.** These hosts set `kernel.apparmor_restrict_unprivileged_userns=1`, which denies unprivileged user namespaces to processes whose AppArmor profile does not allow them. Docker's `docker-default` AppArmor profile does not, so bundled SearXNG is expected to be `unavailable` there even with Grenslan's seccomp profile. It fails closed and never runs unconfined. This is the reference deployment's most common host, so a supported workaround is needed. The maintainer noted on 2026-11-27 that one will most likely be required. It is still to be tested on a real Ubuntu 24.04 host. Candidates:
  1. **A Grenslan AppArmor profile:** `docker-default` plus a `userns` rule, loaded on the host by the operator and selected with `--security-opt apparmor=grenslan`. This is the narrowest change and parallels the seccomp profile.
  2. **The host-wide sysctl** `kernel.apparmor_restrict_unprivileged_userns=0`. Simple, but it weakens the whole host, so it should not be the documented default.
  3. **A separate SearXNG container** (SEARXNG-EGRESS.md option B). This needs no namespaces, but AD-423 rules out a mandatory second container, so it would need an architecture change.
  
  Hosts with `user.max_user_namespaces=0` fail closed the same way. Browser sandboxing in a later milestone is expected to meet the same restriction.
- **Other platforms not tested:** arm64 and rootless Docker.
- **Build-stage packages:** the build stage installs `git` and `ca-certificates` from Debian at build time, unpinned. They are not in the runtime image.
- **Upstream TLS:** a completed upstream TLS exchange through the proxy, from inside the container, is not shown, for the same reason as the real-process test above. The smoke network has no route out by design.
- **Grenslan's own source:** `fetch-sources.sh` covers SearXNG's environment only. If an image is ever distributed, the source set must be extended to Grenslan's environment as well: OpenSSL in cryptography, and the crates of cryptography, pydantic-core and rpds-py.

#### Offline installation

`docker/offline-install-test.sh` demonstrates installation with no network from approved dependencies prepared in advance:
- **Preparation, with network:** builds the Dockerfile's `tools` stage (the pinned base image, Debian's `git` and `ca-certificates`, pinned uv). Downloads the hash-locked wheels of both environments with `pip download --require-hashes`, builds Grenslan's wheel, and mirrors SearXNG's pinned commit into a local bare repository.
- **Installation, with `--network none`:** installs Grenslan with `uv pip install --offline --no-index --require-hashes`. Installs SearXNG with `install.sh`, which now accepts `SEARXNG_GIT_URL` for a local mirror (the commit is still verified), with pip's `PIP_NO_INDEX` and `PIP_FIND_LINKS` (hashes still verified).

Run on 2026-11-27: 42 Grenslan and 32 SearXNG wheels were prepared, and all four checks passed:
- Grenslan installed offline;
- SearXNG installed offline;
- the notices check matched the offline-installed packages;
- both environments import and run. The Grenslan CLI works, SearXNG reports its pinned version `2026.9.21+df67eb6c2`, and Granian starts.

Negative check: a wheel altered by one byte was refused offline with pip's hash-mismatch error, while the intact wheel installed.

#### Diagnostics

`test_output_after_startup_is_discarded` covers what SearXNG writes once healthy. A fake SearXNG prints text resembling a query after reporting healthy, and nothing is retained. Removing either discard step fails the test.

Validation after the final changes, on 2026-11-27:
- `scripts/check.sh` passed with 1245 tests.
- The image was rebuilt, and `docker/smoke-test.sh` passed all 13 checks.

#### F05 gate assessment

Foundation gates are assessed together at the milestone gate. This records what F05 evidences and what remains for later packages.

| Gate | Evidence from F05 | Remaining |
|---|---|---|
| **F-G06** | The SearXNG provider handles multiple upstream engines:<br>- It normalizes URL, title, snippet, rank and attribution (primary and additional engines, publish date, image fields), and drops results without a web URL.<br>- Outcomes are distinct: completed-empty, partial (naming failed engines), failed, rate-limited and refused (`test_searxng_provider.py`, 49 tests).<br>- **Bundled smoke:** the real pinned SearXNG starts confined through `ProviderSet`, is `ready`, searches and shuts down (integration tests and container smoke checks 3, 9a and 11).<br>- **External smoke:** search by POST and health through outbound enforcement, against a loopback instance.<br>- The fixture provider is registered through the same registry (F04). | Replacing SearXNG with the alternate fixture provider without changing the public contract needs `web_search` wired to providers (F06). The T-423 credential case for external instances needs a secret store; `credential_ref` is refused explicitly until then. |
| **F-G13** | Connection-level enforcement in `PolicyBackend` and `OutboundClient`, all of it at the connection, not only on input URLs:<br>- Private, loopback, link-local, metadata, unspecified, multicast and broadcast addresses are denied, including embedded IPv4 forms (mapped, NAT64, 6to4, Teredo) and literals.<br>- A name is resolved once, and denied if any answer is prohibited; the backend connects to the checked literal and verifies the peer. This covers DNS change and rebinding.<br>- Every redirect hop is checked.<br>- The approved private exception applies only to listed destinations with `allow_private_address`. Plain http is limited to listed local destinations.<br>- The egress proxy applies the same checks to SearXNG's tunnels (container check 9b). Mutation checks are recorded above. | None for the search portion. Retrieval-time enforcement (browser and direct HTTP) is PRP-002. |
| **F-G14** | **Credentials:** bound to one origin, never re-sent after a redirect leaves it, and refused as ordinary headers.<br>**Query disclosure:**<br>- The bundled provider will not start unless its disclosure scope allows queries to external destinations.<br>- Each search names exactly the configured engines, and no unlisted engine exists in the generated settings.<br>- No user, agent or application context is sent: the exact request form is asserted.<br>- The egress proxy refuses unlisted hosts.<br>**Diagnostics:** configuration problems name locations, never values. SearXNG's output is discarded once healthy. The proxy logs host and port only. Logged provider issue reasons are escaped and bounded. | Fallback routing, and disclosure checks across providers in the service core, come with `web_search` routing (F06) and bounded execution (F07). Prompt-like text in results is carried only as typed data, and no code path interprets it; an end-to-end test needs the public search tool (F06). |
| **F-G17** | Container smoke test (13 checks):<br>- a non-root image with no added capabilities and no Docker socket;<br>- ingress only on the configured HTTPS port;<br>- an untrusted probe container finds no other open port in a full scan;<br>- SearXNG and its egress proxy are reachable only through owner-only Unix sockets in a 0700 directory, which another uid cannot use;<br>- a confined process has only loopback and no route out;<br>- SearXNG is separately supervised: it fails closed without the profile, and `docker stop` gives a controlled shutdown. | Validated on one host (Docker 29.8.2 on WSL2, x86_64). Ubuntu 23.10 and later need a workaround (see the limitations above); arm64 and rootless Docker are untested. |
| **F-G19** | - **SearXNG distribution:** recorded by commit, version and reference image digest (`packaging/searxng/SOURCE`), with a hash-locked environment, a provider manifest and an AGPL notice. The installed tree keeps the full source.<br>- **Licenses:** inventoried for every package and every compiled-in library and crate (DEPENDENCIES.md). Notices are installed in the image, and the build checks them against what is installed.<br>- **Source availability:** settled with the maintainer.<br>- **Offline installation:** demonstrated, with hash and commit verification.<br>- **No startup downloads:** the service starts, with bundled SearXNG `ready`, under `--network none`. It serves `capabilities_get` on the smoke network, which has no route out. A disabled provider reports `disabled` (F04). | Disabling external providers and reporting capabilities is evidenced at the F04 level. The deployment and license suite as a whole belongs to PRP-006. |

**F05 deliverables:**
- the protected bundled and external integration fixtures (integration tests and `examples/providers.yaml`);
- egress policy tests (`tests/unit/network/`);
- the isolated-endpoint smoke test (`docker/smoke-test.sh`);
- the license inventory (DEPENDENCIES.md, `packaging/notices/`).

All are present. F05 is complete for review, with these limitations carried forward:
- the Ubuntu 23.10 and later workaround;
- credentials and private CAs for external instances (built in F08; see the External mode row);
- the F06 portions of F-G06 and F-G14 listed above.

### 6.5 F06: specialized discovery and normalized search (complete for review)

Decisions made by the maintainer on 2026-11-28, for choices the adopted documents leave open:

| Topic | Decision | Basis |
|---|---|---|
| Aggregating several providers | Reciprocal rank fusion over rank positions only: each provider that returned a URL contributes `1 / (60 + rank)`. No provider weighting and no use of provider scores, which are not comparable. Ties go to the earliest provider in route order, then its rank, then the URL. | AD-372, TC-012; PC-017 names RRF as the candidate to evaluate |
| URLs changed by tracker rules | `url` carries the cleaned URL only; the original is not returned, and duplicates are compared on the cleaned URL. Capability discovery states that tracker removal is applied. | SEARXNG-EGRESS.md T5 |
| Cursors over several providers | One opaque cursor per search. It is context-bound, expires after `cache.cursor_lifetime_ms`, is held in memory, and carries each provider's own continuation. A further page asks every provider that has more and merges them the same way. Providers that cannot page are reported. | TC-015 |
| Order of work | The core pipeline first, then the five specialized adapters, then tracker rules T1–T4, including the ClearURLs license check. | |
| Retention of search results | Retained for `cache.artifact_lifetime_ms`, within `cache.max_bytes`. Decided 2026-11-28; the configuration schema is unchanged. | AD-408, PROVIDER_CONFIG_SCHEMA `Cache` |
| Provider secrets | A `credential_refs.*.secret_ref` names a file in the secrets directory: service configuration `secrets.directory`, by default `/run/secrets`, as Docker and Kubernetes mount secrets. Read when the provider initializes, never logged or quoted. Decided 2026-11-28. | PC-022, AGENTS.md §5 |
| Live checks against the hosted APIs | One anonymous search per adapter, with a fixed non-sensitive query and no identity or credential sent. Everything else uses scripted replies. Decided 2026-11-28. | AGENTS.md §7 |
| Provider notices | The arXiv acknowledgment and NCBI's disclaimer notice go in the README, `docker/NOTICE.md`, the provider manifests and each adapter's capability limitations, which `capabilities_get` lists for `web_search` while the provider serves. Decided 2026-11-28. | arXiv API terms; NCBI E-utilities usage guidelines |
| GitHub scope | Repository search (category `software`) without a token; code search (category `technical`) only with a token. Issue search is not offered. Decided 2026-11-28. | PC-019 |
| Reporting observation and cache provenance | Search results have no field for it, so each provider searched gets a `freshness` constraint entry: `provider_applied` with "live observation at T", `locally_applied` with "retained results observed at T, N s old", or `unsupported` when `cache_only` found nothing and made no live search. Decided 2026-11-28. | TC-015, AD-379 |

Other choices, within the adopted documents:
- **Attribution:** a result is attributed to the configured provider instance ID (PC-002), such as `searxng_bundled`, and that is also the name the `providers` argument takes. Capability discovery still does not list instances.
- **Default provider list:** the `routing.search` order.
- **Default result count:** 10, bounded by the operator's `max_items`. A larger request is reduced, with a `resource_limit` issue.

#### Search core and `web_search`

| Component | Behavior | Basis |
|---|---|---|
| `search/urls.py` | The comparison key for exact duplicates removes only differences that cannot change the resource: scheme and host case, a default port, an empty path, the fragment, a trailing dot. Query, path case, trailing slashes, `www` and the scheme are kept. A URL with user information, a non-http scheme or an invalid host has no key and is dropped. `source_id` is `src_` and 32 hex characters of the SHA-256 of the key: stable and opaque, identifying the source, not a capture, and granting nothing. Tracker cleaning is a hook that changes nothing until rules are loaded. | AD-373, AD-391, PC-018 |
| `search/normalize.py` | Maps each provider discovery to the public record, carrying only supplied facts: title (or the metadata title), snippet, publication date as a calendar date, authors, organization, media type, and category metadata limited to the schema's names and types (license included). No thumbnail is reported, because none has been acquired. An image result without a page URL is dropped. Every upstream engine a provider names becomes its own attribution. | TC-010, PC-058 |
| `search/ranking.py` | Merges exact duplicate URLs, keeping every provider's attribution and original rank, and orders by `provider_order` (each provider's order, providers in route order), `relevance` (RRF) or `recency` (newest first; undated results follow in relevance order). A URL repeated by one provider counts once, at its first rank. | AD-372, AD-373, TC-012 |
| `search/web_search.py` | Selects the ready providers that declare the category, in route order; `providers` narrows that list without substituting for an unavailable name, which is reported. Searches them concurrently within the lowest of the requested, global and instance timeouts, enforcing the deadline and setting cancellation if a provider overruns. Contains provider exceptions without their text. Reports every provider's constraint dispositions with its name, and a requested constraint a provider did not report as `unsupported` for it. Applies domain filters locally (subdomains included; IP addresses match only themselves) and date filters locally (undated results kept, reported `partially_applied`). Defaults to `provider_order` for one provider and `relevance` for several. Bounds the output, marking `omitted`. | TC-010 to TC-013, TC-015, AD-371 |
| `providers/runtime.py` | `ProviderSet` exposes each instance's effective limits and timeout for request contexts. | PC-056 |
| `searxng/provider.py` | SearXNG's publication date now goes into the discovery metadata, where it becomes `published_at`, instead of an unpublished category field. | TC-010 |

Outcomes:
- `completed` when every selected provider completed, including with no results;
- `partial` when some results are returned but a provider failed or was partial, retrieval was requested, or results were omitted for size;
- otherwise `failed`, or `timed_out` / `cancelled` when every provider ended that way.

`execution.mode: async` is refused with `unsupported_capability` until F07, and no provider is contacted. Requested `retrieve` is reported unsupported, and the discovery results are returned as `partial`.

Validation on 2026-11-28 (same environment):
- `scripts/check.sh` passed with 1342 tests, 96 of them search unit tests. They cover URL comparison, normalization, ranking, and the handler through the dispatcher, so every response passed the canonical output schema.
- An integration test runs a search over HTTPS through the configured service and a fixture provider.
- **Mutation checks:** 24 weakenings across the four modules were each caught. They covered:
  - **ranking:** the RRF term, the one-provider-counts-once rule, the tie-break, undated-last ordering and the field-filling rule;
  - **URL comparison:** fragment removal, query retention and the user-information check;
  - **normalization:** two category-metadata type checks;
  - **the handler:**
    - local filtering: the domain filter, subdomain matching, IP-exact matching and keeping undated results;
    - reporting: the unreported-constraint rule, the partial outcome and the retrieval-partial rule;
    - deadlines and cancellation: cancellation on overrun and the instance timeout;
    - result bounds: the `max_results` bound and the output bound;
    - provider selection: the default ranking, `providers` narrowing and the category check.

  Writing the tests found one defect, now fixed: a URL was accepted as a domain constraint because the IP-literal check only looked for a colon.

#### Cursors, retention and freshness

| Component | Behavior | Basis |
|---|---|---|
| `search/cursors.py` | A cursor is `cur_` and 32 random URL-safe characters, a handle to state held in memory. The state holds the owner (application, user, agent and instance), the search parameters, each provider's continuation, results fetched but not yet returned, and the URLs already returned. Cursors expire after `cache.cursor_lifetime_ms`. At most 1024 are held, and the oldest is dropped. They do not survive a restart. An unknown, expired or other caller's cursor gets the same `cursor_expired` answer. A cursor may be presented again until it expires, and each page issues a new one. | TC-015, AD-391 |
| `search/cache.py` | Retains completed provider results only, keyed by caller, provider and the request (freshness aside). Entries last `cache.artifact_lifetime_ms`, within `cache.max_bytes`, oldest dropped first. Entries are private to the caller, or shared within one application when `share_eligible_public_content` is set, never across applications. `default` reuses an entry no older than `cache.default_freshness_ms`. `cache_only` uses any retained entry and never searches live. `revalidate` searches live and replaces the entry, since search providers have no conditional request. `fresh_independent` searches live without reading the cache. | AD-379, AD-408, AD-409, TC-015 |
| `search/web_search.py` | A page uses waiting results first. It fetches a provider's next page only when fewer than `max_results` of that provider's results are waiting, and never returns a URL twice in one search. Results omitted for size stay waiting for the next page. Aggregated ranks continue across pages. A cursor request may repeat the search's parameters with the same values, but may not change or add one; `max_results`, `freshness` and `execution` may differ. Pagination stops after 1000 results for one search, with a `resource_limit` issue. | TC-015 |
| `searxng/provider.py` | Continuation follows SearXNG's result pages, up to page 10. The continuation records the page, how many of its results were already passed on, and the count on earlier pages. A page cut short by `max_results` therefore resumes where it stopped, and ranks count from the start of the search. An invalid continuation is refused before anything is sent. | PC-012, TC-015 |

Validation on 2026-11-28 (same environment):
- `scripts/check.sh` passed with 1381 tests. 31 cover cursors, retention and freshness, and 5 cover SearXNG paging (10 test cases).
- **Mutation checks:** 27 weakenings were each caught:
  - **cursors:** owner binding, expiry and capacity;
  - **cache:** the private key, freshness-independent keys, the reuse window, retention, the byte bound and the oversize rule;
  - **the handler:**
    - freshness: cache use for `cache_only`, `default`, `revalidate` and `fresh_independent`; retaining completed results only; no live search for `cache_only`;
    - paging: the returned-URL check, the parameter checks, rank continuation, keeping omitted results, the pagination bound, and recording provider continuations;
  - **SearXNG continuation:** same-page resumption, rank base, the page bound in parsing and in issuing, and the offset skip.

  One weakening survived at first: fetching a provider's next page even when enough of its results were waiting. A test was added, and it is now caught.

#### `image_search`

| Component | Behavior | Basis |
|---|---|---|
| `search/image_search.py` | Shares the `web_search` pipeline: selection, deadlines, dispositions, merging, cursors, retention and freshness. Its own rules: <br>- the category is always `images`, so only providers declaring it are searched;<br>- the result has no ranking field, and records have no aggregated rank, as the schema defines (one provider keeps its own order, several are merged by relevance, and attributions keep each provider's rank);<br>- domain constraints match the image's host or its source page's host, so an image on a content network is still found by its publishing site, and an exclusion applies if either host matches;<br>- `min_width` and `min_height` are applied locally to known dimensions; results without them are kept and reported `partially_applied`. | TC-011, TC-014, TC-015 |
| `search/normalize.py` (`image_candidate`) | An image record carries only supplied facts: image URL, source page (the discovery URL stands in when there is no page), title, caption, description (the provider snippet when there is no description), positive dimensions, media type, license and thumbnail URL. Duplicates are compared on the image URL, or on the page when there is no image URL. A thumbnail is reported by URL only, never as an artifact, and nothing is fetched. Metadata such as a license does not establish that the original is available or reusable. Acquisition is `image_open`. | TC-014, AD-387, AD-390 |
| `service/capabilities.py` | A requirement may name a category (`search.query#images`). `image_search` is therefore `enabled` only when a serving provider declares `images`, `unavailable` when only a non-serving one does, and `disabled` otherwise. | TC-042, PC-010 |

Validation on 2026-11-28 (same environment):
- `scripts/check.sh` passed with 1400 tests. 18 are `image_search` unit tests, and one integration test runs an image search over HTTPS.
- The output-schema check found one defect while the tests were being written, now fixed: merged image records carried `aggregated_rank`, which the image result schema does not define.
- **Mutation checks:** 14 weakenings were each caught:
  - **normalization:** the duplicate key, both-host matching, dimension validation, the description fallback, the thumbnail URL, and keeping page-only results;
  - **size filtering:** the filter, the unknown-size count and which dimension is compared;
  - **handler:** omitting aggregated rank and the ranking field, the fixed category and the ranking setting;
  - **capabilities:** the category requirement.

#### Specialized discovery adapters

The arXiv, Crossref, PubMed, OpenAlex and GitHub adapters are `SearchProvider` implementations, registered as built-ins. Each is independently configurable and disableable, and the shipped sample lists all five disabled, each with its own network scope (PC-019).

| Component | Behavior | Basis |
|---|---|---|
| `discovery/api.py` | Shared by all five:<br>- **requests** through `OutboundClient` with the instance's network scope, verified TLS, no redirects followed (credentials and request bodies stay at the configured origin) and the instance's `max_download_bytes`;<br>- **pacing:** one request at a time per instance, at least the provider's published interval apart. `adapter_settings.min_interval_ms` may lengthen it, never shorten it. After a rate-limit answer nothing is sent until the provider's retry time (60 s when it gives none), and searches fail at once with the remaining wait. A search that could not send before its deadline fails with `timeout` without sending;<br>- **answers** are reported by class (`rate_limited`, `unauthorized`, `access_restricted`, `invalid_request`, `provider_unavailable`), never with the provider's text;<br>- **continuations** are each adapter's own offsets or pages, validated on return, up to 1,000 results;<br>- **health** is `ready` once initialized. The APIs are not probed, because probes spend the same budgets as searches.<br>Only `User-Agent: grenslan/<version>` identifies a request; no user, agent or application context is sent. | PC-019, PC-022, PC-023, AD-372 |
| `config/secrets.py` | Reads a secret file: a plain reference name, resolved inside the directory (Kubernetes-style links followed), a regular file, not writable by group or others (nor the directory), at most 4,096 bytes of UTF-8, one token after removing a trailing line break. Failures name the reference only. An adapter whose secret cannot be read is `unavailable`. | PC-022 |
| `discovery/arxiv.py` | POST to `/api/query`, so the query is not in a URL. The query's terms are combined with `AND` over all fields; dates are applied to the submission date; 3 s pacing (the arXiv API terms). Atom is parsed after refusing any document type or entity declaration; an arXiv error feed is `invalid_request`. Records: title, authors, abstract excerpt, submission date, arXiv ID, author-supplied DOI and journal reference. No credential. Categories `academic`, `technical`. | PC-019 |
| `discovery/crossref.py` | GET `/works` with `select`; dates as `from-pub-date`/`until-pub-date`. Optional operator `mailto` for the polite pool (334 ms pacing instead of 1 s). Records: title, authors, publication date (year, month or day as deposited), DOI, container title, type, publisher, license URL, abstract excerpt with markup removed. No credential. Category `academic`. | PC-019 |
| `discovery/pubmed.py` | ESearch, then ESummary, both POST, so the query and API key stay out of URLs. Dates on the publication date. Optional API key (100 ms pacing instead of 334 ms) and operator `tool`/`email`. Records: title, authors, publication date, journal, publication types, PMID, DOI, and the PubMed page URL. A missing summary makes the result partial. Category `academic`. | PC-019 |
| `discovery/openalex.py` | GET `/works` with `select`; dates and two-letter `language` as filters; `rerank` is never requested. Optional API key as a bearer credential bound to the API origin. A spent daily budget pauses until OpenAlex's reset. Records: title, authors, publication date, DOI, OpenAlex ID, source, type, license, and an abstract excerpt rebuilt from the word index. Category `academic`. | PC-019 |
| `discovery/github.py` | API version `2026-03-10`. Repository search (`software`) anonymously or with a token; code search (`technical`) only with one. Best-match order; no popularity sort is requested. Primary and secondary rate limits are honored until the reset or `Retry-After`; `incomplete_results` makes the result partial; queries over 256 characters are refused unsent. Records: URL, name, description, SPDX license (not `NOASSERTION`). | PC-019 |
| `service_config.py` | Optional `secrets.directory` (absolute path) and its override `GRENSLAN_SECRETS_DIRECTORY`. | PC-022 |

Interpretations, confirmed by the maintainer on 2026-11-28 unless noted:
- **`allow_credentials`.** An adapter with a credential requires a disclosure scope that sets `allow_credentials`, because its API key or token is disclosed to an external destination. The decision register does not say what the flag governs; the maintainer confirmed this more restrictive reading.
- **Provider ordering.** OpenAlex's relevance includes a capped boost for citation counts, and GitHub's best match is its own. Grenslan passes both orders on unchanged and adds no weighting. Each is disclosed in the adapter's limitations. The maintainer accepted this, and may revisit OpenAlex's citation boost.
- **Queries in URLs.** Crossref, OpenAlex and GitHub accept searches only by GET, so the query is in the URL sent to them; each adapter's limitations say so. arXiv and PubMed use POST. Accepted by the maintainer.
- **Secret rotation.** Secrets are read when providers start, so a rotated secret takes effect at restart, like the rest of the provider configuration. They are not re-read on `SIGHUP`. (Not yet reviewed.)

Validation on 2026-11-28 (same environment):
- `scripts/check.sh` passed with 1537 tests. New: 109 adapter, shared-base and registration tests, 24 secret-store tests, and 4 service-configuration tests. One registration test confirms that `capabilities_get` lists the arXiv and NCBI notices among the `web_search` limitations.
- The registration tests enable each adapter in the shipped sample and pass `check-config`'s registration, including the manifests and notice files. They also start a `ProviderSet` whose GitHub token comes from a secrets directory, and confirm it reaches a loopback API as a bearer header.
- **Defects found while testing, now fixed:**
  - the URL check accepted URLs with user information;
  - with redirects disabled, a redirect answer was reported as a network error. It is now `provider_unavailable`, "answered with a redirect, which is not followed".
- **Mutation checks:** 34 weakenings were each caught, after two tests were added and one unreachable truncation was removed. They covered:
  - **shared base:** redirects, pacing, pauses, credential disclosure, the interval floor, URL checks, continuation ends, and refusal classes;
  - **adapter specifics:** XML refusal, the arXiv error feed and date clause, the Crossref `mailto` and dates, the PubMed key, partial results and ID checks, the OpenAlex credential, budget and abstract rebuilding, and the GitHub categories, partial results, license, query length and secondary limits;
  - **secret store:** containment, permissions and line-break handling, and that the registry reads the secret.
- **Live smoke**, 2026-11-28: one anonymous search for "graphene thermal conductivity", three results each, through the production outbound path. arXiv and Crossref were run twice because the first output was cut off. All five completed:

  | Provider | Outcome | Time | Records |
  |---|---|---|---|
  | arXiv | completed, continuation `o3` | 0.57 s | abs pages over https, titles, authors, submission dates, abstract excerpts; one with DOI and journal reference |
  | Crossref | completed, `o3` | 0.59 s | DOIs and types (a dissertation and two `component` records); these three carried no publication date, which was not investigated further within the agreed request budget |
  | PubMed | completed, `o3` | 0.71 s (two requests) | PMIDs, DOIs, journals, publication types, authors and dates |
  | OpenAlex | completed, `n3p2s0` | 0.63 s | DOIs, OpenAlex IDs, sources, authors, dates; one abstract excerpt |
  | GitHub | completed, `n3p2s0` | 0.58 s | repository URLs, names, one description and one MIT license |

  No response was stored or committed. Keyed behavior (NCBI key, OpenAlex key, GitHub token and code search) has not been checked live, because no credentials were used.

#### Tracker removal

Decisions T1–T5 (SEARXNG-EGRESS.md §4). The maintainer confirmed on 2026-11-28 that the rules are bundled under LGPL-3.0, and that redirect unwrapping is applied but `completeProvider` and `forceRedirection` are not.

| Component | Behavior | Basis |
|---|---|---|
| `search/clearurls/` | Unmodified ClearURLs `data.min.json`, commit `7c30a16c`, with `SOURCE.json` (URL, commit, SHA-256, license), `NOTICE.txt`, LGPL-3.0 `LICENSE` and GPL-3.0 `COPYING`. Installed with the package. Startup refuses a copy that does not match its recorded digest. | T1 |
| `search/tracker_rules.py` | Validates a rules file: strict UTF-8 JSON, at most 4 MiB, exactly the ClearURLs structure, at most 2,000 providers and 50,000 patterns of at most 2,000 characters each, and every pattern must compile. Problems give a location, never content. Cleaning applies matching providers, minus their exceptions: it unwraps redirects to `http` or `https` targets (at most 5 deep), removes `rawRules` matches, and removes parameters whose whole name matches, in the query and the fragment. The rest keep their order and encoding. URLs over 8,192 characters are left unchanged. | T2, T5 |
| `service_config.py`, `deployment.py` | Optional `tracker_rules_file` and `GRENSLAN_TRACKER_RULES_FILE`. `check-config` and startup load the rules, and an invalid file is a configuration problem. `SIGHUP` validates them with the rest of the service file and replaces them atomically. An invalid file changes nothing, not even credentials. | T2, T4 |
| `search/tracker_update.py`, `cli.py` | `grenslan tracker-rules update --output FILE` fetches over verified HTTPS through outbound enforcement limited to the source hosts, with no redirects. It checks the published SHA-256, validates the rules, and replaces the file atomically (fsync, rename, directory fsync). On failure the file is unchanged. | T3 |
| `runner.py`, `capabilities.py` | `web_search` and `image_search` use one cleaner for every provider's result, image, page and thumbnail URLs. `url` holds the cleaned URL only. `capabilities_get` names the rules in use among both tools' limitations, read at each call. | T5, AD-372 |

Validation on 2026-11-28 (same environment):
- `scripts/check.sh` passed with 1604 tests. New tests:
  - 49 rule tests, covering cleaning, the bundled copy and its digest, tampering, validation and the search handlers;
  - 12 update-command tests, using a scripted fetch;
  - 3 reload and configuration tests in `test_deployment.py`;
  - 1 service-configuration test;
  - 1 capabilities test;
  - 1 end-to-end test: a running service cleans a tracked URL with the bundled rules and says so in `capabilities_get`.
- **Mutation checks:** 16 weakenings were each caught. They covered exceptions, whole-name matching, the redirect-target check, raw rules, the bundle digest, the URL length bound, the pattern-count bound, unknown fields, the published digest, cleanup after a failed write, the reload replacing and validating the rules, and the runner passing the cleaner and the capabilities note. The runner mutation first survived; the end-to-end test was added for it.
- **Live check**, 2026-11-28: `grenslan tracker-rules update` against the default source succeeded. It wrote 206 providers, and the published digest matched. With omitted defaults filled in, the fetched file is equivalent to the bundled commit. It is a different serialization (SHA-256 `3da8352e…`), and the release mirror omits empty fields. Nothing fetched was committed.
- **The bundled rules on sample URLs:**
  - `utm_*`, `fbclid` and `gclid` are removed;
  - a Google `/url?q=` link becomes its cleaned target;
  - the YouTube `feature` and `si` parameters are removed;
  - Gmail URLs are left alone by their exception.

  Cleaning takes about 0.1 ms per URL.

Limitations:
- Rules are matched with Python's regular expressions. Every bundled pattern compiles, but no corpus compares the results with ClearURLs' JavaScript behavior beyond the cases tested.
- The bundled copy ages. Operators who want current rules schedule the update command.

Scheduling examples (`docker/README.md`, "Keeping tracker rules current"): host cron, restricted networks and a Kubernetes CronJob. The update is scheduled outside the container, which keeps T3 ("Grenslan never fetches the rules by itself"). Checked on 2026-11-28 with the existing `grenslan:dev` image, built before the tracker command, using `--network none`:
- under `--read-only`, uid 10001 can create a file in a mounted rules directory and rename it into place;
- the image has `sh`, whose `kill` builtin the CronJob uses;
- `grenslan serve` runs as PID 1. `docker kill -s HUP` and `docker exec … sh -c 'kill -HUP 1'` each reload it (`reload: credentials and issuers replaced`), and it keeps running.

Not yet verified:
- `tracker-rules update` inside a rebuilt image. The rebuild failed because the host's `docker0` bridge was missing, and dockerd was not restarted.
- The Kubernetes manifests have not been applied to a cluster.


### 6.6 F07: bounded execution and operation management (complete for review)

Design: EXECUTION-DESIGN.md E1–E9. Decided by the maintainer on 2026-11-28:
- a shared execution layer at the dispatcher;
- the credential rules in E6: an operation survives rotation and ends on revocation, and access-token expiry is treated as rotation;
- admission fairness stays per application, documented as a known limitation (E1, "Fairness").

| Component | Behavior | Basis |
|---|---|---|
| `config/service_config.py` | The required `execution` section, with no built-in defaults. Cross-file check: `max_concurrent_per_application` ≤ `limits.max_concurrency`, and `max_operations_per_application` ≤ `max_operations`. | E8 |
| `service/execution.py` | One `InvocationBudget` per work invocation: the deadline and download allowance shared by every provider call, resolved from an opaque handle through the process ledger. Cancellation keeps its first reason (`cancelled`, `disconnected`, `shutdown`, `timeout`), and each reason maps to one outcome and issue. A revoked operation is stopped as `cancelled` and discarded at once, so it reads as `not_found`. | E2, E5; PC-057, TC-050 |
| `service/admission.py` | Work tools are admitted under the global `limits.max_concurrency` and `max_concurrent_per_application`, through one arrival-ordered queue. A synchronous call's deadline is fixed on arrival from the requested and operator timeouts, so its wait for a slot counts against it. It waits at most `max_wait_ms`, never past that deadline; a wait that reaches the deadline answers `timed_out`. At most `max_waiting` calls wait at once. Refusal is `rate_limited` with a `retry_after_ms` estimate (REST 429 with `Retry-After`). Once closed, refusal is `provider_unavailable` (REST 503). Slots are released in `finally`. Lightweight tools bypass admission. | E1; AD-410 |
| `service/dispatch.py` | Cooperative cancellation, then a hard cut after `cancel_grace_ms`, keeping a handler's own partial result. Explicitly asynchronous work requests become operations. Synchronous work in flight is tracked so a drain can interrupt it. | E1, E5, E7 |
| `service/operations.py`, `service/operation_tools.py` | A bounded, in-memory store: `max_operations`, the per-application count and `max_retained_bytes`, which counts a reservation for live operations. Bounds are never met by eviction; refusal is `resource_limit` with the time to the earliest expiry. IDs are `op_` plus 256 random bits. Operations are visible only to the exact owner context while it is still permitted the originating tool, and every other lookup reads as one `not_found` (REST 404). The first terminal state is final. Progress is counted in providers. Results larger than the caller's `max_output_bytes` are omitted, with `resource_limit`. A stored result's size is measured once, when it is recorded. Only the operation tools answer an unknown object with REST 404; a search that fails with `not_found` issues, such as a `cache_only` miss, stays a 200 outcome. | E3, E4; TC-007, TC-044–046, TC-053 |
| `server/authenticator.py`, `server/auth.py`, `server/oauth.py` | `still_reaches` decides whether any current authority can still act as an operation's owner. Every credential or issuer replacement re-checks every held operation, running or finished: a rotation keeps it, a revocation cancels and discards it. | E6 |
| `server/app.py`, `server/app_support.py`, `server/mcp_endpoint.py` | A client disconnect cancels synchronous work, on REST and MCP. The pinned SDK does not do this itself. Asynchronous operations are never tied to a connection. | E5 |
| `server/runner.py` | `SIGTERM` drains before the listener closes: admission closes, queued operations become `interrupted`, running work and waiting synchronous callers are signaled with `shutdown`, and the service waits up to `shutdown_grace_ms`. Then uvicorn closes connections within `cancel_grace_ms`, and the providers shut down. Nothing persists, so earlier operation IDs read as `not_found` after a restart. The process exits with status 0 after a `SIGTERM` drain; it does not re-raise the signal. | E7; AD-414 |
| `service/capabilities.py` | The operation tools are reported, and `web_search` and `image_search` state that they support asynchronous mode. | E9 |

Validation on 2026-11-28 (same environment):
- `scripts/check.sh` passed with 1729 tests. The F07 test files hold 112 of them:
  - unit: configuration 17, budget 5 plus 3 shared-budget, cancellation 8 plus 3 search cancellation, admission 9, synchronous deadlines 3, operations 25, revocation 7, reach 12;
  - integration over real local HTTPS: admission 3, operations 4, disconnect 3, drain 5, execution gates 2;
  - end to end through the configured service: `SIGTERM` 3.
- Commands: `scripts/check.sh` (`uv sync --locked`, `ruff check`, `ruff format --check`, `mypy`, `pytest`); mutation runs with `uv run pytest tests -q -p no:randomly`.
- **Mutation checks:** 6 weakenings were each caught by the full suite:
  - the owner comparison ignoring `agent_id`: 1 failure (`test_foreign_unknown_and_expired_ids_are_identical`);
  - an admission slot not released in `finally`: 1 (`test_slot_released_on_exception_and_cancellation`);
  - a per-provider copy of the download budget: 4 (the shared-budget tests and `test_nested_budget_cannot_enlarge`);
  - a terminal state overwritten by a later outcome: 1 (`test_cancel_racing_completion_keeps_first_terminal_state`);
  - `still_reaches` ignoring the fixed-identity rule: 2 (the reach and revocation rotation tests);
  - the disconnect signal removed on both ingress paths: 3 (`test_disconnect.py`: MCP, REST, and a caller still queued).

Gate assessment:
- **F-G11:**
  - Shared provider limit and `Retry-After` under concurrency: one provider's pause applies to every application, and the second application is refused locally without a request being sent (`test_shared_provider_rate_limit_across_applications`).
  - Bounded deadline: one deadline per invocation, fixed at acceptance for operations; no adapter retries.
  - Explicit queue saturation: `rate_limited` and 429 with `Retry-After`.
  - Canceling queued and running searches: covered.
  - A nested budget cannot enlarge the allocation: covered (`test_nested_budget_cannot_enlarge`, `test_shared_budget.py`).
  - Met for the search portion.
- **F-G18:**
  - Synchronous and asynchronous `accepted`, `completed`, `partial`, `failed`, `cancelled` and `timed_out` states, with results authorized per call.
  - Disconnect cancellation.
  - `SIGTERM` interruption, with the envelope delivered before the connection closes.
  - Restart expiry (`not_found`), store bounds and lifetime expiry, budget handles closed after each invocation.
  - No durable replay.
  - Met for the search portion.
- **F-G05, operations portion:**
  - Three applications with identical agent names stay isolated.
  - Owners differing only in `agent_id`, unknown IDs and expired IDs get identical answers.
  - Losing the originating tool's permission hides the operation.
  - Revoking one credential ends only the operations it alone could reach.
  - Met for the operations portion. The other F-G05 objects (cursors, cache) were assessed in §6.5.

Limitations:
- Admission is fair between applications, not within one (EXECUTION-DESIGN.md E1, "Fairness").
- The `execution` values in `examples/service.yaml` are examples, not measured recommendations.
- Work that shields itself from cancellation cannot be stopped by an in-process bound. No current handler does.
- The `SIGTERM` drain was verified in-process; the container `docker stop` path is exercised in §6.7.

### 6.7 F08: integration, gate evidence and handoff (complete for review)

Decided by the maintainer on 2026-11-28:
- gate evidence through test markers and a runner script;
- acceptance status in a separate `ACCEPTANCE-STATUS.md`, with `ARCHITECTURE.md` unchanged;
- credentials and a private CA for an external SearXNG instance built as part of F08 (the T-423 credential case of F-G06);
- this WSL2 host as the selected foundation environment, with Ubuntu 23.10 and later, arm64 and rootless Docker kept as open risks.

| Component | Behavior | Basis |
|---|---|---|
| `tests/conftest.py`, `tests/support/gate_ids.py` | `@pytest.mark.gate("F-Gnn", ...)` marks a test as evidence for gates; unknown or missing IDs stop collection. `--gate` selects one gate's tests. `@pytest.mark.slow` tests run only with `--run-slow`. `--gate-results` writes each test's outcome, description and gates as JSON. A failure in any phase or a collection error is FAIL; a skip or a test that never ran is NOT RUN; a skip whose reason starts `BLOCKED:` is BLOCKED. | PRP-001 §8.1 |
| `tests/gates.toml` | The 20 gates with their PRP §8 assertion and T references, at least one negative assertion each (a test asserting something must not happen; a gate whose listed test does not run fails), and the portions outside pytest: the container smoke test (F-G01, F-G17), certificate replacement in the container (F-G03), the offline installation (F-G19), and F-G09's live smoke, the only portion that may be cited. | PRP-001 §8 |
| `scripts/gate-evidence.sh`, `scripts/gate_evidence.py` | Runs each gate's tests and portions and writes `docs/implementation/evidence/FOUNDATION-GATES-<date>.md`. It records an allowlisted environment, never environment variable values. Docker portions need the image to build with `docker build`, or they are BLOCKED. A gate takes its worst outcome (FAIL, BLOCKED, NOT RUN, PASS), and a gate with no tests fails. Exits 1 if any gate fails. `--milestone retrieval` runs the PRP-002 §7 gates from `tests/retrieval-gates.toml`; an existing report is never overwritten. | PRP-001 §8.1 |
| `config/secrets.py`, `providers/registry.py`, `searxng/provider.py`, `network/client.py` | External SearXNG `credential_ref` and `endpoint.private_ca_ref` (see the F05 External mode row). A CA bundle is a PEM file of at most 1 MiB in the secrets directory with at least one CA certificate, checked like a secret; the checked bytes are what the TLS context trusts. Both need an https endpoint. | PC-022, PC-023, T-423, T-429 |
| `tests/support/independent_client.py` | A consumer using only the HTTPS base URL, a token and the service CA: REST with httpx2, MCP with the pinned SDK client. A test checks it imports nothing from Grenslan. | T-450, T-495 |
| `tests/integration/gates/` | MCP/REST equivalence of web, image, capability, cursor and asynchronous-operation results (normalized for request and operation IDs, times and opaque cursors); envelope schemas and issue mapping through the independent client; a synthetic government-records extension registered through the launcher path; provider text written as instructions returned as data with no effect; a clean offline install from the lock serving a search. | T-461, T-481, T-482, T-431, T-434 |
| `docker/certificate-restart-test.sh` | Replaces the mounted certificate and restarts the container without rebuilding the image; a probe verifies certificate A, then B, against the CA, and that a client without the CA refuses it. | T-429, T-503 |
| `ACCEPTANCE-STATUS.md` | All 120 criteria, with the text copied from ARCHITECTURE.md (a test keeps it identical), a status and the remaining scope. | PRP-001 §8.1 |

Validation on 2026-11-29 (UTC), on the same host (WSL2, Linux 5.15.167.4, x86_64, Docker Engine 29.8.2, no `docker0` bridge, so images built with `--network=host`):
- `scripts/check.sh` passed: 1793 tests and 2 slow tests skipped by design. With `--run-slow` the clean-environment tests pass too (2).
- `scripts/gate-evidence.sh` at commit `12001fb` with a clean tree: **all 20 gates PASS**, with no FAIL, BLOCKED or NOT RUN result. The report is `evidence/FOUNDATION-GATES-2026-11-29.md`.

| Gate | Outcome | Tests passed | Portions outside pytest |
|---|---|---|---|
| F-G01 | PASS | 70 | container smoke: PASS |
| F-G02 | PASS | 27 | none |
| F-G03 | PASS | 15 | certificate replacement in the container: PASS |
| F-G04 | PASS | 135 | none |
| F-G05 | PASS | 32 | none |
| F-G06 | PASS | 94 | none |
| F-G07 | PASS | 60 | none |
| F-G08 | PASS | 40 | none |
| F-G09 | PASS | 91 | live smoke: PASS, cited from §6.5 (2026-11-28) |
| F-G10 | PASS | 19 | none |
| F-G11 | PASS | 52 | none |
| F-G12 | PASS | 31 | none |
| F-G13 | PASS | 117 | none |
| F-G14 | PASS | 82 | none |
| F-G15 | PASS | 143 | none |
| F-G16 | PASS | 68 | none |
| F-G17 | PASS | 38 | container smoke: PASS |
| F-G18 | PASS | 69 | none |
| F-G19 | PASS | 23 | offline installation: PASS |
| F-G20 | PASS | 4 | none |

Findings while adding the gate tests:
- MCP and REST returned equal results for every case, apart from the continuation cursor. It is opaque and issued per call by design, and each interface's cursor leads to the same next page.
- F-G14's "retrieved prompt-like text cannot grant authority" had no test; one was added. It needed no new capability.
- The container `docker stop` path, open in §6.6, is now exercised: the smoke test on a freshly built image includes a controlled `docker stop`.

Limitations:
- The gate is demonstrated on this host only (FOUNDATION-HANDOFF.md §6).
- F-G09's live portion is cited, not re-run; the gate run makes no live provider calls.
- Gate markers say which tests are evidence for a gate. They do not prove that every assertion in a gate's row is covered. Each gate lists its negative assertions in `tests/gates.toml`: tests asserting that something must not happen, each with a one-line statement of what. The report prints them, and the gate fails if a listed test did not run. Other test rows show a description only where the test has a docstring; most show only the test name.
