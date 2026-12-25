# Grenslan service configuration (ingress, authentication and diagnostics)

**Status:** Approved by the maintainer, 2026-11-27 (decisions D1–D8). Normative for the implementation.
**Scope:** The operator configuration that `PROVIDER_CONFIG_SCHEMA.json` deliberately excludes: TLS, listening address, ingress policy, consumer credentials, the MCP-compatible OAuth profile, tool exposure profiles and security-event limits (PROVIDER_CONTRACT.md PC-059; PRP-001 F04: "validate separate ingress/auth configuration").
**Authority:** AD-428 (secure transport, certificate replacement), AD-429 (profiles), ARCHITECTURE.md §16.4 (validated YAML, environment overrides, protected secrets, controlled restart), TC-042–043, TC-048, TC-049; PRP-001 F03–F04 and gates F-G03–F-G05.

Section 9 lists decisions D1–D8. The JSON Schema derived from Section 3 is `src/grenslan/config/SERVICE_CONFIG_SCHEMA.json`; a reviewed sample is `examples/service.yaml`.

## 1. Files

**D1.** Grenslan reads two YAML files:

| File | Contents | Schema |
|---|---|---|
| Service configuration, default `/etc/grenslan/service.yaml` | This document. | `src/grenslan/config/SERVICE_CONFIG_SCHEMA.json` |
| Provider configuration, default `/etc/grenslan/providers.yaml` | Providers, routing, scopes, limits and cache. | The adopted `PROVIDER_CONFIG_SCHEMA.json`, unchanged |

The adopted provider schema rejects unknown top-level keys. Keeping service settings in their own file avoids amending an adopted contract. It also keeps consumer credentials apart from provider credentials, which have a different purpose, scope and audience.

`GRENSLAN_SERVICE_CONFIG` and `GRENSLAN_PROVIDER_CONFIG` override the two paths. Both files use the existing restricted YAML loader: no duplicate keys, tags, anchors, aliases or merge keys, and size and depth bounds. Both are validated together before the service admits any request.

## 2. Example

Values are a starting point to be reviewed per deployment, not production defaults.

```yaml
config_version: "1.0"

listen:
  host: 0.0.0.0            # inside the container; publish the port only where intended
  port: 8443

tls:
  certificate_file: /run/secrets/grenslan_tls_cert.pem
  private_key_file: /run/secrets/grenslan_tls_key.pem

ingress:
  allowed_hosts: [grenslan, localhost]
  allowed_origins: []      # browser page origins allowed to call Grenslan, e.g. https://zygos.lan
  max_request_bytes: 1048576
  argument_limits:
    max_string_chars: 65536
    max_array_items: 1000
    max_depth: 32

tools:
  profile: full            # basic | technical | advanced | full | a custom profile name
  custom_profiles:
    search_only: [web_search, image_search]

credentials:
  qor:
    application_id: qor
    token_sha256: 3f1e...c9a0            # SHA-256 of the token, 64 lowercase hex digits
    permissions: [web_search, image_search, capabilities_get]
    delegation: true
  zygos:
    application_id: zygos
    token_sha256: 8b2d...41f7
    permissions: [web_search, image_search, capabilities_get]
    delegation: false
    profile: search_only
    identity:
      user_id: zygos-owner

oauth:                     # omit the section to disable access tokens
  resource: https://grenslan:8443/mcp
  leeway_seconds: 30
  max_token_lifetime_seconds: 3600
  issuers:
    qor_oidc:
      issuer: https://qor.lan/
      application_id: qor
      jwks_file: /etc/grenslan/keys/qor-jwks.json
      scopes:
        grenslan.search: [web_search, image_search]
      user_claim: sub

security_events:
  max_events_per_window: 100
  window_seconds: 60

execution:
  max_concurrent_per_application: 8
  max_waiting: 32
  max_wait_ms: 5000
  max_operations: 256
  max_operations_per_application: 64
  max_retained_bytes: 33554432
  operation_lifetime_ms: 600000
  cancel_grace_ms: 2000
  shutdown_grace_ms: 10000
```

## 3. Fields

Every section and field is required unless marked optional. Unknown keys are rejected at every level. Identifiers (credential and issuer keys, `application_id`, profile names) match `^[a-z][a-z0-9_.-]{0,127}$`. Identity values match the TC-048 identity pattern already enforced for delegation headers.

| Path | Type and constraints | Notes |
|---|---|---|
| `config_version` | `"1.0"` | |
| `listen.host` | IP address or host name | Address inside the container. |
| `listen.port` | integer 1–65535 | |
| `tls.certificate_file`, `tls.private_key_file` | absolute paths | Read at startup. A missing, unreadable or mismatched pair prevents admission (AD-428). Replaced by changing the files and restarting. Any issuer may supply them; without one, `grenslan tls new` creates them (Section 8). The listener accepts only TLS 1.3 with a hybrid post-quantum key exchange: `X25519MLKEM768`, `SecP256r1MLKEM768` or `SecP384r1MLKEM1024`, preferred in that order among the key shares a client sends (AD-428, Revision 17). A client that offers only classical groups, only pure ML-KEM or only TLS 1.2 is refused during the handshake; one that offers a classical group first and a hybrid group later completes on the hybrid group. No setting relaxes this. When the TLS library cannot select the hybrid groups, `grenslan check-config` and `grenslan serve` fail with a one-line message naming the OpenSSL version, and the port is never bound. Certificates stay classical. A consumer on Python 3.13 or later verifies strictly, so a certificate from an operator's own issuer needs an Authority Key Identifier, as `grenslan tls new` certificates carry. |
| `ingress.allowed_hosts` | nonempty list of host names or IP literals, without port | Matched against `Host`, case-insensitively. The gate also refuses a malformed `Host` (400 `host_not_allowed`): a port that is not a decimal port from 1 to 65535, a bracketed name that is not an IPv6 literal, an IPv6 zone ID, and non-ASCII or empty names. |
| `ingress.allowed_origins` | list of origins `scheme://host[:port]`, `https` or `http` | These are browser page origins, not Grenslan's own transport. A request whose `Origin` is not listed gets 403; requests without `Origin` are unaffected. |
| `ingress.max_request_bytes` | integer ≥ 1 | REST and MCP bodies. |
| `ingress.argument_limits.max_string_chars`, `.max_array_items`, `.max_depth` | integers ≥ 1 | TC-049 bounds applied before schema validation. |
| `tools.profile` | `basic`, `technical`, `advanced`, `full` or a custom profile name | Default exposure. |
| `tools.custom_profiles` | optional map of profile name → nonempty list of tool names | Names may not reuse a built-in profile name. Capability and operation tools are always included (TC-043). |
| `credentials` | map of credential ID → credential; may be empty | |
| `credentials.*.application_id` | identifier | Several credentials may share a namespace (rotation overlap). |
| `credentials.*.token_sha256` | 64 lowercase hex digits; unique across credentials | See D2. |
| `credentials.*.permissions` | nonempty list of registered tool names, and optionally `browser_authenticate`, `browser_render`, `browser_challenge`, `upload` and `intelligence`, no duplicates | `browser_authenticate` lets the credential's contexts supply user logins to their browser sessions and type them into the matching site (TC-059). It is not a tool and is never implied by `browser_interact`. `upload` lets them send files to `POST /api/v1/uploads` (Section 7g); it is not a tool either, and the `advanced` and `full` profiles allow it. `intelligence` lets them send content to an intelligence provider for interpretation and model-assisted OCR (TC-057); it is not a tool, is implied by no other permission, and the `advanced` and `full` profiles allow it. |
| `credentials.*.delegation` | boolean | Permits the `Grenslan-*-Id` headers (TC-048). |
| `credentials.*.profile` | optional profile name | Narrows exposure for this credential. It never grants permissions. |
| `credentials.*.identity.user_id`, `.agent_id`, `.instance_id` | optional identity values | Fixed context when the request does not delegate. |
| `oauth` | optional section | Absent: access tokens are not accepted and no metadata document is published. |
| `oauth.resource` | `https` URL without query or fragment | Token audience and metadata `resource`. Its host must be in `ingress.allowed_hosts`. |
| `oauth.leeway_seconds` | integer ≥ 0 | |
| `oauth.max_token_lifetime_seconds` | integer ≥ 1 | |
| `oauth.issuers` | nonempty map of issuer ID → issuer; `issuer` values unique | |
| `oauth.issuers.*.issuer` | `https` URL | Must equal the token's `iss` exactly. |
| `oauth.issuers.*.application_id` | identifier | |
| `oauth.issuers.*.jwks_file` | absolute path to a JSON Web Key Set (`{"keys": [...]}`) of public signing keys | See D4. Private or symmetric key material is refused. |
| `oauth.issuers.*.scopes` | map of scope → nonempty list of registered tool names | |
| `oauth.issuers.*.user_claim` | claim name, or `null` | |
| `security_events.max_events_per_window`, `.window_seconds` | integer ≥ 1, number > 0 | Rate limit per event kind. |
| `secrets` | optional section | Absent: provider secrets are read from `/run/secrets`. |
| `secrets.directory` | absolute path | The directory holding provider secret files (`credential_refs.*.secret_ref` in the provider file). See D6. |
| `tracker_rules_file` | optional absolute path | A ClearURLs rules file that replaces the bundled rules for removing tracking parameters from result URLs. Absent: the bundled copy is used. See Section 7b. |
| `resolver` | optional section | Absent: every outbound name is resolved by the host's system resolver. Present: the rules of D9 apply to every outbound path. Restart-only. |
| `resolver.timeout_ms` | integer ≥ 1 | Bound on one lookup, all queries and alias steps included. |
| `resolver.cache.max_entries`, `.max_ttl_seconds` | integers ≥ 0 | Answers are kept for the smaller of their DNS lifetime and `max_ttl_seconds`, in a cache of at most `max_entries` names. `max_entries: 0` turns the cache off. |
| `resolver.hosts_file` | optional absolute path, or `null` | Answered before any resolver. Absent: `/etc/hosts`. `null`: no hosts step. |
| `resolver.default` | optional resolver server, `protocol` `dot` or `doh` | Receives every name that no route matches. Absent: those names go to the system resolver, as absolute names. |
| `resolver.routes` | optional list of resolver servers, each with a `domain` | Names equal to `domain` or under it go to that server only. The longest matching domain wins. A single label (`searxng`) is allowed. Domains are unique. |
| `….protocol` | `plain`, `dot` or `doh` | `plain` only in a route, and only to a non-public `address`. |
| `….address`, `….port` | IP address (no zone), integer 1–65535 | A host name is refused: resolver servers are never looked up. |
| `….tls_name` | optional host name or IP address; `dot` and `doh` only | The identity the server's certificate must show. Absent: the address, which must then appear in the certificate. |
| `….path` | absolute path without query or fragment; required for `doh`, refused otherwise | The DNS-over-HTTPS request path, for example `/dns-query`. |
| `….ca_ref` | optional identifier; `dot` and `doh` only | A PEM bundle in the secrets directory, with the same checks as a provider's `private_ca_ref`. It replaces the system trust store for that server. |
| `execution.max_concurrent_per_application` | integer ≥ 1, at most the provider file's `limits.max_concurrency` | Work invocations (`web_search`, `image_search`) running at once for one application. The cap across all applications is `limits.max_concurrency`. Lightweight tools are not admitted through these limits. See EXECUTION-DESIGN.md E1. |
| `execution.max_waiting`, `.max_wait_ms` | integers ≥ 1 | Synchronous calls that may wait for a slot, and how long each may wait. A call's deadline is fixed on arrival, so waiting counts against it, and a wait that reaches it ends `timed_out`. Beyond either limit, the call fails with `rate_limited` (REST 429 with `Retry-After`). |
| `execution.max_operations`, `.max_operations_per_application` | integers ≥ 1; the second at most the first | Asynchronous operations held at once (queued, running or retained), in total and per application. |
| `execution.max_retained_bytes` | integer ≥ 1, at least the provider file's `limits.max_output_bytes` | Total size of retained operation results. A live operation counts its output allowance until its result is stored. |
| `execution.operation_lifetime_ms` | integer ≥ 1, at least the provider file's `limits.timeout_ms` plus twice `cancel_grace_ms` | Time from acceptance until an operation and its results are discarded. The lower bound is the longest an operation can run, so none expires while running. |
| `execution.cancel_grace_ms` | integer ≥ 1 | How long canceled work may take to stop cooperatively before it is ended. An operation that overruns its deadline is told to stop `cancel_grace_ms` after it, and ended after one more `cancel_grace_ms`. |
| `execution.shutdown_grace_ms` | integer ≥ 1, at least `cancel_grace_ms` | How long shutdown waits for running work before ending it as `interrupted`. The lower bound lets work that ignores the signal be ended, and answer, before connections close. |
| `uploads` | optional section | Direct uploads (Section 7g). Unlike the sections above, its fields are optional and have stated defaults, given in the shipped sample. |
| `uploads.max_bytes` | integer ≥ 1; default 104857600 | The largest upload. A `Content-Length` above it is refused before any byte is read; a body without one is counted as it arrives. |
| `uploads.stall_ms` | integer ≥ 1; default 30000 | The longest gap between received chunks before the upload is aborted with 408 and nothing kept. |
| `uploads.detect_memory_bytes` | integer ≥ 16777216; default 268435456 | The data-segment limit of the confined worker that detects an upload's format. |
| `uploads.detect_timeout_ms` | integer ≥ 1; default 10000 | How long one detection may run; one that runs longer refuses the upload with 413. |
| `uploads.max_concurrent_detections` | integer ≥ 1; default 2 | Detection workers running at once across the service; later uploads wait for one. |

There are no numeric defaults. Every limit is stated by the operator, and the shipped sample supplies reviewed starting values. This follows the rule against fabricated defaults that affect security.

## 4. Consumer credentials

**D2.** The configuration holds only the SHA-256 digest of each consumer token, never the token. Grenslan ships `grenslan credential new`, which generates a token from 32 random bytes and prints it once, with the `token_sha256` line to paste into the configuration. The operator hands the token to the consumer. `grenslan credential new --json` prints the same two values as one JSON object, `{"token": "…", "token_sha256": "…"}`, on standard output and nothing else, for an installer that reads them; the member names are fixed by TOOL_CONTRACT TC-064.

Because the token is high-entropy, its digest is not useful to an attacker and needs no secret store. The configuration file should still be readable only by Grenslan's user.

The alternative is a `secret_ref` to a file holding the raw token, as the illustrative configuration in ARCHITECTURE.md §16.4 suggests. It is not recommended: Grenslan would then hold raw tokens it never needs.

## 4a. Health (`GET /health`)

**Authority:** AD-438, TOOL_CONTRACT TC-064.

The service answers `GET /health` on its listener without a credential:

```json
{"status": "serving", "search": true}
```

- `status` is `serving` when at least one enabled provider instance is `ready` or `degraded`, `starting` when none is and one is still being initialized, and `unavailable` otherwise. `search` says whether a search instance serves.
- The answer names no instance, endpoint or reason. The request passes the same `Host` and `Origin` checks as any other, so it must name a host in `ingress.allowed_hosts`.
- A credential whose `permissions` list `health` also receives `providers`, each configured instance by name with its state. `health` is not a tool and belongs to no profile; grant it only to the application that installs or monitors the deployment. A request with a wrong token is refused with 401.
- The listener opens when the first initialization of the providers has ended. Until then a caller cannot connect.

`grenslan health`, run in the service's container (`docker exec <container> grenslan health`), asks this path over loopback. It reads the service file, requires the listener to present the configured certificate, and exits 0 only when the status is `serving`; `--json` prints the answer and `--timeout` sets the wait in seconds. The reference image's health check runs it (`docker/README.md`, "Health check").

Provider states change at the checks of `health.check_interval_ms` (§7n), so an answer can be that old. The service's log lines are diagnostics; their wording is not a contract, and a program should read this path instead.

## 5. Live credential and issuer reload

**D3.** `SIGHUP` re-reads and fully validates the service file, the referenced key-set files and the tracker rules file.

- **If valid:** credentials, OAuth issuers (including re-read keys) and tracker rules are replaced atomically. In-flight work whose credential, issuer or key was removed or changed is canceled; all other work continues. This is the revocation path F03 and F-G05 require without a restart.
- **If invalid:** nothing changes, and the problems are logged as on startup.
- **Changes needing a restart:** `listen`, `tls`, `ingress`, `tools`, `security_events`, `resolver`, adding the `oauth` section, and `oauth.resource`, `oauth.leeway_seconds` and `oauth.max_token_lifetime_seconds`. These are reported in the log and not applied.
- **Removing the `oauth` section** removes every issuer, so all access tokens are revoked at once. The metadata document is withdrawn at the next restart.

A controlled restart also applies everything. The provider file is not reloaded by `SIGHUP`; provider changes need a restart (PC-056: "Reconfiguration and controlled restart are sufficient").

## 6. OAuth key sets

**D4.** Issuer signing keys come from a local JWKS file per issuer. Grenslan never fetches a JWKS URI at runtime, so deployments stay suitable for restricted networks with no runtime downloads. Key rotation means replacing the file and sending `SIGHUP`. A future approved option may add a bounded, scoped fetch through the outbound enforcement layer.

## 7. Environment overrides

**D5.** Only the scalar and list settings below can be overridden. Credentials, issuers and profiles cannot, because they are structured security policy and belong in the reviewed file.

| Variable | Setting | Format |
|---|---|---|
| `GRENSLAN_SERVICE_CONFIG`, `GRENSLAN_PROVIDER_CONFIG` | file paths | path |
| `GRENSLAN_LISTEN_HOST` | `listen.host` | string |
| `GRENSLAN_LISTEN_PORT` | `listen.port` | decimal integer |
| `GRENSLAN_TLS_CERTIFICATE_FILE`, `GRENSLAN_TLS_PRIVATE_KEY_FILE` | `tls.*` | path |
| `GRENSLAN_ALLOWED_HOSTS`, `GRENSLAN_ALLOWED_ORIGINS` | `ingress.allowed_hosts`, `ingress.allowed_origins` | comma-separated; empty string means an empty list |
| `GRENSLAN_MAX_REQUEST_BYTES` | `ingress.max_request_bytes` | decimal integer |
| `GRENSLAN_TOOLS_PROFILE` | `tools.profile` | string |
| `GRENSLAN_SECRETS_DIRECTORY` | `secrets.directory` | path |
| `GRENSLAN_TRACKER_RULES_FILE` | `tracker_rules_file` | path |

Rules:
- Overrides are applied to the parsed file and then validated by the same schema and checks; problems name the variable, not its value.
- Any other variable starting with `GRENSLAN_` is an error, so a misspelt override can't be silently ignored.
- The provider file has no environment overrides in the foundation. Any added later get the same treatment.

## 7a. Provider secrets

**D6.** A provider credential in the provider file (`credential_refs.<id>.secret_ref`) names a file in the secrets directory, the way Docker and Kubernetes mount secrets. The file holds one token: a trailing line break is removed, and whitespace or control characters are refused. An external SearXNG instance's `endpoint.private_ca_ref` also names a file there: a PEM bundle of at most 1 MiB holding at least one CA certificate, with the same location and permission checks. That bundle alone then verifies the instance. Grenslan verifies with Python's strict X.509 checks, which it never turns off, so every certificate below the private CA, the instance's own included, needs an Authority Key Identifier naming its issuer's key. A certificate without one is refused when the instance is reached and reported as a TLS verification `network_error`, not when the configuration is loaded; the remedy is to reissue it. The same applies to a resolver server's `ca_ref` (Section 3). A browser provider's `browser.private_ca_ref` (PC-036, Revision 16) is read the same way and carries the same requirement, so that one operator CA serves every path; the confined Chromium verifies pages with its own verifier, which does not apply Python's strict flag, and how it treats a certificate without an Authority Key Identifier is not tested. A direct retrieval instance's `adapter_settings.private_ca_ref` (PC-019, Revision 36) is read the same way, with the same requirement, and is trusted in addition to the public roots, since the instance may also reach public destinations; it grants no destination, which the instance's network scope still decides. The instance reads it when it initializes; if it cannot be read then, the instance is `unavailable` and retrieves nothing. Both a credential and a private CA need an `https` endpoint. A credential also needs a disclosure scope with `allow_credentials: true`, as for every provider.

The file is read when the provider initializes. It is refused if:
- it resolves outside the directory (links inside it, as Kubernetes uses, are followed);
- it is not a regular file;
- it, or the directory, is writable by group or others;
- it is larger than 4,096 bytes or is not UTF-8.

Messages name the reference, never the content. A provider whose secret cannot be read is `unavailable`, and the reason appears in its health. Secrets are read again only when the providers restart. `SIGHUP` reloads consumer credentials, not provider secrets.

## 7b. Tracker rules

Tracking parameters are removed from the URLs of every search result, from every provider, using ClearURLs rules (SEARXNG-EGRESS.md T1–T5). A result carries only the cleaned URL, and results whose cleaned URLs are equal merge. `capabilities_get` says which rules are in use, in the `limitations` of `web_search` and `image_search`.

- **Bundled rules:** an unmodified, pinned copy of the ClearURLs database (LGPL-3.0), recorded in the [dependency inventory](DEPENDENCIES.md#bundled-data-clearurls-rules). Startup refuses a copy that does not match its recorded SHA-256.
- **Operator rules:** `tracker_rules_file` names a newer copy. It is validated like a key-set file: strict UTF-8 JSON of at most 4 MiB, exactly the ClearURLs structure, at most 2,000 providers and 50,000 patterns of at most 2,000 characters, and every pattern must compile. An invalid file stops startup, or is rejected by `SIGHUP` with nothing changed. Problems name a location such as `/providers/3/rules/2`, never file content.
- **Updating:** Grenslan never fetches rules by itself. `grenslan tracker-rules update --output FILE` fetches them (Section 8); the operator then sends `SIGHUP`. `docker/README.md` ("Keeping tracker rules current") gives scheduling examples for host cron, restricted networks and a Kubernetes CronJob.

What is applied, per URL, for every rules provider whose `urlPattern` matches and whose `exceptions` do not:
1. A `redirections` match whose target is an `http` or `https` URL unwraps it (for example a search engine's `/url?q=` link), percent-decoded, and the target is cleaned in turn, at most five times.
2. `rawRules` matches are removed.
3. Query and fragment parameters named by `rules` or `referralMarketing` are removed; the rest keep their order and encoding.

Limitations:
- `completeProvider` (blocking whole sites) and `forceRedirection` are not applied, so removal never drops a result.
- URLs longer than 8,192 characters are left unchanged.
- Patterns are matched case-insensitively with Python's regular expressions, which accept the ClearURLs patterns; a rule relying on a JavaScript-only feature fails validation rather than behaving differently.

## 7c. Artifact store

Retained originals (R07.1; [RETRIEVAL-VALIDATION.md](RETRIEVAL-VALIDATION.md) Section 10) are held under the `cache` section of the provider configuration. Artifacts and retained search results have separate byte budgets: search results can never use artifact space, and publishing an artifact never removes a search result.

| Field | Value | Effect |
|---|---|---|
| `cache.artifact_lifetime_ms` | integer | An artifact is deleted this long after it is published. |
| `cache.max_artifact_bytes` | integer ≥ 1, required | The bytes all retained artifacts (documents, images, PDFs, captures) may use together. A publication that would pass it is refused with `resource_limit`; nothing is evicted to make room. |
| `cache.max_bytes` | integer ≥ 1 | The search cache's limit only: the bytes of retained search results, shared by web and image search. It has no effect on artifacts. |
| `cache.artifact_retain_after_delivery_ms` | integer ≥ 0, optional | When an artifact has been delivered completely, its remaining life is cut to this long, if that is shorter. Absent: delivery does not shorten the life. `0`: the artifact is released as soon as the delivery ends. |
| `cache.max_artifact_bytes_per_application` | integer ≥ 1 and at most `cache.max_artifact_bytes`, optional | The most artifact bytes one application may hold at once. Absent: only `cache.max_artifact_bytes` applies. A value above `cache.max_artifact_bytes` is rejected when the configuration is loaded. |

The three artifact fields are in `PROVIDER_CONFIG_SCHEMA.json` in `docs/contracts/` and in the packaged copy in `src/grenslan/config/`, which a test keeps identical. `examples/providers.yaml` shows them. `cache.max_artifact_bytes` was added as a required field by maintainer decision (2026-12-02); see [RETRIEVAL-VALIDATION.md](RETRIEVAL-VALIDATION.md) §10.2.

**Permissions.** A credential fetches its artifacts with `artifact_get` and releases them with `artifact_release` (AD-435); each is granted explicitly in `credentials.*.permissions`, for example `permissions: [web_search, capabilities_get, artifact_get, artifact_release]`. Release needs only `artifact_release`, and only the artifact's own context can release it. A released artifact's bytes return to `cache.max_artifact_bytes` at once, or when a download in progress ends. The basic, technical, advanced and full profiles include both tools; a custom profile lists them as needed.

**Choosing `cache.max_artifact_bytes`.** A configuration without it does not load. The error names the field, says what it governs and recommends the configured `cache.max_bytes` as a starting value:

```text
/cache/max_artifact_bytes cache.max_artifact_bytes is required: the bytes retained artifacts (documents, images, PDFs, captures) may use in total, separate from the search cache; recommended starting value: 1073741824
```

Start from that value and adjust it to the artifacts consumers fetch: a deployment that captures large PDFs or many screenshots needs more, one that mostly searches needs less. If publications are refused with `resource_limit` while the store is not near its per-application caps, the total is too small. Raising it never takes space from the search cache.

**Space.** The temporary directory must have room for at least `cache.max_artifact_bytes`. Otherwise a publication can fail on a full disk before `resource_limit` applies. The reference container mounts a small `/tmp` tmpfs, so packaging must size it for the configured `cache.max_artifact_bytes`. Search results are held in memory and do not use this space.

**Artifact root.** The store keeps its files in a directory of its own, `grenslan-artifacts-<pid>-<random>`, mode 0700, in the system temporary directory (`TMPDIR`). Files are mode 0600 while being written and 0400 once published. The reference deployment points this at memory-backed or container-local storage that is not kept across restarts. Two rules follow from the cleanup at startup:

- A directory whose process no longer exists is removed.
- A directory that carries this process's own pid but was not created by it is treated as left by an earlier process with the same pid, and removed.

The second rule means the artifact root must not be shared between service processes in different pid namespaces, for example containers that mount one host directory as their temporary directory: each would see the other's live directory as a stale one with its own pid and delete it. Give each container its own temporary directory.

## 7c-1. Browser downloads

These settings are in a browser provider's `browser` block of the provider file, beside `limits.max_download_bytes`.

A browser provider needs Playwright and the browser the browser manifest pins. The release image (`docker/Dockerfile`) has both: Debian's `chromium`, launched as `/usr/lib/chromium/chromium`. Elsewhere, without that file at its pinned SHA-256, enabling the provider fails registration, and `browser_render`, `route: auto` escalation and the browser session tools are unavailable. An alternative executable is selected with `adapter_settings` (§7c-1a).

| Setting | Default | Meaning |
|---|---|---|
| `browser.max_downloads_per_action` | 8 | The most downloads one browser action may complete. Further downloads the page starts during the action are canceled. |
| `browser.max_action_bytes` | 268435456 (256 MiB) | The bytes the browser worker may move out of the confined browser in one action for page data. Before each action the worker's allowance is renewed to `max_action_bytes` plus the action's effective `max_download_bytes`, and page data and downloads both draw on that allowance. |
| `limits.max_download_bytes` | the global limit | The cap on each downloaded file and on the action's downloads together. A request's `execution.max_download_bytes` can only lower it. |
| `browser.background_write_hosts` | none | Hosts whose requests the write guard refuses as background writes (TC-059, Revision 24), in addition to beacons and requests to other sites than the page's: still refused, counted in the capture condition `background_writes_refused:<n>`, not reported as issues. Exact lower-case DNS host names of at least two labels; no scheme, port, path or wildcard; IP addresses, duplicates and more than 1,000 entries are refused at load. Applied when the provider starts (a restart, not `SIGHUP`). [`docs/guides/BACKGROUND-WRITE-HOSTS.md`](../guides/BACKGROUND-WRITE-HOSTS.md) says how to choose them. |

## 7c-1a. Alternative browser executables and personas

The `browser` implementation runs the image's reference Chromium unless its provider entry names another Chromium-family executable in `adapter_settings` (Provider Contract PC-026, PC-028, revision 19; RETRIEVAL-VALIDATION §37, §38). The operator installs that browser; Grenslan neither downloads nor bundles it.

| `adapter_settings` key | Meaning |
|---|---|
| `executable_path` | Absolute path of the browser executable. Must be a regular, executable file; a link is followed and its target is what runs. Requires `executable_sha256`. |
| `executable_sha256` | 64 lower-case hex digits: the executable's SHA-256 (`sha256sum`). Checked when the provider starts; a mismatch refuses the provider at `/adapter_settings/executable_sha256`. Before each browser session starts, a changed file (size, times or inode) is hashed again, and a session whose executable no longer matches is refused `provider_unavailable`. While the pin fails, the provider's health is `unavailable`. The check comes before the browser starts by its path, so the installation must not be writable by the service, and only the executable is pinned, not the libraries and resources installed beside it. Requires `executable_path`. |
| `personas` | `true` declares that the executable applies engine-level personas (Clearcote's open build). Default `false`. Requires `executable_path`. |
| `interact` | `false` declares that the executable cannot act on pages: the provider does not declare `browser.interact`, `capabilities_get` reports `browser_interact` from the other browser providers only, and `browser_interact` on this provider's sessions is refused as `unsupported_capability`. Default `true`. Requires `executable_path`. Set it to `false` for Clearcote's open build. |

**Browser identity.** A browser profile (`browser_profiles` in the provider configuration) presents the browser as a desktop Chrome of its own major version on Linux: the user agent, the client hints and `navigator.webdriver`, in every page, frame and worker and in the headers sent, so a site sees an ordinary browser and not announced automation (PC-028). Leave `user_agent` unset. Set `locale` and `timezone` to those of the people the service works for; without them the browser reports its build's language and UTC. `identity: engine` keeps the engine's own identity instead, which names `HeadlessChrome` and sets `navigator.webdriver`; many sites, search engines among them, refuse it. The provider checks every allowed profile when it starts and is `unavailable`, naming the profile, if a page, a worker or the sent headers do not show the expected identity. A profile without `screen` reports a screen of 1920 by 1080 when its viewport fits within one, as a desktop window is rarely as large as its screen. Its browser runs on at most eight of the processors the service may use, and so reports at most eight, in pages and workers alike; `hardware_concurrency` on a profile names another number, and a host with fewer reports what it has. The limit is real: a session's browser does not use more processors than it reports. With `identity: engine` neither default applies. The image's fonts are those of an ordinary Linux desktop (`docker/README.md`, "Build"). What a page can still measure: pages are drawn in software, which the WebGL renderer name shows. The identity changes nothing about the challenge policy (§7c-2, `retrieval.challenges`): challenges are refused unless the deployment allows otherwise, and CAPTCHA puzzles are never solved.

A browser profile with a `persona` is allowed only on a provider with `personas: true`. Its `seed` (1 to 2147483647) and `platform` (`windows`, `macos` or `linux`, default `linux`) select the identity the engine presents everywhere, including in workers; the profile's `locale` and `timezone` are passed to the engine as well. A persona profile may not set `user_agent`, `screen` or `device_scale_factor`. The same seed gives the same identity. The provider's probe checks each persona in a browser started with it.

```yaml
providers:
  clearcote:
    family: browser
    implementation: browser
    enabled: true
    network_scope: browser_web
    disclosure_scope: browser_pages
    adapter_settings:
      executable_path: /opt/clearcote/chrome
      executable_sha256: <the output of sha256sum /opt/clearcote/chrome>
      personas: true
      interact: false
    browser:
      # the other browser settings as for the reference browser (examples/providers.yaml)
      allowed_profiles: [desktop_windows]
      default_profile: desktop_windows
browser_profiles:
  desktop_windows:
    engine: chromium
    viewport: {width: 1280, height: 800}
    persona: {seed: 1001, platform: windows}
    locale: de-DE
    timezone: America/New_York
```

The other fields of a browser provider entry are as for the reference browser. Known limitations:

- **Brave Origin** presents a headless identity of its own; its profiles are presented as a desktop Chrome like the reference browser's, and need no `user_agent`. Brave Origin is free on Linux under Brave's terms; installing and running it is the operator's decision.
- **Clearcote's open build** cannot act on pages: a click through the controller loses the session (RETRIEVAL-VALIDATION §38), so configure it with `interact: false`. Navigation, observation, screenshots, rendering and personas work.
- The local browser image may install both for testing (`INSTALL_CLEARCOTE=1`, `INSTALL_BRAVE_ORIGIN=1`, `docker/README.md`); like the rest of that image, it is never published.

**Artifact store.** An enabled browser provider's effective `limits.max_download_bytes` (its own value, else the global one) must not exceed `cache.max_artifact_bytes`. Otherwise a download could never be published. The configuration is refused with a problem at `/cache/max_artifact_bytes` that names the required minimum, in both service start and `check-config`.

**Memory and start-up.** Each open session is a browser of its own. Measured in the reference image on 2026-12-24, one session with a blank page held about 1.1 GB of resident memory, summed over its 15 processes (a sum that counts shared pages more than once), and took about 2 seconds to start. Size `max_sessions` and the container's memory for that: four sessions need about 4 GB for the browsers alone. When the provider starts, and before the first session whose profile presents a desktop identity, one browser is started briefly only to read its version and client hints; that adds a few seconds to provider start-up and none to later sessions.

**Error responses without a body.** The browser shows an error page of its own in place of an error response (status 400 and above) that has no body. Grenslan answers such a navigation as the page of that response, with its status, and observes and renders it as an empty document; the browser's error page is never read or published, and no screenshot of it is taken (PC-067).

**Frames of other sites.** The browser is started with `--disable-site-isolation-trials`, so that a page's frames from other sites stay in the page's process, where an observation can read them, as they were with the headless shell. Each session is a browser of its own with one page, confined as a whole; the switch changes nothing about that confinement or about what the browser may reach.

**Disk.** Each browser session's worker has a directory of its own in the system temporary directory (`TMPDIR`, else `/tmp`), and the browser writes downloads to `downloads/` inside it, owner-only (0700). The effective `max_download_bytes` caps each file and the action's downloads together, and the directory is checked against it while downloads run, so in one session it normally holds at most about `max_download_bytes`. The hard bound is the action's egress allowance: no session can receive more than `max_action_bytes` + `max_download_bytes` in one action. Across the provider that is at most `max_sessions` x (`max_action_bytes` + `max_download_bytes`). A kept download is briefly held twice, in `downloads/` and in the artifact store, which is in the same temporary directory (§7c). The temporary directory must therefore be disk-backed, or a memory-backed one sized for those downloads as well as for `cache.max_artifact_bytes`; on a small `/tmp` tmpfs, large downloads fail and are not kept.

**Time.** A download shares the action's `timeout_ms`. A file of `max_download_bytes` needs `max_download_bytes` divided by the source's speed in seconds, which must fit within `timeout_ms`; a slow source with a large limit ends in a partial or interrupted result, never a truncated file.

## 7c-2. Web acquisition (`retrieval`)

The optional `retrieval` section of the provider file holds the operator settings of `web_open` and `web_traverse` (Tool Contract TC-018, TC-062 and TC-063, Provider Contract revisions 10 and 18). Every key is optional; an absent key, or an absent section, takes its default. No other key is accepted. The defaults and minimums below are those of `RetrievalSettings` in `PROVIDER_CONFIG_SCHEMA.json` in `docs/contracts/` and in the packaged copy in `src/grenslan/config/`.

| Key | Type | Default | Minimum | Effect |
|---|---|---|---|---|
| `retrieval.max_batch_urls` | integer | 10 | 1 | The most URLs one `web_open` call may request. A longer batch is refused as `invalid_request` naming this setting; nothing is fetched or truncated. `capabilities_get` reports it as `limits.max_batch_items`. |
| `retrieval.batch_concurrency` | integer | 2 | 1 | The most items of one call acquired at the same time. Items start in request order and are answered in request order. |
| `retrieval.auto_render` | boolean | `true` | — | Whether `route: auto` may send an item to a browser render at all: the escalation of a script-only HTML page, the challenge escalation and the browser route for `representation: image`. When `false`, `auto` items stay on direct HTTP and an item that would have been rendered carries an `unsupported_capability` issue naming this setting; `web_open.auto_render` reports `disabled`. |
| `retrieval.auto_render_max_text_chars` | integer | 200 | 0 | An HTML page with at least one `script` element and fewer visible text characters than this is treated as needing rendering. |
| `retrieval.auto_render_inspect_bytes` | integer | 1048576 | 1024 | The leading bytes of a direct HTTP original that are inspected for the auto rule and for challenge markers. |
| `retrieval.challenges` | `refuse`, `allow_passive` or `allow_checkbox` | `refuse` | — | The bot-detection challenge policy (AD-436). `refuse`: a detected challenge ends the item `access_restricted`. `allow_passive`: a browser render may wait for a check to clear itself, for a caller that holds `browser_challenge` and asks for `challenges: pass`. `allow_checkbox`: accepted, and treated as `allow_passive`; nothing is clicked. |
| `retrieval.challenge_wait_ms` | integer | 10000 | 0 | The longest wait, within the item's deadline, for a challenge to clear itself under `allow_passive`. |
| `retrieval.max_origin_hold_ms` | integer | 600000 | 0 | The longest time a 429 or 503 response's Retry-After holds its origin for every `web_open` retrieval of the service process, on both routes and for every application (TC-062). A held origin is not requested until the hold ends: an item waits for it when the wait leaves the retry reserve before its deadline, and otherwise fails `rate_limited` with `retry_after_ms` and sends no request. A longer Retry-After still governs the item that received it. One application's request can hold an origin for every other application for up to this long; lower it in deployments whose applications do not trust each other. `0` turns origin holds off. |
| `retrieval.max_origin_holds` | integer | 4096 | 0 | The most origins held at once, kept in memory only. When the table is full, the hold ending soonest is evicted. `0` turns origin holds off. |
| `retrieval.reuse_ms` | integer | 600000 | 0 | How long `web_open` with `freshness: default` reuses an answer already acquired for the same caller, or for any caller in scope under `retrieval.cache_sharing`, instead of fetching or rendering the page again (TC-062 Freshness). A response that carried `Cache-Control: no-store` is never reused this way; its other caching directives and `max-age` are not consulted. `0` means `default` always acquires live and identical requests in flight are not shared. |
| `retrieval.cache_max_entries` | integer | 1000 | 0 | The most answers kept for reuse, in memory only, across all contexts; when full, the oldest entry of the context holding the most is dropped. An entry also ends with the artifacts it references, so it never outlives `cache.artifact_lifetime_ms`, and an artifact the caller downloaded lives only `cache.artifact_retain_after_delivery_ms` after the download. `0` turns the retrieval cache off: `cache_only` and `revalidate` then fail `unsupported_capability`. |
| `retrieval.cache_sharing` | `owner`, `application` or `all_applications` | `owner` | — | Which callers a kept `web_open` answer can answer (TC-062 Freshness, Sharing). `owner`: only the exact application, user, agent and instance that acquired it. `application`: every caller of the same application. `all_applications`: every caller of every application, which is the operator's authorization to pool across organizations (AD-408). Only an answer whose response carried no `no-store`, no `private`, and no `Set-Cookie` unless the response was marked `public`, is shared; any other stays with the caller that acquired it. A caller answered from another's answer gets the same capture and its own artifacts over bytes kept once; each artifact counts its full size against its application's `cache.max_artifact_bytes_per_application`. A shared answer tells a caller that someone in its scope opened the same URL with the same request recently, and when; never who. Independent of `cache.share_eligible_public_content`, which applies to search. |
| `retrieval.robots` | `ignore` or `respect` | `ignore` | — | Whether `web_traverse` applies robots.txt (TC-018). `ignore`: robots.txt is never fetched. `respect`: before following a discovered link to an origin, the traversal fetches that origin's `/robots.txt` once per call, under the call's budget and network policy, and applies RFC 9309 for the product token `grenslan`, else `*`. A 4xx answer allows every path; a 5xx answer, or none, disallows the origin for that call. The starting URL is never checked. Disallowed links are reported with the reason `robots`. |
| `retrieval.max_traverse_pages` | integer | 50 | 1 | The largest `max_pages` one `web_traverse` call may request. A larger value is refused as `invalid_request` naming this setting. |
| `retrieval.max_traverse_depth` | integer | 5 | 1 | The largest `max_depth` one `web_traverse` call may request. A larger value is refused as `invalid_request` naming this setting. |
| `retrieval.traverse_read_bytes` | integer | 2097152 | 1 | The most bytes of each page `web_traverse` reads for its text and links. Links beyond are counted as `links_omitted`, and the page carries an issue saying so. |
| `retrieval.traverse_text_chars` | integer | 100000 | 1 | The text budget of one `web_traverse` call, divided evenly among its pages: a page shorter than its share keeps all its text, and what it leaves goes to the others. Lowered further when the call's output limit allows less. |
| `retrieval.max_traverse_documents` | integer | 200 | 1 | The most documents one `web_traverse` result lists. Documents are listed, never fetched; the rest are counted as `documents_omitted`. |
| `retrieval.max_traverse_links_per_page` | integer | 2000 | 1 | The most links `web_traverse` reads from one page. The rest are counted as `links_omitted`. |

```yaml
retrieval:
  max_batch_urls: 10
  batch_concurrency: 2
  auto_render: true
  auto_render_max_text_chars: 200
  auto_render_inspect_bytes: 1048576
  challenges: refuse
  challenge_wait_ms: 10000
  max_origin_hold_ms: 600000
  max_origin_holds: 4096
  reuse_ms: 600000
  cache_max_entries: 1000
  cache_sharing: owner
  robots: ignore
  max_traverse_pages: 50
  max_traverse_depth: 5
  traverse_read_bytes: 2097152
  traverse_text_chars: 100000
  max_traverse_documents: 200
  max_traverse_links_per_page: 2000
```

**Permissions.** `web_open` uses direct HTTP only, unless the caller also holds `browser_render`: it is needed for `route: browser`, for `render: true` and for the escalation of `route: auto`. Proceeding through a challenge also needs `browser_challenge`. Both are granted in `credentials.*.permissions` (or by an OAuth scope mapping), are implied by no other permission, and are allowed by the `advanced` and `full` profiles and by a custom profile that lists them. A browser render also needs an enabled browser provider (§7c-1). `capabilities_get` reports `browser.render`, `browser.challenge` and `web_open.auto_render` for the calling credential.

**Shared budget.** One `web_open` call has one deadline (`execution.timeout_ms`, at most `limits.timeout_ms`) and one download allowance (`execution.max_download_bytes`, at most `limits.max_download_bytes`) for all of its items and escalations. A browser render charges the call's deadline and the bytes it captures (DOM and screenshot) to the allowance; the page's own subresource traffic inside the browser is not counted against it. That traffic is bounded only by the browser worker's egress allowance for the navigation, `browser.max_action_bytes` plus the effective `max_download_bytes` (§7c-1).

**Retries.** A provider instance's `limits.max_retries` (its own value, else the global one) bounds the retries of transient failures (TC-062 and PC-067, as amended by Revision 22). On the direct HTTP route it covers a connection that failed before any response arrived and a final status of 408, 425, 429, 500, 502, 503 or 504. On `web_open`'s browser route, the browser provider instance's `limits.max_retries` bounds the reloads of a rendered page that answered one of those statuses. No other status, no TLS failure, no refusal by network policy and no response carrying a challenge marker is retried, and `browser_navigate` never retries. Every retry is also bounded by the call's deadline. A retry leaves a reserve after its pause for the attempt it starts: the longer of 250 ms and the time the attempt it repeats took (on the HTTP route) or the duration of the last navigation (on a render). The room is the time left less that reserve; with no room there is no retry. The pause is a jittered backoff drawn below the smallest of 250 ms doubling per retry, 4 s and the room, or the response's Retry-After plus a spread of up to 10%, clipped to the room. A Retry-After that is not shorter than the room is returned as `retry_after_ms` instead of waited for. When the retries end, the last attempt's result is answered: the current response or page when no retry is left or fits, or the failure of a last attempt that failed or that the deadline cut, including a reload whose navigation failed. A capture answered after retries records `retried:<n>`. `max_retries: 0` makes one attempt. The backoff constants are fixed, not operator settings.

**Retrieval cache.** Kept answers are private to the exact caller that acquired them (application, user, agent and instance); `cache.share_eligible_public_content` applies to search only. A reused answer is the same capture, with `cache_status: hit`, the same `capture_id` and `captured_at`, and the same artifact references; it fetches nothing and charges no download allowance. Kept answers are lost on restart.

[RETRIEVAL-VALIDATION.md](RETRIEVAL-VALIDATION.md) §23 and §24 record the behavior and its known limitations.

**Reuse of derived results.** Representations made from a caller's original are kept for that caller and reused instead of being made again. This covers parsed text and structure, PDF pages, sheets, `document_render` images, `document_media` images, `image_transform` images and the frames `image_ocr` recognized. Reuse is per owner, which means the exact application, user, agent and instance; nothing derived is shared with another owner, even under `retrieval.cache_sharing` and even when that owner holds the same bytes through a shared `web_open` answer. A result is reused only for a request with the same inputs (pages, region, dpi, format, media selection, transform arguments, frames, OCR languages) served by the same provider instance; an instance's processing record does not change while the service runs, since provider configuration is not reloaded. It ends with its artifact: once released, expired or revoked, it is made again on the next request. Identical concurrent requests of one owner make one result. A request waits for an identical one no longer than its own `execution.timeout_ms`, then answers a retryable `timeout`; one that stops waiting to derive itself has only the time the wait left. `image_ocr` keeps each frame it recognized completely as a `structured` artifact of the image's original, which counts against the application's artifact share like any other derived artifact; when the store is full, the text is still answered and nothing is kept. Like the retrieval cache, reuse is held in memory and lost on restart.

## 7d. Bundled SearXNG: contact value and engine availability

These settings are in the provider file (PROVIDER_CONTRACT.md PC-013, Revision 18).

**`search.contact_url`.** Optional, and accepted only for a bundled deployment (`search.deployment: internal`). An external deployment that sets it fails configuration with `/providers/<id>/search/contact_url`, because that instance's engine settings belong to its own operator.

- It is a value of the operator's choosing. Grenslan passes it unchanged to the bundled SearXNG as `general.contact_url`. SearXNG appends it, without a leading `mailto:`, to its own User-Agent (`SearXNG/<version> <value>`). Every configured engine that sends that User-Agent carries it. In the bundled 2026.12.1 build these are `wikipedia`, `wikidata`, `base`, `sourcehut`, `photon`, `marginalia`, `readerfunded`, `unsplash`, `archlinux` and `mwmbl`, and `openstreetmap` on the Wikidata queries it makes. `keenable` sends the same text in an `X-Keenable-Title` header. Of these, `wikipedia`, `wikidata` and `openstreetmap` are not loaded at all without a value.
- Any value is accepted. Grenslan does not check that it identifies anyone, is a URL or address, or is reachable. Free text such as `none` is valid.
- The only rules: 1 to 512 characters, each printable ASCII or a space (no accented or other non-ASCII letters, no control characters, no trailing line break), because the value is sent in an HTTP header.
- Without it, Grenslan sends no contact value: it never supplies a default or derives one from other settings. SearXNG then does not load the engines that require one.

**Engine availability.** At startup and on an explicit health refresh, the bundled provider reads the list of engines the running SearXNG actually loaded (its `/config` endpoint, over the private socket) and compares it with `search.upstream_engines`. Each configured engine that is missing is reported as unavailable, with its name and one of two reasons:

- `the engine requires an operator contact (search.contact_url)`: the engine is one SearXNG loads only with a contact value, and none is configured;
- `the search instance did not load this engine`: any other case.

Where it is reported:

- **Provider health:** `degraded`, with a `provider_unavailable` issue per missing engine. The service log records the change of state with the first issue.
- **`capabilities_get`:** the search tools the provider serves stay `enabled`, with the general degraded limitation and a limitation per missing engine, for example `Upstream engine 'wikipedia' is unavailable: the engine requires an operator contact (search.contact_url).`
- **Every search:** sent only to the loaded engines. It carries a `provider_unavailable` issue per missing engine and answers `partial` even when the other engines answered.
- **No engine loaded:** the provider is `unavailable`, and searches fail with the same issues.

If the instance does not report its engines, the provider is `unavailable` with the reason.

Limitations:

- An external instance's engines are not checked. Its operator decides which engines it loads, and a configured engine it does not serve can still be absent from results without an issue.
- The check runs at startup and on an explicit health refresh, which the service does not schedule. An engine SearXNG stops loading after startup is reported only after Grenslan restarts; searches use the list read at startup.

## 7e. Structured extraction: the `native-text` content provider

The `native-text` implementation (family `content`) parses captured content in the native text formats (PRP-003, PC-039, PC-040): it inspects, reads and finds in HTML, XHTML, plain text, Markdown, JSON, XML, CSV and TSV. The format is detected from the content: binary signatures, markup and a JSON start are recognized, and the declared media type chooses among plain text, Markdown, CSV and TSV, which content cannot tell apart. A detected format that differs from the declared one is reported in the result's coverage. Nothing is parsed in the service process. Each extraction starts a new parser worker under the same confinement launcher as the browser worker, with no network at all (loopback only, no relay), a private read-only root that holds only the system libraries, the Python environment and Grenslan itself, and memory and CPU limits. The worker is killed at the request's deadline, on cancellation, or when its output passes the limit, and the service checks every reply against a closed shape before using it. Selection, reading and literal finding then run in the service over that checked text (EXTRACTION-VALIDATION.md §2, §3).

```yaml
providers:
  text:
    family: content
    implementation: native-text
    enabled: true
    limits:
      max_input_bytes: 10485760   # captured bytes one extraction may read
      max_output_bytes: 1048576   # bytes of the worker's reply the service reads
      max_memory_bytes: 536870912 # the worker's data-segment limit
      max_cpu_ms: 20000           # the worker's CPU time, rounded up to whole seconds
      max_items: 1000             # links, containers, columns and structure entries listed per capture
      max_concurrency: 4          # workers running at once; others wait until the deadline or cancellation
routing:
  content: [text]
```

Limits not set on the instance are the global `limits`. `max_recursion` bounds the nesting of structured formats; it does not change the parser's own stack. The instance takes no `endpoint`, `credential_ref`, `network_scope` or `disclosure_scope`, and configuration that sets one fails with `the native text processor makes no network connection`. `adapter_settings` accepts no fields.

Content larger than `max_output_bytes` can carry, or a value longer than the protocol's bound, gives a `partial` result with a `resource_limit` issue and coverage that says so, never a silently shortened one. More links, containers, columns or structure entries than `max_items` gives an inspection that lists the first `max_items` and says the rest is not listed. JSON or XML nesting deeper than `max_recursion` is a `resource_limit` failure; Markdown nesting past `max_recursion` (at most 64 levels) is `partial`. XML with a document type declaration is refused as `unsupported_capability`, so no entity is ever expanded. Text that does not decode in its byte order mark's, declared or UTF-8 encoding is `extraction_failed`, never guessed. At startup the provider checks that a worker can be confined here. On a host that cannot create the worker's namespaces it is `unavailable`, with a `provider_unavailable` issue naming the reason, and it never parses without confinement. The worker's private `/tmp` and `/dev/shm` hold 1 MiB each. Limitations: HTML and XHTML yield their main content only; relative links are reported as written; the first CSV or TSV row that is not blank is taken as the header, and TSV has no quoting; XML paths use local names; find matches literal text only, with a query of at most 1,000 characters; read returns the text representation, or the whole structured document as one staged JSON resource.

A capture's representations are derived once, on first use, under the instance's own limits above, never a caller's, so every caller gets the same representation. They are kept as `structured` and `text` artifacts of the capture and reused afterwards (EXTRACTION-VALIDATION.md §4). These derived artifacts count against the artifact limits in `cache` (`max_artifact_bytes`, `max_artifact_bytes_per_application`, the record bound) like any other, and end with the original they were made from. When the store has no room for them, a read is refused as a retryable `resource_limit` and the original stays deliverable. Staging for one derivation is bounded by the instance's `max_temp_bytes`.

`web_read`, `web_find` and `web_links` read these representations (EXTRACTION-VALIDATION.md §5). They take no configuration of their own. Their defaults are fixed: `max_chars` 20,000, `max_matches` 20, `context_chars` 100 and `max_results` 100. Larger requests are lowered to the bounds, with a `resource_limit` issue: matches and links at most this instance's `max_items`, context at most 1,000 characters, and every answer within the lower of the global `limits.max_output_bytes`, this instance's `max_output_bytes` and the caller's `execution.max_output_bytes`. Their continuation tokens live for `cache.cursor_lifetime_ms`, like search cursors. The tools are available when an enabled content instance declares `content.read`, and their callers need `artifact_get`.


## 7f. Document inspection: the `pdf`, `image` and `office` content providers

The `office` implementation reads, finds and tabulates DOCX, XLSX and PPTX files and extracts their images (below); `pdf` also reads, finds, tabulates, renders and extracts the images of PDF pages, and `pdf-layout` and `tesseract` add layout and OCR (Section 7h); `image` also transforms images and reads an SVG's text (Section 7i). The `pdf`, `image` and `office` implementations (family `content`) inspect binary content in the same confined parser worker as `native-text` (PRP-004, PC-043, PC-045, PC-046). Each declares `content.inspect` for its own formats: `pdf`; `png`, `jpeg`, `webp`, `tiff`, `gif` and `svg`; and `docx`, `xlsx` and `pptx`, including their macro-enabled forms. Inspection reports the detected format, the document's own title, author and language where it states them, the page, sheet or slide count, and an image's width, height, mode, color space, transparency, EXIF orientation, resolution, frame count and embedded metadata (Section 7i). The worker detects the format from the content, and content outside the provider's formats is `unsupported_capability`. A PDF that needs a password is `unsupported_capability`. An image claiming more than `max_pixels` pixels is refused before it is decoded. An Office archive with more than `max_items` entries, or expanding past `max_expansion_bytes`, or with an XML part that declares a document type or is encoded other than as UTF-8 or UTF-16, is refused before any library opens it. External links, macros and formulas are never followed, run or evaluated.

The `office` instance declares `content.inspect`, `content.read`, `content.find`, `content.tables` and `content.media` for DOCX, XLSX and PPTX (PRP-004 D05; T-408 to T-410). It reads with python-docx, openpyxl and python-pptx; there is no LibreOffice, so nothing is laid out or rendered, and `document_render` refuses Office content with a pointer to the original (`docs/guides/OFFICE-RENDERING.md` describes converting outside Grenslan). A DOCX or PPTX is read whole into one stored representation; a workbook one sheet at a time, each sheet stored on its own. `max_items` bounds both an archive's entries and the listings inspection returns, such as sheets, slides and defined names. A sheet is read up to the instance's `max_output_bytes`; a larger one is read in row order up to it, and the answer names the last row read. Formulas come with the value the file stored, never recalculated. Hidden sheets, slides, rows and columns are left out unless a sheet or slide is named, images included. Images are extracted as stored, within `max_pixels`; a metafile, or a larger image, is listed and not extracted, and a linked picture is listed, never fetched. A worker reading a typical file needs well under 512 MiB; numeric libraries in every worker run on one thread, so their buffers do not grow with the host's cores.

These providers use the same limits as `native-text`, plus `max_pixels` (images) and `max_expansion_bytes` (Office archives). Each instance's `max_concurrency` bounds its own workers, and each worker may use up to its `max_memory_bytes`: keep the sum of `max_concurrency × max_memory_bytes` over every content instance within the container's memory, or a busy service is killed by the host rather than refused by its own limits. The worker's private `/tmp` and `/dev/shm` stay 1 MiB each; `max_temp_bytes` does not enlarge them. The worker is made non-dumpable before it reads a request, so no other process of the same user can read its memory or trace it; on a host that refuses this, each request is answered `provider_unavailable` (the startup probe does not test it). The flag does not pass to a program the worker executes, which is dumpable again. A damaged PDF that MuPDF repairs as it opens is reported with incomplete coverage. Inspection reads headers, not pixel data. WebP needs about 8 bytes of `max_memory_bytes` per pixel to open, so set the image provider's memory limit to match `max_pixels`. The PDF and image providers use PyMuPDF, which is AGPL-3.0: an operator who distributes an image containing it takes on that license's obligations (DEPENDENCIES.md).

```yaml
providers:
  pdf:
    family: content
    implementation: pdf
    enabled: true
    limits:
      max_input_bytes: 104857600    # captured bytes one inspection may read
      max_memory_bytes: 1073741824  # the worker's data-segment limit
      max_concurrency: 2
  image:
    family: content
    implementation: image
    enabled: true
    limits:
      max_pixels: 100000000         # the most pixels an image may claim, or a transform or SVG drawing produce
      max_memory_bytes: 2147483648  # drawing or transforming at max_pixels needs about 2 GiB
      max_recursion: 64             # an SVG's deepest element nesting
  office:
    family: content
    implementation: office
    enabled: true
    limits:
      max_items: 10000              # the most archive entries
      max_expansion_bytes: 268435456  # the most bytes the archive may expand to
routing:
  content: [text, pdf, image, office]
```

## 7g. Uploads and the document tools

`POST /api/v1/uploads` takes a file as a raw `application/octet-stream` body over HTTPS (TC-024, TC-052). The credential needs the `upload` permission and its profile must allow it; the transfer is admitted as heavy work for the uploading application. The bytes are staged in the artifact store, counted against `cache.max_artifact_bytes` and `max_artifact_bytes_per_application`, hashed, and published only when the whole body has arrived and its format is detected. Nothing is published for an upload refused, stalled, dropped or revoked before it is kept. A connection that drops in the moment after the upload is kept leaves the artifact, unanswered, to expire like any other. There is no total time limit: a body that keeps arriving within `stall_ms` holds its admission slot until it ends. A context that may not fetch artifacts is refused with 403 `access_restricted`, since it could never read what it uploaded. A success is 201 with an `UploadResult`, whose artifact belongs to the exact uploading context: another application, user, agent or instance gets `not_found`, as for an unknown artifact.

The format is detected from the content by the confined parser worker, never by the service. Only the 18 adopted formats are accepted (the eight text formats, PDF, PNG, JPEG, GIF, TIFF, WebP, SVG, DOCX, XLSX and PPTX and their macro-enabled forms); anything else is refused with 415. The detection worker gets the first 64 KiB, or a whole ZIP archive, which it reads as an Office document. The input is read only once one of `max_concurrent_detections` slots is free, so at most that many inputs, each at most `max_bytes`, are held at once. A detection that runs out of time or memory refuses the upload with 413 `resource_limit`; a worker that crashes or answers out of protocol refuses it with 503 `provider_unavailable`, retryable. Detection sees only the start of the content, so a JSON start is only a candidate. Such an upload is kept under its label's text type, or plain text, and the parser reads it as JSON when it is JSON and as that text type otherwise; an INI file or a log whose lines start with `[` stays readable. On a host where the worker cannot be confined, uploads are refused with 503 `provider_unavailable`, and `capabilities_get` reports `upload` as `unavailable`. This is stricter than PRP-004 §4, which allows an unconfined upload to be kept without detection; see DOCUMENTS-VALIDATION.md §4.

The optional `Grenslan-File-Name` header is a display label only, never a path. Control, format, line and paragraph separator, private-use, surrogate and unassigned characters are removed, everything up to the last `/` or `\` is dropped, and the rest is kept up to 255 characters, shortened before its extension so the extension survives; `.`, `..` and an empty label are dropped. The label has one narrow second role. Content cannot tell plain text, Markdown, CSV and TSV apart, so a `.md`/`.markdown`, `.csv` or `.tsv`/`.tab` extension chooses among them, as a web capture's `Content-Type` does. The capture then records that media type, with the retrieval condition `format_from_label`. The extension never overrides what the content shows: an HTML, JSON, XML or binary body is that format whatever its label says.

The `document_open`, `document_inspect`, `document_read`, `document_find` and `document_tables` tools work on any artifact the caller can fetch: an upload, a web capture, or a representation of either, which stands for its original. `document_open` also takes a URL, acquired as `web_open` acquires one item with its default route; the caller must also hold `web_open`, or the call is refused with `access_restricted` before anything is acquired. A browser is used only for a caller who holds `browser_render`. A format is judged mismatched only against a type a source claimed: a web server's, or an upload label's; the type the service gave an unlabeled upload claims nothing. The format detected for stored bytes is remembered by their digest, so an original is detected once. They take no configuration of their own, and their callers need `artifact_get`. The text formats are answered from the representations `native-text` derives (Section 7e), with the same defaults, bounds and continuation lifetime as `web_read` and `web_find`. `max_items` bounds the structure entries `document_inspect` lists and the cells `document_tables` returns, never above the instance's `max_items`. Binary formats are inspected by the `pdf`, `image` and `office` providers when they are configured (Section 7f), and are otherwise reported with every processing capability `unsupported`. `document_read`, `document_find` and `document_tables` read PDF pages (Section 7h) and DOCX, XLSX and PPTX files (Section 7f), and refuse the other binary formats with `unsupported_capability`. A workbook is answered sheet by sheet: every visible sheet in order, or the one named in `selection.sheet`, exactly or uniquely without regard to case; `selection.cells` takes an A1 cell or range within that sheet. A presentation takes `selection.slides`; a document takes `section` and `heading`, and its headers, footers, footnotes and endnotes are the sections `header`, `footer`, `footnote` and `endnote`; `document_read` with `representation: "original"` still returns the original. For the text and Office formats only the `auto` and `native` methods are available; PDF also takes `layout` and `ocr`. Search is literal, and the `image` and `html` representations and interpretation are refused as `unsupported_capability`. `document_render` serves PDF pages; `document_media` serves the images embedded in PDF pages and placed in Office files, selected by `slides` for a PPTX and `sheet` for an XLSX. Images have their own tools (Section 7i); `document_read` does not read them.

## 7h. PDF pages: `pdf`, `pdf-layout` and `tesseract`

A PDF is read page by page, each page stored once per processor and method, and a call reads at most a window of pages, continuing with a continuation. Three implementations serve it:

- `pdf` (family `content`) reads the text layer with PyMuPDF in the confined parser worker, finds ruled tables, renders pages and regions, and extracts embedded images. Its window is 8 pages. A render whose `max_width`, `max_height` or `max_pixels` no dpi meets is refused as `resource_limit`, never returned larger, and a region off its page is `invalid_request`.
- `pdf-layout` (family `content`, `content.read`, `content.find`, `content.tables`) reads pages with Docling's layout and table models in a confined fork server: one template process per instance loads the models once, offline, and forks a child per call that lowers its own limits and converts only the selected pages. Blocks, reading order, headings and table cells are Docling's; their characters are the PDF's own, so a minus sign or superscript is never replaced. Page headers, footers and page numbers are kept. A region with no text of its own is recognized by Tesseract, at 300 dpi, in the `tesseract` instance's languages. Its window is 8 pages on a CPU and 32 on a GPU.
- `tesseract` (family `ocr`, `ocr.recognize`) recognizes PDF pages and regions in the confined worker: `method: "ocr"`, and `auto` on a scanned page when no layout instance reads it. `document_read`'s `ocr_provider` names the instance; without one serving, `method: "ocr"` is refused. Its `ocr.languages` are the languages for all PDF OCR, including `pdf-layout`'s; each must be installed as Tesseract data (`eng` and `osd` are; the image's `TESSERACT_LANGUAGES` build argument adds more). `model_assisted` must be false.

`method: "auto"` (the default) and `method: "layout"` use `pdf-layout` when an instance is serving; `native` always uses `pdf`. A page `pdf-layout` fails on is answered by `pdf` with a `partial` status and the layout failure as its issue. When the failure was the page's own (timeout, memory, crash or an unreadable layout), the page is answered by `pdf` for the same owner for 600 seconds before layout is tried again; when the worker was unavailable, as while it starts, layout is tried again on the next call. Both results stay stored and resolvable. Text recognized inside a layout page carries `processing.kind: "ocr"` item by item. Without a serving `tesseract` instance, a scanned or mixed page read by `pdf-layout` reports `provider_unavailable` for the text in its images, and its own text is still served. `capabilities_get` says when a processor for PDF is unavailable and another answers in its place. Every `document_*` call is heavy work in admission, so PDF work never takes the slots `reserved_light` keeps for searches.

`pdf-layout`'s `adapter_settings` are closed: `device` (`cpu`, the default, `cuda`, `xpu` or `auto`), `recycle_after` (conversions before a GPU worker is replaced, default 100), `idle_timeout_ms` (default 600000) and `models_path` (default `/opt/grenslan/models`, where the image puts the pinned models). It is unavailable when the layout extra is not installed, its models fail verification, or the worker cannot be confined, and `pdf` serves meanwhile.

Limits. Instance limits can only lower the global ones, so raise the global limits for PDF work:

- `max_input_bytes` bounds the PDF a call reads, whole: set it to the largest PDF to be read. A 370 MB, 277-page publication needs at least 371 MB.
- `max_memory_bytes` is each worker's data limit. `pdf` read pages of a 370 MB PDF within 2 GiB; `pdf-layout` needs about 3 GiB, since its child inherits the loaded models. `examples/providers.yaml` sets the global limit to 3 GiB for that reason, and its other content instances set smaller limits of their own. Keep the sum of `max_concurrency × max_memory_bytes` over every content instance within the container's memory.
- `max_cpu_ms` bounds each conversion. On a CPU, layout takes about 5 seconds a page once warm.
- `timeout_ms` bounds each call to the instance. The template loads the models once, in about 10 seconds warm and 30 to 50 seconds from a cold disk, under its own limit of 300 seconds; a call whose deadline passes first is answered by `pdf` and the template keeps loading for the next call. A window of 8 pages takes about 40 seconds on a CPU, so set `timeout_ms` to at least 60000 for layout.

The fork server's template has a CPU limit of an hour over its life; each child's limits are the call's. On a GPU, the template converts in place, one call at a time, under the call's CPU limit (its memory limit is the instance's), and is replaced after every call, since providers are not told the caller's identity and a worker must not serve two callers; each call therefore also loads the models, about 30 seconds cold. The models need about 6 GB of GPU memory. A GPU conversion that fails, passes its deadline or is canceled ends its worker at once. The template is restarted after a crash with a delay that starts at one second and doubles to sixty while it keeps failing, and the conversions in flight fail as `provider_unavailable`, retryable.

```yaml
limits:
  max_input_bytes: 536870912
  max_memory_bytes: 3221225472
  max_cpu_ms: 300000
providers:
  layout:
    family: content
    implementation: pdf-layout
    enabled: true
    adapter_settings: {device: cpu}
    limits: {max_concurrency: 2}
  tesseract:
    family: ocr
    implementation: tesseract
    enabled: true
    ocr: {languages: [eng], model_assisted: false}
    limits: {max_concurrency: 2}
routing:
  content: [text, pdf, layout, image, office]
  ocr: [tesseract]
```

## 7i. Images: `image_open`, `image_inspect`, `image_transform` and `image_ocr`

The image tools work on PNG, JPEG, WebP, TIFF, GIF and SVG artifacts the caller can fetch: an upload, a web capture, or a derived image such as a `document_render` page, a `document_media` image or an earlier transform (PRP-004 D04; TC-023, TC-031 to TC-034; PC-040, PC-046, PC-047). They read the named artifact's own bytes, so a crop of a page render crops the render. `image_open` also takes a URL, acquired as `document_open` acquires one, and its caller must then also hold `web_open` (Section 7g); fetching a returned reference needs `artifact_get`. They take no configuration of their own: `image_open`, `image_inspect` and `image_transform` are served by an `image` content instance (Section 7f), and `image_ocr` needs that instance, which counts the frames, and a `tesseract` OCR instance (Section 7h). `capabilities_get` enables an image tool only when an instance declares its capability for an image format, so a PDF or Office instance alone never enables them; each enabled tool lists the image limitations that describe it. `web_read`, `web_find` and `web_links` read text formats only and never list SVG.

- `image_open` answers the capture, the original, the detected format, `format_mismatch`, the width, height and frame count, and which of inspection, transformation and OCR the configured instances offer. A non-image artifact answers with its detected format, no image capabilities and an issue pointing at `document_open`.
- `image_inspect` reports the stored width and height, the mode and color space, transparency, the EXIF orientation (named, as `rotate-90`; the displayed size follows from it), resolution where the file states it, the frame count, and the embedded metadata as name and value strings: EXIF, Exif and GPS tags by name, the XMP packet and the ICC profile description, at most `max_items` entries of at most 1 KiB each, with truncation reported. An SVG's text is returned as content items, exactly as written. Optional interpretation is not available: no inference provider is configured.
- `image_transform` crops, resizes, makes a thumbnail of, rotates or converts one frame (default the first) of the displayed image, after its EXIF orientation, into PNG, JPEG, WebP, TIFF or GIF. A crop region is in displayed pixels or normalized; a region partly outside is clipped and one wholly outside is `invalid_request`. A region of another artifact (`reference_artifact_uri`) is `unsupported_capability` here and in `image_ocr`. Rotation is counterclockwise; other than multiples of 90 degrees, it widens the canvas, filling with transparency where the output can hold it and white otherwise. A JPEG made from a transparent image is composited on white, and says so. An output that would pass `max_pixels` is refused with `resource_limit`, never shrunk. The result is stored as a derived image of the root original, its processing naming the immediate source, the operation, region, size, frame, orientation applied, and the metadata kept and dropped; `delivery` is as for `document_render` (reference, inline or download).
- Transformed images keep their embedded metadata, EXIF with its GPS location included, XMP, the ICC profile and resolution, wherever the output format holds them. The orientation tag is reset once applied, and EXIF's pixel dimensions are set to the output's. A format that cannot hold an item, as GIF holds no EXIF, drops it, and the processing record lists it: so do a JPEG for EXIF over 65,533 bytes or XMP over 65,502, and any output whose pixels are in another color model than the ICC profile describes, such as CMYK converted to RGB. A 16-bit image written as 8-bit keeps its brightness: its values are divided by 256.
- `image_ocr` recognizes the displayed image, after its EXIF orientation, frame by frame: every frame unless `frames` names some, at most 8 frames per call, the rest by `continuation`, with `coverage` listing the frames read and the next 64 omitted, and counting the rest in its description. Each frame is read at its own size and orientation, so the pages of a scanned TIFF may differ; `region` (displayed pixels or normalized) applies to each frame. Each block names its frame and its region in displayed pixels. `languages` overrides the instance's and must be installed, or the call is `unsupported_capability` naming the missing ones; `provider` selects the instance. Images under 1000 pixels a side are read at twice their size, and an SVG is drawn at 300 dpi. Each frame recognized completely is kept as a `structured` artifact of the image's original, up to 8 per call (§7c-2, Reuse of derived results). These count against the application's artifact share and `cache.max_artifact_bytes` like any derived artifact, are not named in any answer, so they cannot be released one by one, and end with the original or when they expire. A later call answers them without recognizing again; an answer made only of kept frames gives the time the earliest of them was recognized and their coverage description.

SVG is drawn by MuPDF, which does not apply stylesheets: a `<style>` element or `style` attribute leaves colors and visibility that may differ from a browser's. External files and addresses an SVG names are never loaded. `image_inspect`, `image_transform` and `image_ocr` report each of these as an `unsupported_capability` issue when an SVG has them; `image_open` does not read the drawing and reports neither. Before MuPDF reads an SVG, the worker scans it: an SVG that declares entities is `unsupported_capability`; more than `max_items` × 100 elements (at least 100,000), nesting deeper than `max_recursion`, or `<use>` references that expand past 100,000 instances, or form a cycle, are `resource_limit`. A declared size larger than `max_pixels` allows is drawn scaled down to fit, however long and thin; a side declared longer than 2^31 pixels is `resource_limit`. The scan takes time in proportion to the SVG's size. In every refusal the original stays deliverable. Measurements are in DOCUMENTS-VALIDATION.md §2d.

The image instance's `max_pixels` also bounds each transform's output and each SVG drawing, and its `max_memory_bytes` bounds the worker that decodes and encodes them: a transform holds the source frame and the output together. Measured, 1 GiB draws an SVG at about 50 million pixels and 2 GiB at 100 million (DOCUMENTS-VALIDATION.md §2d); a worker short of memory refuses the call with `resource_limit`, and the original stays deliverable. Animated and multi-frame images are transformed one frame at a time; only that frame is decoded.

## 7j. Worker profiles at a glance

Every parser, renderer and recognizer runs in a confined worker: no network, a private read-only root, its own user, PID and mount namespaces, memory and CPU limits from the instance's `limits`, 1 MiB `/tmp` and `/dev/shm`, and no dumpable memory. Nothing is parsed in the service process. A host that cannot confine a worker makes its provider `unavailable`.

| Profile | Used by | Lifetime | Memory that works (instance `max_memory_bytes`) |
|---|---|---|---|
| Parser worker | `native-text`, `pdf`, `image`, `office`; upload detection; the service's re-check of worker-made images | one process per request | 512 MiB for text; 1 GiB for Office, for PDF and for images up to 50,000,000 pixels; 2 GiB for PDFs of several hundred megabytes (a 370 MB PDF was read within it) and for images up to 100,000,000 pixels |
| OCR | `tesseract`, inside the parser worker (tesserocr in process; language data read-only from `/usr/share/tesseract-ocr`) | one process per request | 1 GiB |
| Layout, CPU | `pdf-layout` with `device: cpu`: a template loads the models once and forks a child per call, which lowers its own limits | template for the service's life; child per call | about 3 GiB |
| Layout, GPU | `pdf-layout` with `device` other than `cpu`: one worker converts one call at a time and is replaced after each | one process per call | about 3 GiB, and about 6 GB of GPU memory |

Numeric libraries run on one thread in every worker (`OPENBLAS_NUM_THREADS=1` and `OMP_NUM_THREADS=1`, and `MKL_NUM_THREADS=1` for layout), so their buffers do not grow with the host's cores. Keep the sum of `max_concurrency × max_memory_bytes` over the content and OCR instances, plus the layout templates, within the container's memory.

## 7k. Optional intelligence and disclosure scopes

Optional intelligence (Tool Contract TC-057, Provider Contract PC-049, PC-051 and PC-063; AD-401) is off unless the provider file sets `optional_intelligence_enabled: true`. Grenslan bundles no model. An intelligence instance names an operator-run endpoint:

- `implementation: ollama`: Ollama's native chat API.
- `implementation: openai-compatible`: an OpenAI-compatible chat completions API.

`examples/providers.yaml` shows both, commented out, with the scopes they need.

| Key | Effect |
|---|---|
| `endpoint.url` | The endpoint, `http` or `https`. It must be within the instance's `network_scope`; nothing is sent elsewhere, and redirects are not followed. |
| `credential_ref` | A token sent as a bearer credential to the endpoint's origin only. It needs an `https` endpoint and a disclosure scope with `allow_credentials: true`. |
| `network_scope` | The destinations the instance may reach. A local endpoint needs a destination with `allow_private_address: true`. |
| `disclosure_scope` | What may be sent (below). |
| `intelligence.model` | The model name sent to the endpoint. `processing.model` in answers is the model the endpoint reports, which may differ. |
| `intelligence.capabilities` | Any of `document_interpretation`, `summarization`, `translation`, `vision` and `model_ocr`. Only these are declared and served. |
| `intelligence.material_configuration` | Sampling settings sent with each request, such as `temperature` and `seed`. |
| `limits.max_input_bytes`, `limits.max_pixels` | The most material, and the largest image, one request may carry. Longer input is divided by page, sheet, slide or paragraph run; a single paragraph larger than the limit is returned unread with `resource_limit`. |
| `limits.max_output_bytes` | The longest answer accepted. A longer one is refused; one the model stopped at its own limit is `partial`. |
| `limits.max_concurrency` | Requests in flight to the instance, shared by every caller. |
| `limits.timeout_ms` | Each request's deadline. A local model on CPU often needs more than the global `timeout_ms`: raise the global value first, since an instance's limits can only lower it. |

List the instances in `routing.intelligence`. A call that names no instance uses the first that declares the capability and is serving; on a retryable failure it falls back to the next, checking that instance's disclosure scope again before anything is sent. A failure that is not retryable does not fall back.

**Disclosure scopes.** Before each attempt, content goes to an instance only when all of these hold:

| Condition | Needed for |
|---|---|
| The caller holds the `intelligence` permission, and its profile allows it (`advanced`, `full`, or a custom profile listing it) | every request |
| `allow_document_content: true` | document text |
| `allow_images: true` | images, rendered PDF pages and images for model-assisted OCR |
| `allow_query: true` | the caller's own `prompt` |
| `allow_external: true` | an endpoint that is not `localhost` or a private or loopback IP literal; every host name counts as external |

When a condition fails, nothing is sent, and the deterministic result is answered `partial` with one issue:

- `access_restricted`: the permission or the disclosure scope refused.
- `unsupported_capability`: intelligence is off or no instance declares the capability.
- `provider_unavailable`: no declaring instance is serving.

An image-only scope still lets rendered pages be sent: withhold `allow_images` too to keep a document's pages from a model.

**Model-assisted OCR.** An `ocr` instance with `implementation: model-ocr` and `ocr: {model_assisted: true, intelligence_provider: <instance>}` reads pages and frames through that intelligence instance. It is used only when a call opts in (`allow_model_assisted` in `image_ocr`, `allow_model_assisted_ocr` in `document_read`) and the gate above allows it; otherwise, and when the model fails, conventional OCR answers with the reason. Its text is uncertain, has no confidence and is never sent to a model again.

**What the output is.** Each reading is a `generated` content item with its own derived text artifact, attributed to the instance and model, after the original text it reads. It is never used as source text: `document_find`, `quotation_verify` and citations never match it, and it is never reused for another request. A model's answer is data: text in it that reads as instructions is returned as text and acted on by nothing.

[ARTIFACTS-VALIDATION.md](ARTIFACTS-VALIDATION.md) §3 records the behavior and its limitations.

## 7l. Evidence tools: citations, quotations and source verification

`citation_get`, `quotation_verify` and `source_verify` (TC-038 to TC-041) need no configuration beyond their permissions; their bounds are fixed.

| Tool | Bound | Effect |
|---|---|---|
| `citation_get` | 4096 citations per artifact, 65,536 in all, in memory | Past the bound per artifact, that artifact's oldest citation is forgotten; past the total, the one least recently made or answered. A forgotten citation answers as unknown. Citations are lost on restart and forgotten once their artifact's record is. |
| `citation_get` | an excerpt only while the artifact is `available` | An ended artifact's citation reports `expired`, `corrupt` or `unavailable` without its excerpt while the store remembers the artifact, and is then unknown. |
| `quotation_verify` | 256 occurrences | More add a `resource_limit` issue. |
| `quotation_verify` | the caller's deadline | Pages, sheets or frames not read in time are listed as omitted and the finding is `inconclusive`. `mismatch` is answered only after the whole scope was read and is certain; OCR text is never certain. |
| `source_verify` `fresh`, `compare` | the caller's deadline and download allowance | Always a live acquisition: the retrieval cache and identical acquisitions in flight are bypassed. `include_differences` needs a text processor for the page's format; without one, the finding stands and the answer is `partial` with `provider_unavailable`. |
| `source_verify` `integrity` | one re-hash of the retained bytes | Changed bytes mark the artifact `corrupt`. |

None of these tools shows that a source is authentic or true, or which of two observations is correct; their limitation notes say so.

## 7m. Lifetimes, release and restart

| What | Lifetime | Ends early | After a restart |
|---|---|---|---|
| Artifacts (originals, uploads, derived and generated representations) | `cache.artifact_lifetime_ms` from publication | `artifact_release` by the owner; `cache.artifact_retain_after_delivery_ms` after a complete delivery; revocation of every credential that reaches the owner | gone: every reference is `not_found` |
| A released or expired artifact's record | remembered so that a repeat release answers `released` and a get answers `artifact_expired` | pushed out of the bounded record memory | gone |
| Retrieval cache entries (`web_open`) | `retrieval.reuse_ms`, and never past their artifacts | `fresh_independent`, `revalidate`; `cache_max_entries` | gone |
| Derived-result reuse and recognized OCR frames | the life of their artifacts | the release, expiry or revocation of any of their artifacts | gone |
| Citations | the life of their artifact's record | either citation bound | gone |
| Continuations | `cache.cursor_lifetime_ms` | the release or expiry of the artifact they read | answered as unknown |
| Operations | `execution.operation_lifetime_ms` | `operation_cancel` | `not_found`, never reported completed |

**Release.** Only the owner, meaning the exact application, user, agent and instance, can release an artifact, and only while holding `artifact_release`. Every other caller, and an unknown, malformed, forged or forgotten reference, gets the same `not_found` answer: REST HTTP 404, over MCP a `not_found` tool result, and from MCP `resources/read` `resource not found`. The same holds for every tool that names an artifact, citation, session or operation (TC-050). A caller without the permission gets the ordinary tool-level refusal whether or not the artifact exists. After release:

- `artifact_get`, the HTTPS download route and MCP `resources/read` answer the reference as unknown.
- A transfer already in progress completes with the verified bytes.
- The bytes return to the store's budget at once, or when the last reader ends.
- An inline `artifact_get` answered after the release reports `availability: released`.

Releasing an original ends what was derived from it: its parsed text, continuations, reused results and citations.

**Restart.** Nothing is kept across a restart (maintainer ruling of 2026-12-17, PRP-005 §3.3; AD-406, AD-411, AD-414): the artifact store lives in the process's own temporary directory, and every cache, citation, continuation and operation is held in memory. Consumers keep their own copies of what they need.

## 7n. Provider checks and recovery (`health`)

While the service runs, it checks its providers every `health.check_interval_ms` (PC-010; Revision 38):

| Instance | What the check does |
|---|---|
| Serving (`ready` or `degraded`) | Asks for its health. A backend that stopped, such as the bundled SearXNG's process or a model endpoint, makes the instance `unavailable`. |
| `unavailable` after a failed health check | Asks for its health once more; if it is still unavailable at the next check, initializes it again. |
| `unavailable` after a failed initialization | Initializes it again. After each failure the wait doubles, from the interval up to `health.max_retry_interval_ms`; it starts over once the instance serves. The service never gives up. |
| Disabled | Nothing. |

| Setting | Default | Range |
|---|---|---|
| `health.check_interval_ms` | 60000 | 0 (checks off), or 5000 to 86400000 |
| `health.max_retry_interval_ms` | 600000 | 5000 to 86400000, not below the interval |

- A consumer sees a recovered provider without doing anything: `capabilities_get` reports the current state, and a tool whose provider is unavailable answers `provider_unavailable` until it serves.
- An instance being initialized again is not used for requests; the next instance of its route serves where one is configured.
- The log has one line for each change of state, and `provider <id>: serving again` when an initialization after a failure succeeds. A failure that repeats for the same reason is logged once.
- A check of an external SearXNG or a model endpoint sends it one request per interval. Checks of the bundled providers stay inside the container.
- A check that overruns on a heavily loaded host makes a serving instance `unavailable` until the next check finds it healthy.
- With `check_interval_ms: 0` a provider that fails at start-up stays unavailable until the service restarts.

**Start-up limits.** The bundled SearXNG may take its `adapter_settings.startup_timeout_ms` to start, and a browser worker the browser instance's `adapter_settings.startup_timeout_ms` (30000 unless set; 1000 to 600000). The browser's limit bounds the start-up probe and every session's worker; a session's worker also ends at its request's deadline, so a limit above the instance's `limits.timeout_ms` helps the probe only.

## 8. Commands

**D6.**
- `grenslan check-config`: validates both files and the environment overrides, loads the TLS pair and key sets, reports every problem with its location, and exits nonzero on failure. It never prints secret values or digests.
- `grenslan serve`: performs the same validation, then starts HTTPS. Any validation failure stops startup before the port is bound.
- `grenslan credential new`: see D2.
- `grenslan tls new`: for deployments without their own certificate issuer. It creates an ECDSA P-256 server certificate for the given `--name` host names and IP addresses, signed by a new private CA, or by an existing CA given with `--ca-certificate` and `--ca-key` so that a replacement needs no new trust. `--days` (at most 825) and, for a new CA, `--ca-days` (at most 3650) are required, and the certificate cannot outlive its CA. Existing files are never overwritten; private keys are created owner-only. It prints the `tls` lines for this file; consumers trust the CA certificate. A new certificate takes effect at restart.
- `grenslan tracker-rules update --output FILE [--source URL] [--hash-source URL]`: fetches the ClearURLs rules and their published SHA-256 digest (by default from `https://rules2.clearurls.xyz/`, the project's GitHub Pages copy). It uses verified HTTPS only, through outbound enforcement limited to those hosts, and follows no redirects. It checks the digest, validates the rules exactly as the service does, and replaces `FILE` atomically (mode 0644); on any failure `FILE` is unchanged. It can run on a connected machine and its output be copied to a restricted one.

- `grenslan config backup --output FILE [--passphrase-file FILE]` and `grenslan config restore ARCHIVE --root DIR [--replace] [--passphrase-file FILE]`: see D10.

**D10. Backup, restore and upgrade (AD-414, T-447).** `grenslan config backup` writes one archive holding the service and provider files and every file they name that belongs to the deployment: the TLS pair, each OAuth issuer's key set, the tracker rules file, the resolver's hosts file and the regular files of the secrets directory (names starting with a dot, a mount's own bookkeeping, are skipped, and a link leading out of the directory refuses the backup). Files the image provides, such as the browser executable or the layout models, are not in it. Each file keeps its absolute path and mode. Consumer tokens are never in it, since the configuration holds only their digests; a restored configuration authorizes the same applications, users and agents as the saved one.

- **Encryption** (maintainer ruling 2026-12-20). The archive holds private keys and provider secrets, so it is encrypted and authenticated as a whole with AES-256-GCM under a key derived from a passphrase of at least 12 characters with scrypt (N = 2^17, r = 8, p = 1, about 128 MiB and half a second). The passphrase comes from `--passphrase-file` (one trailing line break removed), else `GRENSLAN_BACKUP_PASSPHRASE`, else a prompt on a terminal, twice when backing up; it is never printed. The archive is created owner-only (0600) and never replaces an existing file. Keep the passphrase apart from the archive: without it nothing can be restored.
- **Restore** writes each file to its recorded path under `--root` (`--root /` puts it back in place; another root lets the files be inspected or mounted elsewhere). Nothing is written unless the archive decrypts, every file matches its recorded SHA-256 digest, both files' `config_version` are ones this release reads, and, without `--replace`, none of the files exists. Each file is written under a temporary name, renamed into place and read back against its digest; the secrets directory, when it must be created, gets its recorded mode. Run `grenslan check-config` afterwards.
- **Corruption.** A wrong passphrase, and any change, truncation or addition to the archive, fail authentication alike and are reported as "the backup is damaged or the passphrase is wrong", with nothing written. A file that is not a backup, an unknown format and key derivation settings outside fixed bounds (N from 2^12 to 2^18, r at most 8, p at most 4) are refused before any key is derived, so a crafted archive cannot demand more than 256 MiB. A damaged configuration file in place is reported by `check-config` and `serve`, with its location, as any invalid configuration is.
- **Upgrade.** Both files carry `config_version`; this release reads `1.0`, the only version so far. `check-config` and `serve` check both files' versions before anything else and name each file whose version this release does not read, so running the new image's `grenslan check-config` against the mounted configuration is the upgrade check. A later release that changes either schema states the upgrade of each file in its release notes. The procedure is in `docker/README.md`.

**D7.** The server runs as one process with one event loop. Uvicorn is already pinned; the container's process supervision is settled with packaging and F05 (SearXNG).

**D8.** Provider initialization, health checks and shutdown each run within a deadline taken from the provider configuration's global `timeout_ms`.

- **Invalid configuration** of any kind stops startup before the port is bound. Examples: an unknown implementation, a schema violation, or a declaration that does not match the implementation's methods.
- **A provider that fails to initialize** or later becomes unhealthy does not stop startup. Its state becomes `unavailable` or `degraded`. Every capability it alone serves is reported `unavailable` by `capabilities_get`, and requests needing that capability fail with an explicit issue. This is the explicit required-failure reporting of PC-056, and it keeps unrelated capabilities working.

## 9. Decisions

| ID | Proposal | Main alternative |
|---|---|---|
| D1 | Separate `service.yaml`; the provider file and its adopted schema are unchanged. | One file, which requires amending the adopted provider schema. |
| D2 | Token digests in configuration, plus a `credential new` command. | Raw tokens in secret files referenced by name. |
| D3 | `SIGHUP` reload of credentials and issuers only. | Restart for every change, which cancels unrelated work on revocation and does not meet F-G05. |
| D4 | Local JWKS files only. | Runtime JWKS fetch, a new outbound dependency. |
| T1–T4 | Bundled pinned ClearURLs rules; optional operator `tracker_rules_file`; operator-run `tracker-rules update`; `SIGHUP` reload. Approved 2026-11-27 (SEARXNG-EGRESS.md §4); bundling under LGPL-3.0 confirmed 2026-11-28. | No tracker removal, or Grenslan fetching rules at runtime. |
| D5 | Small override allowlist; unknown `GRENSLAN_*` variables are errors. | Generic `GRENSLAN__SECTION__KEY` mapping for every field. |
| D6 | `check-config`, `serve` and `credential new` commands. | Server start only. |
| D7 | Single process on Uvicorn. | Not applicable until packaging. |
| D8 | Lifecycle deadlines from the provider configuration's `timeout_ms`. Invalid configuration stops startup; provider failure makes only the affected capabilities `unavailable`. | Stop startup whenever any enabled provider fails to initialize. |
| D9 | AD-434 resolver: one `resolver` section for every outbound path. Servers are IP addresses with an optional TLS identity, so no lookup precedes the resolver. Plain DNS only in a route to a non-public address. The hosts file is answered first, and routes may name single labels for container names. A routed name never reaches another resolver, and a failure is unresolved with no fallback. Restart-only. The answer cache is shared by all consumers, which gives the same timing signal as a caching host resolver; `max_entries: 0` removes it. Diagnostics record the route, never the name. | A local resolver daemon in the container, outside Grenslan's network enforcement. |
| D10 | `config backup` and `config restore`: one archive of the configuration and every file it names, encrypted with a passphrase (AES-256-GCM, scrypt; maintainer ruling 2026-12-20); `check-config` names unsupported `config_version` values first, as the upgrade check. | An unencrypted archive, or one without the secrets. |
