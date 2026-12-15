# Grenslan Retrieval Technical Preflight

| Attribute | Value |
|---|---|
| Date | 2026-11-29 (UTC) |
| Scope | PRP-002 §5 R01: foundation checkpoint (gate R-G01), the shared controlled test fixtures, the direct HTTP(S) acquisition preflight and the browser runtime preflight. R02, the direct HTTP(S) retrieval provider, records its results in §6; R03, the service-wide resolver (AD-434) and the confined browser worker, in §7; R04, the browser provider, in §8; R05.1, the browser session lifecycle, in §9; R05.2a, browser navigation, in §13; the hybrid post-quantum TLS requirement, the move to Python 3.15 and the bundled SearXNG 2026.12.1, with every foundation and retrieval gate run again, in §14; R05.2b, browser observation, in §15 |
| Architecture | v0.1, Revision 12, Checkpoint 011 during this preflight; Revision 13, Checkpoint 012 adds AD-434 (§3.8); Revision 14, Checkpoint 013 adds AD-435 (§11); Revision 15, Checkpoint 014 amends it (§12); Revision 16, Checkpoint 015 adds PC-036 and T-514, approved private CAs for a browser provider (§13); Revision 17, Checkpoint 016 amends AD-428 with T-515 to T-517, hybrid post-quantum key exchange on the endpoint (§14); Revision 18, Checkpoint 017 amends PC-013 with T-518 and T-519, the bundled SearXNG's operator contact value and engine availability (§14) |
| PRP-002 | Adopted by the maintainer, 2026-11-28 (§10) |
| Preflight status | In progress. Complete: foundation checkpoint (§1; evidence of record in §1.5), controlled fixtures (§2), direct HTTP(S) acquisition (§3; proposals in §3.8 approved) and browser runtime (§5; proposals in §5.9 approved). Deferred by the maintainer until the rest of PRP-002 is complete: alternative browser evaluation (PRP-002 §10). Adopted by the maintainer on 2026-12-02: the explicit artifact release contract amendment (§11), implemented in §11.9 |
| Runtime acceptance | 30 verified, 86 partial, 25 unverified, of 141, after the recheck against the demonstrated retrieval milestone (§40). Preflight evidence does not establish runtime T compliance (PRP-002 §7.1) |

## 1. Foundation checkpoint (R-G01)

### 1.1 Baseline

| Item | Value |
|---|---|
| Commit | `46ad3aa03265811c4aff8774f70aac1e71ed171d` (`main`, "Adopt PRP-002 and record the maintainer's pre-implementation decisions") |
| Working tree | Not clean: the gate tooling and fixture changes in §2, plus the build commands without `--network=host`. They were uncommitted when the run was made |
| Host | WSL2, Linux 5.15.167.4-microsoft-standard-WSL2, x86_64, glibc 2.39, Docker Engine 29.8.2, default bridge `ubuntu-docker0` |
| Stack | Python 3.12.3, uv 0.13.10, mcp 2.3.0 (MCP revision 2026-07-28), Starlette 1.10.0, uvicorn 0.54.0, AnyIO 4.16.0, httpx2 2.16.2, SearXNG 2026.9.21+df67eb6c2 |

The stack matches the versions in PRP-002 §2.1 and the foundation report.

SHA-256 of the adopted documents and the lock at that baseline:

| File | SHA-256 |
|---|---|
| `docs/contracts/TOOL_CONTRACT.md` | `19d95e6b4887a36e4e49a40f8e85d5c0cb9c279e50ce0c17418631daf566b5fc` |
| `docs/contracts/TOOL_SCHEMAS.json` | `b50ca06c75bcdad9e1b2ccfbbcc2c5cd6704c73d29fd767fd40656deca6db1eb` |
| `docs/contracts/PROVIDER_CONTRACT.md` | `f71431422cc88344fa7fef4ded79f5816ba3d61d4f26460fcba6258ab0ea92f9` |
| `docs/contracts/PROVIDER_INTERFACES.py` | `cdb0328820d2ab844d7057c702429665628d3157348046f71907548b616a6802` |
| `docs/contracts/PROVIDER_CONFIG_SCHEMA.json` | `6729ae1c98c73389f19ff7668f6ca903c92b56e8d3a2b3bd288c4cc7dc7d9505` |
| `docs/DECISION_REGISTER.md` | `33783ebc18db093291f84e7f458136fe99fca7424552b41f738338d0d91f4c79` |
| `docs/ARCHITECTURE.md` | `4d4c56390abe0c5368af8a1ecf6abf02c8e14d1e6ddfec11c336c7d9891dbbea` |
| `uv.lock` | `40fda39c2b5be3a8fa8ab8452fffa1cd06a22d6f23b8fbb31dee43a42479c6f4` |

### 1.2 Commands and results

| When (UTC) | Command | Result |
|---|---|---|
| 2026-11-29 18:22–18:25 | `scripts/check.sh --run-slow` | Lock, ruff, format and mypy clean; 1840 passed, 0 failed, 0 skipped |
| 2026-11-29 18:25–18:40 | `scripts/gate-evidence.sh --milestone retrieval --gate R-G01` | R-G01 PASS, exit 0 |

R-G01's evidence is one portion, `scripts/gate-evidence.sh --milestone foundation --require-demonstrated`. It reruns all twenty foundation gates, including the Docker portions (image build, container smoke, certificate replacement and offline installation), and passes only if every gate passes. F-G09's live smoke remains cited from its recorded run on 2026-11-28, as in the foundation report; no live provider call was made.

Reports:

- [`evidence/RETRIEVAL-GATES-2026-11-29-partial.md`](evidence/RETRIEVAL-GATES-2026-11-29-partial.md): R-G01 only. The other 23 retrieval gates were not selected, so the retrieval milestone gate is not demonstrated.
- [`evidence/FOUNDATION-GATES-2026-11-29-2.md`](evidence/FOUNDATION-GATES-2026-11-29-2.md): the foundation rerun. Milestone gate demonstrated: yes.
- [`evidence/FOUNDATION-GATES-2026-11-29.md`](evidence/FOUNDATION-GATES-2026-11-29.md): the foundation acceptance run at `12001fb`. It is unchanged; the tooling never overwrites a report.

### 1.3 Comparison with the foundation acceptance run

The columns give the outcome and the tests (pass / fail / not run).

| Gate | 2026-11-29 01:46, `12001fb` | 2026-11-29 18:25, `46ad3aa` + uncommitted tooling | Portions |
|---|---|---|---|
| F-G01 | PASS 70 / 0 / 0 | PASS 70 / 0 / 0 | container start: PASS |
| F-G02 | PASS 27 / 0 / 0 | PASS 27 / 0 / 0 | none |
| F-G03 | PASS 15 / 0 / 0 | PASS 15 / 0 / 0 | certificate replacement: PASS |
| F-G04 | PASS 135 / 0 / 0 | PASS 135 / 0 / 0 | none |
| F-G05 | PASS 32 / 0 / 0 | PASS 32 / 0 / 0 | none |
| F-G06 | PASS 94 / 0 / 0 | PASS 94 / 0 / 0 | none |
| F-G07 | PASS 60 / 0 / 0 | PASS 60 / 0 / 0 | none |
| F-G08 | PASS 40 / 0 / 0 | PASS 40 / 0 / 0 | none |
| F-G09 | PASS 91 / 0 / 0 | PASS 91 / 0 / 0 | live smoke: PASS (cited) |
| F-G10 | PASS 19 / 0 / 0 | PASS 19 / 0 / 0 | none |
| F-G11 | PASS 52 / 0 / 0 | PASS 52 / 0 / 0 | none |
| F-G12 | PASS 31 / 0 / 0 | PASS 31 / 0 / 0 | none |
| F-G13 | PASS 117 / 0 / 0 | PASS 117 / 0 / 0 | none |
| F-G14 | PASS 82 / 0 / 0 | PASS 82 / 0 / 0 | none |
| F-G15 | PASS 143 / 0 / 0 | PASS 143 / 0 / 0 | none |
| F-G16 | PASS 68 / 0 / 0 | PASS 68 / 0 / 0 | none |
| F-G17 | PASS 38 / 0 / 0 | PASS 38 / 0 / 0 | container smoke: PASS |
| F-G18 | PASS 69 / 0 / 0 | PASS 69 / 0 / 0 | none |
| F-G19 | PASS 23 / 0 / 0 | PASS 23 / 0 / 0 | offline installation: PASS |
| F-G20 | PASS 4 / 0 / 0 | PASS 4 / 0 / 0 | none |

Every gate has the same outcome and test count. No foundation regression was found.

What changed between the runs:
- The commits `b67f250` and `46ad3aa` (documentation and PRP adoption only).
- The image build no longer uses `--network=host`, because the host's default bridge is restored. This applies to the gate script and to the offline-installation test's preparation step; the offline install itself still runs with `--network none`.
- The milestone-aware gate tooling in §2.1.

The acceptance ledger still reads 12 verified, 58 partial and 50 unverified, of 120.

### 1.4 First run limitations

- The first run (18:25) was made on an uncommitted working tree, so both of its reports say `git_tree_clean: no`.
- Its R-G01 report shows only the nested run's last line in the detail column. The per-gate evidence is in `FOUNDATION-GATES-2026-11-29-2.md`.

§1.5 records a rerun on a committed, clean tree. It covers both points.

### 1.5 Rerun on a committed tree

| When (UTC) | Command | Result |
|---|---|---|
| 2026-11-29 18:58–19:11 | `scripts/gate-evidence.sh --milestone retrieval --gate R-G01` at `93ad67d2a4fb24eb0c661050ee478d76a2d65eda` (`git_tree_clean: yes`) | R-G01 PASS, exit 0 |

- Reports:
  - [`evidence/RETRIEVAL-GATES-2026-11-29-partial-2.md`](evidence/RETRIEVAL-GATES-2026-11-29-partial-2.md). Its R-G01 portion names the foundation report it produced.
  - [`evidence/FOUNDATION-GATES-2026-11-29-3.md`](evidence/FOUNDATION-GATES-2026-11-29-3.md). Milestone gate demonstrated: yes.
- Every gate's outcome and test counts are identical to the acceptance run in §1.3.
- The files hashed in §1.1 are unchanged between `46ad3aa` and `93ad67d`, so the hashes apply to this run as well.

This rerun is the R-G01 evidence of record.

## 2. Controlled fixtures

PRP-002 §7 requires probing real network targets with instrumented sentinels: a rejected API call without observed traffic is not enough. These fixtures are shared by the retrieval preflight and the later work packages. They listen on loopback, or on addresses that exist only inside a private network namespace with no route off the host, and use test-only certificates.

### 2.1 Gate tooling

| Change | Where | Tests |
|---|---|---|
| Gate IDs for both milestones: `F-G01`–`F-G20` (PRP-001 §8) and `R-G01`–`R-G25` (PRP-002 §7; R-G25 added with AD-434). Markers with any other ID fail collection | `tests/support/gate_ids.py`, `tests/conftest.py` | `tests/unit/test_gate_markers.py` |
| Retrieval manifest. Titles and T references are copied from the PRP-002 §7 table, and R-G01 runs the full foundation gate run | `tests/retrieval-gates.toml` | `tests/unit/test_gate_evidence.py` |
| `--milestone foundation\|retrieval`, and `--require-demonstrated` (exit 1 unless every selected gate passed) | `scripts/gate_evidence.py`, `scripts/gate-evidence.sh` | `tests/unit/test_gate_evidence.py` |
| A gate that lists criteria it cannot verify (`[[R-Gnn.unverified]]` entries, each with a `ref` and a one-line `reason`) reports NOT RUN even when its tests and negatives pass; the report names each criterion and its reason under "Criteria this gate does not verify yet". FAIL and BLOCKED still take precedence | `scripts/gate_evidence.py` (`UnverifiedCriterion`, `load_manifest`), `tests/retrieval-gates.toml` | `tests/unit/test_gate_evidence.py` |
| No overwrite: a report name in use gets the next free `-2`, `-3`, ... suffix, and the report is created exclusively, so a concurrent run cannot replace it. A portion that runs a nested gate run records the nested report's path | `scripts/gate_evidence.py` (`report_path`, `write_report`) | `test_report_path_never_reuses_an_existing_name`, `test_cli_writes_a_new_report_beside_an_existing_one`, `test_report_is_never_overwritten_even_if_the_name_appears_late`, `test_portion_detail_names_the_report_a_nested_run_wrote` |
| Retrieval gates: a gate with no evidence yet is NOT RUN; a gate with tests but no listed negative assertion fails; no cited evidence | `scripts/gate_evidence.py` | `test_empty_retrieval_gate_is_not_run`, `test_retrieval_gate_with_tests_but_no_negative_fails`, `test_retrieval_milestone_allows_no_cited_portion` |

The foundation report's wording is unchanged. A rendering of all twenty foundation gates was compared byte for byte before and after the change, and `test_foundation_report_keeps_its_wording` asserts the wording.

### 2.2 Network fixtures

| Fixture | Purpose | Tests | Result on this host |
|---|---|---|---|
| `network_fixtures.sentinel()` | Records every TCP connection (and optionally UDP datagram) on chosen loopback addresses, with the first 64 bytes. `assert_untouched()` probes each listener first, and fails if a listener is dead or hit an accept or receive error, so a lost contact cannot pass. Non-loopback addresses are refused, except inside the private namespace below. `port=` fixes the listening port; a scoped link-local address such as `fe80::5%lo` is accepted | `tests/unit/support/test_network_fixtures.py`, `tests/unit/support/test_netns_fixtures.py` | 9 passed, including `::1`. The host has IPv6 loopback; without it the `::1` cases skip as BLOCKED. 5 consecutive runs were stable |
| `tls_fixtures.make_tls_material(...)` variants | Several DNS and IP names, plus expired, not yet valid and self-signed certificates. `make_unrelated_ca()` provides an untrusted issuer | `tests/unit/support/test_tls_variants.py` | 8 passed. The refusals carry OpenSSL verify codes 10 (expired), 9 (not yet valid), 18 (self-signed), 62 (hostname mismatch) and 20 (unknown issuer) |
| `outbound_fixtures.SequencedResolver` | Scripted DNS answers per name, one per lookup (the last repeats), with every lookup recorded. Used for DNS change and rebinding | `tests/unit/support/test_outbound_fixtures.py` | Passed |
| `outbound_fixtures.add_redirect`, `add_redirect_chain` | 301/302/303/307/308 redirects, chains, loops and `Location` values served exactly as given, including malformed ones | `tests/unit/support/test_outbound_fixtures.py` | Passed |
| `outbound_fixtures.plain_fixture_server()` | Plaintext HTTP origin for operator-authorized HTTP-only sources (AD-428) and downgrade tests | `tests/unit/support/test_outbound_fixtures.py` | Passed |
| `outbound_fixtures.fixture_server(host=, port=, tls_maximum=)` and `Routes.slow`, `Routes.unsized`, `Routes.closed` | Origins on a chosen address and port (inside the private namespace), a capped TLS version, delayed headers, trickled bodies, bodies without `Content-Length`, and a record of clients that disconnected mid-body | `tests/unit/support/test_outbound_fixtures.py` | Passed |
| `netns_fixtures.run_in_namespace()` | Runs a test body in a private, unprivileged user and network namespace with chosen addresses on its loopback interface (§3.1) | `tests/unit/support/test_netns_fixtures.py` | 12 passed |
| `boundary_fixtures` | Shared policy, destination and `attempt()` helpers for boundary tests | Used by `tests/unit/network/test_outbound_*.py` | – |

There are no scripted browser pages yet. They will be added with the browser runtime.

## 3. Direct acquisition

PRP-002 §4 requires the foundation's outbound client, adapted where necessary, to be proven against every outbound boundary before the direct HTTP(S) retrieval provider (R02) is built on it. §7 requires that proof to observe traffic with sentinels. This section records permanent tests of the client as it stands, five disposable spikes that settle the mechanisms R02 and R03 must add, and the proposals the maintainer approved (§3.8). No service code, contract, schema, decision or lock entry was changed.

| Item | Value |
|---|---|
| Commits | `431ff1b`..`fa87522` on branch `r01-2-direct-http-preflight`, from `e9f08c0` |
| Host | As §1.1. User and network namespaces available; iproute2 6.1.0; OpenSSL able to serve TLS 1.1 when asked |
| Evaluated, not adopted | brotli 1.2.1 (MIT, no dependencies) and dnspython 2.9.2 (ISC, no dependencies), each installed only into a throwaway environment by the spike runner |

### 3.1 Permanent boundary tests

The tests are not yet marked for any gate. R-G12 and R-G13 are written against the direct retrieval provider, so R02 adds the markers and negative-assertion entries once the provider path is exercised too. A test that shows the client is wrong is kept as a strict expected failure naming the gap (§3.7).

**Private namespace harness.** Several forbidden destinations cannot sit on host loopback: private ranges, CGNAT, link-local, metadata and a public address on port 443. `netns_fixtures.run_in_namespace()` forks a child into a new unprivileged user and network namespace, adds the test's addresses to that namespace's `lo`, and runs the test body there, with real sentinels on those addresses. The namespace has no other interface: `test_namespace_has_no_route_off_the_host` shows a connection to 1.1.1.1 fails with no route. A body that raises, exits early or hangs fails the test. A host without user namespaces or `ip` reports the case as BLOCKED, never as passed. The in-namespace "public" address is 9.9.9.9 (`2620:fe::9`), because documentation ranges such as 203.0.113.0/24 are classified non-public.

| File | What it proves | Result | Where |
|---|---|---|---|
| `tests/unit/support/test_netns_fixtures.py` | The harness itself: requested addresses present, port 443 bindable, no route off the host, scoped `fe80::5%lo` sentinel, body error, early exit, hang (2 s timeout), BLOCKED without namespaces, skips propagate, the loopback-only guard is unchanged on the host | 12 passed | Namespace and host |
| `tests/unit/network/test_outbound_boundaries.py` | Positive control: a public TLS origin at 9.9.9.9:443 is reached. Every forbidden answer is denied with its sentinel untouched: 127.0.0.1, 10/8, 172.16/12, 192.168/16, 100.64/10, 169.254/16, metadata v4 and v6 (even where private addresses are allowed), `::1`, `fd00::/8`, scoped `fe80::5`, unspecified, multicast and broadcast answers, IPv4-mapped, NAT64 and 6to4 forms of loopback and metadata, `127.1`, `2130706433`, `0x7f.0.0.1`, `017700000001` and `0177.0.0.1` through the system resolver, bracketed IPv6 literals. Unlisted, zero and out-of-range ports are denied before any lookup. Controls: a private-allowing scope does reach its sentinel, and the denial helper fails when its forbidden address is contacted | 35 passed | Namespace, except the port cases |
| `tests/unit/network/test_outbound_rebinding.py` | A name answering 9.9.9.9 and then 127.0.0.1, between requests and on a redirect hop, never reaches the loopback sentinel. A mixed public and private answer is refused with neither address contacted. No answer is `unresolved` | 4 passed | Namespace |
| `tests/unit/network/test_outbound_redirects.py` | Each of 301, 302, 303, 307 and 308 to a forbidden address is denied with its sentinel untouched. Control: each of the same statuses, pointed at a permitted private hop, is followed and reaches its sentinel. A redirect to an unlisted port is denied and the other server sees nothing. An HTTPS→HTTP redirect to a listed local plain-HTTP destination is denied when plain HTTP is not enabled; the client has no rule specific to downgrades, so this is the same check a direct `http://` request meets. Loops and over-long chains stop at the limit after exactly six requests. A relative `Location` resolves correctly. A credential is not sent again after a redirect returns to its origin. A malformed `Location` sends no second request | 17 passed, 1 expected failure (gap G1) | Namespace and host |
| `tests/unit/network/test_outbound_limits.py` | Expired, not-yet-valid, self-signed, wrong-host and unknown-issuer certificates fail as `tls` with no request reaching the server. A server limited to TLS 1.1, which a fixture test shows does negotiate TLS 1.1, is refused. Slow headers and a trickled body hit the total deadline in under 2 s. A body with no `Content-Length` fails as `too_large` (the test asserts the failure kind, not the bytes read). Cancellation while the name is being resolved, while waiting for headers and mid-body leaves the client usable; mid-body, the server observes the disconnect | 12 passed | Host |

Host-name normalization (case, trailing dot) is already covered by `test_host_names_are_compared_case_insensitively_without_trailing_dot` in `tests/unit/network/test_outbound.py`.

**Not covered by sentinels.** Teredo forms are classified in `tests/unit/network/test_outbound.py` but not sentinel-tested. The alternate IPv4 spellings run through the system resolver only, not also as stub-resolver answers. IDNA host names are not tested.

**Can the tests fail?** `test_denial_helper_fails_when_the_forbidden_address_is_contacted` runs the denial helper under a scope that admits the forbidden address, and the helper fails with `sentinel was contacted`. Each namespace test file has a positive control on the same harness: a reached public origin (boundaries and rebinding), a reached private hop for every redirect status (redirects). For the TLS 1.1 case, a client context weakened after construction was confirmed to complete the request (`ok:200`), so the refusal test detects acceptance; the client's constructor otherwise refuses such a context.

**Commands.**

| When (UTC) | Command | Result |
|---|---|---|
| 2026-11-29 | `scripts/check.sh` | Lock, ruff, format and mypy clean; 1919 passed, 2 skipped (slow), 1 expected failure (G1) |
| 2026-11-29 | `scripts/check.sh --run-slow` | Lock, ruff, format and mypy clean; 1921 passed, 0 skipped, 1 expected failure (G1) |
| 2026-11-29 | `scripts/check.sh`, after the TLS 1.1 fixture fix and the added controls | Lock, ruff, format and mypy clean; 1927 passed, 2 skipped (slow), 1 expected failure (G1) |

**Limitation.** The harness forks the test process. When earlier tests have left threads running, Python warns that forking a multi-threaded process may deadlock the child; this was seen for two tests in a full run. A deadlocked child fails on the harness timeout and is never counted as a pass. Entering the namespace from a freshly started interpreter, before any thread exists, would remove the risk, but needs every test body to be importable at module level; it is left for when the tests are gate-marked, or sooner if a timeout is ever seen.

### 3.2 S1: streaming capture

**Question.** Can a response be written to a scoped temporary file while being hashed, within byte and cancellation limits, leaving nothing behind on failure?

**Command.** `docs/implementation/preflight/retrieval-http/run.sh s1`, using the project environment. A 200 MiB deterministic body is served from a separate process, and streamed through an `httpcore2` pool built on `PolicyBackend` as `OutboundClient` builds it, into a file opened with `O_CREAT | O_EXCL` and mode 0600 in a fresh `mkdtemp` directory.

```json
{
  "body_bytes": 209715200,
  "full": {
    "sha256_matches": true,
    "size": 209715200,
    "mode": "0o600",
    "seconds": 0.9,
    "mib_per_second": 222.3,
    "peak_rss_kib": 41536,
    "baseline_rss_kib": 41536
  },
  "cancel_at_50_mib": {
    "outcome": "cancelled",
    "files_left": [],
    "descriptors_before": 9,
    "descriptors_after": 9
  },
  "cap_10_mib": {
    "outcome": "too_large",
    "files_left": [],
    "descriptors_before": 9,
    "descriptors_after": 9
  }
}
```

Memory did not grow while streaming 200 MiB: peak RSS equalled the baseline taken before the transfer. The SHA-256 matched. Cancellation at 50 MiB and the 10 MiB cap each removed the file, and left the descriptor count unchanged.

**Recommendation for R02.** Add a streaming entry point beside `request()`, for example `OutboundClient.stream_to(method, url, sink, *, timeout, max_bytes, budget_handle, credential) -> StreamedResponse`. It applies the same per-hop redirect and credential rules, writes each chunk to a sink that hashes as it writes, charges the budget per chunk as `request()` does, and removes the partial file on any failure, cancellation or limit.

### 3.3 S3: connection-pool isolation

**Question.** Can a pooled connection opened for one consumer context or credential carry another context's request?

**Command.** `run.sh s3`. A keep-alive TLS origin records each request's client port.

```json
{
  "shared_client_two_contexts": {
    "client_ports": [
      46459,
      46459
    ],
    "connection_reused": true
  },
  "cost_over_tls": {
    "requests": 200,
    "pool_per_context_ms_per_request": 1.24,
    "pool_per_context_connections": 1,
    "pool_per_invocation_ms_per_request": 5.98,
    "pool_per_invocation_connections": 200
  }
}
```

One `OutboundClient` reused the connection opened by a credentialed request for the next, uncredentialed request (gap G2). Credentials are headers, so they were not resent. But the connection, and any state bound to it, is shared across contexts. Over loopback TLS, a pool kept per context costs 1.24 ms per request; a fresh pool per invocation costs 5.98 ms, mostly the handshake (other runs measured 1.06 / 5.35 and 1.12 / 5.73 ms). A first measurement showed about 52 ms for both, an artifact of delayed ACKs with Nagle's algorithm on the fixture server; it was disabled for the run above.

**Recommendation for R02.** Key the pool, or select a client, by (application namespace, user, agent instance, credential identity). Never share connections across those keys. A fresh pool per invocation is the simple fallback where a keyed pool is not yet available.

### 3.4 S2: content decoding

**Question.** What are the "original bytes" of a response sent with `Content-Encoding`, and how are expansion bombs bounded?

**Command.** `run.sh s2`, in a throwaway environment with brotli. Each case runs in its own process so its peak memory is its own. The decoder works in 64 KiB output steps (`zlib` `max_length` and `unconsumed_tail`; brotli `output_buffer_limit`), with a 64 MiB decoded cap and an optional ratio cap of 100 judged only after a threshold of decoded bytes. The gzip bomb is 10 GiB of zeros produced lazily, about 10 MB compressed (gzip cannot exceed a ratio of about 1030); the brotli bomb is 1 GiB of zeros.

| Path | Accept-Encoding | Ratio cap | Ratio judged after (bytes) | Unrequested | Outcome | Encoded | Decoded | Exact | Peak RSS (KiB) |
|---|---|---|---|---|---|---|---|---|---|
| `/gzip` | gzip, deflate | 100 | 65,536 | no | stopped: ratio cap | 348 | 116,000 | – | 30,752 |
| `/gzip` | gzip, deflate | 100 | 1,048,576 | no | decoded | 348 | 116,000 | True | 28,864 |
| `/deflate-zlib` | gzip, deflate | 100 | 1,048,576 | no | decoded | 336 | 116,000 | True | 28,868 |
| `/deflate-raw` | gzip, deflate | 100 | 1,048,576 | no | decoded | 330 | 116,000 | True | 28,868 |
| `/br` | gzip, deflate, br | 100 | 1,048,576 | no | decoded | 41 | 116,000 | True | 29,084 |
| `/unrequested-gzip` | identity | 100 | 1,048,576 | yes | decoded | 348 | 116,000 | True | 28,868 |
| `/mislabeled-gzip` | gzip, deflate | 100 | 1,048,576 | no | stopped: invalid gzip data: Error -3 while decompressing data: incorrect header check | 13,032 | 0 | – | 28,872 |
| `/bomb-gzip` | gzip, deflate | off | 1,048,576 | no | stopped: decoded cap | 65,742 | 67,136,732 | – | 28,992 |
| `/bomb-gzip` | gzip, deflate | 100 | 1,048,576 | no | stopped: ratio cap | 4,119 | 1,114,112 | – | 28,992 |
| `/bomb-br` | gzip, deflate, br | off | 1,048,576 | no | stopped: decoded cap | 1,617 | 67,119,776 | – | 33,188 |
| `/bomb-br` | gzip, deflate, br | 100 | 1,048,576 | no | stopped: ratio cap | 1,617 | 1,080,992 | – | 33,176 |

- Every supported encoding decodes exactly, including raw deflate, which is detected from the first two bytes.
- A gzip body sent in reply to `Accept-Encoding: identity` arrives regardless; the client can tell it was not requested.
- A body mislabeled as gzip fails explicitly.
- Both bombs stop at the decoded cap with flat memory, after reading only about 65 KB (gzip) and 1.6 KB (brotli). With the ratio cap they stop after about 1 MiB.
- A ratio cap judged after only 64 KiB stopped a legitimate, very repetitive 116 KB text body (ratio 333). Judged after 1 MiB, it passed.
- A decoder must drain buffered output at the end of the stream and treat a stream that ends early as an error. The spike's first brotli run lost the last 18 KB until it did.

**Recommendation for R02.**
- The retained original is the decoded entity. Its record also carries the received `Content-Encoding` and the encoded size.
- Request `Accept-Encoding: gzip, deflate`, or `identity` if decoding is turned off. Decode an unrequested but supported encoding, and record that it was unrequested.
- An unsupported or invalid encoding fails explicitly: `protocol`, or a new failure kind to be proposed.
- The decoded-size cap is the primary bound. A ratio cap, if configured, applies only after at least 1 MiB has been decoded.
- `br` needs brotli, a new dependency, and stays out until the maintainer approves it.

### 3.5 S4: resolver (secure DNS and domain routes)

**Question.** How would the resolver proposed in AD-434 (§3.8) be built and proven?

**Command.** `run.sh s4`, in a throwaway environment with dnspython, inside a new user and network namespace created with `unshare --map-root-user --net`, whose loopback interface also carries 10.0.0.5. The spike refuses to run unless `lo` is the only interface. Loopback fixtures:
- a plain-DNS customer resolver at 127.0.0.53:5353 (UDP and TCP);
- a DNS-over-TLS server at 127.0.0.2:8853;
- a DNS-over-HTTPS server at 127.0.0.3:8443;
- a DoT server presenting a wrong-host certificate at 127.0.0.4:8853.

Each records the names it was asked. A UDP and TCP sentinel on 127.0.0.1:53 stands in for the system resolver, and `socket.getaddrinfo` is counted.

The prototype `RouteResolver` sends a name to the route with the longest matching whole-label suffix, or else to the default, and never falls back. `DnsResolver` asks for A and AAAA records and follows up to eight CNAMEs, using dnspython only for messages. DoT runs over `PolicyBackend`, and DoH over `OutboundClient` whose scope lists only the DoH server, so the resolver's own connections are policy-checked. Resolver servers are IP literals, so no bootstrap lookup is needed. Plain DNS is accepted only to a non-public address.

```json
{
  "1_secure_default": {
    "dot": [
      "2620:fe::11",
      "9.9.9.11"
    ],
    "doh": [
      "9.9.9.10"
    ]
  },
  "2_routing": {
    "answers": {
      "corp.example.com": [
        "corp.example.com",
        [
          "10.0.0.5"
        ]
      ],
      "a.corp.example.com": [
        "corp.example.com",
        [
          "10.0.0.6"
        ]
      ],
      "alias.corp.example.com": [
        "corp.example.com",
        [
          "10.0.0.6"
        ]
      ],
      "example.com": [
        "(default)",
        [
          "9.9.9.10"
        ]
      ],
      "notcorp.example.com": [
        "(default)",
        [
          "2620:fe::11",
          "9.9.9.11"
        ]
      ],
      "A.Corp.Example.COM.": [
        "corp.example.com",
        [
          "10.0.0.6"
        ]
      ]
    },
    "default_asked": [
      "example.com",
      "notcorp.example.com"
    ],
    "customer_asked": [
      "a.corp.example.com",
      "alias.corp.example.com",
      "corp.example.com"
    ]
  },
  "3_customer_down": {
    "a.corp.example.com via dot": "unresolved: lookup failed: TimeoutError",
    "a.corp.example.com via doh": "unresolved: lookup failed: TimeoutError",
    "default_asked_after": []
  },
  "4_dot_identity_failure": {
    "example.com": "unresolved: lookup failed: ConnectError",
    "wrong_server_answered": []
  },
  "6_plain_to_public": "refused: plain DNS is permitted only to a non-public resolver, not 9.9.9.9",
  "7_private_answer": {
    "outcome": "denied",
    "private_sentinel_contacts": 0
  },
  "8_median_lookup_ms": {
    "dot": 8.03,
    "doh": 2.85,
    "plain_route": 1.65
  },
  "5_system_resolver": {
    "sentinel_127.0.0.1:53_contacts": 0,
    "getaddrinfo_hosts": []
  },
  "routed_names_ever_sent_to_a_default_resolver": []
}
```

All checks held:
- DoT and DoH resolve.
- Routed names, including a CNAME and a mixed-case name with a trailing dot, reached only the customer resolver, and no routed name ever reached a default resolver.
- With the customer resolver stopped, the lookup failed as `unresolved`, and the default resolver received nothing.
- A DoT identity failure failed the lookup, with no plain-DNS retry.
- A plain-DNS route to 9.9.9.9 was refused at configuration.
- A customer answer of 10.0.0.5, for a destination admitted only through `public_web`, was denied, and its sentinel was untouched.
- The system-resolver sentinel was untouched, and `getaddrinfo` was never called.

**Findings and recommendation for R03.**
- dnspython (ISC, no dependencies) is preferred to a hand-written parser, because DNS messages are untrusted input. Selecting it is the maintainer's decision.
- The resolver reaches `OutboundClient`, `PolicyBackend` and the egress proxy through their existing `resolver=` parameter. No interface change is needed.
- `httpcore2` reports a DoT certificate failure as a connection error, so R03 should classify TLS-upgrade failures as `tls` in diagnostics.
- DoT should keep its connection open across queries (RFC 7858 §3.4). Opening one per query cost 8.03 ms, against 2.85 ms for pooled DoH and 1.65 ms for plain DNS in the run above (an earlier run measured 4.98 / 1.75 / 1.2 ms).

### 3.6 S5: public plain HTTP for retrieval

**Question.** How are the maintainer's decisions on public `http://` sources for retrieval providers enforced at both the URL and the connection layer?

**Command.** `run.sh s5`, using the project environment, in a private network namespace (`netns_fixtures`) with a plain origin at 9.9.9.9:80, a TLS origin at 9.9.9.9:443 and a local plain origin at 10.0.0.5:80. The prototype subclasses `NetworkPolicy` and `PolicyBackend` within the spike; `policy.py` is unchanged.

```json
{
  "1_listed_public_http": {
    "retrieval": "ok:200",
    "non_retrieval": "denied"
  },
  "2_public_web_never_admits_http": "denied",
  "3_credential_to_public_http": {
    "outcome": "denied",
    "requests_seen": 0
  },
  "3b_connection_time_backstop": {
    "outcome": "denied",
    "requests_seen": 0
  },
  "4_credential_to_local_http": {
    "outcome": "ok:200",
    "authorization_sent": true
  },
  "5_https_to_http_redirect": {
    "to_listed": "ok:200",
    "landed_with_authorization": [
      false
    ],
    "to_unlisted": "denied",
    "unlisted_requests_seen": 0
  },
  "6_existing_outbound_tests": "89 passed in 12.88s"
}
```

**How the credential rule is enforced.** A listed public `http://` destination's connection rule admits only public addresses, and a listed local one only non-public addresses. A credential can therefore be refused from the destination's listing when the request is made. A backstop also refuses it where the connection is opened, from the address actually resolved. Check 3b disables the request-time check to show the backstop refusing on its own, before any byte is sent. A credential never follows an HTTPS-to-HTTP redirect, because credentials are bound to their origin.

**Proposal for R02.** For approval with §3.8:
- `NetworkPolicy` gains a retrieval-scope flag. `check_url` and `connection_rule` admit a listed `http://` destination with `allow_private_address: false` only for a retrieval scope. The rule for that destination is `public`, and `public_web` never admits plain HTTP.
- `OutboundClient.request` refuses a `Credential` whose origin is such a destination. `PolicyBackend` refuses a credentialed plain-HTTP connection to a public address.
- `PROVIDER_CONFIG_SCHEMA.json` documents that a public `http://` destination is accepted only in a retrieval provider's scope.
- The pool's network backend needs a supported construction hook; the spike swapped a private attribute.

### 3.7 Gaps

| Gap | Found by | Effect | Closes in |
|---|---|---|---|
| G1. A malformed redirect `Location` (for example `http://[::1`) raises `ValueError` out of `OutboundClient.request` rather than an `OutboundError`. No second request is sent | `test_malformed_location_fails_as_an_outbound_error` (strict expected failure) | An unclassified failure reaches the caller | Closed in R02: the test now passes without the expected-failure marker (§6) |
| G2. One `OutboundClient` reuses a connection across consumer contexts and credentials | S3 | Connections, and any state bound to them, are shared between contexts | Closed in R02 for retrieval by a fresh client per call rather than keyed pools: `test_each_call_uses_a_fresh_connection` (§6). Search and discovery providers are unchanged |
| G3. Responses are buffered in memory up to 16 MiB; there is no streaming capture to staging with a hash | S1 | Large originals cannot be captured | Closed in R02: `OutboundClient.stream_to` and request staging, `test_streams_200_mib_with_flat_memory` (§6) |
| G4. No `Content-Encoding` handling or expansion limits | S2 | Encoded bodies are stored as received, without bomb protection | Closed in R02: `tests/unit/network/test_outbound_stream.py` (§6) |
| G5. Public plain HTTP for retrieval is not yet expressible | S5 | Maintainer decision not yet implemented | Closed in R02: `tests/unit/network/test_outbound_public_http.py` and the provider-configuration tests (§6) |
| G6. No configurable resolver: secure DNS and domain routes are absent | S4 | AD-434, if approved, is not yet met | Closed in R03 for the direct client and the SearXNG egress proxy (§7): `tests/unit/network/test_resolver_boundaries.py`. The browser worker uses the same resolver through the egress proxy once it exists (R03 worker boundary, R04) |
| G7. A TLS-upgrade failure on a resolver connection surfaces as a connection error | S4 | Diagnostics say `connect` where `tls` is meant | Closed in R03 (§7): `test_dot_with_unapproved_ca_is_a_tls_failure`, `test_resolver_identity_failure_fails_the_lookup` |

No security defect was found in the existing foundation behavior: no forbidden sentinel was ever contacted, no credential leaked and no TLS failure was bypassed.

### 3.8 Proposals approved

The maintainer approved all four on 2026-11-29. AD-434 and T-504 to T-507 are in the decision register and architecture (Revision 13, Checkpoint 012); the other three are implementation rules for R02 and R03. On the same day the maintainer selected dnspython (ISC, no dependencies; 2.9.2 evaluated in §3.5) for the AD-434 resolver. It enters `uv.lock` and `DEPENDENCIES.md` with the first code that uses it, after a security advisory review of the pinned version. brotli is not selected, so `br` is not requested or decoded.

**AD-434, resolver selection and secure DNS.** Adopted into `docs/DECISION_REGISTER.md` with this text, as `Accepted (maintainer approval, 2026-11-29)`; T-504 to T-507 are in `docs/ARCHITECTURE.md` §14. The text as proposed:

> ### AD-434 — Resolver selection and secure DNS
>
> **Status:** Proposed
>
> Grenslan SHALL resolve every outbound destination name through one service-wide resolver configuration, applied equally to service requests, provider requests, the egress proxy used by bundled SearXNG and browser workers, and any other outbound path. Without configuration, Grenslan SHALL use the host's system resolver.
>
> An operator MAY configure:
> - a default resolver using DNS-over-HTTPS (RFC 8484) or DNS-over-TLS (RFC 7858), with an operator-chosen server, verified TLS identity and an approved CA where needed;
> - domain routes that send lookups for named domains and their subdomains to an operator-designated resolver.
>
> A domain route MAY use DNS-over-HTTPS, DNS-over-TLS or plain DNS. Plain DNS SHALL be permitted only to a resolver at a non-public address. Every configured resolver SHALL be an explicitly configured destination; resolver traffic SHALL NOT be used to reach any other destination.
>
> When a configured resolver cannot answer, the lookup SHALL fail as unresolved. Grenslan SHALL NOT fall back to another resolver, to the system resolver or to plain DNS. A name matching a domain route SHALL NOT be sent to any other resolver.
>
> A resolver answer SHALL NOT grant access. Resolved addresses remain subject to the destination's address rules (AD-400 and the connection-time checks). Grenslan SHALL NOT require any external DNS service by default, and SHALL NOT download resolver lists at runtime.
>
> Diagnostics SHALL record the resolver route used, not query contents tied to consumer context, consistent with the redaction rules.

Proposed acceptance criteria:
- T-504: with a DoH or DoT default resolver configured, a sentinel listening for plain DNS receives no query, and names resolve through the configured server.
- T-505: a routed internal name resolves only through its route's resolver. With that resolver unavailable, the lookup fails and the default resolver receives no query for the name.
- T-506: a plain-DNS route to a public resolver address is refused at configuration load, and secure resolver identity failures fail the lookup.
- T-507: a private address returned by a customer resolver is denied unless the destination allows private addresses.

**Retrieval plain-HTTP amendment.** The maintainer decided on 2026-11-29 that an operator may list a specific public `http://` destination for retrieval providers only. It is never admitted through `public_web`, and an HTTPS-to-HTTP redirect is followed only to a listed HTTP destination. A credential is refused only for public plain-HTTP destinations: listed local-network `http://` destinations may still receive one, and other providers are unchanged. This amends, for retrieval providers only, the 2026-11-27 local-network-only rule (FOUNDATION-VALIDATION §6.4), and applies PRP-002 §4.1 and AD-428's allowance for "authorized outbound retrieval of HTTP-only sources". The concrete change is in §3.6. Approved for R02, which applies it to `NetworkPolicy`, the client and the provider configuration schema.

**Content-decoding rule.** Approved as recommended in §3.4, without `br`: brotli is not selected.

**Streaming capture and pool isolation.** Approved as sketched in §3.2 and §3.3.

## 4. Open items carried into retrieval

- **Ubuntu 23.10+ AppArmor.** The maintainer decided on 2026-11-29 to ship and require an explicit `grenslan` AppArmor profile (docker-default plus `abi <abi/4.0>,` and `userns,`; `mqueue,` only if tests show it is used). It is generated and parse-checked in §5.7. No host with AppArmor is available: the reference host and the maintainer's laptop both run stock WSL2 kernels without AppArmor. The profile's AppArmor-dependent behavior therefore remains unverified, and the release documentation must say so. Seccomp and the Chromium sandbox can be tested on the reference host. Since 2026-11-30 the profile is shipped as `docker/grenslan.apparmor`, with the mount rules the worker's private root needs (§7.8); it remains unverified.
- **Untested hosts:** arm64, rootless Docker, and Windows and macOS Docker (FOUNDATION-HANDOFF §6).
- **Retrieval gates.** R-G02, R-G12 and R-G13 pass at the direct-provider level (§6). The other retrieval gates have no evidence yet and are reported NOT RUN.

## 5. Browser runtime

PRP-002 §4 requires a pinned Playwright and a compatible Chromium to be proven on the reference host before any browser capability is built (R04): the browser's own sandbox on, launch failing closed without it, every network path mediated by Grenslan's policy, and page and download limits enforced by the worker, not only by caller parameters. This section records six disposable spikes, run inside the Grenslan container, and the proposals they lead to (§5.9). No service code, contract, schema, decision, shipped seccomp profile, Dockerfile or lock entry was changed.

| Item | Value |
|---|---|
| Commits | `204edfc`..`cf41440` (merged to `main` at `5c530ff`, then `cf41440` for the harness checks), from `bcc72b8` |
| Host | As §1.1: WSL2 x86-64, kernel 5.15.167.4-microsoft-standard-WSL2, Docker Engine 29.8.2. No AppArmor in this kernel |
| Spikes | `docs/implementation/preflight/browser-runtime/`, driven by `run.sh b0`–`b5` (and `harness`, `b3-trace`, `b4-proxy`, `b5-control`) |
| Images | Base built from `docker/Dockerfile` at the branch commit (`sha256:7a839ab6d623…`); spike image `Dockerfile.spike` on top (`sha256:6874587c41da…`). The spike layer is the only place Playwright, the browser and their Debian packages are installed |
| Container flags (every run) | `--network none --read-only --tmpfs /tmp:rw,nosuid,nodev,size=512m --shm-size=256m --cap-drop ALL --security-opt no-new-privileges --user 10001:10001 --security-opt seccomp=<profile under test>`; B5 adds `--memory=4g --memory-swap=4g` as a host safety net only |
| Selected | Playwright for Python 1.65.2 and its headless Chromium shell, with Chromium's Debian runtime libraries: selected by the maintainer on 2026-11-29 (§5.9). The redistribution review (G11) replaced the Chrome for Testing build with Debian's `chromium-headless-shell`, bundled in the release image (§39) |

### 5.1 Design as tested

The browser runs as a confined worker. A copy of the SearXNG launcher (`confine_browser.py`, built on `grenslan.searxng.confine`) puts Playwright's browser server and Chromium in new user and network namespaces, where the only interface is loopback. Their only way out is the launcher's relay from `127.0.0.1:3128` to an egress proxy socket, and Chromium is started with `--proxy-server` pointing at that relay. The launcher also accepts one inbound channel: an owner-only Unix socket relayed to the browser server's port inside the namespace, and to nothing else. The service side, outside the namespaces, connects with Playwright's documented `browser_type.connect()`. That call needs a `ws://` URL, so in the spike it goes through a loopback TCP listener outside the namespaces that relays to the Unix socket. That listener is unauthenticated: the random WebSocket path is its only gate (gap G15).

The browser server is started with Playwright's documented Node API `chromium.launchServer()` (`launch_server.js`, run by Playwright's bundled Node). The launch options, including `chromiumSandbox: true`, Chromium arguments and a random WebSocket path, are fixed by the launcher, not by the connecting client. They are passed to the browser server on standard input, so the WebSocket path appears in no process's command line: B2 searches every `/proc/<pid>/cmdline` for it and finds none, where an earlier version that passed the options as an argument showed it in the launcher's and Node's. The launcher refuses `chromiumSandbox` false before anything starts. Playwright's `run-server` command was rejected: it is undocumented, and it drops a client's `chromiumSandbox` and `args` unless started with `--unsafe`, so the browser would run with `--no-sandbox` or any client could choose arguments and executable.

Each worker has its own directory under `/tmp`, holding the control socket, a home directory with its own NSS certificate store built at launch from the configured trust anchors, and a downloads directory. Stopping a worker signals the launcher's whole process group, because the launcher makes no PID namespace and Chromium's processes otherwise outlive it. "Clean", in every result below, means that after the stop no Chromium, launcher or browser-server process remains and nothing has appeared under `/tmp` or `/dev/shm` since the worker started. Playwright's own temporary profile and artifact directories are in `/tmp`, so they are included. B0 has a control: a worker that leaves a directory in `/tmp` is reported. Besides the check with a page open, every B2, B4 and B5 worker is sampled from `/proc` every 0.2 s for its whole life. Each renderer seen is judged by its last sample, so one that exits before the final check is still counted, and none was unsandboxed. A process counts as the browser's if it runs the browser executable or carries a Chromium `--type=` argument. `harness_check.py` (`run.sh harness`) tests these judgments, and the exact-name matching of fixture hosts in the proxy log, on constructed inputs. It also shows that a worker whose launch fails is still checked for leftovers.

### 5.2 B1: pin and integrity

This section records the spike's pin, Chrome for Testing's headless shell. The redistribution review (G11) replaced it with Debian's `chromium-headless-shell` (§39).

| Item | Value |
|---|---|
| Playwright for Python | 1.65.2 (current on PyPI, uploaded 2026-11-14; checked 2026-11-29), Apache-2.0. Requires `greenlet>=3.1.1,<4` |
| Driver | `playwright-core` 1.65.1 (Apache-2.0) with bundled Node v26.13.1. The Node binary needs `libatomic1`, which the slim base image lacks |
| Browser | Chrome Headless Shell 159.0.8154.6 (Playwright `chromium-headless-shell` revision 1255), downloaded at build time from `https://cdn.playwright.dev/builds/cft/159.0.8154.6/linux64/chrome-headless-shell-linux64.zip` |
| Executable SHA-256 | `24eb0a14de64ab0c9c2e283a5512ca817db64af8fd853cdb4d818f19a8e23b9b` (`chrome-headless-shell`); every other file over 1 MiB is hashed in the B1 output |
| Also installed | FFmpeg (Playwright revision 1013, LGPL-2.1), which `playwright install --only-shell chromium` adds although headless capture does not need it |
| Debian packages | 112 added by `playwright install --with-deps` (licenses from their `copyright` files: mostly GPL-2+, LGPL-2.1+, MIT/Expat, Apache-2.0, BSD; 13 files did not parse and need reading by hand), plus `libnss3-tools` for the per-worker certificate store. The spike image also has `strace`, for B3 only |
| Run-time downloads | None. The browsers directory is read-only and `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1`; with the browser missing, launch fails with Playwright's "Executable doesn't exist" error |

**Redistribution.** The archive is Google's Chrome for Testing build of the headless shell, served from Playwright's CDN. Its bundled license file (`LICENSE.headless_shell`, 2.2 MB) is Chromium's BSD-3-Clause license followed by the third-party notices, which permit redistribution with those notices. Three questions remain **unresolved and need the maintainer's review** before bundling: whether Google's Chrome for Testing distribution adds terms beyond the bundled license file; whether the build includes proprietary codecs (H.264, AAC) and their patent licensing; and the corresponding-source obligations of the GPL and LGPL Debian packages and FFmpeg when the image is distributed, in the way DEPENDENCIES.md already handles SearXNG.

### 5.3 B3: seccomp rules

Under a diagnostic profile (Grenslan's shipped profile plus `clone` and `unshare` with any flags and unconditional `chroot`, used only for this), `strace` recorded every namespace call Chromium's sandbox made while confined:

| Call | Exact flags | Purpose |
|---|---|---|
| `clone` | `CLONE_NEWUSER \| SIGCHLD` | Probe for user namespace support |
| `clone` | `CLONE_NEWUSER \| CLONE_NEWPID \| CLONE_NEWNET \| SIGCHLD` | Sandboxed zygote in new user, PID and network namespaces |
| `clone` | `CLONE_NEWPID \| SIGCHLD` | Nested PID namespace inside the sandbox |
| `unshare` | `CLONE_NEWUSER` | New user namespace for a sandboxed process |
| `chroot` | (into `/proc/self/fdinfo/`, an empty directory) | Filesystem isolation |

`clone3` was also called, for threads. Docker's default profile answers it with `ENOSYS` and glibc falls back to `clone`, so no `clone3` rule is needed, and none could filter flags, since its flags are in memory.

The candidate profile is the shipped profile plus one rule per row, each an exact `SCMP_CMP_EQ` on the flags argument (`chroot` takes no flags). Removing each rule in turn:

| Variant | Result |
|---|---|
| candidate | Launches; sandboxed (§5.4); clean |
| without `chroot`, the zygote `clone`, the probe `clone` or `unshare(NEWUSER)` | The browser exits during launch ("Failed to launch browser"); clean |
| without `clone(NEWPID)` | The browser starts but no renderer ever does; no page within 60 s; clean |

Every rule is necessary, and no removal produced an unsandboxed renderer.

### 5.4 B2: sandbox

| Profile | Result |
|---|---|
| candidate | Launches. Every renderer has one more seccomp filter than the browser process (three against two: Chromium's own BPF policy on top of the filters it inherits) and sits two PID namespaces deeper (`NSpid` `102 4 1` against `21`). No process has `--no-sandbox`. Clean |
| shipped (`docker/seccomp.json`) | The browser exits during launch; no renderer ever runs. Clean |
| Docker's default alone | The confining launcher cannot make its namespaces and exits with status 70; no browser starts |

Every process in the container already has Docker's seccomp filter, so `Seccomp: 2` in `/proc/<pid>/status` proves nothing about Chromium's sandbox. The evidence is the filter count and the PID namespace depth, read from outside the namespaces. `chrome://sandbox` is not served by the headless shell (`net::ERR_INVALID_URL`). Chromium's GPU and network-service processes run in the browser process's namespaces, which is Chromium's design on Linux; they remain inside the confined network namespace.

### 5.5 B4: confined egress

The spike runs in its own user and network namespaces, keeping its real user ID (Chromium refuses a sandboxed launch as root), with `10.0.0.5` on loopback for the forbidden sentinel. Inside the confined namespace `127.0.0.0/8` is the namespace's own loopback, so a sentinel there would prove nothing. The worker's Chromium uses the browser proxy for everything, loopback included (`--proxy-bypass-list=<-loopback>`), and resolves nothing itself (`--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1`).

The browser proxy (`browser_proxy.py`) is built on the shipped `EgressProxy`, with every outbound connection through `PolicyBackend`. It refuses a `CONNECT` target for which neither https nor http is allowed, answers 200 otherwise, reads the tunnel's first bytes and checks the real scheme: a TLS ClientHello as `https`, a plaintext WebSocket upgrade as `http` (so `ws://` needs a listed plain-HTTP destination). It forwards absolute-form `http://` requests only to listed plain-HTTP destinations, rewritten to origin form with `Connection: close`, one request per client connection. An earlier version checked only a connection's first request and then relayed raw bytes. Against a keep-alive upstream, a second request on the same connection, to an unlisted host, reached the upstream unchecked. `proxy_check.py` (`run.sh b4-proxy`) reproduces that case and now shows that only the first request arrives. One instance is one worker's scope, with a cap on bytes returned.

| Scenario | Result |
|---|---|
| Permitted HTTPS page | Loads and runs its script (`generated by script`) |
| Forbidden destination from that page: iframe, image, stylesheet, script, prefetch, `fetch`, XHR, `wss://`, each under its own name (`<channel>.forbidden.test`) | Exactly one proxy refusal (403, before any connection) for each name, so each channel was both sent and refused; `fetch`, XHR and `wss://` also fail in the page |
| `fetch` by IP literal of the forbidden address | Fails in the page; refused by the proxy |
| `ws://` from that HTTPS page | Blocked by Chromium as mixed content before any request: no proxy event |
| `fetch` to the browser server's port inside the namespace | Sent to the proxy and refused (403) |
| WebRTC with a STUN server at the sentinel's UDP port | No candidates gathered (no interface but loopback) |
| Top-level redirect to the forbidden destination | `net::ERR_TUNNEL_CONNECTION_FAILED` |
| Listed `http://` destination | 200 |
| Unlisted `http://` destination | 403 |
| Untrusted certificate | `net::ERR_CERT_AUTHORITY_INVALID`: the worker's NSS store trusts only the test CA |
| WebSockets from a plain-HTTP page (`ws://` is blocked from HTTPS pages as mixed content) | `ws://` to the listed HTTP host admitted (checked as http); `wss://` to the allowed host admitted (https); `ws://` to an https-only host refused after the upgrade was read; `ws://` to the forbidden host refused |
| Worker without any proxy flag | `net::ERR_INTERNET_DISCONNECTED` for names and addresses alike. This is Chromium's own offline detection, so it shows the browser found no network, not that the kernel refused a connection; the next row shows that |
| Raw sockets from inside a confined namespace (no browser) | TCP, UDP, DNS (UDP and TCP port 53) and QUIC (UDP 443) to the forbidden address and to a public address (`1.1.1.1`) all fail with `ENETUNREACH`; a TCP connection to the egress relay on loopback succeeds, as a control |
| Startup and 60 s idle with no page open | No proxy events in the idle window, and no event for any non-fixture name anywhere in the log, which starts before the browser is connected. This build made no background requests in this period |
| Forbidden sentinel (TCP and UDP) | No contact in any scenario |

The fixture servers do not speak WebSocket, so admitted WebSocket tunnels are judged by the proxy's decision, not by an open socket.

### 5.6 B5: limits

| Scenario | Result |
|---|---|
| Navigation to a body that never ends, 5 s timeout | Fails at 5.0 s |
| Infinite script loop, 5 s timeout | Navigation fails at 5.01 s; `page.close()` returns in 0.05 s |
| Full-page screenshot of a 40,000 px page, cap 1280×16384 | PNG exactly 1280×16384 |
| 50 MiB download, proxy cap 10 MiB | The proxy closes at the cap; Playwright reports the download `canceled`; nothing remains |
| JavaScript heap growth, `--js-flags=--max-old-space-size=512` | Renderer killed at 14.7 s, worker peak 948 MiB |
| Array-buffer growth, same flag | Not bounded by the flag: the worker grew to the container's 4 GiB safety-net limit (peaks of 3984 to 4177 MiB across five runs), which stopped it |
| JavaScript heap growth, `RLIMIT_DATA` 2 GiB on the confined tree | Renderer killed at 16.8 s, worker peak 1991 MiB |
| Array-buffer growth, `RLIMIT_DATA` 2 GiB | No renderer crash within 60 s; worker peak 1444 MiB. What the page's allocations did was not recorded |
| Control: heap growth with only the container limit | Renderer killed by the kernel's out-of-memory killer at 4094 MiB after 9.7 s |

In every case a sibling process kept running, the fixture server and the worker's egress proxy (both in the spike process) still accepted connections afterwards, and the worker was clean (§5.1). The navigation timeout and the screenshot clip are options the caller passes to Playwright. B5 shows Playwright and Chromium honor them; it does not show that a worker enforces them against a caller that omits them. That is R04's job (proposal 7). `RLIMIT_DATA` bounds each process, not the worker: a worker with several renderers can use several times the limit. A total per-worker memory budget needs a cgroup the worker can be placed in, which an unprivileged container without cgroup delegation cannot create, so it is **BLOCKED** on this host (gap G13). The container limit alone is not a per-worker bound: every worker and the service share it.

### 5.7 AppArmor profile

`apparmor_profile.py` renders `grenslan.apparmor` from Docker's default container profile: `baseTemplate` in `github.com/moby/profiles` `apparmor/template.go` at `apparmor/v0.2.2`, the version Docker Engine 29.8.2 vendors (Apache-2.0; SHA-256 `cce1c730656ad73cb04b19bf25caa2351732a00e04a06eeaf3010105e1ba6a57`, vendored unchanged). It uses Docker's own values for the template fields, names the profile `grenslan`, declares `abi <abi/4.0>,` (the comment above `baseTemplate` in the same file, at that tag, says that ABIs above 4.0 drop Unix sockets from `network,`) and adds `userns,`. `mqueue,` is not added: nothing observed uses POSIX message queues.

`apparmor_parser` 4.1.0-1 (Debian trixie, the base image's release, in a throwaway container) compiles the profile with `-Q -K` (exit 0) and rejects a control with an unknown ABI (exit 1). The profile cannot be loaded or exercised on this host, so its enforcement, and whether it lets SearXNG and the browser create their namespaces under Ubuntu 23.10+, are **unverified**, as the maintainer decided on 2026-11-29. The shipped profile, `docker/grenslan.apparmor`, adds the private-root mount rules to this one (§7.8).

### 5.8 Gaps

| Gap | Found by | Effect | Closes in |
|---|---|---|---|
| G8. The shipped seccomp profile lacks the browser sandbox's five calls | B2, B3 | The browser cannot run in the shipped container | R04 |
| G9. The shipped egress proxy accepts only `CONNECT`, checks every tunnel as https and has one scope per process | B4 | Plain-HTTP pages and `ws://` cannot be mediated; workers cannot have their own scopes | R03 |
| G10. No browser runtime in the image (Playwright, headless shell, Debian libraries, `libatomic1`, `libnss3-tools`) and no notices for the Debian packages | B1 | No browser capability can be built or distributed | R04, after the redistribution review (G11); closed by §39 |
| G11. The redistribution questions in §5.2 | B1 | The browser binary cannot be bundled until resolved | Maintainer review; closed by §39 |
| G12. No end-to-end WebSocket fixture | B4 | Admitted WebSocket tunnels are proven only at the proxy decision | R03 fixtures |
| G13. No per-worker total memory budget (cgroup) in an unprivileged container | B5 | Several renderers can together exceed one worker's share; only per-process bounds hold | R09 (R-G20, R-G22) |
| G14. Chromium's GPU and network-service processes are not in Chromium's sandbox (Linux design) | B2 | They rely on the confined namespace and Docker's filter only | R03 (record in the worker isolation design) |
| G15. The spike reaches the control socket through an unauthenticated loopback TCP listener outside the namespaces, gated only by the WebSocket path | §5.1 design | Any process in the service's network namespace that learns the path can drive the browser | R04: connect without a TCP hop, or authenticate the control channel |

Status on 2026-11-30, after the R03 browser worker (§7.5 to §7.9):
- **G8 closed.** `docker/seccomp.json` carries the five rules (`test_the_profile_is_dockers_default_plus_the_confinement_rules`); the worker runs sandboxed in the shipped profile (`test_worker_is_sandboxed_and_has_no_no_sandbox_flag`) and fails closed without the rules (`test_without_the_sandbox_rules_the_worker_fails_closed`).
- **G9 closed.** `BrowserEgressProxy` checks each tunnel's real scheme and forwards listed plain HTTP, one scope and budget per worker (`tests/unit/network/test_browser_proxy.py`, e.g. `test_websocket_upgrade_in_a_tunnel_is_checked_as_http`, `test_absolute_form_http_is_forwarded_only_to_listed_hosts`; `test_two_workers_keep_separate_scopes`).
- **G12 closed.** WebSocket fixtures echo end to end: `test_websockets_exchange_messages_only_where_allowed`.
- **G15 closed.** Playwright connects over `ws+unix://` on the owner-only control socket; there is no TCP listener outside the namespaces, and a client without the WebSocket path is refused (`test_control_channel_refuses_a_client_without_the_credential`).
- **G14 recorded** (§7.9): residual risk accepted in the worker design, not removed.
- G10 and G11 stay open: the browser exists only in the test image. G13 stays open.
- **G10 and G11 closed on 2026-12-14** (§39): the release image installs Debian's `chromium-headless-shell` with its pinned packages, notices and source.

### 5.9 Proposals approved

The maintainer approved all seven on 2026-11-29. None adds or changes a decision or acceptance criterion. They are implementation rules for R03 and R04, which apply them to `docker/seccomp.py`, `docker/Dockerfile`, `notices.py`, `pyproject.toml` and `uv.lock`, the egress proxy and the browser worker, each with its own tests. Playwright enters `uv.lock` and `DEPENDENCIES.md` with the first code that uses it, after a security advisory review of the pinned version. Proposal 1 was approved as proposed, subject to the redistribution review. Until G11 is resolved, the browser binary is not bundled in a distributed image.

1. **Browser pin (a dependency selection).** Playwright for Python 1.65.2, its driver and Chrome Headless Shell 159.0.8154.6 (revision 1255), installed at image build and pinned by the hashes in §5.2, subject to the redistribution review (G11). The headless shell, not full Chromium: it is what Playwright uses for headless runs, and its sandbox was proven here.
2. **Seccomp.** Add to `docker/seccomp.py` the five exact rules of §5.3, alongside the existing SearXNG rule, with `docker/seccomp.py --check` guarding the generated file as it does now. The profile applies to the whole container, so every process in it, not only the browser, could then call `chroot` and `unshare(CLONE_NEWUSER)` and make those `clone` calls.
3. **Image.** A build stage that installs Playwright into the venv, runs `playwright install --with-deps --only-shell chromium` into a read-only `/opt/ms-playwright`, adds `libatomic1` and `libnss3-tools`, sets `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1`, and leaves FFmpeg out if Playwright allows it. Extend `notices.py` to the Debian packages, with corresponding source available as for SearXNG.
4. **Worker design for R03/R04.** The confined worker of §5.1: Playwright's documented `chromium.launchServer()` inside, `browser_type.connect()` outside through an owner-only control socket, launch options fixed by the launcher, `chromiumSandbox: true` always, a per-worker NSS store from the configured trust anchors, `--proxy-bypass-list=<-loopback>` and no local resolution, and process-group cleanup. Launch options passed on standard input, never in a command line, and a control channel that needs no unauthenticated TCP hop (G15). The sandbox check of §5.4 (filter count and PID namespace depth) as the worker's start-up self-test, failing closed.
5. **Browser egress proxy for R03.** The scheme-aware `CONNECT`, absolute-form plain HTTP to listed destinations only with every request checked (one request per connection, as in the spike, or each request parsed and checked), one scope and byte budget per worker (§5.5).
6. **AppArmor.** Ship `grenslan.apparmor` (§5.7) in `docker/apparmor/`, documented as required and unverified.
7. **Default limits.** B5 showed each mechanism below takes effect; the values are proposed defaults, not measured optima, and R04's worker applies the timeout and screenshot cap itself rather than trusting the caller: navigation timeout 30 s, screenshot cap 1280×16384 pixels, download cap by the per-worker proxy budget, `--js-flags=--max-old-space-size=512` and `RLIMIT_DATA` 2 GiB per browser process. The per-worker total memory budget stays open (G13).

## 6. R02: direct HTTP(S) retrieval provider

| Attribute | Value |
|---|---|
| Commits | `2e12b9f`..`d9587e6` (branch `r02-direct-http`, merged to `main`), then `6118ffb` (edge cases, §6.3) |
| Gate report | [`evidence/RETRIEVAL-GATES-2026-11-30-partial-3.md`](evidence/RETRIEVAL-GATES-2026-11-30-partial-3.md), at `6118ffb`, clean tree. The earlier reports, [`-partial.md`](evidence/RETRIEVAL-GATES-2026-11-30-partial.md) at `df8e669` and [`-partial-2.md`](evidence/RETRIEVAL-GATES-2026-11-30-partial-2.md) at `c1957da`, preceded the fixes in §6.3 |
| Host | The reference host of §1.1 (WSL2, Linux 5.15.167.4-microsoft-standard-WSL2, x86_64) |

### 6.1 What was built

- **Streaming capture.** `OutboundClient.stream_to` follows redirects under the same per-hop rules as `request`, then hands the final head and the decoded body, chunk by chunk, to a sink. Received bytes are bounded by `max_download_bytes` and charged to the invocation budget per chunk; decoded bytes are bounded by `max_expansion_bytes` and, once 1 MiB has been decoded, by the optional `max_expansion_ratio`. It asks for `gzip, deflate`, or `identity` when decoding is off, decodes whatever coding the response uses, and refuses `br`, stacked and invalid codings. A declared `Content-Length` that is not met, or a connection cut mid-body, fails as `incomplete`; a body without a length, ended by the connection closing, is complete. A failure after the head carries the head.
- **Plain HTTP for retrieval.** `NetworkPolicy.from_scope(scope, retrieval=True)` admits a listed public `http://` destination and connects it only to public addresses. `public_web` never admits plain HTTP. The configuration loader accepts a public `http` destination only in a network scope used by retrieval providers alone, as the schema note in `PROVIDER_CONFIG_SCHEMA.json` says. The client refuses to send a credential to a public plain-HTTP destination.
- **Request staging.** `RequestStaging` is the request's `ResourceAccess`: an owner-only directory under the system temporary directory, owner-only files hashed while written, a total bounded by `max_temp_bytes`, and removal of everything when the request's scope closes. A failed or canceled stage deletes its own file.
- **The provider.** `grenslan.retrieval.http`, implementation `direct-http`, family `retrieval`, capability `retrieval.http`, registered in `builtin_implementations()`. A fresh client per call. GET only, with `If-None-Match` and `If-Modified-Since` from the request and `Cache-Control: no-cache` for revalidation and independent fresh retrieval. 401, 403 and 429 fail with `unauthorized`, `access_restricted` and `rate_limited` (with `Retry-After`) and no original; a conditional 304 is `not_modified`; any other status is a capture of the body as served (superseded by §24 for Revision 21 and Revision 22). It refuses a `credential_ref` and an `endpoint` at load, `cache_only` and request profiles at call time, and a URL with userinfo before anything is sent. A retry is made only for a connection failure before any response.
- **The core call.** `grenslan.retrieval.invoke.retrieve` builds the execution context, contains provider exceptions, reports an overrun as timed out and tells the provider, and accepts a result only if it answers the requested URL, a completed result is complete, an unsuccessful one carries no original, and any original still matches its reported size and SHA-256 in this request's staging (`integrity_error` otherwise).
- **Runtime contract.** `RetrievalRequest`, `RetrievalResult` and `RetrievalProvider` entered `grenslan.providers.contract`, field for field as in `PROVIDER_INTERFACES.py`, with construction checks: an original requires a complete retrieval, and a not-modified result carries no original.

### 6.2 Commands and results

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` | 2081 passed, 0 skipped (lock, ruff, format and mypy clean), at `6118ffb` |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G02 --gate R-G12 --gate R-G13` | R-G02 PASS (5 tests), R-G12 PASS (59), R-G13 PASS (47) |

The provider-level SSRF, rebinding and redirect tests were also run against a policy temporarily changed to admit every address: 22 of the 28 failed. The six that still passed are the URL, port, listing and private-exception checks, which do not depend on address rules.

### 6.3 Findings while building

- **httpcore2 logs response headers at DEBUG.** Its transport trace records every response header, cookies included. The service logs at INFO, so nothing was recorded by default, but any operator who set a service-wide DEBUG level would have logged `Set-Cookie` values. `grenslan.network.client` now holds the `httpcore2` logger at INFO; an operator who sets that logger explicitly has chosen otherwise. This applies to every outbound client, not only retrieval (`test_transport_tracing_never_logs_headers`). The maintainer accepted this default for all outbound clients on 2026-11-30.
- **Found by the whole-branch review, and fixed with tests that failed first.**
  - A gzip or deflate body with more input after the end of its stream, in the same chunk, was cut short and reported complete. Every gzip member is now decoded (RFC 1952), and other data after an encoded stream is refused as an encoding failure (`test_every_gzip_member_is_decoded`, `test_data_after_the_encoded_stream_is_refused`).
  - Repeated `Content-Encoding` header lines were read only from the first; they are now one list, so a stacked coding is refused however it is sent (`test_repeated_content_encoding_lines_are_one_list`).
  - An exhausted download allowance raised an error from the core call; it is now a `resource_limit` answer before the provider runs (`test_an_exhausted_allowance_is_a_resource_limit`).
  - A staging write error, such as a full temporary file system, escaped the provider; it is now `resource_limit` or `retrieval_failed` (`test_a_full_disk_is_a_resource_limit`).
  - No failure path leaks a descriptor (`test_failures_leak_no_descriptor`).
- **Edge cases from the same review**, each with a test that failed first (`6118ffb`):
  - A zlib-wrapped `deflate` body whose first chunk was a single byte was taken for raw deflate and failed; the wrapper check now waits for two bytes.
  - The `httpcore2` logger is held at INFO only when it has no level of its own, so a level an operator set before `grenslan.network.client` loads is kept.
  - A redirect's body is read only up to 64 KiB (`REDIRECT_BODY_BYTES`) and then abandoned, so a hostile redirect cannot spend the download budget or limit.
  - A redirect to a destination the scope forbids is reported as `retrieval_failed`, with the redirect's status, URL and history, rather than as the consumer's `invalid_request`. Nothing is sent to the forbidden destination, as before. A destination denied directly is still `invalid_request`.
  - An answer with no stored body (a 204 or 304) records no content coding.
  - Staging writes run in a worker thread, and the core deletes what a refused or unverifiable answer staged, freeing its share of `max_temp_bytes`.
- **A malformed URL raised out of the policy.** `parse_origin` let `ValueError` from `urlsplit` escape (for example `https://[::1/`), despite its documented `DestinationDenied`. It now denies the URL as malformed; search and discovery callers see a denial too (`test_malformed_url_is_denied_before_lookup`).

### 6.4 Scope and what is not yet shown

- The evidence is at the provider and core-call level. No public tool exposes retrieval yet: `web_open` and the end-to-end part of R-G04 are R08, and resource publication of originals is R07. Until then originals are request-local.
- Cache status and `cache_only` retrieval are R05. The resolver of AD-434 is recorded in §7.
- The provider sends no outbound credentials, by the maintainer's decision; the credential rules are evidenced at the client level.
- **G16. The direct provider trusts only the system store.** A listed internal HTTPS source signed by a private CA fails as a TLS error, because no private CA can be configured for a retrieval destination. The service's other private-CA paths are unchanged, so T-429's status is not changed here. Closes in: a maintainer decision on how retrieval destinations name an approved CA. The maintainer is looking into whether internal sources can instead carry publicly trusted certificates from Let's Encrypt (for example through the DNS-01 challenge, which needs a public DNS name but no inbound access); such a source already verifies against the system store. A source that keeps a private CA still needs the decision. Noted 2026-11-30.


## 7. R03: service-wide resolver (AD-434) and confined browser worker

§7.1 to §7.4 record the resolver; §7.5 to §7.10 the confined browser worker and the browser part of R-G25.

| Attribute | Value |
|---|---|
| Commits | `f8ea609`..`eef7ac2` (branch `r03-1-resolver`) |
| Gate report | [`evidence/RETRIEVAL-GATES-2026-11-30-partial-5.md`](evidence/RETRIEVAL-GATES-2026-11-30-partial-5.md), at `eef7ac2`, clean tree. The earlier [`-partial-4.md`](evidence/RETRIEVAL-GATES-2026-11-30-partial-4.md), at `d9293bd`, preceded the fixes in §7.3 |
| Dependency | dnspython 2.9.2 (ISC), selected by the maintainer on 2026-11-29 (§3.8). Advisory review on 2026-11-29 recorded in `DEPENDENCIES.md`: the three known advisories are fixed in or before 2.9.2 |
| Host | The reference host of §1.1 (WSL2, Linux 5.15.167.4-microsoft-standard-WSL2, x86_64) |

### 7.1 What was built

- **Configuration.** An optional `resolver` section in the service configuration (SERVICE-CONFIGURATION.md §3, decision D9). Without it, the system resolver is used. It names an optional DoT or DoH default, domain routes (DoT, DoH, or plain DNS to a non-public address only), an optional hosts file (default `/etc/hosts`), and operator-stated lookup and cache limits. Servers are IP literals with an optional TLS identity, so no lookup precedes the resolver. A change needs a restart, and `check-config` reads the resolver's CA bundles and hosts file.
- **The resolver** (`grenslan.network.resolver`). The hosts file is answered first. Each other name goes to the route whose domain is its longest whole-label suffix, else to the default, else (with no default) to the system resolver as an absolute name, so the search list cannot expand it. An alias chain is followed only while it stays in the queried name's route; a name in another route is looked up afresh there. A failure is unresolved, with no fallback. Its message and log name the route and the cause (`connect`, `tls`, `timeout` or `protocol`), never the name. Positive answers are cached for the smaller of their TTL and `max_ttl_seconds`, in at most `max_entries` names.
- **Transports** (`grenslan.network.dns_transports`). DoT over `PolicyBackend` and DoH over `OutboundClient`, each with a network scope of one destination and a resolver that knows only the server's identity. DoT keeps one connection open (RFC 7858 §3.4) and retries once on a new connection when a reused one has closed. DoH follows no redirects and accepts at most 65,535 bytes. Plain DNS falls back to TCP on truncation.
- **Every outbound path.** The resolver is a required argument of `OutboundClient`, `EgressProxy`, `BundledSearxng`, the discovery fetcher, the direct retrieval provider and `InstanceSettings`. The service opens it before its providers start and closes it after they stop. `grenslan tracker-rules update` uses the service configuration's resolver, or the system resolver when no service file exists, as in the offline preparation workflow (`docker/README.md`).

### 7.2 Commands and results

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` | 2211 passed, 0 skipped (lock, ruff, format and mypy clean), at `eef7ac2` |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G25` | R-G25 PASS (17 tests), at `eef7ac2`, clean tree |

The gate tests run in a private network namespace with DoT, DoH and plain-DNS fixtures that record every name they are asked. A plain-DNS sentinel at 127.0.0.1:53 stands in for the system resolver, and every name passed to `getaddrinfo` is counted. Each assertion is made through the direct client and through a CONNECT on the egress proxy that bundled SearXNG uses. The sentinel was never contacted, and `getaddrinfo` was never given a name. Before the gate tests were registered, they were run against three deliberate faults:
- the resolver replaced by the system resolver: 13 of 17 failed;
- the alias route boundary removed: the chain test failed;
- TLS failures classified as connection failures: the identity tests failed.

**Correction, 2026-11-30.** The sentinel at 127.0.0.1:53 was not a valid stand-in for the system resolver on this host. glibc sends system lookups to the nameservers that `/etc/resolv.conf` names, here `8.8.8.8` and `1.1.1.1`, so the sentinel would not have received a system lookup even if one had been made, and "the sentinel was never contacted" showed nothing. The R-G25 result above therefore rested on the `getaddrinfo` count alone, which does hold. The R-G25 labs now run a logging stand-in at each nameserver `resolv.conf` names, inside the lab's namespace, assert that the stand-ins were asked nothing, and show with a positive control that a system lookup does reach them (`test_a_system_lookup_reaches_the_stand_ins`). Lab server addresses are chosen clear of those nameservers; a clash with an origin address is reported BLOCKED. The rerun with these labs is recorded in §7.7. The result above is kept as it was recorded.

### 7.3 Findings from the whole-branch review

Each was fixed with a test that failed first (`eef7ac2`):
- A name with an empty label, such as `localhost..`, was accepted after one trailing dot was stripped, then failed the hosts lookup with an exception that escaped the resolver and stopped the egress proxy. Routing, the hosts step and the cache key now all use the text of the parsed DNS name, and such a name is unresolved (`test_names_with_empty_labels_are_unresolved`, `test_a_name_with_an_empty_label_is_refused_and_the_proxy_keeps_serving`). A name written with other label separators now routes as it is queried (`test_a_name_is_routed_as_it_is_queried`).
- A route whose domain was `default`, `system` or `hosts` was confused with the resolver's own labels for those steps, so its names reached the default or system resolver. Those steps now have labels no domain can equal (`test_a_route_named_like_an_internal_label_is_still_its_own_route`).
- An alias that the route's server named without its addresses ended the lookup empty. The target is now looked up as a new step in the same route (`test_same_route_cname_ending_without_addresses_starts_a_new_step`).

### 7.4 Scope and what is not yet shown

- The hosts-file step, single-label plain routes and the system path for unrouted names without a default are shown by unit tests with in-memory transports (`tests/unit/network/test_resolver.py`), not in the namespace gate.
- **R-G25 is reported PASS by the gate tooling, but covers only two of its three paths.** The browser worker portion runs once the worker exists (the R03 worker boundary, then R04). T-504 to T-507 are therefore partial, not verified.
  - *2026-11-30:* the browser worker portion now runs, and R-G25 passes on all three paths (§7.7). T-504 to T-507 remain partial: the browser provider (R04) and the inference endpoints (PRP-005) add outbound paths that the resolver must also govern.
- DNSSEC validation is out of scope by the maintainer's decision.
- The answer cache is shared by all consumers. That gives the same timing signal as a caching host resolver, and `max_entries: 0` removes it (SERVICE-CONFIGURATION.md D9).

### 7.5 Confined browser worker: what was built

| Attribute | Value |
|---|---|
| Commits | `792a0c3`..`12ee9be` (branch `r03-2-browser-worker`, from `5ab23a3`) |
| Gate reports | [`evidence/RETRIEVAL-GATES-2026-12-01-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-01-partial-2.md) (R-G14, R-G15, R-G25) and [`evidence/FOUNDATION-GATES-2026-12-01-partial.md`](evidence/FOUNDATION-GATES-2026-12-01-partial.md) (F-G17), both at `12ee9be`, clean tree. Each replaces the report of the earlier run at `c906d64` (retrieval) and `773bf3c` (F-G17), which preceded the changes of §7.10 |
| Host | The reference host of §1.1 (WSL2, Linux 5.15.167.4-microsoft-standard-WSL2, x86_64, Docker Engine 29.8.2). No AppArmor in this kernel |
| Browser | Playwright for Python 1.65.2 and Chrome Headless Shell 159.0.8154.6 (§5.2), in the test image only (below) |

- **Shared launcher.** The SearXNG launcher moved from `grenslan.searxng.confine` to `grenslan.workers.confine`, unchanged for SearXNG, and gained what workers need: one inbound control channel (an owner-only Unix socket relayed only to one port inside the namespaces), `--rlimit-data`, standard input passed to the command, `--private-root`, and `--tmpfs PATH:SIZE` for sized in-memory directories inside the private root. FOUNDATION-VALIDATION's rows keep the module name that ran then. The disposable §5 spike scripts still import `grenslan.searxng.confine`; they ran at their recorded commits and are not maintained against the move.
- **Private root and PID namespace.** With `--private-root` the launcher enters new user, network, mount and PID namespaces in one `unshare` (`CLONE_NEWUSER | CLONE_NEWNET | CLONE_NEWNS | CLONE_NEWPID`, `0x70020000`) and forks the namespace's init as PID 1. The init has the kernel kill it when the launcher dies (`PR_SET_PDEATHSIG`), and also checks a pipe from the launcher so that a launcher which died before the request is noticed. It builds a tmpfs root holding only the host's `/bin`, `/sbin` and `/lib*` (read-only), the `/etc` allowlist (`ld.so.cache`, `fonts`, `passwd`, `group`, `nsswitch.conf`, `localtime`), the bound paths (a read-only bind is read-only all the way down: every mount beneath it is remounted read-only too, keeping its own locked flags), the `--tmpfs` mounts (owner-only, `nosuid`, `nodev`, `noexec`, each capped at its size), private `/tmp` and `/dev/shm`, four `/dev` nodes and a fresh procfs, and enters it with `pivot_root(".", ".")` followed by `umount2(".", MNT_DETACH)`, leaving no old-root directory. The fresh procfs lists only the namespace's processes. Docker's `/proc` masks (moby `oci/defaults.go`, `MaskedPaths` and `ReadonlyPaths`) are applied again inside it: `/dev/null` is bound over each masked file, a read-only tmpfs mounted over each masked directory, and each read-only path bound onto itself and remounted read-only. Any failed step exits with status 70 before the command runs.
- **Seccomp.** `docker/seccomp.py` adds to Docker's default the exact `unshare(CLONE_NEWUSER | CLONE_NEWNET | CLONE_NEWNS | CLONE_NEWPID)` rule, unconditional `mount`, `umount2` and `pivot_root` (pointer arguments cannot be filtered; the kernel refuses them outside a user namespace the process created), and Chromium's five sandbox rules of §5.3. A `no-browser-sandbox` variant, Docker's default plus only the launcher's rules, is generated at run time for the fail-closed test and never deployed. On s390 and s390x the `clone` flags are argument 1, not 0, so the `clone` rules never match there and Chromium's sandbox fails closed; those architectures are untested.
- **Browser egress proxy** (`grenslan.network.browser_proxy`). One per worker, with the worker's own scope, tunnel limit and byte budget. It serves only processes in the worker's PID namespace: each accepted connection's peer (`SO_PEERCRED`) must have the namespace the worker recorded at start (`/proc/<pid>/ns/pid`); before that, and for any other peer, such as bundled SearXNG running as the same user, the connection is closed with no answer and no upstream connection, and the refusal is logged with the worker, the peer's PID and the reason. The byte budget counts both directions: bytes returned to the worker, and bytes sent upstream for it (request heads and bodies, tunnel and WebSocket uploads). It is checked before every upstream connection; a plain-HTTP request whose head and `Content-Length` body would not fit is refused with 403 before any connection; a tunnel closes as soon as either direction spends the budget, with `the byte budget is exhausted` logged. `CONNECT` is admitted only where https or http is allowed for the target; the tunnel's first bytes decide its real scheme (a TLS ClientHello as https, a WebSocket upgrade as http, anything else refused before any upstream connection). An upgrade must name the `CONNECT` authority in `Host`, may carry no bytes after its head, and is relayed only if the upstream answers 101. Absolute-form `http://` is forwarded only to listed plain-HTTP destinations, one request per client connection. Every upstream connection goes through `PolicyBackend` and the service resolver.
- **The worker** (`grenslan.browser.worker`). Playwright's `launchServer()` inside the confinement with `chromiumSandbox: true`; launch options, including the random WebSocket path, on standard input; Playwright connects with `ws+unix://<control.sock>:<path>`, so no TCP listener exists outside the namespaces (G15). Since Revision 31 (AD-437, §34) the Playwright client runs in a controller host inside the confinement, which connects to the server over loopback there, and `control.sock` carries only the bounded protocol between the host and the service. A per-worker NSS store to which the configured anchors are added (Chromium also trusts its built-in roots, §7.9), `--proxy-bypass-list=<-loopback>`, no local resolution, `RLIMIT_DATA` and `--js-flags=--max-old-space-size`. The worker's `home/`, `tmp/` and `downloads/` are `--tmpfs` mounts inside the confinement, sharing `WorkerSettings.local_data_bytes` (default 256 MiB: half for `tmp/`, which holds Playwright's profile with its IndexedDB, Cache Storage and blob files, a quarter each for `home/` and `downloads/`), so nothing a page stores or downloads reaches the service's disk, and a write past a cap fails with `ENOSPC`. Only the NSS store, built outside, is bound into `home/`, read-write, because Chromium rejects the configured anchors when its NSS store is read-only (the permitted page then fails with `net::ERR_CERT_AUTHORITY_INVALID`); no page API writes to it. The sockets stay on the bound worker directory. Start fails closed: launcher status 70, a launch error, a step that does not finish within what is left of the startup timeout (the trust store's `certutil` runs, which are killed, and Playwright's client start are bounded too), or no sandboxed renderer (the §5.4 filter count and PID namespace depth, read from `/proc`) within the startup timeout raises `BrowserWorkerUnavailable`; there is no unsandboxed fallback.
- **Stop.** The worker signals the launcher's process group, which holds the namespace's init; `SIGKILL` to the init ends every process in the PID namespace, including any that started a process group or session of its own. As defense in depth it also signals Chromium's own process group, because Playwright starts Chromium detached in a group of its own. The launcher's group is signaled only while the launcher is still unreaped, so its ID cannot have been reused; once it has exited, the init died with it (`PR_SET_PDEATHSIG`) and the kernel ended the namespace. The browser's group is signaled only while one of its running members is in the worker's PID namespace, the only proof of ownership a process outside cannot fake; a command line can be. When start ended before the namespace and the browser's group were recorded, they are looked up by the launcher's PID, and only while the launcher is unreaped, because a reaped launcher's PID may already belong to another worker's launcher. A reused group ID is therefore never signaled, even when the process now holding it looks like a worker. The worker then waits until the namespace is empty, stops the proxy and removes its directory. The §5 spikes had no PID namespace, which is why §5.1 stops them through the launcher's process group alone.
- **Test image.** `docker/Dockerfile.browser-test` layers Playwright, the headless shell (executable SHA-256 checked at build), Chromium's Debian libraries and the test packages onto the gate image. It must not be published (G11). Playwright stays the optional extra `browser` until G11 is resolved (DEPENDENCIES.md). G11 was resolved by §39: Playwright is a base dependency and the release image installs Debian's `chromium-headless-shell`.

### 7.6 Spikes B6 and B7

Run in the §5 spike image (`sha256:8f27ba2cb7cb…`) at `792a0c3`, under the §5 container flags; B7 adds `--tmpfs /run` for its `/run/secrets` decoy.

| Spike | Result |
|---|---|
| B6: control channel (`control_spike.py`) | Playwright connects with `ws+unix://<control.sock>:<path>` in 0.03 s, with no TCP hop, loads a page and finds the renderer sandboxed; the WebSocket path is in no command line; a wrong path is refused with `400 Bad Request`; clean after stop |
| B7: private root (`private_root_spike.py`, profile `private-root.json`) | Under user, network and mount namespaces and `pivot_root`, the root holds only `bin dev etc lib lib64 opt proc sbin tmp usr`. The `/run/secrets` decoy, a Docker-socket stand-in, another worker's control socket, `/etc/shadow`, `/etc/hosts`, `/sys`, `/home` and `/root` are absent (`ENOENT`); `/usr` and `/` refuse writes (`EROFS`). The browser launches sandboxed (renderer with three filters, two PID namespaces deeper), loads a page through the proxy and leaves nothing behind. Under the §5 candidate profile, which lacks the private-root rules, the launcher cannot create its namespaces and exits with status 70 |
| B7 `/etc` minimization | The browser launches sandboxed and loads the page with any one of the six allowlist entries removed, and with an empty `/etc`. The allowlist keeps the six for name service, fonts and time zone behavior that the fixture page does not exercise |

B7 found two things the worker design then changed:
- A fresh procfs could not be mounted from a mount namespace alone (`EPERM`), so the spike bound the container's `/proc`. Through that bind other processes' `/proc/<pid>/environ` and `root` were refused (`EACCES`), but their `/proc/<pid>/cmdline` was readable, so a compromised browser process could read the command lines of other processes in the container. The worker now has a PID namespace of its own, whose init mounts a fresh procfs listing only the worker's own processes, with Docker's masks applied again (§7.5). `test_worker_view_has_no_outside_processes`, `test_outside_processes_roots_are_unreachable_through_proc` and `test_private_proc_masks_the_paths_docker_masks` show it. Secrets are never passed in command lines in any case.
- The worker directory must be bound after the private `/tmp` tmpfs is mounted, or the tmpfs hides it.

### 7.7 Commands and results

All on the host of §7.5. The retrieval gates and F-G17 ran at `12ee9be`, on a clean tree; `scripts/check.sh` ran with these records uncommitted.

| Command | Result |
|---|---|
| `scripts/browser-gates.sh` | Builds `grenslan:gate` (`sha256:8ac6abee38e8…`) and the test image `grenslan:browser-test` (`sha256:faf9131e0f957b7f71bd7e6d982b129fb15399b7706fabce96fd3599e26700cf`). Run 1, under `docker/seccomp.json` (`sha256:92879e126996…`) with `--network none --read-only --cap-drop ALL --security-opt no-new-privileges --user 10001:10001`, small `/tmp`, `/dev/shm` and `/run` tmpfs mounts and nothing else: 161 passed, 1 skipped (the fail-closed test, which runs only in run 2), in 325 s. Run 2, the same flags under the generated `no-browser-sandbox` variant (`sha256:20049527bccd…`): `test_without_the_sandbox_rules_the_worker_fails_closed` passed. Both runs merged with a host run into the gate report: **R-G14 PASS (72 tests), R-G15 PASS (69), R-G25 PASS (23)**, exit 0. Two earlier runs, at `ab02dbb` and `b2589a9`, reported R-G15 FAIL and were not kept: first three new tests failed only under the container's confinement (a `noexec` `/tmp` for a `certutil` stand-in, the seccomp profile's single admitted `unshare` flag set, and a file control placed in the worker's now in-memory `tmp/`), fixed in `b2589a9`; then one negative listed for R-G15 was marked only for R-G14, fixed in `12ee9be` |
| `scripts/gate-evidence.sh --milestone foundation --gate F-G17` | **F-G17 PASS** (45 tests and the container smoke test against `grenslan:gate`), with the launcher's `--tmpfs` option and read-only submounts |
| `python3 docker/apparmor.py --check`, `apparmor_parser -Q -K` | Current; compiles (§7.8) |
| `scripts/check.sh --run-slow` | 2347 passed, 47 skipped (lock, ruff, format, mypy and the AppArmor `--check` clean). The 47 skips are the browser tests, which need the browser runtime and run only in the test image (`scripts/browser-gates.sh`, above) |

The `/run` tmpfs (`mode=1777`) gives the tests a writable `HOME` and decoy files outside `/tmp` and `/dev/shm`, which the worker's private root replaces; decoys under `/tmp` would be hidden by the private `/tmp` alone and prove nothing. It adds no privilege or capability. The test image adds `iproute2` for the network-namespace fixtures.

What the gates show, through a real sandboxed Chromium in the worker:
- **R-G14.** Script, iframe, image, stylesheet, prefetch, `fetch`, XHR, WebSocket and redirect requests to a forbidden destination are each refused by the worker's proxy under their own name, and an IP-literal `fetch` too; the forbidden sentinel is never contacted; the permitted page loads and runs its script. Raw TCP, UDP, DNS and QUIC sockets from inside the worker's namespaces are unreachable, with a positive control: the same probe run outside the confinement reaches the sentinel by UDP and TCP (`test_raw_sockets_from_the_confined_namespace_are_unreachable`). That test, not the WebRTC one, is the evidence that UDP and STUN are denied at the kernel; `test_webrtc_gathers_no_candidates_to_the_sentinel` checks the browser's behavior only. Plain HTTP, WebSocket and per-worker scopes are as in §5.5, now with end-to-end WebSocket fixtures.
- **R-G15.** The renderer is sandboxed and no process carries `--no-sandbox`; without the sandbox rules the worker fails closed, and the failure names the sandbox self-test, so the launcher itself started. A page cannot read local files. The browser's view holds no `/run` secrets, no Docker-socket stand-in and no other worker's or the service's sockets; internal service ports are unreachable from the page and from the namespace. The worker sees no outside process, its `/proc` carries Docker's masks, the container runs with no capabilities and `NoNewPrivs`, the data-segment limit and heap flag reach the browser, and a stop ends every process, including one that left its process group.
- **R-G25.** All three paths, now including the browser worker: names resolve only at the secure default, a routed name reaches only its route and fails closed when the route is down, a private answer is refused unless the scope allows it, a DoT default whose certificate does not carry the configured server name fails the navigation with a `tls` failure logged and nothing asked of any resolver (`test_browser_resolver_identity_failure_fails_the_navigation`, whose positive control loads the same page through the resolver expecting the certificate's name), and the browser resolves nothing itself. The identity test fails when the configured name is set to the certificate's own name, so it depends on the identity check. The stand-ins for the system resolver's nameservers, and the plain-DNS sentinel, received nothing, and the positive control shows a system lookup reaches the stand-ins (§7.2, correction).

### 7.8 AppArmor profile

The profile of proposal 6 (§5.9) is shipped next to the seccomp profile, as `docker/grenslan.apparmor`, rather than in a `docker/apparmor/` directory. `docker/apparmor.py` renders it from `docker/apparmor-template.go`, moby/profiles `apparmor/template.go` at `apparmor/v0.2.2` vendored unchanged and refused if its SHA-256 is not `cce1c730656ad73cb04b19bf25caa2351732a00e04a06eeaf3010105e1ba6a57`. As in §5.7 it names the profile `grenslan`, declares `abi <abi/4.0>,` and adds `userns,`. It also replaces the template's `deny mount,`, which would override any allow rule, with rules for exactly the mounts the launcher makes for a private root, derived from its `mount(2)` calls:

| Rule | Launcher call |
|---|---|
| `mount options=(rprivate) -> /,` | make the namespace's mounts private |
| `mount fstype=tmpfs options=(rw, nosuid, nodev) tmpfs,` | the new root, `/tmp` and `/dev/shm` |
| `mount fstype=tmpfs options=(rw, nosuid, nodev, noexec) tmpfs,` | the sized `--tmpfs` mounts (a browser worker's `home/`, `tmp/` and `downloads/`) |
| `mount fstype=tmpfs options=(ro, nosuid, nodev, noexec) tmpfs,` | the `/proc` directories Docker masks |
| `mount fstype=proc options=(rw, nosuid, nodev, noexec) proc,` | the fresh procfs |
| `mount options=(rw, rbind),` | bound paths, and the `/proc` paths Docker makes read-only, bound onto themselves |
| `mount options=(rw, bind),` | `/dev/null` over the `/proc` files Docker masks, and the four `/dev` nodes |
| `mount options=(ro, remount, bind) options in (nosuid, nodev, noexec, noatime, nodiratime, relatime),` | read-only remounts of a bound path and of every mount beneath it, each repeating its own locked flags |
| `pivot_root,` | entering the new root; the template's `umount,` already allows detaching the old one |

`python3 docker/apparmor.py --check` runs in `scripts/check.sh`, and `tests/unit/packaging/test_apparmor_profile.py` checks the template hash and the exact rule set. `apparmor_parser` 4.1.0 (Debian `apparmor` 4.1.0-1, installed in a throwaway `debian:trixie` container, image `sha256:28c78786d96a…`, not added to the repository) compiles the profile with `-Q -K` (exit 0), and refuses a control copy with an invalid `pivot_root` conditional (exit 1). This host has no AppArmor, so the profile has not been loaded or enforced: whether its mount rules match the launcher's calls as the kernel mediates them, and whether it lets SearXNG, the worker and Chromium's sandbox create their namespaces under Ubuntu 23.10 and later, remain **unverified**.

### 7.9 Residual risks and what is not shown

- **G14.** Chromium's GPU and network-service processes are not inside Chromium's own sandbox (its Linux design). They share the browser process's user, network, mount and PID namespaces and its private root, and rely on those and on the container's seccomp filter. A compromise of either process is contained by the worker's confinement, not by Chromium's.
- **Fresh procfs on other kernels.** Mounting a fresh procfs from inside the container requires that the kernel find it no more revealing than the `/proc` the container already has (`mount_too_revealing`). Docker's own masks over `/proc` can make a stock kernel refuse it. On the validation host (WSL2 5.15.167.4) it succeeds; elsewhere it is **unverified**. Where it is refused, the launcher exits with status 70 and the worker fails closed.
- **AppArmor** is shipped and unverified (§7.8).
- **Wider seccomp surface.** `mount`, `umount2`, `pivot_root` and `chroot`, and the namespace flag combinations of §7.5, are allowed to every process in the container, not only workers (`docker/seccomp.py`).
- **Per-worker memory.** `RLIMIT_DATA` bounds each process, not a worker; G13 stays open.
- **Distribution.** The browser exists only in the never-published test image, and Playwright stays the optional extra `browser`, until the redistribution review (G11) is resolved. G10 stays open with it. Both were closed by §39.
- **Built-in roots.** Chrome Headless Shell 159 carries the Chrome Root Store: its executable embeds the root store data (`chrome_root_store`) and public roots such as ISRG Root X1. On Linux, Chromium verifies a certificate against those roots and against the anchors in its NSS store, so the configured anchors add trust and do not restrict it: a destination the scope admits that presents a publicly trusted certificate is accepted even when no configured anchor issued it. Grenslan's own client differs: with a configured CA bundle it trusts only that bundle (`outbound_ssl_context`). The scope, not the trust store, limits where the browser can connect. This was established from the executable and Chromium's documented behavior, not shown with a public certificate, because the test container has no network. Whether the browser must be limited to the configured anchors is **open** for the maintainer.
- **Tunnel classification.** A tunnel whose first two bytes are a TLS handshake record header (`0x16 0x03`) is classified as https and relayed from then on. A client can follow those two bytes with plaintext to a `host:port` that the scope admits only for https; the proxy does not parse the ClientHello. It still reaches only an admitted destination and port, through `PolicyBackend`.
- **Egress peer check.** The peer's PID is read with `SO_PEERCRED` when the proxy accepts the connection and its namespace from `/proc/<pid>/ns/pid` just after. A process outside the worker that connects and exits, and whose PID the kernel gives in that instant to a new process inside the worker's namespace, would be admitted. A pidfd for the peer (`SO_PEERPIDFD`, Linux 6.5) would close that window; the validation host's kernel (5.15) does not have it.
- **Local data in memory.** The worker's `home/`, `tmp/` and `downloads/` tmpfs mounts are charged to the container's memory, not its disk, so `local_data_bytes` adds to each worker's memory use; per-worker memory is G13 (above). A browser-group member in a deeper PID namespace (a sandboxed renderer) does not count as proof that a group is the worker's; such a process ends with the worker's PID namespace when the init dies.
- **Scope.** This is the R03 worker boundary. No public tool drives the browser yet: the browser provider is R04 and browser sessions are R05.

### 7.10 Hardening of the worker boundary

Made after the first gate run (`c906d64`), each with a test that failed first unless stated; the gates of §7.7 ran afterwards. The maintainer decided on 2026-11-30 the egress peer check (B), sized tmpfs mounts for page data (C) and counting bytes in both directions (D).

| Change | Tests |
|---|---|
| A. `stop()` signals the launcher's group only while the launcher is unreaped, and the browser's group only while a running member is in the worker's PID namespace. Neither is looked up by the launcher's PID once the launcher has been reaped. A command line is not taken as proof of ownership. | `test_stop_never_signals_a_reaped_launcher_s_reused_pid`, `test_stop_after_a_failed_start_never_looks_up_a_reaped_launcher_s_reused_pid`, `test_stop_never_signals_a_browser_group_outside_the_worker_s_pid_namespace`, and the positive control `test_stop_signals_a_browser_group_inside_the_worker_s_pid_namespace` |
| B. The browser egress proxy serves only peers in the worker's PID namespace (`SO_PEERCRED`), closing any other connection with no answer and logging the peer's PID. Counted under R-G15, whose criterion covers what the worker shares with other processes, including bundled SearXNG. | `test_a_client_outside_the_worker_s_pid_namespace_is_refused_without_contact`; in the container, `test_a_process_outside_the_worker_cannot_use_its_egress_socket` |
| C. `home/`, `tmp/` and `downloads/` are sized `noexec` tmpfs mounts (`--tmpfs`, `local_data_bytes`). The NSS store is bound read-write: with a read-only bind every permitted page failed with `ERR_CERT_AUTHORITY_INVALID`. | `test_a_sized_tmpfs_stops_writes_at_its_cap_and_leaves_the_bound_directory_unchanged`, `test_a_sized_tmpfs_is_not_executable`, `test_a_malformed_tmpfs_option_is_refused`; in the container, `test_page_data_stays_in_the_worker_s_sized_memory_directories` (64 MiB in IndexedDB and a 32 MiB download against a 32 MiB cap: the download fails, the worker directory grows by at most 64 KiB, the worker still loads a page). **Amended for `downloads/` by maintainer decision of 2026-12-06 (browser downloads, R06.3):** `downloads/` is not a tmpfs of the worker. It is an owner-only (0700) directory on disk under the worker's directory, bound with `--bind-rw-noexec` (read-write, `noexec`, `nosuid`, `nodev`, not recursive; the remount repeats the source's locked atime flags, and a refused remount fails the confinement closed with status 70), deleted with the worker's directory. Downloaded files therefore reach the storage behind the service's temporary directory (`TMPDIR`, else `/tmp`), transiently: the host's disk when that directory is disk-backed, memory when it is a tmpfs such as the reference container's `/tmp` (`SERVICE-CONFIGURATION.md` 7c-1). `local_data_bytes` covers `home/` and `tmp/` only (half each). The AppArmor profile gains `mount options=(rw, remount, bind, nosuid, nodev, noexec) options in (noatime, nodiratime, relatime),` (compiled with `apparmor_parser` 4.1.0 `-Q -K`, not enforced). Tests: `test_bind_rw_noexec_remounts_without_exec`, `test_a_refused_noexec_remount_fails_closed`, `test_a_noexec_bind_is_written_through_to_disk_and_is_not_executable`, `test_downloads_is_an_owner_only_noexec_bind`; in the container, `test_page_data_stays_in_the_worker_s_sized_memory_directories` expects an 8 MiB page-generated download to complete into `downloads/` alone. A page-generated (`blob:`) download passes through Chromium's blob storage in the memory-backed `tmp/`: with `local_data_bytes` of 32 MiB a 32 MiB blob download is canceled with nothing written to `downloads/`, and with the default 256 MiB it completes, so such downloads stay bounded by `tmp/`'s cap |
| D. The byte budget counts bytes sent upstream as well as returned, is checked before each upstream connection, refuses an oversized plain-HTTP request with 403 and closes a tunnel when either direction spends it. | `test_an_upload_beyond_the_byte_budget_is_cut_off_and_logged`, `test_a_plain_http_request_body_beyond_the_byte_budget_is_refused`, `test_a_tunnel_admitted_before_the_budget_ran_out_opens_no_upstream_connection`; `test_declined_upgrade_body_is_streamed_within_the_budget` now counts the upgrade request in the 1,000 bytes |
| E. Every mount beneath a `--bind-ro` path is remounted read-only, keeping its own locked flags. | `test_a_submount_of_a_read_only_bind_is_read_only_too`, which also fails with the submount remount removed |
| Building the trust store and starting Playwright's client are bounded by the startup timeout; a hung `certutil` is killed. | `test_a_hanging_certutil_fails_the_start_within_the_startup_timeout`, `test_a_hanging_playwright_start_fails_within_the_remaining_time` |
| Proxy cases without a defect, which passed when added: a WebSocket upgrade split across writes, a client dribbling bytes past the classification deadline, a `CONNECT` head arriving with the first tunnel bytes. | `test_websocket_upgrade_split_across_writes_is_classified_once`, `test_a_dribbling_client_is_refused_within_the_idle_timeout_without_upstream`, `test_connect_head_and_first_tunnel_bytes_in_one_write_are_both_handled` |

With the downloads directory in memory, `test_download_beyond_the_byte_budget_is_canceled`'s check that no file is left in the outer `downloads/` always holds; its evidence is the canceled download and the logged refusal. Since the 2026-12-06 amendment of decision C, `downloads/` is on disk, so that check now also shows that the canceled download left no file behind.

## 8. R04: the browser provider

### 8.1 What was built

| Part | Module | Role |
|---|---|---|
| Profiles | `src/grenslan/browser/profiles.py` | Operator-configured fixed and randomized-approved browser profiles; the user-agent and identity rules (§8.3). Unsupported profile options are rejected at configuration load by the schema (`additionalProperties: false`), at the profile's location, and a profile's `timezone` must be a known IANA zone when time zone data is available |
| Engine | `src/grenslan/browser/engine.py` | `chromium`: launches one confined worker (§7.5) per session and reports a lost worker |
| Controller | `src/grenslan/browser/controller.py` | `playwright`: drives one Playwright context per worker with the session's profile and reads the page identity |
| Provider | `src/grenslan/browser/provider.py` | Registered as implementation `browser`: session creation and close, the startup probe, session expiry and interruption |
| Manifest | `src/grenslan/browser/browser.manifest.json` | Pins `playwright` 1.65.2 and the headless shell binary with its SHA-256 digest |

The modules import without Playwright installed; `playwright` and `grenslan.browser.worker` are imported inside functions.

### 8.2 Sessions and workers

Every session has its own confined worker, its own Playwright context, its own egress proxy and its own byte budget (PC-030). Two sessions never share any of them, so cookies, storage and cache do not cross sessions. A session whose worker is lost or whose lifetime expires ends as interrupted or expired and is never relaunched. The session handle the provider returns is an unguessable random token; it is not authorization. `close_session` does no per-namespace authorization in the provider: the core does, which arrives with R05. Ending a session detaches its context and then terminates its worker, even if the detach is interrupted. A context close is given the worker's close bound (`CLOSE_SECONDS`, 5 s) and is then abandoned, so a wedged browser cannot hold a close, an expiry or a slot. A shutdown cut off at its deadline leaves the session endings running and still stops every worker through the engine, and the engine finishes stopping its workers even when that stop is itself canceled. The provider offers session creation and close only; navigation, observation, interaction and screenshots are not implemented until R05 and R06.

### 8.3 User-agent and identity rules

A profile's `user_agent` must be the reduced Chromium form `Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) <HeadlessChrome|Chrome>/<major>.0.0.0 Safari/537.36` for the engine's own major version, or the engine's exact full-version user agent. The headless shell in the test image reports `HeadlessChrome/159.0.8154.6`, not a reduced version, so a profile without a `user_agent` uses that full-version string.

At startup the provider launches a probe worker and reads the identity of a real context. The page it reads is `https://identity.invalid/`, a fixed document that the browser itself serves to the probe page; no request leaves the browser (the registered-provider test asserts that the egress proxy logged no refusal during the probe). A page on `about:blank` is not a secure context, so `navigator.userAgentData` is hidden there. A profile is accepted only if:

- `navigator.userAgent` equals the expected user agent (the profile's, or the engine's own);
- `userAgentData.platform` is `Linux` and `mobile` is false;
- some brand carries the user agent's major version;
- a `HeadlessChrome` brand is present exactly when the user agent's product token is `HeadlessChrome`.

A profile that fails is rejected at startup, and the provider reports itself unavailable naming the profile. Client hints are never rewritten.

**Measured outcome.** Chromium 159.0.8154.6 does not make its `userAgentData` brands or `Sec-CH-UA` follow a `Chrome/<major>` user-agent override: `navigator.userAgent` and the `User-Agent` header follow, but the brands stay `HeadlessChrome;159`, `Not/A)Brand;8`, `Chromium;159`. A profile with a `Chrome/159.0.0.0` user agent is therefore rejected at startup (`the HeadlessChrome brand disagrees with the user agent's product token`), while a profile that restates the engine's own identity is accepted. In practice a profile's `user_agent` can only restate the engine's own identity. Locale, timezone, viewport, screen and device scale factor follow the profile; `Accept-Language` equals the profile locale exactly.

### 8.4 Trust anchors, limits and registration

- **Trust anchors.** Chromium's built-in public roots apply. Since Revision 16 an operator may approve private CAs for a browser provider through `browser.private_ca_ref` (PC-036, T-514): the provider reads the reference at startup and its workers trust those certificates in addition to the public roots. A reference that cannot be read as CA certificates leaves the provider unavailable, naming `/browser/private_ca_ref` (§13).
- **Limits.** The instance `max_temp_bytes` becomes the worker's `local_data_bytes`. `max_memory_bytes` is not enforced for browser workers until per-worker memory is built (G13). The worker keeps the approved `RLIMIT_DATA` of 2 GiB per process and the 512 MB JavaScript heap (§7.7).
- **Registration.** An enabled browser provider needs the `browser` extra and the pinned binary listed in the manifest (PROVIDER-REGISTRATION R1 and R3). Without them startup fails and names what is missing. The only platform is `linux-x86_64`. The browser binary is not distributed with Grenslan (G11); it exists only in `docker/Dockerfile.browser-test`, whose `local` stage runs the service with the browser on the operator's own machine (docker/README.md, "Local browser image") and whose `test` stage runs the browser gates. Since §39 the release image installs the browser and Playwright, and the manifest's binary is Debian's `chromium-headless-shell`.

### 8.5 Measurements

From `evidence/browser/provider-measurements.json` (not committed), in the test image `grenslan:browser-test` (`sha256:193c42efab60a328a80ad7c7b005d48c606467eb21ee1a5bad4493ba2297a64f`, browser 159.0.8154.6) on the validation host of §7.5, by `test_measure_session_startup_and_memory` in the `browser_provider or worker or isolation or egress or resolver` run of §8.6.

| | `create_session` wall time | summed VmRSS (launcher and every process in the worker's PID namespace, one `about:blank` page) |
|---|---|---|
| Five sequential sessions | 1.022, 0.992, 0.995, 0.999, 1.097 s | 572.6, 571.8, 575.1, 578.0, 575.4 MB (10 processes each) |
| Median / maximum | 1.00 s / 1.10 s | about 575 MB / 578 MB |

The probe's launch at startup took 1.06 s. Summed VmRSS counts shared pages (libraries, shared memory) once per process, so it overstates the memory a session adds; PSS would be nearer. The egress proxy runs in the service process and is not included.

### 8.6 Commands, results and gates

| Command | Result |
|---|---|
| `scripts/browser-gates.sh --gate=R-G05 --gate=R-G23 -k "browser_provider or worker or isolation or egress or resolver"` | In `grenslan:browser-test` under the worker confinement flags recorded in `evidence/browser/environment.json`: 112 passed, 1 skipped (the fail-closed test that the second run executes and passes), 326.6 s. The script always selects R-G14, R-G15 and R-G25, and `--gate` keeps only marked tests, so R-G05 and R-G23 must be named as shown |
| `uv run pytest -q` and `scripts/check.sh`, on `79b8d27` with only the documentation changes of this section uncommitted (later fixes are recorded in §8.8) | `uv run pytest -q`: 2495 passed, 60 skipped (the browser-marked tests skip on the host). `scripts/check.sh`: exit 0, 2495 passed, 60 skipped |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G05 --gate R-G14 --gate R-G15 --gate R-G23 --gate R-G25 --import-results evidence/browser/results.json --import-environment evidence/browser/environment.json --import-results evidence/browser/results-no-browser-sandbox.json --import-environment evidence/browser/environment-no-browser-sandbox.json` | `docs/implementation/evidence/RETRIEVAL-GATES-2026-12-01-partial-3.md` (the tool wrote it as `-partial.md`; it was renamed to continue the existing numbering): R-G05 PASS, R-G14 PASS, R-G15 PASS, **R-G23 NOT RUN**, R-G25 PASS. The report's `git_commit` is `79b8d27`, the commit the import ran on. The container run whose results it imports executed on an uncommitted working tree whose `src/` and `tests/integration/` equal those at `067656c` (they are unchanged between `067656c` and `79b8d27`), not on `79b8d27` itself |

**R-G05** passes with these tests and negatives: `test_fixed_profile_identity_is_consistent_across_navigations` (profile identity equal at the first navigation and after three more, as seen by the page and by the headers the fixture server recorded), `test_randomized_profile_stays_the_one_selected_for_the_session_lifetime`, `test_independent_sessions_share_no_cookies_storage_or_cache` (negative) and `test_probe_rejects_a_user_agent_that_chromium_does_not_present_consistently` (negative). That unsupported options are explicit is shown by unit tests, not by the container run: `test_describes_one_browser_session_capability_with_its_limitations` (`tests/unit/browser/test_provider.py`) checks that the provider's description lists the profile properties it supports, and `test_browser_profile_unsupported_option_is_rejected` (`tests/unit/config/test_provider_config.py`, marked R-G05) checks that a profile with an unsupported option, such as `geolocation`, is rejected at configuration load at that profile's location.

**R-G23** reports NOT RUN by design. The reference half is evidenced: `test_registered_provider_starts_sandboxed_chromium_via_registry` and `test_registered_provider_session_cannot_reach_a_forbidden_destination` (negative) run Chromium through the provider registered from configuration, with the sandbox and egress results observed. The criteria the gate cannot verify are recorded as `[[R-G23.unverified]]` entries, which keep it NOT RUN: T-454 and T-462 (alternative engines, deferred as R01.4, PRP-002 §10) and T-460 (browser distribution license and integrity records, G11).

### 8.7 Known limitations

- The brand check settles that only the engine's own `HeadlessChrome` user agent is usable (§8.3); no other presentation is offered.
- Browser memory per session is not limited by `max_memory_bytes` until G13.
- Private-CA destinations can be browsed only through an approved `browser.private_ca_ref` (§13).
- The browser is available only on `linux-x86_64`, and only where the extra and the binary are installed.
- AppArmor behavior stays unverified (§5.7).
- The probe's worker is stopped in the background after `initialize` and is not counted against `max_sessions`, so right after startup one more worker than `max_sessions` may briefly run. `shutdown` waits for that stop.

### 8.8 Session cleanup bounds and profile configuration checks

| Change | Tests |
|---|---|
| A context close in `detach` is bounded by the worker's `CLOSE_SECONDS` and then abandoned; teardown terminates the worker even if detach is interrupted; `shutdown` shields its session endings and always calls `terminate_all`; a canceled `terminate_all` still stops every worker before re-raising | `test_detach_gives_up_on_a_context_close_that_hangs_and_drops_the_context`, `test_the_context_close_bound_is_the_worker_close_bound` (`test_controller.py`); `test_shutdown_cut_off_by_its_deadline_still_stops_every_worker`, `test_a_close_whose_context_close_hangs_ends_within_the_bound_and_terminates_the_worker`, `test_browser_lost_during_attach_interrupts_the_create_and_cleans_up` (`test_provider.py`); `test_a_canceled_terminate_all_still_stops_running_sessions` (`test_engine.py`) |
| A profile `timezone` must be a known IANA zone (`zoneinfo.available_timezones()`), reported at `/browser_profiles/<name>/timezone`; without any time zone data the check is skipped | `test_browser_profile_timezone_must_be_a_known_iana_zone`, `test_browser_profile_timezone_is_not_checked_without_time_zone_data` (`tests/unit/config/test_provider_config.py`) |
| An unsupported profile option is rejected at `/browser_profiles/<name>` | `test_browser_profile_unsupported_option_is_rejected` (same file, marked R-G05) |

On the host: `uv run pytest -q`: 2504 passed, 60 skipped (the browser-marked tests skip on the host). `scripts/check.sh -q`: exit 0, 2504 passed, 60 skipped. The browser gates of §8.6 were not run again for these changes: the cleanup bounds only act when a context close hangs or a shutdown is cut off, which the container tests do not exercise.

## 9. R05.1: browser session lifecycle in the core

PRP-002 §5 R05 is split by the maintainer into two work packages (§9.2). R05.1, recorded here, makes the core the owner of public browser sessions and implements `browser_session_create` and `browser_session_close` (TC-019) over the R04 provider. R05.2 adds `browser_navigate`, `browser_observe`, page-state and element handles; the selection of stronger isolation for mutually untrusted trust domains (R05 bullet 3, T-425) is also assigned to R05.2 (§9.2).

Requirements implemented, in part: AD-397 (sessions associated with their authorized context; identical names never commingle; an ID grants no access), AD-399 (browser state isolated by context; bounded explicit sessions), AD-403 (no state from one context reaches another through workers), AD-405 (revocation of active protected work), AD-412 (deadlines, concurrency and limits) and PC-029 with the PROVIDER_CONTRACT rule that the core owns the public `browser_session_id` mapping and its per-context scope. Criteria: portions of T-386, T-393, T-420, T-424 and T-445; the admitted browser tools also extend the deadline and cancellation rules of T-444, shown only by unit tests so far. Gates: R-G06, R-G11, R-G22 and R-G24, each in part (§9.4).

### 9.1 What was built

| Part | Module | Role |
|---|---|---|
| Session store | `src/grenslan/service/browser_sessions.py` | `BrowserSessionStore`: issues public session IDs, scopes them, enforces the limits and the lifetime, and ends sessions on close, expiry, revocation and shutdown |
| Tool handlers | `src/grenslan/service/browser_tools.py` | `browser_session_create` and `browser_session_close` under the canonical schemas; profile and provider selection; refusal of `credential_ref` and of a viewport other than the profile's |
| Dispatch | `src/grenslan/service/dispatch.py` | Synchronous tools named as admitted work get an admission slot, a deadline and drain tracking; synchronous handlers receive the trusted principal; `exposed_tools` takes a `served` predicate |
| Capabilities | `src/grenslan/service/capabilities.py` | `advertised(tool)`: false only when no enabled provider declares what the tool needs |
| Wiring | `src/grenslan/server/runner.py` | Registers both tools as `browser.session` tools, builds the store with the authenticator as its `Reach`, adds the limits notes and orders shutdown |
| Configuration | `PROVIDER_CONFIG_SCHEMA.json` (both copies), `src/grenslan/config/provider_config.py` | Optional `max_sessions_per_context` (§9.2) |

**Session IDs and scope.** The core issues every public `browser_session_id`: `bs_` followed by 32 random bytes (URL-safe base64), unrelated to the provider's internal handle. The provider never sees the public ID and the consumer never sees the handle; the handle appears in no answer, issue or log line. A session is visible only to the exact context that created it: application, user, agent and instance. Another context, an unknown ID, a forged ID and a forgotten ID all get the same `not_found` issue (`retryable: false`), so the cases cannot be told apart (AD-397: an ID grants no access). Over REST, another application's session and a forged ID get the same 404 body.

**Limits.** Each browser provider instance has `max_sessions`, optional `max_sessions_per_application` and optional `max_sessions_per_context`. All three are checked, and the slot reserved, before the provider is called and before the first `await`, so concurrent creates cannot overshoot them. A refusal is `resource_limit` with `retryable: true`. A session holds its slot until its ending finishes; a create that does not complete releases it. The ending finishes when the provider's close answers, fails or raises, or when the provider's timeout passes. The core stops waiting at that timeout only for a provider that honors cancellation; the R04 browser provider instead finishes its own bounded ending first (the context close bound, `CLOSE_SECONDS`, plus terminating the worker, §8), and the core waits for it. In every case the session reads as ended (a close answers `state: closed`, or `state: expired` for an expiry whose provider close failed) and its slot is released. An ending that raises unexpectedly is logged at warning level with the exception's type only. After a close that did not complete, the browser may therefore live on until the provider's own lifetime backstop, outside the core's count; the provider's own `max_sessions` check, which remains as a second line, still bounds how many browsers it runs.

**Lifetime and expiry.** The effective lifetime is the requested `lifetime_ms` capped at the provider's `session_lifetime_ms`, which is also the default; the provider receives the capped value for its own backstop, so the core's expiry is never later than the provider's. `expires_at` is RFC 3339 UTC. At expiry the core closes the provider session and the session reads as `expired`. Close, expiry, revocation and shutdown share one ending per session, so a provider session is closed at most once.

**Close.** Closing is idempotent for the owner and answers `completed`: an open or already closed session answers `state: closed`; an expired one `state: expired`; one whose browser was lost `state: closed`, a completed answer carrying an `interrupted` issue. The exception is a close that the dispatcher's hard deadline cuts off (below): it answers `timed_out`, the ending still closes the session, and a repeated close then answers `completed` with `state: closed`.

**Ended records.** The final state of up to 1024 ended sessions is kept (`ENDED_KEPT`, equal to the provider's `FINAL_STATES_KEPT`), so a repeated close answers correctly. The bound is global; when it is reached, the oldest record of the application holding the most ended records is forgotten, so one application closing many sessions cannot evict another application's records. Each record is forgotten at the latest one lifetime cap after the session ended, and the ID then reads as `not_found`.

**Revocation.** Each credential or token replacement re-checks every session with `Reach.still_reaches` for `browser_session_create`, the check operations use. A session that no current authority reaches is closed at once and forgotten, so its ID reads as `not_found` to everyone, its owner included. A session that a rotated credential still reaches carries on. A create in progress for a context that no current authority reaches is canceled at the provider and answers `unauthorized`, whatever the provider answers; a session the provider still opens is closed.

**Crash.** A lost browser is never replaced. The core learns of the loss from the provider's answer the next time it acts on the session (close, in R05.1) and reports it as `interrupted`.

**Shutdown.** The order is: the dispatcher drains its admitted work, the store refuses new creates with `provider_unavailable` and closes every open session, and then the providers stop. A create still in progress is canceled at the provider and answers `interrupted`, whatever the provider answers; a session the provider still opens is closed. The store's shutdown is bounded by twice the largest provider timeout, and it runs even when serving fails. Nothing survives a restart; an ID from before a restart reads as `not_found`.

**Admission, deadline and drain.** The dispatcher gives an admission slot, a `timeout_ms` deadline and drain tracking to tools that can run asynchronously and to synchronous tools named as admitted work. `browser_session_create` and `browser_session_close` are synchronous (the schema refuses `mode: async`), but a create launches Chromium and takes about a second (§8.5), so both are admitted work: a call waits for an admission slot, gets a deadline from `timeout_ms` and is interrupted at drain. A create honors the caller's deadline. A close does not read it: it waits for the session's ending, which is bounded by the provider's own bounded ending (for the R04 provider, its context close bound plus terminating the worker), and a close that is not cut off answers `completed` once that ending finishes. Every admitted synchronous call has a hard deadline (EXECUTION-DESIGN.md E5): at its deadline plus `cancel_grace_ms` the dispatcher signals `timeout`, and `cancel_grace_ms` later it cuts the call's scope off, so the call holds its slot for at most its timeout plus twice `cancel_grace_ms` and answers `timed_out`; a handler that honors the signal keeps its partial result. A close whose ending outlasts that bound answers `timed_out`, while the ending, which runs shielded, still finishes and closes the session; until then the session keeps its place under the session limits. A create canceled or cut off by its deadline still lets the provider answer; if the provider returns an open session, the store closes it before answering `cancelled`, `timed_out` or `interrupted`. An open session holds no admission slot; only calls on it do.

**Capabilities and the MCP tool list.** `capabilities_get` reports each browser session tool with the session limits of the eligible browser providers as text in its limitations, for example "sessions last at most 300000 ms; at most 4 open sessions per context, 8 per application, 16 in all". The closed `limits` object is not extended. Provider IDs do not appear in the text; providers with different settings are joined as "depending on the browser provider: …; or …". MCP `tools/list` leaves out only tools whose capability status is `disabled`, that is tools no enabled provider declares. A tool whose provider is declared but not ready (`unavailable`, for example a browser provider whose startup probe failed) stays listed and answers `provider_unavailable`, while `capabilities_get` reports its true status; a tool list that changed with provider health would break clients. Without a browser provider both tools are `disabled`, not listed, and a create is refused `provider_unavailable`. `browser_navigate`, `browser_observe`, `browser_interact` and `browser_screenshot` stay unimplemented and are never listed.

**Profiles and provider choice.** Profile selection uses the R04 `select_profile`: an `identity_profile` outside the provider's `allowed_profiles` is `invalid_request`, before any launch. `browser_provider` chooses among the enabled browser providers; absent, the first one serving sessions in `routing.browser` order is used. An unknown or unavailable `browser_provider` is `invalid_request` ("the browser provider is not available"), which does not reveal which instances exist.

### 9.2 Maintainer decisions

- **R05 split.** R05 is split into R05.1 (this section) and R05.2: navigation, observation, page-state and element handles (R05 bullets 4 to 6).
- **`max_sessions_per_context`.** A contract change approved by the maintainer: an optional integer (minimum 1) in the browser settings of `PROVIDER_CONFIG_SCHEMA.json`, in both `docs/contracts/` and the packaged `src/grenslan/config/` copy, which a test keeps byte-identical. It limits open sessions per exact application, user, agent and instance; absent, there is no per-context limit beyond the application limit. Configuration load rejects a value above `max_sessions`, or above `max_sessions_per_application` when that is set. `examples/providers.yaml` shows it, commented, in the browser provider example.
- **MCP tool list.** Confirmed by the maintainer on 2026-12-02: MCP `tools/list` hides a tool only when no enabled provider is configured that declares what it needs. Tools whose provider is configured but not ready stay listed and answer `provider_unavailable`, while `capabilities_get` reports their true status (§9.1).
- **Viewport.** A requested `viewport` is accepted only when it equals the selected profile's own viewport; any other is refused `unsupported_capability`, with a message that viewports come from the operator's browser profiles. The provider interface is unchanged, so every session runs a profile that the startup probe verified (§8.3).

Further implementation choices: T-425, selecting stronger isolation for mutually untrusted trust domains (R05 bullet 3), is assigned to R05.2; cleaning state before eligible reuse (also bullet 3) does not arise in R05.1, since every session has its own worker (§8.2) and no worker is reused; `credential_ref` is refused `unsupported_capability` before any browser starts (authenticated sessions need the separate authorization R06 brings); ended records are bounded at 1024; close answers as in §9.1; the synchronous browser tools are admitted work as in §9.1.

### 9.3 Known limitations

- The core does not poll providers; it learns that a session's browser was lost only when it next acts on the session. A navigate that finds the browser gone closes the session and frees its per-context, per-application and provider slots at once (§13); until such an action or a close, the crashed session keeps its slots.
- A close that fails, raises or times out at the provider still ends the session in the core: the close answers `state: closed` (or `state: expired` after an expiry) and the slot is released, while the browser may live on until the provider's lifetime backstop. During that time the core's limits do not count it; only the provider's own `max_sessions` does.
- A close cut off by its deadline leaves the session's ending running; the session holds its place under the per-context, per-application and provider limits until the provider's ending finishes.
- `credential_ref` is unsupported until R06.
- The limits count per browser provider instance, where the configuration puts them. No total across browser providers is configured, so none is enforced; with a single browser provider, the reference setup, its `max_sessions` is the global limit.
- Navigation, page states and the cookie and storage isolation tests through the public tools are done in R05.2a (§13), as is T-425, stronger isolation for mutually untrusted trust domains (§13.2). Observation (including DOM and screenshot representations) and element handles are R05.2b, and interaction, screenshots and downloads R06; T-424 remains partial for downloads and temporary files.
- Sessions live only in memory; a restart forgets them and their IDs read as `not_found`.
- The real-browser tests locate workers through private attributes of the store, provider and engine, as the R04 browser tests do.

### 9.4 Commands, results and gates

Tests added for R05.1:

| Area | Tests |
|---|---|
| Store (`tests/unit/service/test_browser_sessions.py`, fake provider) | 37 tests, including `test_another_context_cannot_see_or_close_the_session`, `test_the_provider_handle_is_not_a_session_id`, `test_per_context_limit_refuses_before_the_provider_is_called`, `test_per_application_limit_counts_every_context_of_the_application`, `test_provider_limit_counts_every_application`, `test_concurrent_creates_for_the_last_slot_admit_exactly_one`, `test_a_canceled_create_closes_the_provider_session_and_releases_the_slot`, `test_requested_lifetime_is_capped_at_the_configured_lifetime`, `test_close_after_expiry_reports_expired`, `test_expiry_racing_a_close_ends_the_session_once`, `test_close_of_a_lost_session_reports_closed_with_an_interrupted_issue_and_no_new_session`, `test_ended_records_are_bounded_and_forgotten_after_the_lifetime_cap`, `test_recheck_closes_sessions_no_authority_reaches`, `test_recheck_keeps_sessions_a_rotated_credential_still_reaches`, `test_shutdown_closes_every_open_session_and_refuses_new_ones`, `test_a_create_canceled_by_a_cancel_scope_waits_out_the_provider_without_spinning`, `test_a_failed_provider_close_reports_closed_and_releases_the_slot`, and, each with a provider that finishes the session and one that stops early, `test_a_disconnect_during_create_answers_canceled_and_releases_the_slot`, `test_revocation_during_create_answers_unauthorized_and_releases_the_slot` and `test_shutdown_during_create_answers_interrupted_and_closes_the_provider_session`; also `test_a_deadline_passing_during_create_answers_timed_out_and_releases_the_slot`, `test_concurrent_creates_for_the_last_slot_of_one_context_admit_exactly_one`, `test_a_close_during_an_expiry_joins_it_and_reports_expired`, `test_one_application_closing_many_sessions_keeps_another_applications_ended_record`, `test_an_unexpected_failure_while_ending_is_logged_and_retrieved`, `test_limits_statement_builds_each_clause` and `test_limits_statement_of_no_providers_is_empty`. The revocation-during-create test compares its issue with the literal wire text |
| Provider (`tests/unit/browser/test_provider.py`) | `test_a_close_canceled_by_a_cancel_scope_waits_out_the_ending_without_spinning` |
| Handlers (`tests/unit/service/test_browser_tools.py`) | 16 tests, including `test_credential_ref_is_refused_as_unsupported_before_any_session_starts`, `test_matching_viewport_is_accepted`, `test_other_viewport_is_refused_as_unsupported_capability`, `test_identity_profile_outside_allowed_profiles_is_invalid_request`, `test_unknown_browser_provider_is_invalid_request_without_naming_instances`, `test_close_of_an_unknown_session_is_not_found`, `test_no_browser_provider_is_provider_unavailable`, `test_randomized_selection_uses_every_allowed_profile`, `test_identity_profile_defined_but_not_allowed_for_the_provider_is_invalid_request`, `test_named_browser_provider_that_is_not_eligible_is_invalid_request` (disabled and not ready) |
| Dispatch | `test_admitted_sync_tool_waits_for_an_admission_slot`, `test_admitted_sync_tool_gets_a_deadline_from_timeout_ms`, `test_admitted_sync_tool_is_interrupted_at_drain`, `test_a_sync_tool_that_is_not_admitted_is_not_tracked_as_work`, `test_admitted_browser_create_that_runs_past_timeout_ms_is_timed_out` (`test_sync_deadline.py`; it shows the session store enforcing the deadline the dispatcher passes it, not the dispatcher enforcing it); `test_sync_invocation_carries_the_principal`, `test_not_found_close_maps_to_not_found_dispatch_kind`, `test_exposed_tools_leave_out_tools_the_served_predicate_rejects` (`test_dispatch.py`) |
| Capabilities (`tests/unit/service/test_capabilities.py`) | `test_browser_session_limits_are_stated_for_each_eligible_provider`, `test_identical_browser_session_limits_are_stated_once`, `test_advertised_leaves_out_only_tools_no_enabled_provider_declares`, `test_an_empty_service_note_adds_no_limitation` |
| Configuration (`tests/unit/config/test_provider_config.py`) | `test_browser_max_sessions_per_context_is_accepted`, `test_browser_max_sessions_per_context_above_max_sessions_is_rejected`, `test_browser_max_sessions_per_context_above_per_application_is_rejected`, `test_browser_max_sessions_per_context_zero_is_rejected_by_schema` |
| HTTPS, REST and MCP (`tests/integration/ingress/test_browser_sessions_http.py`, real runner wiring, fixture provider) | `test_rest_create_then_close_round_trip`, `test_mcp_create_and_close`, `test_identical_agent_names_in_two_applications_cannot_close_each_others_sessions`, `test_revoking_the_creating_credential_closes_its_sessions` (a real `SIGHUP` reload; the closed handle is the revoked session's), `test_mcp_close_of_another_owners_session_answers_as_an_unknown_id`, `test_browser_tools_are_listed_only_when_a_browser_provider_is_configured`, `test_browser_tools_stay_listed_as_unavailable_while_their_provider_is_not_ready`, `test_create_without_a_browser_provider_is_refused_as_unavailable`, `test_capabilities_report_the_session_limits_as_limitations`, `test_shutdown_closes_open_sessions_before_providers_stop` |
| Real Chromium (`tests/integration/browser/test_real_browser_sessions.py`, marked `browser`; skipped on a host without the browser runtime) | `test_create_and_close_a_real_chromium_session`, `test_a_real_session_expires_and_its_worker_stops`, `test_sessions_of_identical_agents_in_two_applications_use_separate_workers`, `test_a_killed_browser_is_reported_interrupted_and_not_recreated` (kills only the worker's own browser process group, checked to be neither 0, 1, the worker's group nor the test's), `test_store_shutdown_stops_every_worker`, `test_revoking_a_credential_stops_only_its_sessions_workers` |

| Command | Result |
|---|---|
| `scripts/browser-gates.sh --gate=R-G06 --gate=R-G11 --gate=R-G22 -k "browser_sessions"` | In `grenslan:browser-test` (`sha256:93afb21f4c895a8821d83b6268f7ce265add260ccb891f77da4247610c93727f`) under the worker confinement flags recorded in `evidence/browser/environment.json`, 2026-12-02T03:59:02Z, on the tree of `c7aa6b3`: 12 passed, 2157 deselected, 48.39 s. These are the 6 real-Chromium tests and the 6 HTTPS tests selected by `browser_sessions` and the gate marks. The script's second run, the no-browser-sandbox R-G15 fail-closed test, passed (1 passed). **The script then exits 1.** Its merge step always verdicts R-G14, R-G15 and R-G25 with `--require-demonstrated`, and `-k browser_sessions` deselected their tests, so it reports those three NOT RUN. Nothing failed; the script cannot report R-G06, R-G11 or R-G22 itself, so their verdicts come from the next command |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G06 --gate R-G11 --gate R-G22 --gate R-G24 --import-results evidence/browser/results.json --import-environment evidence/browser/environment.json` | Exit 0. [`RETRIEVAL-GATES-2026-12-02-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-02-partial-4.md) (the tool wrote it as `-partial.md`; it was renamed to continue the existing numbering), `git_commit` `bcfbe83`, tree clean. **R-G06 NOT RUN** (7 passing, 0 failing), **R-G11 NOT RUN** (2 / 0), **R-G22 NOT RUN** (6 / 0), **R-G24 NOT RUN** (5 / 0). The host runs the unit and HTTPS tests; the real-Chromium results are imported from the container run above. `bcfbe83` differs from `c7aa6b3` only in `tests/retrieval-gates.toml` reason wording and a comment in `examples/providers.yaml` |
| `uv run pytest -q` and `scripts/check.sh -q`, on the tree of `bcfbe83` with only the documentation of this section uncommitted | `uv run pytest -q`: exit 0, 2563 passed, 66 skipped (the browser-marked tests, the 6 real-Chromium session tests among them, skip on the host), 591.6 s. `scripts/check.sh -q`: exit 0 (lock, ruff check, ruff format, mypy on 243 source files, AppArmor profile check), 2563 passed, 66 skipped |
| `uv run pytest -q` and `scripts/check.sh -q`, on the tree of `804d54b` with only the documentation and docstrings of this section uncommitted | `uv run pytest -q`: exit 0, 2573 passed, 66 skipped, 584.7 s. `scripts/check.sh -q`: exit 0 (lock, ruff check, ruff format, mypy on 243 source files, AppArmor profile check), 2573 passed, 66 skipped. Both print 4 `DeprecationWarning`s about `fork()` in a multi-threaded process, from `tests/support/netns_fixtures.py` in `tests/unit/network/test_outbound_public_http.py`. The real-Chromium and container runs above were not repeated for this tree |
| `uv run pytest -q`, `scripts/check.sh -q` and `scripts/browser-gates.sh --gate=R-G06 --gate=R-G11 --gate=R-G22 -k "browser_sessions"`, on the tree of `7c5a4d3` (ended records kept per application, ending failures logged, the limits note built clause by clause, the tests added above) with only this section's documentation uncommitted | `uv run pytest -q`: exit 0, 2586 passed, 66 skipped, 594.8 s, no warnings. `scripts/check.sh -q`: exit 0 (lock, ruff check, ruff format, mypy on 243 source files, AppArmor profile check), 2586 passed, 66 skipped, no warnings. The four `fork()` `DeprecationWarning`s of the earlier runs are gone: they came from handler threads of the outbound fixture server in `test_slow_headers_hit_the_total_deadline` and `test_trickled_body_hits_the_total_deadline` (`test_outbound_limits.py`) still sleeping after their tests, alive when `test_outbound_public_http.py` forked its namespace child; the fixture server now cuts those delays short and waits for its handlers when it stops. Container run in `grenslan:browser-test` (`sha256:8e448cbe187e4a2bd6a1b174f513aba84abf9d8aa2e5192bd7388df9bbfafea0`), 2026-12-02T06:06:56Z, under the same confinement flags: 13 passed, 2179 deselected, 47.87 s (the 6 real-Chromium tests and the 7 HTTPS tests); the no-browser-sandbox run passed (1 passed). The script exits 1 for the reason given above (its merge step reports R-G14, R-G15 and R-G25 NOT RUN); nothing failed. `gate-evidence.sh` was not re-run, so the gate reports above stand |

Every negative assertion listed for the four gates passed. Each gate is NOT RUN only because each of its T references has an `[[unverified]]` entry naming the later work that completes it:

- **R-G06:** T-394 and T-396 need navigation and observation (R05.2); T-420 is shown only for session IDs and session state; T-424 needs pages to exercise cookies and storage (R05.2) and downloads (R06/R07).
- **R-G11:** T-420 as for R-G06; T-424–425 need navigation (R05.2) and downloads (R06/R07), and stronger isolation across trust domains is R05.2; T-432 is proved under R-G15.
- **R-G22:** T-424 as above; T-436, temporary resources across restart and container replacement, is R09/R10; T-439–440 are R06/R07; T-445 needs interactions (R06/R07) and asynchronous browser work (R08/R09).
- **R-G24:** T-385 needs `web_open` and navigation (R05.2, R08), and its SDK and CLI part is PRP-006-INTEGRATION; T-386 batches need `web_open` (R08); T-450 needs `web_open`, navigation and artifacts; T-481–484 need the retrieval tools; T-494 and T-495 are shown end to end at integration (R10), T-497 and T-498 need artifact delivery (R07), and the HTTPS and legacy-transport regressions for retrieval tools run at integration (R10).

`ACCEPTANCE-STATUS.md` changes no status: no criterion becomes verified while its gate is NOT RUN, and every affected criterion was already partial or stays unverified. The counts stay 12 verified, 70 partial and 42 unverified, of 124. The rows of T-386, T-420, T-424 and T-445 add the R05.1 evidence above to what they show, and the remaining work named in the rows of T-393 and T-425 now points at R05.2.

## 10. R07.1: artifact store and minimum delivery

R07 is split into R07.1, recorded here, and the later work that publishes artifacts from real producers (§10.2). R07.1 builds the store that retains published originals under an owner-scoped `grenslan://artifacts/<artifact_id>` URI, and the three ways a consumer fetches them: `artifact_get` (TC-006), the HTTPS download route and MCP `resources/read` (TC-036). No tool publishes into the store yet: the producers are R05.2, R06 and R08 (§10.3), so every test publishes bytes it supplies itself.

Requirements implemented, in part: AD-391 to AD-395 (retained originals, references instead of forced content, resolvable authorized URIs), AD-397 (artifacts scoped to their authorized context; an ID grants no access), AD-405 (revocation of active protected work), AD-408 (bounded retention) and AD-430 (HTTPS artifact delivery). Contract: TC-006, TC-009, TC-035, TC-036 and TC-048. Criteria: portions of T-399, T-412, T-413, T-417, T-421, T-422, T-439, T-440, T-487 and T-490. Gates: R-G18, R-G19 and R-G22, each in part (§10.4).

### 10.1 Behavior

| Part | Module | Role |
|---|---|---|
| Artifact store | `src/grenslan/service/artifacts.py` | `ArtifactStore`: captures, publication, descriptors, verified delivery, lifetime, revocation and shutdown |
| Byte budget | `src/grenslan/service/budget.py` | `ByteBudget`: a total its holders reserve from. The artifact store has one (`cache.max_artifact_bytes`) and the web and image search caches share another (`cache.max_bytes`) |
| `artifact_get` | `src/grenslan/service/artifact_tools.py` | The handler for the three delivery modes; `inline_payload` shared with MCP reads |
| Dispatch | `src/grenslan/service/dispatch.py` | `ToolDispatcher.transfer`: an admitted, tracked transfer; the checked `Host` reaches the handler |
| HTTPS route | `src/grenslan/server/app.py` | `GET /api/v1/artifacts/{artifact_id}` |
| MCP resources | `src/grenslan/server/mcp_endpoint.py` | `resources/read` for `grenslan://artifacts/…`; an empty `resources/list` |
| Shared transfer | `src/grenslan/server/app_support.py` | `transfer_artifact`: admission, verified delivery, cancellation and refusals for the route and for MCP reads |
| Configuration | `PROVIDER_CONFIG_SCHEMA.json` (both copies), `SERVICE-CONFIGURATION.md` §7c | One required and two optional `cache` fields (§10.2) |

**Scope.** An artifact is visible only to the exact context that owns it (application, user, agent and instance), and only while that context may call `artifact_get`. Every other lookup gets the same `not_found` issue (`retryable: false`, "no artifact with this URI is available to this context"): another owner's artifact, one that belongs to a context that lost the permission, an unknown ID, a forged or malformed URI, an artifact that was forgotten, and an ID from before a restart. Over HTTPS all of these are the same 404 body; over MCP they are one resource-not-found error. A hash or a URI is not authorization.

**Publishing.** A producer opens a capture per observation and receives a new `capture_id` (`cap_` and 16 random bytes) every time, even for identical bytes, and a `source_id` (`src_` and 16 random bytes) that stays the same for one owner and final URL while the store remembers it (at most 65,536 sources, least recently used forgotten first). It then publishes each artifact of the capture. The store writes the bytes to a new file in its own directory while hashing them, so the size and SHA-256 are always the store's own computation. The `artifact_id` is `art_` and 32 random bytes, unrelated to any internal name, and the URI is `grenslan://artifacts/<artifact_id>`. Only originals are published (`representation: original`, origin `web`). A publication is refused, in this order, when the store is shutting down (`provider_unavailable`, retryable), when the caller's context may not fetch artifacts (`artifact_unavailable`; the bytes are not read) and when a limit would be passed (`resource_limit`, retryable). A storage call that fails (opening, writing, protecting or closing the file, for example on a full disk) is refused with `resource_limit` (retryable) and a message that names storage space and no path. An error raised by the producer's own chunks, such as a network failure, is not a storage limit: it propagates unchanged to the producer, after the same cleanup. A publication that fails or is canceled removes its partial file and releases what it reserved. A producer must publish with the principal of the call it serves; a publication without one is a programming error. Metadata given with a publication is kept as a read-only deep copy, and every descriptor carries its own copy, so neither the producer nor a consumer of an answer can change the record.

**The three paths.**

- `artifact_get` with `delivery: reference` (the default) answers the descriptor: URI, media type, size, SHA-256, `expires_at`, capture and availability. `inline` returns the bytes in the answer only within the effective output limit, the smaller of the request's `max_output_bytes` and the service's: text types that decode as UTF-8 (`text/*`, JSON and XML types) as `text`, counted by bytes, everything else as base64, counted at its encoded size. Over the limit the answer is `partial`, carries the descriptor with `omitted: true` and a `resource_limit` issue, and is not a delivery. Whether an artifact is over the limit is decided from its recorded size before delivery, so its bytes are neither re-hashed nor read; a text artifact within the limit whose bytes turn out not to be UTF-8 and whose base64 does not fit is the one case found only after reading. `download` answers `https://<host>/api/v1/artifacts/<artifact_id>` on the validated request host, with no token in it; without a host there is no URL (`unsupported_capability`). The ingress gate admits a `Host` only as an allowed name, optionally followed by `:` and a decimal port from 1 to 65535; a bracketed name must be an IPv6 literal without a zone ID; anything else, including non-ASCII bytes and an empty name, answers 400 `host_not_allowed`. `continuation` is `unsupported_capability` (§10.3). An expired, corrupt or unavailable artifact answers `failed` with its own issue in every mode.
- `GET /api/v1/artifacts/{artifact_id}` authenticates as a tool call does and streams the exact bytes. Headers: `Content-Type`, `Content-Length`, `Repr-Digest: sha-256=:…:` (RFC 9530), `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-store` and `Content-Security-Policy: sandbox; default-src 'none'`. Refusals are answered before any success status and carry the failed envelope: 401 (challenged), 403 (the credential lacks `artifact_get`), 404, 409 (corrupt), 410 (expired), 429 with `Retry-After` (admission full) and 503 (unavailable, outside the profile, or the service is draining). `HEAD` answers 405, because it would read without delivering.
- MCP `resources/read` of the same URI returns `text` for text types and a `blob` otherwise, within the output limit. `resources/list` is empty: artifacts are never enumerated. Not-found is `-32602` "resource not found" with the requested URI in `data`, as the pinned 2026-07-28 specification requires (SEP-2164; `-32002` is retired). Over the limit is `-32602` with a message that names the HTTPS download; as for `inline`, it is decided from the recorded size, after admission and before the bytes are verified. Expired, corrupt and unavailable answer `-32602` with the store's message. A full admission is `-32600` "busy; retry later", a drain `-32600` "the service is shutting down; retry later" and a revoked credential `-32600` "the credential is no longer authorized".

The route and MCP reads run the same admitted transfer: a slot of `artifact_get` admission, then verified delivery, in one task, so a drain, a revoked credential or a disconnect cancels the read. An MCP read also has the synchronous deadline (EXECUTION-DESIGN.md E5): admission, verified delivery and building the contents are cut off `limits.timeout_ms` plus `cancel_grace_ms` after the read starts, and the read then answers "the read timed out; retry later" without counting as a delivery. The HTTPS download has no total deadline, by maintainer decision (2026-12-02): a large file over a slow link is legitimate, and the stall timeout, admission, drain, disconnect and revocation bound it.

**Integrity.** Before anything is yielded, delivery opens the file, re-hashes the open descriptor and compares size and digest with the record. A mismatch marks the artifact `corrupt`, and a missing file or a read error while verifying marks it `unavailable`; either way its bytes are removed and released, with every record of them, and the read is refused. A file that cannot be opened only because the service is short of descriptors or memory (`EMFILE`, `ENFILE`, `ENOMEM`) refuses that read alone, `artifact_unavailable` and retryable (HTTPS 503), and every record stays available. The bytes are then read from the descriptor that was verified. Because hashing runs in a worker thread that cannot be interrupted, every path checks once more after it (`ArtifactStore.delivery_refusal`): before the HTTPS success status, before the MCP contents, and before an inline answer is made, whether it carries the bytes or is the over-limit answer with the descriptor. A credential revoked meanwhile answers as a revocation before hashing does (HTTPS 401, MCP "the credential is no longer authorized"; an inline `artifact_get` is a tool call inside the `run_while_authorized` scope every tool call runs in, and a checkpoint after hashing and reading delivers a revocation before the answer counts as a delivery, so a caller revoked while its bytes are verified gets the revocation answer, REST 401 or MCP "the credential is no longer authorized", with no bytes and no delivery counted), and an artifact that expired, was deleted, was found corrupt or unavailable, or became unreadable to the context meanwhile answers as a lookup then would (for example 410 or 404 over HTTPS, the store's message or resource-not-found over MCP, the store's issue inline). An artifact its owner released meanwhile is still delivered (§11.9); an inline answer then describes it as the delivery found it, with availability `released` (§12). A read that comes up short or fails after verification is refused as `artifact_unavailable`: an HTTPS transfer is aborted, and an inline answer or an MCP read fails, so a partial artifact is never presented as whole. A transfer that has sent no chunk for `limits.timeout_ms` is aborted; it has no total deadline.

**Lifetime and release after delivery.** An artifact expires `cache.artifact_lifetime_ms` after publication: its file is deleted and its bytes released. The record is remembered as expired (or corrupt, or unavailable) for another lifetime, at most 1,024 such records, so the answer is `expired` rather than `not_found` for a while. A delivery that sent every byte shortens the remaining life to `cache.artifact_retain_after_delivery_ms`, never lengthening it. An inline answer reports the artifact as it stood when the answer was made (or, after a release during verification, as the delivery found it with availability `released`; see Integrity), so with a grace of 0 the answer that delivered it reports `available` with `expires_at` at the delivery time; the next lookup finds it expired. A delivery that is refused, over the limit, canceled, revoked or stalled is not a delivery. An inline `artifact_get` whose caller went away (or that a drain stopped) while its bytes were verified or read answers as canceled work does and counts no delivery. Over HTTPS, the cancellation is checked again right after the final body message: when that send waited for the socket to drain and the client went away meanwhile (or a drain began), the transfer is not counted. The expiry timer follows the shortened life.

**Limits.** Artifacts and retained search results have two independent byte budgets. The artifact store's budget is `cache.max_artifact_bytes`, which nothing else uses, and each application's artifacts are also held to `cache.max_artifact_bytes_per_application`, which may not exceed it. The web and image search caches share a budget of `cache.max_bytes`. Search results can never use artifact space, and a publication never touches the search caches. Bytes are reserved chunk by chunk as they arrive. When a chunk would pass either artifact limit, the publication stops, answering `resource_limit` with one message for every limit (a caller cannot learn another application's usage). Artifacts are never evicted, by a publication or by anything else. A search cache makes room for its own new entry only from its own entries, and discards none of them when the new entry would not fit even with all of them gone (for example, when the other search cache holds the rest of the budget). At most 65,536 artifacts are live.

**Active reads.** While a delivery is open, expiry, release after delivery, corruption found by another reader and revocation take the artifact out of the index but leave its file and its accounted bytes until the last reader ends. The file is then unlinked and the bytes released exactly once.

**Revocation.** Each credential or token replacement re-checks every artifact, live or remembered, with `Reach.still_reaches` for `artifact_get`. For an application credential, an artifact is removed when no current credential of its application can still reach its owner for `artifact_get`, the same rule operations and browser sessions use; for an access token, when the issuer settings and key that admitted the token have changed. A removed artifact is deleted, not hidden: its file and bytes go, and it reads as `not_found` even if a credential that reaches the owner is configured again later. A transfer in progress is canceled when its credential is no longer authorized, and the response is aborted before its body is complete.

**Restart and shutdown.** Nothing survives a restart; an ID from before one reads as `not_found`. The store keeps its files in `grenslan-artifacts-<pid>-<random>`, mode 0700, in the system temporary directory; files are 0600 while written and 0400 once published. At startup, directories of processes that no longer exist are removed, and so are directories named with this process's own pid that this process did not create. The artifact root must therefore not be shared between service processes in different pid namespaces (`SERVICE-CONFIGURATION.md` §7c). At shutdown, after the dispatcher has drained, the store refuses new publications, waits for active reads up to the shutdown grace, releases every byte and deletes its directory. A publication still running then stops and releases only its own bytes.

**What appears in output.** No file path, internal file name or staging handle appears in any answer, header, issue or log line. Issue codes come only from the adopted set. An aborted transfer is logged by the service at info (stalled) or warning (refused or read failure) level, and also by uvicorn as an incomplete response (§10.3), with no paths. `capabilities_get` lists `artifact_get` with the lifetime, the delivery grace and the byte limits in its limitations.

### 10.2 Maintainer decisions (2026-12-02)

- Work order: R07.1, then R05.2, then the client reference, then R06.
- Consumers pull `grenslan://` URIs; Grenslan never pushes an artifact to a consumer.
- A completed delivery shortens the artifact's remaining life to `cache.artifact_retain_after_delivery_ms`.
- A full store refuses new publications and never evicts a retained artifact.
- `cache.max_artifact_bytes_per_application` caps one application's artifact bytes.
- Contract change: two optional fields in `Cache` of `PROVIDER_CONFIG_SCHEMA.json`, in both `docs/contracts/` and the packaged `src/grenslan/config/` copy: `artifact_retain_after_delivery_ms` (integer, minimum 0) and `max_artifact_bytes_per_application` (integer, minimum 1, and at most `max_artifact_bytes`; configuration load rejects a larger value). `examples/providers.yaml` shows both.
- Separate storage for search results and artifacts (2026-12-02, after reviewing the artifact store). Artifact storage must never lose space to search results. `cache.max_bytes` bounds the search caches only, and a new **required** field, `cache.max_artifact_bytes` (integer, minimum 1), bounds the artifact store; the two budgets are independent. This is a schema amendment to `Cache` in both copies of `PROVIDER_CONFIG_SCHEMA.json`. A configuration without the field fails to load at `/cache/max_artifact_bytes` with a message that says what the field governs and gives the configured `cache.max_bytes` as the recommended starting value (the maintainer confirmed this reading of "provide an option to the user"). `examples/providers.yaml` sets it, and `SERVICE-CONFIGURATION.md` §7c explains how to size it.

Further implementation choices: MCP not-found is the pinned specification's `-32602` (above); a search cache evicts only its own entries for itself; `FOUNDATION-HANDOFF.md` stays the foundation milestone's record (its statement that `resources/read` serves nothing describes that milestone) and this section records the current state.

### 10.3 Limitations

- No producer publishes into the store. The original and screenshot producers are R05.2 and R06, and `web_open` originals are R08. Every test supplies its own bytes.
- Only originals are published; deterministic representations and derived interpretations are later.
- There is no inline continuation: `continuation` is `unsupported_capability`, and an inline answer over the limit omits the bytes and points to the download. HTTP range requests are not supported.
- Nothing survives a restart or a container replacement, and an expired reference is not a permanent citation resolver.
- A released artifact is remembered only in the bounded record of ended artifacts (at most 1,024 at once, each for one artifact lifetime); once it is forgotten, a repeated `artifact_release` answers `not_found` (§11).
- Revocation during an MCP read and an admission "busy" refusal for MCP reads use the HTTPS route's code path but have no MCP integration test. A drain during an MCP read has one.
- An HTTPS transfer counts as a delivery once its final body message has been handed to uvicorn with no disconnect signaled. A client that goes away after that, while the last bytes are still in the socket buffers, cannot be told apart from one that received them.
- An MCP read counts as a delivery when its result is built, before the answer is sent, so a client that disconnects before receiving it still shortens the artifact's life to the delivery grace. mcp 2.3.0 writes the response itself after the handler returns (`_streamable_http_modern._write`, a Starlette `Response`) and exposes no hook that runs once the response has been accepted or sent, so the read cannot wait for that.
- When a transfer is aborted after its 200 status (stalled, revoked, a refusal or read failure mid-stream, a drain), the route returns without completing the response, and uvicorn 0.54 logs "ASGI callable returned without completing response." at error level and closes the connection; it does not log this when the client has already disconnected. Ending the response instead would hide the abort: the response declares `Content-Length`, so h11 refuses a final empty body before every byte is sent ("Too little data for declared Content-Length"), which uvicorn would log as an exception, and without `Content-Length` a short body would look complete. Filtering uvicorn's log line would also hide that message for any other route that fails to complete a response. The line is therefore left as it is: one error-level line per aborted transfer, beside the service's own record of the reason where it has one (an info or warning line for a stall, a refusal or a read failure; a `WORK_REVOKED` security event for a revocation).
- `ArtifactStore.expire()` scans every live and remembered record on each lookup, publication and re-check, so a lookup costs time proportional to the number of records, at most `MAX_ARTIFACTS` (65,536) live and `EXPIRED_KEPT` (1,024) remembered. This is a known cost, to be measured and revisited once real producers publish.
- A read in progress is not protected against its file being overwritten in place; corruption is found when the next delivery verifies it.
- Hashing or reading an artifact runs in a worker thread that cannot be interrupted, so an MCP read held there ends only when the thread returns, after its deadline has passed.

### 10.4 Tests, commands and results

Tests of the artifact store and its delivery paths (the release tests are listed in §11.9; counts are of test functions in each file, which includes them):

| Area | Tests |
|---|---|
| Store (`tests/unit/service/test_artifacts.py`, fake clock and permissions, real files) | 52 tests (64 with their parameters), including `test_two_observations_of_identical_bytes_get_distinct_capture_ids_and_one_source_id`, `test_published_descriptor_is_a_valid_artifact_with_the_computed_digest` (validated against the packaged `TOOL_SCHEMAS.json`), `test_publish_without_fetch_permission_is_refused_before_reading_bytes`, `test_publish_over_the_application_share_is_refused_and_keeps_existing`, `test_publish_over_the_total_budget_is_refused_never_evicting`, `test_search_cache_and_artifacts_have_independent_budgets`, `test_artifact_publish_never_evicts_search_entries`, `test_a_failed_publish_leaves_no_record_file_or_budget`, `test_a_write_failure_is_a_retryable_storage_refusal_without_paths`, `test_publish_without_a_principal_is_a_programming_error`, `test_describe_by_another_owner_or_unknown_or_forged_id_is_the_same_not_found`, `test_expiry_removes_bytes_then_reports_expired_then_not_found`, `test_files_are_owner_only_and_read_only_once_published`, `test_startup_removes_directories_of_dead_processes_only`, `test_startup_removes_an_earlier_process_leftover_that_reused_this_pid`, `test_startup_treats_an_impossible_pid_as_a_dead_process`, `test_deliver_yields_exact_bytes_and_digest`, `test_tampered_or_missing_bytes_are_never_served`, `test_a_read_error_while_verifying_marks_the_artifact_unavailable`, `test_a_read_error_mid_stream_refuses_the_rest`, `test_an_active_read_outlives_expiry_and_release`, `test_complete_shortens_life_to_the_delivery_grace_but_never_lengthens_it`, `test_recheck_deletes_artifacts_whose_publisher_no_longer_reaches_the_owner`, `test_shutdown_waits_for_active_reads_up_to_the_drain_bound`, `test_a_publish_in_flight_during_shutdown_stops_and_releases_its_bytes`, `test_publish_closes_the_producers_chunks_whatever_the_outcome`, `test_a_producer_network_error_propagates_and_leaves_nothing`, `test_a_storage_call_failure_is_a_storage_refusal` (a failed `open`, `fdopen` or `fchmod`, with no descriptor left open), `test_a_close_failure_after_a_complete_write_is_a_storage_refusal`, `test_metadata_cannot_be_changed_through_inputs_or_answers`, `test_unknown_availability_is_an_error` and `test_a_delivery_reports_its_shortened_life_and_ignores_completion_once_closed` |
| `artifact_get` (`tests/unit/service/test_artifact_tools.py`) | 30 tests (41 with their parameters), including `test_reference_returns_the_descriptor`, `test_inline_text_within_limit_returns_text_and_marks_delivery`, `test_inline_delivery_with_no_grace_reports_available`, `test_inline_image_returns_base64_counting_encoded_size`, `test_inline_over_limit_is_partial_with_omitted_and_no_delivery`, `test_inline_over_limit_is_answered_from_the_recorded_size_without_hashing`, `test_inline_at_exactly_the_limit_is_returned`, `test_inline_continuation_is_unsupported`, `test_download_returns_an_https_url_on_the_request_host_without_secrets`, `test_expired_and_corrupt_and_unknown_answer_with_their_issue` (all three modes), `test_inline_discovers_corruption_and_sends_nothing`, `test_inline_get_released_during_hashing_still_returns_the_verified_bytes`, `test_inline_get_ended_during_hashing_is_refused_without_bytes` (expired, revoked), `test_an_over_limit_inline_get_ended_during_hashing_returns_no_descriptor` (expired, revoked), `test_an_inline_get_whose_caller_disconnects_during_hashing_is_not_a_delivery`, `test_malformed_uris_are_not_found` (each of 18 near misses pinned to the uniform `not_found` where the schema admits it and to an invalid request where it does not), `test_artifacts_note_does_not_mention_search_results` and the capabilities entry |
| Byte budget (`tests/unit/service/test_byte_budget.py`, `tests/unit/search/test_paging_and_cache.py`) | 4 budget tests (reserve and release, refusal beyond the total, at least one byte); and `test_search_cache_evicts_its_own_entries_to_fit_the_shared_budget`, `test_search_cache_never_takes_bytes_held_by_another_budget_user`, `test_search_cache_releases_bytes_when_entries_expire`, `test_search_cache_keeps_its_entries_when_a_new_one_could_not_fit_after_dropping_them_all` |
| Dispatch (`tests/unit/service/test_dispatch.py`) | `test_transfer_takes_an_admission_slot_and_is_tracked_for_drain`, `test_transfer_is_refused_when_forbidden_or_outside_the_profile`, `test_transfer_is_refused_as_unavailable_once_admission_closes` |
| Configuration (`tests/unit/config/test_provider_config.py`) | `test_cache_artifact_lifetime_grace_and_per_application_cap_are_optional`, `test_cache_artifact_fields_are_accepted`, `test_per_application_artifact_cap_over_the_artifact_total_is_rejected`, `test_per_application_artifact_cap_may_exceed_the_search_cache_limit`, `test_missing_max_artifact_bytes_names_a_recommended_value`, `test_missing_max_artifact_bytes_never_repeats_an_invalid_max_bytes`, `test_missing_max_artifact_bytes_beside_another_missing_field_is_reported_like_it`, `test_zero_max_artifact_bytes_is_rejected`, `test_negative_retain_after_delivery_is_rejected`, `test_zero_per_application_artifact_bytes_is_rejected` |
| HTTPS (`tests/integration/ingress/test_artifacts_http.py`, real runner over local HTTPS) | 20 tests: exact bytes with digest and safe headers (and `HEAD` 405), the same 404 for another application, another user and an unknown ID, malformed IDs, 401 and 403 and 503 outside the profile, 410 and 409, release after the delivery grace, revocation mid-stream, a stalled transfer aborted while a slow one has no total deadline, the download URL from `artifact_get` resolving, a drain during verification answering 503, a credential revoked during verification answering 401 with no body bytes (`test_revocation_during_hashing_is_answered_before_any_bytes`), the caller of an inline `artifact_get` revoked during verification answering 401 with no bytes and no delivery counted while an authorized credential of the same owner still gets the text (`test_revocation_of_the_caller_during_inline_hashing_returns_no_bytes`), the same for an over-limit artifact, answering 401 without its descriptor (`test_revocation_of_the_caller_during_hashing_of_an_over_limit_artifact_returns_no_descriptor`), an artifact that expires during verification answering 410 (`test_an_artifact_that_expires_during_hashing_is_answered_as_expired`), and an artifact deleted once no credential of its application reaches its owner (`test_an_artifact_is_deleted_when_no_credential_of_its_application_reaches_its_owner`, R-G22). Tests that hold verification share `tests/support/artifact_hold.py` and wait for states (verification started, the drain begun, the artifact described as expired) rather than for fixed times |
| HTTPS route over ASGI (`tests/unit/server/test_artifact_download.py`) | `test_a_disconnect_after_the_final_send_is_not_a_delivery`: a client that goes away while the final body message waits to drain gets every byte sent but the artifact keeps its full life; a completed response is a delivery |
| MCP (`tests/integration/ingress/test_artifacts_mcp.py`) | 13 tests: text and blob reads with the advertised capability, the same resource-not-found for another owner and an unknown URI, over-limit reads pointing at the download and refused from the recorded size without hashing, an empty `resources/list`, a read marking delivery, corrupt and missing bytes without paths, a drain during verification, a read past its deadline timing out, an artifact that expires during verification answering expired, and the caller of an inline `artifact_get` through `tools/call` revoked during verification answering "the credential is no longer authorized" with no bytes (`test_revocation_of_the_caller_during_inline_hashing_returns_no_bytes`) |
| Host plumbing (`tests/integration/ingress/test_rest.py`, `test_mcp.py`) | `test_handler_receives_the_validated_request_host`, `test_handler_receives_the_host_as_name_and_port`, `test_well_formed_host_ports_are_accepted`, `test_malformed_host_values_are_rejected` (F-G02; ports out of range or malformed, `[localhost]`, a zone ID, `:80`, `[]:80`), `test_a_non_ascii_host_is_rejected` (F-G02), and the MCP call carrying the validated host |

Test counts: the suite collects 2,853 tests; 2,787 run on the host and 66 browser-marked or slow ones skip.

The full suite was run once on `472e84e`, in four parts with nothing edited meanwhile (this section and the evidence report were set aside, so the tree was clean). The first, third and fourth parts ran in the foreground; the second (`tests/unit/network` alone) ran 356.2 s and was moved to the background by the session after 180 s, then awaited to completion:

| Command | Result |
|---|---|
| `scripts/check.sh -q -p no:cacheprovider tests/unit/service tests/unit/server tests/unit/config tests/unit/contracts tests/unit/test_*.py` | Exit 0 (lock, ruff check, ruff format, mypy, AppArmor profile check): 1265 passed, 90.3 s |
| `uv run pytest -q -p no:cacheprovider tests/unit/network` | Exit 0: 372 passed, 1 skipped (slow), 356.2 s |
| `uv run pytest -q -p no:cacheprovider` over the other `tests/unit` directories (browser, discovery, packaging, providers, retrieval, search, searxng, support, workers) | Exit 0: 950 passed, 79.2 s |
| `scripts/check.sh -q -p no:cacheprovider tests/integration` | Exit 0 (the same checks): 200 passed, 65 skipped (browser runtime not installed, slow), 170.6 s |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G11 --gate R-G18 --gate R-G19 --gate R-G22` | Exit 0. [`RETRIEVAL-GATES-2026-12-03-partial.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial.md), `git_commit` `472e84e`, tree clean. **R-G11 NOT RUN** (12 passing, 0 failing, 1 not run), **R-G18 NOT RUN** (1 / 0 / 0), **R-G19 NOT RUN** (77 / 0 / 0), **R-G22 NOT RUN** (24 / 0 / 4). The tests not run are the browser-marked session tests, which need the browser runtime. No row failed |
| `scripts/gate-evidence.sh --milestone foundation --gate F-G02 --gate F-G11 --gate F-G18` (the gates of the `Host` and synchronous-deadline tests), on `261962c`, whose `Host` and deadline code is unchanged since | Exit 0. [`FOUNDATION-GATES-2026-12-02-partial.md`](evidence/FOUNDATION-GATES-2026-12-02-partial.md), `git_commit` `261962c`, tree clean. **F-G02 PASS** (43 / 0 / 0), **F-G11 PASS** (60 / 0 / 0), **F-G18 PASS** (77 / 0 / 0) |

Every negative assertion listed for the four retrieval gates that ran passed. Each gate is NOT RUN because of its `[[unverified]]` entries, and R-G11 and R-G22 also because of their browser-marked tests:

- **R-G11:** T-420 and T-424–425 need page observations and navigation (R05.2) and downloads and staged files (R06/R07); T-432 is proved under R-G15, not with this gate's fixtures. The release isolation tests of §11.9 pass.

- **R-G18:** the hit, revalidate, cache-only and fresh-independent outcomes of retrieved pages (T-437–438) need `web_open` (R08), and capture IDs are shown only for published artifacts (T-399; the producers are R05.2, R06 and R08).
- **R-G19:** no producer publishes originals or screenshots yet (T-417 and T-439–440: R05.2 and R06; `web_open` originals, T-497–498: R08).
- **R-G22:** T-424 (the closure of a browser session leaves its retained artifact alone) needs a producer that publishes from a session (R05.2); T-436 is R09 and R10; T-439–440 interrupted staging by real producers is R05.2 and R06; T-445 is as in §9.4.

`ACCEPTANCE-STATUS.md` records the evidence of T-399, T-412, T-413, T-417, T-421, T-422, T-439, T-440, T-487 and T-490, and of T-508 to T-512 (§11.9), as partial; no criterion becomes verified while its gate is NOT RUN. The foundation gates passed in a partial run, which changes no foundation criterion's status. The counts are 12 verified, 80 partial and 37 unverified, of 129.

## 11. Contract amendment: explicit artifact release

| Attribute | Value |
|---|---|
| Status | Adopted by the maintainer on 2026-12-02, as written, including the nine choices in §11.1 |
| Document headers | Brought to the adopted baseline with the adoption: the headers of `docs/prp/PRP-000-MASTER.md` and `docs/prp/PRP-002-RETRIEVAL.md` and the `Architecture baseline` row of `docs/contracts/PROVIDER_CONTRACT.md` name Revision 14, Checkpoint 013, with AD-365 to AD-435, T-384 to T-512 and TC-001 to TC-058 where each carries them. The Provider Contract's own revision (05) is unchanged |
| Baseline | Architecture and decision register Revision 14, Documentation Checkpoint 013 (from Revision 13, Checkpoint 012); Tool Contract revision 07 (from 06), wire contract 1.0 unchanged |
| Identifiers | AD-435, T-508 to T-512, TC-058, normative in the adopted documents |
| Requested by | The maintainer, 2026-12-02, after reviewing the artifact store (§10): consumers get an explicit way to say "I have it", in addition to the release that follows a completed delivery |

This section holds the exact text of each change, as applied to the adopted documents, with where it goes. The adopted documents are authoritative; this section records what changed in them. Adding a tool, closed input and result objects and the existing envelope shape is an additive change to wire contract 1.0 (TC-047): no existing definition, tool record or field changes, so no incompatible contract revision is needed.

### 11.1 Behavior, and the adopted choices

`artifact_release` is a synchronous tool. Its input is the artifact URI (the same pattern as `artifact_get`) and the usual synchronous `execution` options. A successful answer is `completed` with `{"artifact_uri": ..., "state": "released"}`.

- **Who may release.** Only the artifact's exact owner (application, user, agent and instance), and only while that context is permitted `artifact_release` and has it in its profile. Every other object-level case gets the same `not_found` as `artifact_get`: another owner, an unknown, malformed or forged URI, or a record expired and forgotten. Existence is never disclosed. A context not permitted `artifact_release`, or without it in its profile, gets the same tool-level answer the dispatcher gives for any tool (`unauthorized`, REST 403, when not permitted; `unsupported_capability` when not in the profile), as `artifact_get` does today; that answer says nothing about any artifact.
- **Effect.** Release removes the artifact at once. Its URI then reads as `not_found` on every fetch path, and its bytes return to the artifact budget. A transfer already in progress finishes with the verified bytes first, and the file goes when the last reader ends, exactly as expiry works.
- **Repeat.** Releasing an artifact this owner has already released answers `completed`, `state: released`, for as long as the store remembers the released record; after that it answers `not_found`.
- **Execution.** Release is admitted work like `artifact_get`: it takes an admission slot, has a deadline and is tracked by the shutdown drain. Its `not_found` is REST 404, like the other object tools.

The maintainer confirmed the following choices:

1. **Which records release acts on.** Any record the owner can still see through `artifact_get`: live, or remembered as expired, corrupt or unavailable. Each answers `released`, frees any bytes it still holds and is then remembered as released.
2. **Released records are hidden.** `artifact_get`, the HTTPS download route and MCP `resources/read` answer a released record as `not_found` (HTTPS 404, not the 410 of an expired record). Only a repeated `artifact_release` by the same owner sees it.
3. **Bounded memory.** Released records share the existing bounded memory of ended records (in the current store, at most 1024 remembered at once, each for one artifact lifetime, the oldest forgotten first). Once a record is forgotten its URI reads `not_found` to everyone, the same rule as for expired records.
4. **Revocation.** The revocation re-check removes released records too.
5. **Permission.** Release checks its own permission, `artifact_release` (granted and in the profile, enforced by the dispatcher gate before the handler runs), plus exact ownership (checked by the store). It does not also require `artifact_get`. An artifact still lives only while its publishing principal can reach its owner for `artifact_get`, as now.
6. **Immediate release.** Release frees the space now, rather than shortening the life to the delivery grace (which adds nothing over the delivery acknowledgment), and an in-progress transfer completes.
7. **Profiles.** Built-in profiles that include `artifact_get` (basic, and so technical, advanced and full) get `artifact_release` automatically; operator-defined custom profiles may list it. A credential still needs `artifact_release` granted.
8. **Not-permitted answer.** The uniform `not_found` covers object-level cases only (another owner, unknown, malformed, forged, forgotten). A context not permitted `artifact_release`, or without it in its profile, gets the dispatcher's tool-level answer, the same as for any other tool and as for `artifact_get` today, which discloses nothing about any artifact.
9. **Expired and unavailable answers end.** Once an owner releases a record remembered as expired, corrupt or unavailable, the explicit answer for it (`artifact_expired`, HTTPS 410; `integrity_error`, 409; `artifact_unavailable`, 503) ends and the record reads as `not_found`. AD-394, TC-037 and TC-050 are otherwise unchanged.

### 11.2 TOOL_SCHEMAS.json

Both copies change identically: `docs/contracts/TOOL_SCHEMAS.json` and the packaged byte-identical copy `src/grenslan/contracts/TOOL_SCHEMAS.json` (kept in sync by `scripts/sync-contracts.sh`). The file keeps its two-space indentation; the fragments below are shown at their own top level.

**Top-level `title`** changes from `"Grenslan v0.1 public Tool Contract schemas (TC-057 adopted)"` to:

```json
"title": "Grenslan v0.1 public Tool Contract schemas (TC-057 and TC-058 adopted)",
```

**Top-level `amendment`** changes from `"TC-057 accepted: explicit optional translation and model-assisted OCR, material configuration attribution. No other definitions or tools changed."` to:

```json
"amendment": "TC-058 accepted: explicit artifact release (artifact_release). Adds artifact_release_input, artifact_release_result, artifact_release_output and the artifact_release tool record; no other definitions or tools changed. TC-057 accepted: explicit optional translation and model-assisted OCR, material configuration attribution.",
```

**`$defs`**: three new definitions, inserted directly after `artifact_get_output`. `artifact_release_output` is `artifact_get_output` with its result reference changed to `artifact_release_result`; like every synchronous tool's envelope, it keeps the common status enum and its `oneOf` admits no `accepted` envelope.

```json
{
  "artifact_release_input": {
    "type": "object",
    "properties": {
      "artifact_uri": {
        "type": "string",
        "pattern": "^grenslan://artifacts/[^/?#]+$"
      },
      "execution": {
        "$ref": "#/$defs/SyncExecution"
      }
    },
    "required": [
      "artifact_uri"
    ],
    "additionalProperties": false
  }
}
```

```json
{
  "artifact_release_result": {
    "type": "object",
    "properties": {
      "artifact_uri": {
        "type": "string",
        "pattern": "^grenslan://artifacts/[^/?#]+$"
      },
      "state": {
        "const": "released"
      }
    },
    "required": [
      "artifact_uri",
      "state"
    ],
    "additionalProperties": false
  }
}
```

```json
{
  "artifact_release_output": {
    "type": "object",
    "properties": {
      "schema_version": {
        "const": "1.0"
      },
      "request_id": {
        "type": "string",
        "minLength": 1,
        "maxLength": 512
      },
      "status": {
        "enum": [
          "completed",
          "partial",
          "accepted",
          "failed",
          "cancelled",
          "timed_out",
          "interrupted"
        ]
      },
      "effective_mode": {
        "enum": [
          "sync",
          "async"
        ]
      },
      "issues": {
        "type": "array",
        "items": {
          "$ref": "#/$defs/Issue"
        }
      },
      "result": {
        "$ref": "#/$defs/artifact_release_result"
      },
      "operation": {
        "$ref": "#/$defs/Operation"
      }
    },
    "required": [
      "schema_version",
      "request_id",
      "status",
      "effective_mode",
      "issues"
    ],
    "additionalProperties": false,
    "oneOf": [
      {
        "properties": {
          "status": {
            "enum": [
              "completed",
              "partial"
            ]
          }
        },
        "required": [
          "result"
        ],
        "not": {
          "required": [
            "operation"
          ]
        }
      },
      {
        "properties": {
          "status": {
            "enum": [
              "failed",
              "cancelled",
              "timed_out",
              "interrupted"
            ]
          },
          "issues": {
            "minItems": 1
          }
        },
        "not": {
          "required": [
            "operation"
          ]
        }
      }
    ],
    "allOf": [
      {
        "if": {
          "properties": {
            "status": {
              "const": "partial"
            }
          }
        },
        "then": {
          "properties": {
            "issues": {
              "minItems": 1
            }
          }
        }
      }
    ]
  }
}
```

**`tools`**: a new record, inserted directly after `artifact_get`.

```json
{
  "artifact_release": {
    "description": "Release an owned retained artifact: its URI stops resolving and its bytes are freed.",
    "inputSchema": {
      "$ref": "#/$defs/artifact_release_input"
    },
    "outputSchema": {
      "$ref": "#/$defs/artifact_release_output"
    },
    "async_supported": false,
    "contract_decisions": [
      "TC-037",
      "TC-058"
    ],
    "architecture_decisions": [
      "AD-394",
      "AD-397",
      "AD-430",
      "AD-435"
    ],
    "acceptance_criteria": [
      "T-421",
      "T-490",
      "T-508",
      "T-509",
      "T-510",
      "T-511",
      "T-512"
    ]
  }
}
```

### 11.3 TOOL_CONTRACT.md

**Header table.** Four rows change:

```markdown
| Architecture baseline | v0.1, Revision 14, Checkpoint 013 |
| Contract revision | 07 |
| Review round | TC-5, TC-057 and TC-058 amendments |
| Status | Adopted: TC-001 through TC-058 |
```

and the `Date` row becomes the approval date, 2026-12-02. In the paragraph under the table, "the companion machine-readable registry TOOL_SCHEMAS.json and TC-5 and TC-057 semantic rules govern exact wire details" becomes:

```markdown
the companion machine-readable registry TOOL_SCHEMAS.json and TC-5, TC-057 and TC-058 semantic rules govern exact wire details
```

**TC-043, second paragraph**, replaced by:

```markdown
Basic, technical, advanced, full and operator-defined custom profiles expose appropriate tools under applicable authorization. Visibility is not authority. The basic profile includes web_search, web_open, web_read, web_find, image_search, artifact_get and artifact_release; technical adds document and verification, advanced adds explicit browser interaction, full exposes enabled and authorized functions.
```

**TC-054, first sentence of the second paragraph**, replaced by:

```markdown
Basic profile includes web_search, web_open, web_read, web_find, image_search, artifact_get, artifact_release and capability/operation support as authorized.
```

**TC-047, first sentence of the second paragraph**: "canonical public registry of 32 tools" becomes "canonical public registry of 33 tools".

**TC-056, first sentence**: "for each of the 32 tools" becomes "for each of the 33 tools".

**TC-056 tool inventory table**: a new row directly after the `artifact_get` row:

```markdown
| `artifact_release` | TC-037, TC-058 | AD-394, AD-397, AD-430, AD-435 | T-421, T-490, T-508, T-509, T-510, T-511, T-512 | Sync |
```

The "Design validation performed" list and TC-057's "All 32 public tools remain" record what was checked at those reviews and stay as written.

**Acceptance boundary**, first sentence, replaced by:

```markdown
TC-047 through TC-056 and the companion registry are accepted; TC-057 and TC-058 supplement the contract.
```

**New section TC-058**, inserted after TC-057 and before "Review record":

```markdown
## TC-058: Explicit artifact release

**Status:** Accepted. **Authority:** AD-394, AD-397, AD-408–409, AD-412, AD-430, AD-435.

This is an additive amendment to wire contract 1.0. It adds one tool, `artifact_release`, with three schema definitions (`artifact_release_input`, `artifact_release_result`, `artifact_release_output`) and its registry record. No existing definition or tool record changes.

`artifact_release` takes `artifact_uri` (the `grenslan://artifacts/<opaque-id>` form) and optional synchronous `execution`. It is synchronous only. A successful release answers `completed` with the same `artifact_uri` and `state: released`.

Only the artifact's owner may release it: the exact application, user, agent and instance context it was published for, while that context is permitted `artifact_release` and the tool is in its profile. Release does not require `artifact_get` permission. Every other object-level request (another owner, or an unknown, malformed, forged or forgotten URI) fails with the same `not_found` issue that `artifact_get` gives for an unknown artifact, so the answer never discloses whether the artifact exists. On REST it is HTTP 404 (TC-050). A context not permitted `artifact_release`, or without it in its profile, receives the same tool-level answer as for any other tool (TC-048, TC-050), which discloses nothing about any artifact.

Release acts on any record its owner can still see through `artifact_get`: a live artifact, or one remembered as expired, corrupt or unavailable. It removes the artifact at once. Afterwards `artifact_get`, `GET /api/v1/artifacts/{artifact_id}` and MCP `resources/read` answer the URI as an unknown artifact (`not_found`, HTTP 404), and the artifact's bytes return to the artifact storage budget. A transfer already in progress completes with the verified bytes; the retained file is removed, and its bytes freed, when the last active reader ends. A release by the owner ends the explicit expired or unavailable answer for that record; TC-037 and TC-050 are otherwise unchanged.

A repeated release by the same owner answers `completed` with `state: released` while the service still remembers the released record in its bounded record of ended artifacts; after that it answers `not_found`. Released records are removed on revocation like other records.

Release is admitted synchronous work: it takes an admission slot, is bounded by the call's deadline and is tracked by the shutdown drain. A consumer that wants the bytes keeps its own copy before releasing; release is not a recovery or undo operation.

The canonical TOOL_SCHEMAS.json incorporates this amendment. 33 public tools; 127 shared definitions.
```

**Review record table**: a new last row:

```markdown
| TC-058 | Explicit artifact release amendment | Accepted |
```

and the closing paragraph under the table is replaced by:

```markdown
TC-057 adopts no new architecture decision or acceptance criterion. TC-058 is adopted with AD-435 and acceptance criteria T-508–512, in Architecture Revision 14, Checkpoint 013. No runtime conformance tests have been executed by this contract. This revision is the adopted Tool Contract implementation baseline; no architecture acceptance test has been executed.
```

### 11.4 DECISION_REGISTER.md

**Header table**: `Document revision` 13 becomes 14, `Documentation checkpoint` 012 becomes 013, `Date` becomes the approval date, 2026-12-02, and `Status` becomes:

```markdown
| Status | Adopted foundational architecture through Round 10; project naming adopted; resolver selection and secure DNS adopted; explicit artifact release adopted |
```

**Register authority**: "the current Revision 13 baseline" becomes "the current Revision 14 baseline", and after the AD-434 sentences ("…and changes no other decision.") this is inserted:

```markdown
AD-435 is accepted by the maintainer on 2026-12-02, following the artifact store review (`docs/implementation/RETRIEVAL-VALIDATION.md` §10 and §11). It adds explicit artifact release, with T-508–512, and the `artifact_release` tool (Tool Contract TC-058); it changes no other decision.
```

**Counts table** becomes:

```markdown
| Active decisions | Active acceptance criteria | Next decision | Next test |
|---:|---:|---|---|
| 71 | 129 | AD-436 | T-513 |
```

**New section**, after AD-434's `**Conformance:** T-504–507.` line, replacing the final line `Next unused decision ID: AD-435. Next unused test ID: T-508.`:

```markdown
## Artifact release

### AD-435 — Explicit artifact release

**Status:** Accepted (maintainer approval, 2026-12-02)

Grenslan SHALL provide `artifact_release`, a synchronous tool by which a consumer releases a retained artifact it no longer needs, in addition to the release that follows a completed delivery.

Only the artifact's owner, the exact application, user, agent and instance context it was published for, SHALL be able to release it, and only while that context is permitted `artifact_release` and the tool is in its profile. Release SHALL NOT require `artifact_get` permission. Every other object-level request, including another owner or an unknown, malformed, forged or forgotten reference, SHALL receive the same not-found outcome as `artifact_get`, and SHALL NOT disclose whether the artifact exists. A context not permitted `artifact_release`, or without it in its profile, SHALL receive the same tool-level answer as for any other tool, which SHALL NOT disclose anything about any artifact.

Release SHALL act on any record its owner can still see through `artifact_get`: a live artifact, or one remembered as expired, corrupt or unavailable. It SHALL take effect at once: afterwards `artifact_get`, the HTTPS download route and MCP resource reads SHALL answer the reference as an unknown artifact, and the artifact's bytes SHALL return to the artifact storage budget. A transfer already in progress SHALL complete with the verified bytes; the retained bytes are then removed when the last active reader ends. A release by the owner ends the explicit expired or unavailable answer for that record. Revocation SHALL remove released records as it removes other records.

A repeated release by the same owner SHALL answer released while the service still remembers the released record in its bounded record of ended artifacts, and not found after that. The record of ended artifacts SHALL remain bounded.

Release SHALL be admitted synchronous work, subject to admission, the call's deadline and the shutdown drain. Artifact delivery, expiry, revocation and the consumer's own durable copies are otherwise unchanged (AD-394, AD-430).

**Conformance:** T-508–512.

Next unused decision ID: AD-436. Next unused test ID: T-513.
```

### 11.5 ARCHITECTURE.md

**Header table**: the same four rows as the decision register (Revision 14, Checkpoint 013, the approval date, 2026-12-02, and the `Status` text above).

**§10 Working tool inventory.** After "Round 10 adopts the working inventory of 32 tools below." insert "AD-435 adds `artifact_release`, for 33." The `Delivery and verification` row becomes:

```markdown
| Delivery and verification | `artifact_get`, `artifact_release`, `source_verify`, `quotation_verify`, `citation_get` |
```

**§17.2, the basic profile sentence**, replaced by:

```markdown
Basic profile: web_search, web_open, web_read, web_find, image_search, artifact_get, artifact_release.
```

**§17.6 Round 10 acceptance criteria**: after T-507, append:

```markdown
- [ ] T-508: only an artifact's owner, permitted `artifact_release`, can release it. Another application, user, agent or instance, and an unknown, malformed, forged or forgotten reference, all receive the same not-found answer, indistinguishable from one another. A context without `artifact_release` permission or profile receives the same tool-level answer as for any other tool, whether or not the artifact exists.
- [ ] T-509: after a release, `artifact_get`, the HTTPS download route and MCP resource reads all answer the reference as an unknown artifact.
- [ ] T-510: a transfer in progress when its artifact is released completes with the verified bytes.
- [ ] T-511: repeating a release while the released record is remembered answers released; once it is forgotten, the answer is not found.
- [ ] T-512: released bytes return to the artifact storage budget at once, or when the last active reader ends.
```

**New §20**, inserted after §19 "Outbound name resolution"; the current §20 is renumbered §21 and replaced as below.

```markdown
## 20. Explicit artifact release

A consumer that has what it needs from a retained artifact can release it with `artifact_release`, instead of waiting for expiry or for the release that follows a completed delivery. Only the artifact's owner can release it, under its own `artifact_release` permission; any other request gets the same not-found answer as `artifact_get`, so release never discloses or removes another owner's artifact. Release frees the artifact's storage at once and its reference stops resolving on every delivery path. A transfer already sending verified bytes finishes first, and the storage it holds is freed when it ends. A repeated release answers released while the service still remembers the record, in the same bounded record that keeps expired artifacts.

| Decision | Requirement |
|---|---|
| AD-435 | Explicit artifact release |

## 21. Documentation checkpoint 013

Round 10 remains adopted with current MCP compatibility only, URI-first large-artifact delivery and mandatory HTTPS for all consumer-facing network interfaces. The foundational architectural review is closed; all active implementation requirements target v0.1. Grenslan is adopted under AD-433. Revision 14 supersedes Revision 13 (Checkpoint 012) as the implementation baseline. It adds AD-435, explicit artifact release, approved by the maintainer on 2026-12-02, with acceptance criteria T-508–512 and the `artifact_release` tool (Tool Contract TC-058); no other requirement is changed. Revision 13 added AD-434, resolver selection and secure DNS, with T-504–507. Historical IDs remain reserved, not implementation requirements. Acceptance criteria remain unexecuted until implementation and recorded validation; their status is recorded in `docs/implementation/ACCEPTANCE-STATUS.md`.

| Item | Count or identifier |
|---|---|
| Active accepted decisions | 71 (AD-365–435) |
| Pending architectural decisions | 0 |
| Active acceptance criteria | 129 (T-384–512) |
| Next decision | AD-436 |
| Next test | T-513 |
| Next activity | Continue PRP-002 (retrieval) implementation |
```

### 11.6 Other documents that follow from the amendment

These follow from the amendment and are listed so the full effect is visible. The PRP-002 scope change is part of what the maintainer approved; the rest is editorial:

- **`docs/contracts/PROVIDER_CONTRACT.md`**, the tool-to-provider table: the row `| artifact_get, citation_get | Core authorized resource/citation resolution; no provider recapture |` becomes `| artifact_get, artifact_release, citation_get | Core authorized resource/citation resolution and owner release; no provider recapture |`. No provider interface changes: release is core-only. In its header, the `Public Tool Contract` row becomes `Revision 07, TC-001 through TC-058 accepted`; the Provider Contract revision (05) and its PC decisions do not advance, since no PC decision changes. Its `Architecture baseline` row, stale since AD-434, and the header of `docs/prp/PRP-000-MASTER.md` are brought current with the adoption (Document headers, above).
- **`docs/prp/PRP-002-RETRIEVAL.md`.** PRP-002 says "No public schema additions", caps the milestone at 15 implemented public tools and describes its artifact delivery as adding no public endpoint and no public contract change. The adopted amendment changes its scope as well. Release is implemented by the R07.1 follow-ups, a work package under R07. The exact changes:
  - **§3.2**, the sentence "This is a sequencing refinement for maintainer review, not a change to public contract or product scope." becomes:

    ```markdown
    This is a sequencing refinement for maintainer review, not a change to public contract or product scope. The one public addition, the `artifact_release` tool (AD-435, Tool Contract TC-058), is a separately approved contract amendment implemented by the R07.1 follow-ups under R07; it is served through the existing MCP and REST tool endpoints and adds no new endpoint.
    ```

  - **§6**, a new row directly after the `artifact_get` row:

    ```markdown
    | artifact_release | Owner-only release of retained artifacts (AD-435, TC-058) |
    ```

    and in the paragraph after the table, "plus minimal artifact_get are a maximum of 15 implemented public tools" becomes "plus minimal artifact_get and artifact_release are a maximum of 16 implemented public tools", and "No public schema additions." becomes "No public schema additions other than the adopted `artifact_release` amendment (TC-058)."
  - **§7 gate table**, the R-G11, R-G19 and R-G22 rows become:

    ```markdown
    | R-G11 | Cross-app/user identical agent-name fixtures cannot access/reuse cookies, storage, profile, downloads, temporary files or page handles, or release another context's artifacts; clean reuse; distinct trust-domain stronger isolation; missing boundary fails closed | T-420, T-424–425, T-432, T-508 |
    | R-G19 | Authorized artifact_get + HTTPS binary GET + applicable MCP resource reads return exact retained original/screenshot bytes; ID guessing/cross-context denied, no secret URLs; expire/corrupt/missing resource explicit, active authorized read protected from ordinary eviction; owner-only artifact_release hides the artifact on every path, lets a transfer in progress complete and repeats idempotently | T-413, T-417, T-421–422, T-439–440, T-487, T-490, T-497–498, T-508–511 |
    | R-G22 | Browser crash, worker failure, session expiry, service shutdown/restart, interrupted staging, storage quota and cleanup; no silently recreated session or automatic replay; no unverified bytes published; retained authorized artifacts independent of session closure; released bytes return to the artifact budget at once or when the last reader ends | T-424, T-436, T-439–440, T-445, T-512 |
    ```

  - **§7.1**, "Maintain the full conformance ledger (124 criteria since AD-434)." becomes "Maintain the full conformance ledger (129 criteria since AD-435)."
  - **§10**, a dated maintainer note inserted after the note on deferring the alternative browser evaluation and before "The text below is the proposal as reviewed.":

    ```markdown
    The maintainer amended this PRP on 2026-12-02, after adopting AD-435 (explicit artifact release, Revision 14) from the artifact store review (RETRIEVAL-VALIDATION §10 and §11):

    - The R07.1 follow-ups, a work package under R07, implement the `artifact_release` tool (Tool Contract TC-058). It is the one public schema addition in this milestone, made by that approved amendment, and the milestone's maximum becomes 16 implemented public tools.
    - Gates R-G11, R-G19 and R-G22 measure it, mapped to T-508 to T-512, and the conformance ledger counts 129 criteria.
    ```

  - The PRP-002 header rows (Architecture Revision 12, AD-365 through AD-433, T-384 through T-503, TC-001 through TC-057) were not advanced when AD-434 was adopted; they are brought current with the adoption (Document headers, above).
- **`README.md`**: the project status line names Revision 14, Documentation Checkpoint 013.
- **`docs/implementation/ACCEPTANCE-STATUS.md`**: five new rows, T-508 to T-512, recorded as `unverified` until gate runs show them, and the total becomes 129. The header's range "(T-384 to T-507)" becomes "(T-384 to T-512)". `tests/unit/test_acceptance_status.py` pins the total at 124 and changes with it.
- **This record**: the header's `Architecture` row names Revision 14, Checkpoint 013, and §10.3's limitation "There is no explicit release call" is replaced once release is implemented.

### 11.7 Implementation consequences

These are implemented as §11.9 records.

- **Handler.** A new `ArtifactReleaseHandler` beside `ArtifactGetHandler` (`src/grenslan/service/artifact_tools.py`), and a store operation in `src/grenslan/service/artifacts.py` that checks exact ownership, takes the record out of the index, frees its bytes now or when the last reader exits, and remembers it as released in the existing ended-record memory. `artifact_get`, the HTTPS route and MCP reads treat a released record as not found; the revocation re-check removes it.
- **Dispatch and runner.** `artifact_release` joins `ADMITTED_SYNC_TOOLS` and `TOOL_REQUIREMENTS` (no provider capability) in `src/grenslan/server/runner.py`, the handler map, `capabilities_get`'s notes, and `_OBJECT_TOOLS` in `src/grenslan/service/dispatch.py` so its `not_found` is REST 404. It is bounded by the synchronous deadline like `artifact_get`.
- **Profile set.** `_BASIC` in `src/grenslan/service/profiles.py` gains `artifact_release`, so the basic, technical, advanced and full profiles all expose it, and custom profiles may list it.
- **Permission.** The caller's `artifact_release` permission and profile are enforced by the existing dispatcher gate (`_gate` and the profile check in `src/grenslan/service/dispatch.py`) before the handler runs, as for every tool; the store checks only exact ownership. `artifact_release` becomes a registered tool name, so credential `permissions` lists in the service configuration accept it; no configuration schema change is needed. Operators grant it explicitly. `examples/` and `SERVICE-CONFIGURATION.md` show it alongside `artifact_get`.
- **Tests pinned to the registry.** `tests/unit/contracts/test_adopted_contract_files.py` and `tests/unit/contracts/test_registry.py` pin 32 tools and become 33; `tests/unit/service/test_profiles.py` follows the profile change.

### 11.8 Checks of the amendment text

Before adoption, the amended `TOOL_SCHEMAS.json` was built in a scratch copy from the current file, with the insertions and the two top-level changes above and nothing else (174 changed lines, all insertions apart from `title` and `amendment`), and loaded with the repository's `ToolRegistry` (`uv run python`, jsonschema Draft 2020-12):

- The registry document and every tool's projected input and output schema are valid against the Draft 2020-12 meta-schema. The registry has 33 tools and 127 shared definitions.
- Input accepted: a URI alone; a URI with `execution` `{"mode": "sync", "timeout_ms": 5000}`. Input rejected: no URI; `grenslan://artifacts/a/b`; an `https://` URI; `execution.mode` `async`; an `artifact_get` field (`delivery`); forged context fields (`application_id`, `user_id`).
- Output accepted: `completed` with `{"artifact_uri", "state": "released"}`; `failed` with one `not_found` issue. Output rejected: a result without `state`; `state` `expired`; `completed` without a result; `failed` without an issue.

No service code, contract file or test was changed for these checks.

### 11.9 Implementation and validation

`artifact_release` is implemented as §11.1 to §11.7 describe:

- **Store** (`src/grenslan/service/artifacts.py`): `ArtifactStore.release(context, artifact_id)` finds the record, live or remembered, by exact owner (application, user, agent and instance) and answers the same `not_found` for anything else. A live record is ended as `released` through the same path as expiry, so its file and bytes go at once, or when the last open delivery exits. A record remembered as expired, corrupt or unavailable has already given up its bytes and is re-marked `released`, keeping its place and keeping time in the bounded memory of ended records. `describe` and `deliver` treat a released record as not found; the revocation re-check removes released records with the rest. `Availability` gains `released`, which never reaches an `artifact_get` answer.
- **Permission.** The dispatcher gate checks `artifact_release` permission and profile before the handler runs, as for every tool; the store checks ownership only and does not require `artifact_get`.
- **Tool** (`src/grenslan/service/artifact_tools.py`): `ArtifactReleaseHandler` answers `completed` with `{"artifact_uri", "state": "released"}`; a malformed URI is `not_found`. `capabilities_get` notes that release takes effect at once and that a transfer in progress completes.
- **Dispatch and runner:** `artifact_release` is in `TOOL_REQUIREMENTS` (no provider capability), `ADMITTED_SYNC_TOOLS` (admission, deadline and drain) and `_OBJECT_TOOLS` (REST 404). The basic profile, and so every built-in profile, includes it.

A transfer in progress completes whenever the release arrives, including while an HTTPS download, an MCP read or an inline `artifact_get` is still verifying the bytes: the re-check after hashing (`ArtifactStore.delivery_refusal`) asks whether the delivery's own record is still held by its context, live or remembered as released, and whether that context may still fetch. Revocation, a lost permission, a record that was forgotten, and expiry, corruption or unavailability found meanwhile still stop it as before, also when the owner releases the record after it ended that way: the store keeps what a record was when it was released (`released_from`), and only the release of a live artifact lets the delivery go on.

| Area | Tests |
|---|---|
| Store (`tests/unit/service/test_artifacts.py`) | `test_only_the_owner_releases_and_others_see_not_found`, `test_released_artifact_is_not_found_on_every_path`, `test_release_during_a_download_lets_it_finish`, `test_repeated_release_is_idempotent_until_forgotten`, `test_released_bytes_return_to_the_artifact_budget`, `test_release_of_an_expired_or_corrupt_record_answers_released` (expired, corrupt, unavailable), `test_release_without_artifact_get_permission_still_releases_own_artifact`, `test_revocation_removes_released_records`, `test_an_open_delivery_survives_release_but_not_other_endings`, `test_a_release_after_another_ending_does_not_let_an_open_delivery_go_on` (expired, corrupt, unavailable) |
| Tool and dispatch (`tests/unit/service/test_artifact_tools.py`) | `test_only_the_owner_releases_and_others_see_not_found`, `test_release_without_permission_or_profile_gets_the_tool_level_answer`, `test_released_artifact_is_not_found_on_every_path` (three delivery modes), `test_repeated_release_is_idempotent_until_forgotten`, `test_released_bytes_return_to_the_artifact_budget`, `test_release_without_artifact_get_permission_still_releases_own_artifact`, `test_release_of_malformed_uris_is_not_found`, `test_artifact_release_is_in_the_basic_profile`, `test_capabilities_get_lists_artifact_release_with_its_note` |
| HTTPS (`tests/integration/ingress/test_artifacts_http.py`) | `test_rest_release_is_owner_only_and_hides_the_artifact_on_every_path`, `test_release_during_an_https_download_lets_it_finish` (48 MiB), `test_release_during_hashing_still_sends_the_verified_bytes`, `test_release_without_artifact_get_permission_still_releases_own_artifact` |
| MCP (`tests/integration/ingress/test_artifacts_mcp.py`) | `test_mcp_tools_call_releases_and_the_resource_is_then_not_found`, `test_release_during_hashing_still_returns_the_verified_bytes` |
| Inline `artifact_get` (`tests/unit/service/test_artifact_tools.py`) | `test_inline_get_released_during_hashing_still_returns_the_verified_bytes` (the answer carries the bytes and the descriptor as the delivery found it), `test_inline_get_ended_during_hashing_is_refused_without_bytes` (expired, revoked) |

The registry, profile and minimal-request tests follow the 33-tool registry. `tests/retrieval-gates.toml` carries the amended R-G11, R-G19 and R-G22 titles and T references and lists the new tests.

The suite, the repository checks and the gate runs covering these tests are recorded in §10.4.

T-508 to T-512 are recorded `partial` in `ACCEPTANCE-STATUS.md`: their portion is shown with test-supplied artifacts, and R-G11, R-G19 and R-G22 are NOT RUN in the gate run of §10.4 (`RETRIEVAL-GATES-2026-12-03-partial.md`), every listed test that ran passing. The counts are 12 verified, 80 partial and 37 unverified, of 129.

## 12. Released availability

| Attribute | Value |
|---|---|
| Status | Adopted by the maintainer on 2026-12-02, for the complete and the partial inline answer, with the registry's amendment note and `artifact_get` traceability updated |
| Baseline | Architecture and decision register Revision 15, Documentation Checkpoint 014; Tool Contract revision 08; wire contract 1.0 unchanged |
| Identifiers | AD-435 amended; acceptance criterion T-513; next unused test ID T-514 |

An inline `artifact_get` that completes after its owner released the artifact during verification (§11.9) answers with the verified content and a descriptor that reports `availability: released`. The descriptor is the one the delivery found, with only its availability changed. An over-limit inline answer released the same way is `partial` with that descriptor. `artifact_get`, the HTTPS download route and MCP `resources/read` still answer a released artifact as `not_found`, so these inline answers are the only place the value appears.

The `Artifact` schema's `availability` enum gains `released` in both copies of `TOOL_SCHEMAS.json`. The rule that an `available` artifact carries its media type, size and digest is unchanged; a released answer carries them too, from the descriptor the delivery found. `Citation` availability is unchanged: a citation of a released artifact resolves as not found.

The store builds the answer's descriptor when it is asked for, so a release that lands while the bytes are read is reported too (`src/grenslan/service/artifacts.py`): the full answer takes it from `Delivery.complete()`, and the partial answer from `Delivery.current()`, both after the re-check that follows hashing (`src/grenslan/service/artifact_tools.py`).

| Test | Shows |
|---|---|
| `tests/unit/service/test_artifact_tools.py::test_inline_get_released_during_hashing_still_returns_the_verified_bytes` | the full inline answer carries the verified bytes and `availability: released`, and validates against the output schema; the next lookup is `not_found` |
| `tests/unit/service/test_artifact_tools.py::test_an_over_limit_inline_get_released_during_hashing_reports_released` | the over-limit answer is `partial`, omits the content and reports `availability: released` |
| `tests/unit/service/test_artifact_tools.py::test_an_over_limit_inline_get_released_while_its_bytes_are_read_reports_released` | a release after verification, while the bytes are read, is reported as `released` in the partial answer |

Validation at `5472c34` on this host: `uv run pytest tests/unit --ignore=tests/unit/network` 2216 passed; `uv run pytest tests/unit/network` 372 passed, 1 skipped; `uv run pytest tests/integration` 200 passed, 65 skipped; ruff and mypy clean. `scripts/gate-evidence.sh --milestone retrieval --gate R-G11 --gate R-G19 --gate R-G22 --gate R-G18` on a clean tree wrote `evidence/RETRIEVAL-GATES-2026-12-03-partial-2.md`: R-G11 12/0/1, R-G19 78/0/0, R-G22 24/0/4 and R-G18 1/0/0 (pass/fail/not run), each NOT RUN only through its recorded unverified entries; the tests not run need the browser runtime. T-513 is partial.

At `de93aed`, which adds the read-window test and the wording for the partial answer, `scripts/gate-evidence.sh --milestone retrieval --gate R-G19` on a clean tree wrote `evidence/RETRIEVAL-GATES-2026-12-03-partial-3.md`: R-G19 79/0/0, NOT RUN only through its recorded unverified entries. The affected tests (`tests/unit/contracts`, the acceptance and gate-evidence checks, `tests/unit/service/test_artifact_tools.py` and `tests/integration/ingress`) passed: 728.

## 13. Browser navigation (R05.2a)

R05.2 (PRP-002 §5 R05, bullets 3 to 6) is split by the maintainer into R05.2a, recorded here, and R05.2b (`browser_observe`, element handles and DOM and screenshot artifacts). R05.2a adds the approved browser private CA of Revision 16, `browser_navigate`, page-state IDs, same-session conflicts, the handling of a lost browser during navigation, and the T-425 isolation tests.

Requirements implemented, in part: AD-428 and AD-400 with PC-036 (approved private CAs for a browser provider, T-514), PC-031 and PC-032 (page state issued by the core; bounded readiness), TC-049 (meaningless argument combinations are invalid), TC-050 and TC-053 (conflicting same-session actions refused, REST 409), AD-397, AD-399 and AD-403 (session state isolated by context and by session). Criteria: portions of T-394 (none yet), T-396, T-420, T-424, T-425, T-426, T-427 and T-514. Gates: R-G06, R-G07 and R-G11, each in part, and R-G15 (§13.5).

### 13.1 Behavior

- **Private CA.** `browser.private_ca_ref` names a protected reference resolved like `endpoint.private_ca_ref`. The provider reads it when it starts, writes the verified PEM text to a provider-owned file of mode 0600 in a directory of mode 0700, and passes that file to every worker as its one added trust anchor; the browser's public roots stay. A reference that cannot be read as CA certificates leaves the provider unavailable at startup with a `provider_unavailable` issue naming `/browser/private_ca_ref` and the reference, before any worker is launched. The anchor file is removed at shutdown. Without a reference nothing is added.
- **`browser_navigate`.** The handler refuses, with `invalid_request`, a `selector` without `wait_until: "selector"` and a selector longer than 1024 characters. `wait_until` defaults to `load`. Selector readiness polls the fixed function `(s) => document.querySelector(s) !== null` in the main frame with the selector as its argument, so Playwright's selector engines (`text=`, `xpath=`, `>>`) have no meaning; a selector the browser cannot parse is `invalid_request`. The navigation deadline is the smaller of the request's deadline and the worker's `navigation_timeout_s`. Nothing committed by the deadline answers `timed_out`; a committed page whose readiness was not reached answers `partial` with `complete: false` and a `timeout` issue. The controller reports the document response's final status and Retry-After as `BrowserPage.http_status` and `BrowserPage.retry_after_ms` and adds no issue for them (PC-067); the core maps the status with the shared table of TC-062 (`src/grenslan/retrieval/status.py`): a final 401 answers `partial` with the page and an `unauthorized` issue, a 403 or 407 an `access_restricted` issue, a 429 a retryable `rate_limited` issue with `retry_after_ms` when the Retry-After is known, and any other final status of 400 or more a `retrieval_failed` issue naming the status, retryable for 408, 425, 500, 502, 503 and 504. `browser_navigate` never retries. A final address that is not http(s) is `failed` with `retrieval_failed`. Issue messages are fixed texts: no browser error text, address, proxy detail or provider handle.
- **Pre-check.** Before the browser runs, the handler refuses `access_restricted` a URL that the session provider's network scope refuses, and an IP-literal host that the scope's address rule does not admit (`https://127.0.0.1/`, `https://[::ffff:127.0.0.1]/` and `https://169.254.169.254/` under the public web, for example). It does not resolve host names: a host name that resolves to a prohibited address, and a non-canonical IPv4 form such as `https://2130706433/` or `https://127.1/`, which is a host name to the scope, pass it and are refused by the worker's egress proxy, which checks every connection. The pre-check adds to the proxy and replaces nothing.
- **Classification rule.** The egress proxy answers every failed tunnel the same way to Chromium, so the browser's error cannot tell a refusal from a network failure. The controller records the URL of every main-frame navigation request, each redirect hop included; when the scope refuses any of them (judging an IP-literal host by its address too), the navigation is `failed` with `access_restricted` and no page, whatever the browser reported. Every other load failure is `network_error`. The proxy remains the only enforcement; the rule only names the outcome. Two cases are named less precisely, and both are still refused: a host name that passes the scope but resolves to a prohibited address reports `network_error`, and so does a load refused because the worker's egress byte budget is exhausted. A non-canonical IPv4 form is named precisely, because Chromium canonicalizes it (`https://2130706433/` becomes `https://127.0.0.1/`) before the request is recorded.
- **Error page after a failure.** Chromium commits its own error page (`chrome-error://chromewebdata/`) to the main frame after a failed load has already been reported, and a navigation started before that commit is interrupted by it. Found by `test_a_non_canonical_ip_literal_is_access_restricted`: the navigation after a refused one was reported `network_error` although the fixture server received its request. A failed navigation therefore waits for that commit, at most `ERROR_PAGE_WAIT_S` (1 s) and never past its deadline, before it answers (`src/grenslan/browser/controller.py`).
- **Page state.** Every navigate that returns a page mints a new `page_state_id`, `ps_` and 32 hexadecimal characters, unrelated to the provider's own page state, and the PageState carries the session's public ID, the final URL, the title, the observation time and `complete`. No `capture` is attached.
- **Title.** A page title is text the page controls. The core omits a title that is empty, longer than 1024 characters or contains a control character (U+0000 to U+001F or U+007F), so the PageState then has no title; this mirrors the response-metadata rule of the direct retrieval provider (`_METADATA_TEXT_LIMIT` and `_CONTROL` in `src/grenslan/retrieval/http.py`). It is applied in the core (`src/grenslan/service/browser_sessions.py`), so it covers every browser provider.
- **Cancellation.** A caller that disconnects or cancels during a navigate has that cancellation forwarded to the provider. The built-in controller races the navigation against it: it stops waiting at once, removes its listeners and answers `cancelled` with a `cancelled` issue, and the page stays the session's page for the next navigate, whose load replaces the one left running in the browser. The core then answers as any canceled invocation does (`cancellation_outcome`: `cancelled`, with the issue naming a disconnect or a cancellation), and the session is free at once, so a following navigate is no `conflict`. A provider that ignores the cancellation is still bounded by its timeout.
- **One page per session.** A session's single page is created on its first navigate and reused. Any other page or window it opens is closed as it opens, and the navigate is `partial` with `complete: false` and an `unsupported_capability` issue saying a popup was closed. A popup that a page opens after its navigate has answered is closed too, and is reported on the session's next PageState.
- **Conflicts.** A navigate on a session already running one fails at once with a retryable `conflict` issue; nothing is queued. A close is never a conflict: it closes the session and the navigate in progress answers `interrupted`. An answer whose every issue is `conflict` or `stale_handle` is dispatch kind `CONFLICT`: REST answers 409 and MCP keeps it a tool result.
- **Lost browser.** A navigate that finds the session's browser gone answers `interrupted`, closes the session and frees its slots at once; a later close reports `state: closed` with the `interrupted` issue. The browser is never relaunched (§9.3).
- **Capabilities.** The provider declares `browser.session` and `browser.navigate`; `browser_navigate` is admitted synchronous work like the session tools, and `capabilities_get` states the navigation note: default readiness, selector rules, one page per session, and the deadline bound.

### 13.2 Maintainer decisions (2026-12-02)

- **T-425 is met by one confined worker per session.** Every session gets its own confined worker: its own user, network, mount and PID namespaces, sandbox, private root, egress proxy and byte budget, and no worker is ever reused. That is the configured stronger isolation for mutually untrusted trust domains; there is no trust-domain configuration. A worker whose required isolation is missing fails explicitly (R-G15, `test_without_the_sandbox_rules_the_worker_fails_closed`).
- **Private CAs for the browser are an operator setting** (`browser.private_ca_ref`, Revision 16), and the end-to-end tests reach the HTTPS lab through it.
- **R05.2 is two packages**, R05.2a and R05.2b, each with its own review and merge.

### 13.3 Limitations

- There is no `browser_observe` yet (R05.2b): a page's contents, links and element handles cannot be read through the public tools, and T-394 stays unverified. Stale and forged element handles are rejected where a handle is used, which is `browser_interact` and `browser_screenshot` (R06).
- A session has one page; popups and new windows are closed and reported, never followed.
- Selector readiness and the selector validity check run in the page's own JavaScript world. A hostile page can replace `document.querySelector`, so a valid selector can read as `invalid_request`, or readiness can be reached or missed at the page's choice. The page controls only its own answer; nothing it does reaches the core beyond that answer.
- The two named-imprecision cases of §13.1 report `network_error` for a refusal.
- A browser private CA that cannot be read is reported when the provider starts (provider unavailable, naming `/browser/private_ca_ref`), not when the configuration is loaded.
- A failed load that commits no error page waits the 1 s bound before it answers.
- The wait for the error page is bounded, so a race remains: an error page that Chromium commits more than 1 s after its failed load can still interrupt the session's next navigate, which then answers `network_error`.
- A page that calls `window.close()` closes the session's only page; the session's next navigate then finds its page gone, answers `interrupted` and the session ends.
- A canceled navigate stops waiting at once, but the browser's own load of that page goes on until the session's next navigate replaces it or the session ends.
- AppArmor behavior stays unverified (§5.7).

### 13.4 Tests

| Area | Tests |
|---|---|
| End to end, real Chromium (`tests/integration/browser/test_real_browser_sessions.py`, through `BrowserSessionStore` and `BrowserNavigateHandler`, provider configured with `browser.private_ca_ref`) | `test_navigate_a_real_session_end_to_end`, `test_navigate_cannot_reach_prohibited_addresses` (lab scope and public-web scope: loopback, `[::1]`, private, link-local, `169.254.169.254`, `https://[::ffff:127.0.0.1]/` and the sentinel's port, each `access_restricted` with no provider navigation; `http://2130706433/` is refused too, but for its scheme, since the scope does not permit plain http), `test_a_non_canonical_ip_literal_is_access_restricted` (the non-canonical https forms `https://2130706433/` and `https://127.1/` under the public web), `test_a_script_request_to_a_prohibited_address_is_refused`, `test_a_huge_page_title_with_control_characters_is_omitted`, `test_a_disconnect_stops_a_real_navigation_and_frees_the_session` |
| Isolation, real Chromium (same file) | `test_sessions_of_one_context_share_no_cookies_or_storage`, `test_sessions_of_different_contexts_share_no_cookies_or_storage`, `test_separate_sessions_run_in_separate_workers` (launcher PIDs, PID, mount and network namespaces, directories), `test_a_closed_session_s_state_is_gone` |
| Controller, real Chromium (`tests/integration/browser/test_browser_navigation.py`) | 14 tests: `load`, `dom_ready` and selector readiness, a selector that never matches, perpetual background work, Playwright engine strings as CSS, an invalid selector, 403 and 404, a refused destination and a refused redirect, a popup, errors without internal detail, and `test_a_navigation_after_a_failed_one_loads` |
| Private CA, real Chromium (`tests/integration/browser/test_browser_provider.py`) | `test_a_registered_provider_trusts_its_private_ca`, `test_without_the_private_ca_the_lab_certificate_is_refused` |
| Unit | `tests/unit/service/test_browser_sessions.py` (navigate, page-state minting, conflicts, close during navigate, lost browser, deadline, title bounding, a disconnect honored by the provider and one bounded by the timeout), `tests/unit/service/test_browser_tools.py`, `tests/unit/browser/test_controller.py` (including `test_a_failed_load_answers_once_the_error_page_is_committed`, `test_a_failed_load_without_an_error_page_waits_only_the_bound` and `test_a_cancellation_during_the_load_answers_canceled_long_before_the_deadline`), `tests/unit/browser/test_provider.py` (private CA), `tests/unit/browser/test_navigation.py`, `tests/unit/config/test_browser_private_ca_schema.py` |
| HTTPS, REST and MCP (`tests/integration/ingress/test_browser_sessions_http.py`) | `test_browser_navigate_is_listed_with_a_navigating_provider`, `test_rest_answers_409_for_a_conflict`, `test_mcp_answers_a_conflict_as_a_tool_result` |

### 13.5 Commands, results and gates

| Command | Result |
|---|---|
| `scripts/browser-gates.sh --gate=R-G06 --gate=R-G11 --gate=R-G22 tests/integration/browser/test_real_browser_sessions.py`, on `a0f9b0d` with this section's tests uncommitted (exploratory) | 14 passed, 1 failed: `test_a_non_canonical_ip_literal_is_access_restricted`, whose refusals were classified correctly but whose following allowed navigation was `network_error`. Investigated in the test image: the navigation was interrupted by the error page Chromium commits after the refused load (§13.1). The evidence partial that run wrote was deleted |
| `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G15 -k "real_browser_sessions or browser_navigation or private_ca or browser_sessions_http or browser_isolation or test_worker"`, on `1c138c1` (clean tree) | In `grenslan:browser-test` (`sha256:756496484bf6c1c2c3b63dda94ffb64da57bd1dcfc3209189b9d33d2202eeab1`) under the worker confinement flags recorded in `evidence/browser/environment.json`, 2026-12-03T08:24:40Z: 70 passed, 1 skipped (the fail-closed test the second run executes), 2446 deselected, 223.8 s. The second run, the no-browser-sandbox R-G15 fail-closed test, passed (1 passed). **The script then exits 1**, as expected: its merge step verdicts R-G14, R-G15 and R-G25 with `--require-demonstrated`, and `-k` deselected the R-G14 and R-G25 tests, so it reports those two NOT RUN. Its report, [`RETRIEVAL-GATES-2026-12-03-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial-4.md), gives R-G14 NOT RUN (53 / 0 / 19), **R-G15 PASS** (70 / 0 / 0) and R-G25 NOT RUN (18 / 0 / 5). Nothing failed |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G06 --gate R-G07 --gate R-G11 --gate R-G15 --import-results evidence/browser/results.json --import-environment evidence/browser/environment.json --import-results evidence/browser/results-no-browser-sandbox.json --import-environment evidence/browser/environment-no-browser-sandbox.json`, on `1c138c1` | Exit 0. [`RETRIEVAL-GATES-2026-12-03-partial-5.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial-5.md), `git_commit` `1c138c1`, tree clean. **R-G06 NOT RUN** (31 passing, 0 failing, 0 not run), **R-G07 NOT RUN** (4 / 0 / 0), **R-G11 NOT RUN** (17 / 0 / 0), **R-G15 PASS** (70 / 0 / 0). Every listed negative assertion passed; each NOT RUN comes only from the gate's recorded unverified entries. The host runs the unit and HTTPS tests; the real-Chromium results are imported from the container run above |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G07`, on `6a8903d` (R-G07 lists T-420 and T-421 as unverified as well as T-394) | Exit 0. [`RETRIEVAL-GATES-2026-12-03-partial-6.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial-6.md), `git_commit` `6a8903d`, tree clean: **R-G07 NOT RUN** (4 / 0 / 0), with T-394, T-420 and T-421 NOT RUN as unverified. Its negatives are host unit tests, so nothing is imported. This report supersedes the R-G07 verdict of `partial-5`, which listed only T-394 as unverified |
| `.venv/bin/pytest tests/unit --ignore=tests/unit/network -q`, `.venv/bin/pytest tests/unit/network -q` and `.venv/bin/pytest tests/integration -q`, on the tree of `1c138c1` with only this section's documentation uncommitted | 2322 passed, 185.6 s; 372 passed, 1 skipped (slow), 352.9 s; 203 passed, 90 skipped (the browser-marked tests and two slow tests skip on the host), 172.1 s. No failures |
| The checks of `scripts/check.sh` before its test run: `uv sync --locked --extra browser`, `ruff check`, `ruff format --check`, `mypy` and `python docker/apparmor.py --check` (each through `uv run --locked --extra browser`), on the same tree | Exit 0: ruff clean, 266 files formatted, mypy clean on 258 source files, AppArmor profile check passed. `scripts/check.sh -q` itself was not run, because its test run repeats the suite above and does not fit in one 600 s command |
| `scripts/browser-gates.sh --gate=R-G06 -k "huge_page_title or disconnect_stops"`, with `test_a_huge_page_title_with_control_characters_is_omitted` and `test_a_disconnect_stops_a_real_navigation_and_frees_the_session` added and the source of `672c768` (before the title bound and the cancellation race) | Both failed, as expected before the fix: the 100 000-character title with control characters was in the PageState, and the disconnected navigate answered `completed` once the stalled response arrived instead of `cancelled`. The evidence partial that run wrote was deleted |
| `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G15 -k "browser_sessions or browser_navigation or browser_provider"`, on `4c173ba` (clean tree) | In `grenslan:browser-test` (`sha256:4f0b95723009673a1db852622894a455bf291eb37ead0a0eb9d895079c212091`) under the worker confinement flags recorded in `evidence/browser/environment.json`, 2026-12-03T09:14:26Z: 41 passed, 2484 deselected, 127.2 s, including both tests above. The second run, the no-browser-sandbox R-G15 fail-closed test, passed (1 passed). **The script then exits 1**, as expected: `-k` deselected the R-G14 and R-G25 tests and the R-G15 isolation tests its merge step requires, so it reports R-G14, R-G15 and R-G25 NOT RUN. Nothing failed; the report that merge step wrote was deleted |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G06 --gate R-G07 --gate R-G11 --import-results evidence/browser/results.json --import-environment evidence/browser/environment.json`, on `c7b63cb` (clean tree; it differs from `4c173ba` only by gate marks on three unit tests) | Exit 0. [`RETRIEVAL-GATES-2026-12-03-partial-7.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial-7.md), `git_commit` `c7b63cb`, tree clean. **R-G06 NOT RUN** (36 passing, 0 failing, 0 not run), **R-G07 NOT RUN** (4 / 0 / 0), **R-G11 NOT RUN** (17 / 0 / 0), each only through its unverified entries. The host runs the unit tests, including the title and cancellation negatives; the real-Chromium results are imported from the container run above. This report supersedes `partial-5` for R-G06 and R-G11 and `partial-6` for R-G07; R-G15 PASS stays recorded in `partial-5`. An earlier run of the same command on `4c173ba` reported R-G06 FAIL only because the three unit negatives lacked their gate mark and were not collected; its report was deleted |
| `.venv/bin/pytest tests/unit --ignore=tests/unit/network -q`, `.venv/bin/pytest tests/unit/network -q` and `.venv/bin/pytest tests/integration -q -m "not browser"`, on `c7b63cb` | 2328 passed, 173.4 s; 372 passed, 1 skipped (slow), 353.4 s; 203 passed, 2 skipped (slow), 90 deselected (browser), 167.1 s. No failures |
| `.venv/bin/mypy`, `.venv/bin/ruff check` and `.venv/bin/ruff format --check`, on `c7b63cb` | mypy clean on 258 source files; ruff clean; 266 files formatted |

Each gate is NOT RUN only through its unverified entries:

- **R-G06:** T-394 needs `browser_observe` (R05.2b), and screenshots and stale-handle rejection R06; T-420 is shown for session IDs, session state and navigation, not yet for observations and artifacts; T-424 for cookies and storage (under R-G11), not for downloads (R06/R07). T-396's readiness portion is covered, so its entry was removed; T-514 is covered by the two real-Chromium private-CA tests and the unusable-reference unit test.
- **R-G07:** T-394, stale and forged element handles, which are issued by `browser_observe` (R05.2b) and rejected where used (R06); T-420 and T-421, because another context's page states and element handles, and guessed or forged ones, cannot be presented until `browser_observe` issues them (R05.2b) and `browser_interact` and `browser_screenshot` take them (R06). Its four negatives show conflicts, close during navigate, a new page state per navigate and another context's session as `not_found`.
- **R-G11:** T-420 as for R-G06; T-424 needs downloads and temporary files (R06/R07); T-432 is proved under R-G15. T-425 is shown by the isolation tests together with the maintainer decision of §13.2.

`ACCEPTANCE-STATUS.md` marks no criterion verified: R-G06, R-G07 and R-G11 are NOT RUN. T-396 and T-514 become partial; T-425 stays partial with the maintainer decision and the isolation evidence; the rows of T-424, T-426 and T-427 add the navigation evidence. The counts become 12 verified, 83 partial and 36 unverified, of 131. The rows of T-396, T-424, T-425, T-426, T-427 and T-514 cite `RETRIEVAL-GATES-2026-12-03-partial-7.md` for R-G06 and R-G11; T-425 keeps `partial-5` for R-G15 PASS. The title bound and the cancellation race add evidence to R-G06 and change no count.

## 14. Hybrid post-quantum TLS and Python 3.15 (Revisions 17 and 18)

Revision 17 (Checkpoint 016) amends AD-428. Consumer-facing endpoints accept only TLS 1.3 with a hybrid post-quantum key exchange; a service that cannot provide one refuses to start; outbound connections offer one first and may complete classically. Python's `ssl` module can select key exchange groups only from 3.15, so Grenslan moved to Python 3.15.2 with OpenSSL 3.5.9: the development environment (`.python-version`, `requires-python = ">=3.15,<3.16"`), lint (`py315`) and typing (`3.15`), the image (`python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e`, OpenSSL 3.5.9), the bundled SearXNG's interpreter and the gates.

Revision 18 (Checkpoint 017) follows from that move. The bundled SearXNG is 2026.12.1 (commit `21ec628`), whose egress behavior is recorded in [SEARXNG-EGRESS.md](SEARXNG-EGRESS.md) §6. PC-013 gains the optional `search.contact_url` and the explicit reporting of bundled engines that SearXNG did not load ([SERVICE-CONFIGURATION.md](SERVICE-CONFIGURATION.md) §7d).

Requirements implemented: AD-428 as amended (T-515, T-516, T-517) and PC-013 as amended (T-518, T-519). A change of runtime invalidates the evidence of every criterion, so every foundation and retrieval gate was run again on 3.15 (§14.5), and `ACCEPTANCE-STATUS.md` cites only those runs.

### 14.1 Behavior

- **Server groups.** The endpoint's TLS context (`src/grenslan/server/tls.py`) sets its minimum to TLS 1.3 and its groups to `X25519MLKEM768:SecP256r1MLKEM768:SecP384r1MLKEM1024`, preferred in that order among the key shares a client sends (`HYBRID_GROUPS`). Classical-only groups, pure `MLKEM768` and TLS 1.2 are refused during the handshake. A client that offers a classical group first and a hybrid group later receives a HelloRetryRequest and completes on the hybrid group. One context serves MCP, REST and artifact delivery, which share the one listener, so the requirement applies to all three before any request is routed.
- **Refusal at the listener.** A refused client gets no application data. The asyncio transport under uvicorn closes the connection without sending a TLS alert, so a refused client reports an unexpected end of file (OpenSSL `unexpected eof while reading`, Python `SSLEOFError`, curl `SSL_ERROR_SYSCALL`) rather than a `handshake_failure` alert. The refusal writes no warning or error trace to the uvicorn or asyncio logs, and the next client is served normally (`tests/integration/ingress/test_hybrid_tls.py`).
- **Startup refusal.** When the TLS library cannot select the hybrid groups, building the context raises `TlsConfigError` with a message that names `ssl.OPENSSL_VERSION`. `grenslan check-config` and `grenslan serve` print that one line and exit nonzero, without a traceback; `serve` fails while validating its configuration, before uvicorn's startup binds the port (`tests/unit/test_cli.py::test_serve_refuses_to_start_on_a_runtime_without_hybrid_groups`, which fails if startup is reached). No configuration, environment variable or flag relaxes the requirement.
- **Outbound offer.** Every outbound TLS context (`outbound_ssl_context()` in `src/grenslan/network/client.py`) offers `*X25519MLKEM768:SecP256r1MLKEM768:SecP384r1MLKEM1024:*X25519:secp256r1:secp384r1` (`OUTBOUND_GROUPS`) with a TLS 1.2 minimum. The `*` gives X25519MLKEM768 and X25519 a key share in the first flight, so a server that supports only classical groups completes in one connection attempt without a HelloRetryRequest. Outbound connections never refuse a classical-only peer. This covers the open web, discovery APIs, an external SearXNG, DoT and DoH resolvers and tracker-rule updates.
- **Certificates.** Certificate validation is unchanged and stays strict: Python 3.13 and later verify with `VERIFY_X509_STRICT`, which Grenslan never turns off. The test CA and every test certificate carry key identifiers, as `grenslan tls new` certificates do.

### 14.2 Maintainer decisions (2026-12-03)

- **D1, require on the endpoint.** The consumer-facing HTTPS listener accepts only TLS 1.3 with a hybrid key exchange; clients that cannot do this are refused during the handshake.
- **D2, offer only outbound.** Outbound connections offer hybrid first but still accept classical, because requiring it there would break retrieval from sites without it.
- **D3, refuse to start.** A TLS library that cannot do hybrid key exchange stops the service. There is no operator switch.
- **D4, Python 3.15.** Grenslan moves to Python 3.15, whose `ssl.SSLContext.set_groups()` and `ssl.SSLSocket.group()` let the server context alone require hybrid and let tests read the negotiated group. A front TLS process, a process-wide OpenSSL configuration (which would also force hybrid outbound, against D2), calls through `ctypes` and `set_ecdh_curve` were rejected.

The same day the maintainer approved Revision 18: the operator's `search.contact_url` is any printable-ASCII value of 1 to 512 characters. Grenslan does not require it to identify anyone or to be reachable, and never supplies one. It is sent in the User-Agent of every bundled engine that uses SearXNG's own User-Agent, and in `keenable`'s `X-Keenable-Title` header. The loaded-engine check runs at startup and on an explicit health refresh (`refresh_health`), which the service does not schedule, so an engine SearXNG stops loading after startup is reported only after Grenslan restarts; an external instance's engines are not checked.

### 14.3 Limitations

- **Clients on OpenSSL 3.0 are refused.** System Python 3.12.3 and curl 8.5.0 on this host use OpenSSL 3.0.13, which has no ML-KEM, and cannot connect (§14.4). A consumer needs OpenSSL 3.5 or a TLS stack with X25519MLKEM768; Python consumers need 3.15 to set the groups themselves or an interpreter built against OpenSSL 3.5. Python `httpx` and `requests` follow the interpreter's `ssl`.
- **Strict X.509 verification applies outbound.** On Python 3.15, outbound verification for open-web retrieval also uses strict X.509 verification (the default since Python 3.13), so some non-conforming public certificate chains, for example a CA certificate without a critical `basicConstraints` or without key identifiers, fail verification.
- **Certificates stay classical.** `grenslan tls new` issues ECDSA P-256 certificates, and an operator's certificates are whatever their issuer provides. Only the key exchange is post-quantum.
- **An operator's private CA must issue Authority Key Identifiers.** Strict verification refuses a certificate below an operator CA that lacks one. For an external SearXNG this is reported as a TLS verification `network_error` when the instance is reached, not at configuration load (`tests/unit/searxng/test_external_credentials.py::test_a_private_ca_without_authority_key_identifier_is_refused`). The requirement is documented for `endpoint.private_ca_ref`, a resolver's `ca_ref` and `browser.private_ca_ref` in SERVICE-CONFIGURATION §7a.
- **Mnemosyne and Zygos are not checked.** Whether they can connect depends on their TLS stacks, which were not tested.
- **Chromium uses its own TLS stack.** The confined browser's outbound connections are governed by Chromium, not `OUTBOUND_GROUPS`; Chromium offers X25519MLKEM768 by default, which makes it offer-only, as D2 requires. This was not measured here.
- **No alert on refusal.** A refused client sees the connection closed rather than a TLS alert (§14.1), so its error message does not say that the key exchange was the reason.

### 14.4 Client matrix

Observed 2026-12-03 against a service started in-process with the fixture configuration of `tests/support/independent_fixtures.py` (a throwaway CA and test credentials only), on `127.0.0.1`, requesting `/`. The Grenslan route answers 404 for `/`, so an HTTP status shows a completed handshake.

| Client | TLS library | Observed |
|---|---|---|
| Node 22.23.3, `https.get` with the fixture CA | OpenSSL 3.5.8 (bundled) | Admitted: HTTP 404 |
| uv CPython 3.15.2, `urllib` | OpenSSL 3.5.9 | Admitted: HTTP 404 |
| The image's `openssl s_client -groups X25519MLKEM768 -tls1_3` (`grenslan:gate`, `sha256:f6e8337f7c5127a36d9efec82051981a8989034541e48de965276e447ee2cc66`) | OpenSSL 3.5.9 | Admitted: `Negotiated TLS1.3 group: X25519MLKEM768`, `TLS_AES_256_GCM_SHA384` |
| The image's `openssl s_client -groups X25519 -tls1_3` | OpenSSL 3.5.9 | Refused: `unexpected eof while reading`, no peer certificate |
| `curl --cacert` (curl 8.5.0) | OpenSSL 3.0.13 (system) | Refused: exit 35, `SSL_ERROR_SYSCALL` |
| `/usr/bin/python3` 3.12.3, `urllib` | OpenSSL 3.0.13 (system) | Refused: `SSLEOFError`, `UNEXPECTED_EOF_WHILE_READING` |
| uv CPython 3.11.13 and 3.13.6, `urllib` | OpenSSL 3.0.16 | Refused: `SSLEOFError` |
| QOR's backend | OpenSSL 3.5.9 per QOR's design | Not tested here |
| Mnemosyne, Zygos | — | Not checked |

uv CPython 3.12.16 and 3.14.10: not tested, not installed on this host.

### 14.5 Commands, results and gates

All runs on this host (WSL2, Linux 5.15.167.4, Docker Engine 29.8.2) on the branch's commits `99e898f` (the listener tests) and `83f03bb` (the gated startup refusal), with the working tree clean of tracked changes. The branch's earlier commits: `53d5e2c` (Revision 17), `c75851f` and `e8b3891` (Python 3.15), `bcb704a` (key identifiers in test certificates), `3de2198` (SearXNG 2026.12.1), `9fd4112` (Revision 18), `f97aa8f` and `828bfbd` (contact value and engine availability), `7eae3b2` (endpoint requirement), `5d3df75` and `37dd27e` (outbound offer).

| Command | Result |
|---|---|
| `.venv/bin/pytest tests/integration/ingress/test_hybrid_tls.py -q` | 3 passed, 3.1 s. The tests use a plain `ssl` socket and expect `ssl.SSLEOFError`, because the listener closes a refused handshake without an alert (§14.1); asyncio's TLS client reports `ConnectionResetError` instead. A copy of the classical test with an injected `uvicorn.error` error record fails, so the log assertion is not vacuous |
| `scripts/gate-evidence.sh --milestone foundation` | Exit 0. [`FOUNDATION-GATES-2026-12-03.md`](evidence/FOUNDATION-GATES-2026-12-03.md), Python 3.15.2, SearXNG `2026.12.1+21ec6283b`, `git_commit` `99e898f`, tree clean: **all 20 gates PASS**, the milestone demonstrated. F-G02 46 / 0 / 0, F-G03 34 / 0 / 0 (with the container certificate replacement), F-G06 152 / 0 / 0. The image it built, `grenslan:gate` `sha256:f6e8337f…`, also served the client matrix |
| `scripts/browser-gates.sh --gate=R-G05 --gate=R-G06 --gate=R-G07 --gate=R-G11` | Exit 0. In `grenslan:browser-test` (`sha256:875e14e2e75358e1112ffcf402ba119f4d5a150349f2fb4b7d3a94afd0f8d0aa`) under the worker confinement flags, 2026-12-03T21:01:31Z: 225 passed, 1 skipped (the fail-closed test the second run executes), 2379 deselected, 713.0 s; the no-browser-sandbox run, 1 passed. No `-k`, so R-G14, R-G15 and R-G25 ran in full. Its merge step wrote [`RETRIEVAL-GATES-2026-12-03-partial-8.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial-8.md): **R-G14, R-G15 and R-G25 PASS** |
| `scripts/gate-evidence.sh --milestone retrieval --import-results evidence/browser/results.json --import-environment evidence/browser/environment.json --import-results evidence/browser/results-no-browser-sandbox.json --import-environment evidence/browser/environment-no-browser-sandbox.json` | Exit 0. [`RETRIEVAL-GATES-2026-12-03.md`](evidence/RETRIEVAL-GATES-2026-12-03.md), every retrieval gate, `git_commit` `99e898f`, tree clean. **PASS:** R-G01 (its foundation run wrote [`FOUNDATION-GATES-2026-12-03-2.md`](evidence/FOUNDATION-GATES-2026-12-03-2.md), all 20 PASS), R-G02 (5 / 0 / 0), R-G05 (6 / 0 / 0), R-G12 (59 / 0 / 0), R-G13 (47 / 0 / 0), R-G14 (72 / 0 / 0), R-G15 (70 / 0 / 0), R-G25 (23 / 0 / 0). **NOT RUN only through their recorded unverified entries:** R-G06 (36 / 0 / 0), R-G07 (4 / 0 / 0), R-G11 (17 / 0 / 0), R-G18 (1 / 0 / 0), R-G19 (79 / 0 / 0), R-G24 (8 / 0 / 0). **NOT RUN with no tests yet:** R-G03, R-G04, R-G08, R-G09, R-G10, R-G16, R-G17, R-G20 and R-G21. R-G22 (25 / 0 / 3) and R-G23 (0 / 0 / 5) had browser tests that the browser run above did not select; the next two runs complete them |
| `scripts/browser-gates.sh --gate=R-G22 --gate=R-G23` | Exit 0. Same image, 2026-12-03T21:38:16Z: 195 passed, 1 skipped, 2409 deselected, 600.8 s; the no-browser-sandbox run, 1 passed. Its merge step wrote [`RETRIEVAL-GATES-2026-12-03-partial-9.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial-9.md): **R-G14, R-G15 and R-G25 PASS** again |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G22 --gate R-G23 --import-results evidence/browser/results.json --import-environment evidence/browser/environment.json` | Exit 0. [`RETRIEVAL-GATES-2026-12-03-partial-10.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial-10.md), `git_commit` `99e898f`, tree clean: **R-G22 NOT RUN** (28 / 0 / 0) and **R-G23 NOT RUN** (5 / 0 / 0), each only through its unverified entries. This report supersedes `RETRIEVAL-GATES-2026-12-03.md` for R-G22 and R-G23 |
| Client matrix (§14.4), with the service of `tests/support/independent_fixtures.py::deployment()` running in-process; `$PORT` was 45974 and `$CA` its throwaway `ca.pem` | |
| `node -e "require('https').get({host:'127.0.0.1',port:$PORT,servername:'localhost',ca:require('fs').readFileSync('$CA'),path:'/'},r=>console.log(r.statusCode)).on('error',e=>console.log(e.code))"` | Exit 0, `404` |
| `curl -sS -o /dev/null -w '%{http_code}\n' --cacert $CA https://localhost:$PORT/` | Exit 35, `000`, `curl: (35) OpenSSL SSL_connect: SSL_ERROR_SYSCALL in connection to localhost:$PORT` |
| `/usr/bin/python3 -I -c "$PROBE" $PORT $CA`, where `$PROBE` prints `sys.version` and `ssl.OPENSSL_VERSION`, then calls `urllib.request.urlopen('https://localhost:'+sys.argv[1]+'/', context=ssl.create_default_context(cafile=sys.argv[2]))` and prints the HTTP status, or the exception. The exact text of `$PROBE` was not kept; this is the description recorded when the probe ran, not a script that can be re-run verbatim | `3.12.3 OpenSSL 3.0.13`, `URLError(SSLEOFError(8, '[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol (_ssl.c:1000)'))` |
| The same probe with `~/.local/share/uv/python/cpython-3.11.13-linux-x86_64-gnu/bin/python3`, `cpython-3.13.6-…` and `cpython-3.15.2-…` | 3.11.13 and 3.13.6 (OpenSSL 3.0.16): `SSLEOFError`; 3.15.2 (OpenSSL 3.5.9): `HTTP 404` |
| `docker run --rm --network host --entrypoint openssl grenslan:gate s_client -connect 127.0.0.1:$PORT -groups X25519MLKEM768 -tls1_3 </dev/null` | Exit 0: `Negotiated TLS1.3 group: X25519MLKEM768`, `TLSv1.3`, `TLS_AES_256_GCM_SHA384`, certificate `CN=localhost` from `CN=Grenslan test CA` (no `-CAfile` was given, so `s_client` notes that it could not verify the chain) |
| `docker run --rm --network host --entrypoint openssl grenslan:gate s_client -connect 127.0.0.1:$PORT -groups X25519 -tls1_3 </dev/null` | Exit 1: `no peer certificate available`, `Negotiated TLS1.3 group: <NULL>`, `SSL routines::unexpected eof while reading` |
| `docker run --rm --entrypoint openssl grenslan:gate version` | `OpenSSL 3.5.9 29 Sep 2026 (Library: OpenSSL 3.5.9 29 Sep 2026)` |
| `.venv/bin/pytest tests/unit --ignore=tests/unit/network -q`, `.venv/bin/pytest tests/unit/network -q` and `.venv/bin/pytest tests/integration -q -m "not browser"`, on `99e898f` | 2398 passed, 171.2 s; 376 passed, 1 skipped (slow), 353.9 s; 209 passed, 2 skipped (slow), 90 deselected (browser), 183.2 s. No failures |
| `.venv/bin/ruff check`, `.venv/bin/ruff format --check` and `.venv/bin/mypy` | ruff clean; 270 files formatted; mypy clean on 261 source files |
| `.venv/bin/pytest tests/integration/ingress/test_hybrid_tls.py tests/unit/test_cli.py tests/unit/server/test_tls.py -q`, on `83f03bb`, which adds the gated `serve` refusal test, gates the `check-config` refusal test and expects `ssl.SSLEOFError` in the refusal tests | 33 passed, 11.6 s |
| `scripts/gate-evidence.sh --milestone foundation`, on `83f03bb` | Exit 0. [`FOUNDATION-GATES-2026-12-03-3.md`](evidence/FOUNDATION-GATES-2026-12-03-3.md), `git_commit` `83f03bb`, tree clean: **all 20 gates PASS**; F-G03 36 / 0 / 0 with both CLI refusal tests, F-G02 46 / 0 / 0. It supersedes `FOUNDATION-GATES-2026-12-03.md` for every foundation gate |
| `scripts/gate-evidence.sh --milestone foundation`, on `098554f`, after the outbound context reports a runtime without hybrid groups and the preference test sends key shares for both groups | Exit 0. [`FOUNDATION-GATES-2026-12-03-4.md`](evidence/FOUNDATION-GATES-2026-12-03-4.md), `git_commit` `098554f`, tree clean: **all 20 gates PASS**; F-G03 37 / 0 / 0, F-G02 46 / 0 / 0. It supersedes `FOUNDATION-GATES-2026-12-03-3.md` for F-G03 and every other foundation gate |
| `scripts/gate-evidence.sh --milestone foundation`, on `896b63d`, which adds the tracker-rules hybrid refusal test to F-G03, a test that an outbound client negotiates `SecP256r1MLKEM768`, tests for a contact that SearXNG reduces to nothing, and a test of a failing provider description refresh | Exit 0. [`FOUNDATION-GATES-2026-12-03-5.md`](evidence/FOUNDATION-GATES-2026-12-03-5.md), `git_commit` `896b63d`, tree clean: **all 20 gates PASS**; F-G03 39 / 0 / 0 (37 before: the tracker-rules refusal test is now gated F-G03, and the new outbound group test), F-G06 155 / 0 / 0 (152), F-G13 124 / 0 / 0 (123), F-G16 79 / 0 / 0 (78), F-G02 46 / 0 / 0. It was run again because F-G03's membership changed. It supersedes `FOUNDATION-GATES-2026-12-03-4.md` for every foundation gate |

No gate regressed against its last recorded evidence. Every foundation gate passed, as in `FOUNDATION-GATES-2026-11-29-3.md`. R-G02, R-G05, R-G12, R-G13, R-G14, R-G15 and R-G25 passed, as in their last reports; R-G14 and R-G25 ran in full, where `RETRIEVAL-GATES-2026-12-03-partial-4.md` had them NOT RUN under `-k`. The NOT RUN gates have the same unverified entries as before and no failing or unrun test. No evidence file was deleted: none of this section's runs was exploratory.

`ACCEPTANCE-STATUS.md` reads 16 verified, 84 partial and 36 unverified, of 136:

- The 12 criteria verified on Python 3.12 (T-388, T-389, T-419, T-429, T-433, T-434, T-451, T-459, T-461, T-471, T-486 and T-496) stay verified: their gates F-G01, F-G02, F-G03, F-G04, F-G06, F-G07, F-G09 and F-G15 passed on 3.15 in `FOUNDATION-GATES-2026-12-03.md` and again in `FOUNDATION-GATES-2026-12-03-3.md`.
- T-515 becomes verified through F-G02 and F-G03 (`FOUNDATION-GATES-2026-12-03-4.md`). The listener refuses a classical-only and a TLS 1.2 client and admits X25519MLKEM768 (`test_hybrid_tls.py`); each hybrid group is accepted, and `X25519`, `secp256r1` and pure `MLKEM768` refused (`tests/unit/server/test_tls.py`). MCP, REST and artifact delivery share the listener and its context.
- T-516 becomes verified through F-G03 (`FOUNDATION-GATES-2026-12-03-4.md`): `test_a_runtime_without_hybrid_groups_fails_startup` shows the context refusal and the OpenSSL version in its message, and `tests/unit/test_cli.py` shows `check-config` and `serve` exiting 1 with that one line and no traceback, `serve` without reaching uvicorn's startup.
- T-517 becomes partial through F-G03 (`FOUNDATION-GATES-2026-12-03-4.md`): `test_outbound_negotiates_hybrid_with_a_hybrid_server` and `test_outbound_completes_with_a_classical_only_server`, the latter in one connection, cover `OutboundClient` and `outbound_ssl_context`. The confined Chromium's connections and the bundled SearXNG's own upstream connections are not measured, because Grenslan does not set their key-exchange groups.
- T-518 and T-519 become verified through F-G06, including the bundled SearXNG tests in `tests/integration/searxng/test_searxng_contact_bundled.py`.
- No criterion drops to partial. Every partial and unverified row that cited a run on Python 3.12 cites `RETRIEVAL-GATES-2026-12-03.md` or, for R-G22 and R-G23, `RETRIEVAL-GATES-2026-12-03-partial-10.md`; the rows for T-508 to T-513 record that every listed test of their gates passed.

## 15. Browser observation (R05.2b)

R05.2b completes R05.2 (PRP-002 §5 R05, bullets 5 to 7): `browser_observe`, the element IDs the core issues for it, and the rendered DOM and a full-page screenshot as artifacts of one browser capture. It builds on R05.2a (§13): page-state minting, the in-flight conflict marker, the lost-browser rule and cancellation forwarding in `src/grenslan/service/browser_sessions.py`, and `ArtifactStore.open_capture` and `publish`.

Requirements implemented, in part: TC-020 (structured browser observations), PC-027 (the provider stages through the `ResourceAccess` the core supplies, and the core publishes), PC-030 (an observation reads only its own session's page), PC-031 (page states and element IDs issued and validated by the core), PC-032 (bounded completion of an observation), AD-376 (observation of a browser page), AD-391 (the DOM and the screenshot are `original` representations of one browser capture; no HTML original of the server's response is fabricated), AD-397 (owner-scoped sessions, element IDs and artifacts; denials disclose nothing), AD-402 (page content is untrusted data, read in an isolated world and validated in the core) and AD-430 (large outputs delivered by artifact reference, not inline in the result). Criteria: portions of T-394, T-396, T-399, T-417, T-420, T-421, T-424, T-439 and T-440. Gates: R-G06, R-G07, R-G11, R-G18, R-G19, R-G22 and R-G24, each in part (§15.6).

### 15.1 Behavior

- **Request.** `include` defaults to `text`, `headings`, `links` and `elements`; duplicates are ignored and the first occurrence kept. `max_chars` defaults to 16 000; the provider is asked for at most the effective `max_output_bytes` characters, since no more can be delivered, and the core still cuts to `max_chars`. A `continuation` fails `unsupported_capability`; a session that has not navigated fails `invalid_request` ("the session has no page"), and one whose page has left the web since (`about:blank`, a `blob:` URL or Chromium's error page, after the page navigated itself) fails `retrieval_failed` ("the session's page is not a web page; navigate it to observe it"). The deadline is the smaller of the request's deadline and the worker's `navigation_timeout_s` (30 s), as for navigate. Another context's session, and an unknown one, answer the same `not_found`; an observe during another action on the session is a retryable `conflict` (REST 409), and a close during an observe answers it `interrupted`.
- **Extraction in an isolated world.** The controller creates an isolated JavaScript world of the main frame over CDP (`Page.createIsolatedWorld`, world `grenslan-observe`), naming the main frame by the page target's ID (`Target.getTargetInfo`), and runs one fixed extraction function there; no caller input is evaluated. A page cannot replace the built-ins the extraction calls. It returns the title, the rendered text, headings h1 to h6 with their level, `a[href]` links with resolved URL and anchor text, and interactive elements with their role, accessible name or text and actions. Hidden and disabled elements, and hidden headings and links, are skipped. A password field (`type=password`, `autocomplete` listing `current-password` or `new-password`, or a computed `-webkit-text-security` other than `none`) is a `textbox` with no text and only `press`.
- **Element handles (maintainer decision, 2026-12-04).** The extraction wraps each listed element in a plain object of the isolated world, the element held in a non-enumerable property, and the element's handle is that wrapper's remote object ID. The wrapper list is read by reference and its entries with `Runtime.getProperties` without previews, so every reply names a wrapper only as "Object"; no DOM command is sent and no wrapper's own properties are read. Later actions reach the element through the wrapper, in the isolated world. The wrappers live in their own object group (`grenslan-elements`) of the extraction's CDP session, which the controller keeps, under its current page state's element handle IDs, until a navigate or a later observe replaces the page state or the session is detached; the group is then released and the CDP session detached. A wrapper from a world the page has since destroyed, by loading a new document, reaches no element. The extraction's other remote objects are released before observe answers, and a CDP session that holds no handle is released and detached on every path, each step bounded by 1 s. A detach that lands while an observation waits for popups to close leaves the handle lost, so that observation answers `interrupted` and keeps no element handle or CDP session for it. The releases that run in the background (those of a replaced page state, and of a CDP session the browser created after its caller stopped waiting) are awaited when the provider shuts down, after every session has ended (`PlaywrightController.settle`).
- **Title and address (maintainer decision, 2026-12-05).** Navigation never calls Playwright's `page.title()`, which transfers the whole `document.title`. It reads the title with one fixed function (`TITLE_SCRIPT`) in an isolated world of the main frame, over a CDP session of its own that is released in the background, and the function cuts the title in the page to `TITLE_CHARS` (1 025) code points (a read that fails, does not answer by the deadline or answers in an unexpected shape gives no title), one more than the core's title bound of 1 024, so the core still sees that a longer title was cut and omits it; a surrogate pair is never split, and a lone surrogate reaches the core as one code point, which the core replaces with U+FFFD. Every page address the controller takes from Playwright is checked against `MAX_URL_CHARS` (8 192, `grenslan.search.urls`) before it is used or passed on: each main-frame hop of a navigation, the page's URL once the response is committed and again once readiness is reached, the main frame's committed URL before it is compared with Chromium's error-page prefix, and the page's URL at the start of an observation and when its page state is minted. A navigation or observation that meets a longer address fails `retrieval_failed` with "the page's address is too long", never an internal error and never the address; an over-long committed main-frame URL is simply not the error page.
- **Frames and shadow roots.** (Revision 25 reads open shadow roots and rendered child frames; see §28.) Neither is entered. Frames are detected from Playwright's frame list, and open shadow roots by the extraction itself, which walks the document's child nodes of every kind and the open shadow roots it meets, and stops at the first open root or after `OPEN_SHADOW_SEARCH_MAX_NODES` (50 000) nodes. A page with either answers `partial` with `unsupported_capability` ("content in frames or shadow roots was not observed"). Closed shadow roots are invisible to every page script, the isolated world included, and no CDP command locates them with replies bounded independently of the page's content (§15.3), so the browser is never asked for the document's nodes (maintainer decision, 2026-12-04): every other page answers `partial` with `unsupported_capability` ("whether the page has content in shadow roots could not be determined"). Either sets `omitted` and `complete: false`, so no observation of a real page answers `completed`.
- **A crashed renderer.** The controller records each session page's `crash` event, and a page whose renderer crashed is lost, as when its browser disconnects (maintainer decision, 2026-12-04): a navigation or observation in progress stops waiting and answers `interrupted` ("the browser session's browser was lost"), and so does every later one, without waiting for its deadline. The core then closes the session as for any lost browser (§13), and later calls on it answer `not_found`.
- **Validation in the core.** The core treats the provider's observation as untrusted (`src/grenslan/service/browser_observation.py`). It removes C0 and C1 control characters other than tab and newline from every string and replaces each lone UTF-16 surrogate, which a page script can make and which reaches the service as such, with U+FFFD (the page title included), so a result can always be encoded, cuts names, anchor texts, heading texts and element texts to 512 characters, drops URLs longer than 2048 characters, gives a link whose resolved URL is not http(s) relation `unknown` without `resolved_url`, and otherwise `internal` when its host is the page's (case and a trailing dot ignored) and `external` when not. It keeps at most 200 headings, links and elements, drops unknown roles and actions outside the role table, and cuts text at `max_chars`. Every cut sets `omitted`, makes the PageState `complete: false` and adds one `resource_limit` issue naming what was cut. A requested part the provider did not return is answered empty with an `extraction_failed` issue.
- **Page states and element IDs.** Every observe mints a new `ps_` page state and new `el_` element IDs, random and unrelated to the provider's handles, which never appear in an answer. The core keeps the element-ID map for the session's current page state only and drops it when any navigate or observe starts, so a failed action also invalidates earlier IDs. `BrowserSessionStore.element_handle` is the core's lookup (§15.2); no public input takes an element ID before R06.
- **Output limit.** The handler bounds the serialized result by the effective `max_output_bytes`, cutting elements, then links, then headings, then text, and reports what it cut. A page state and artifact references that alone exceed the limit fail `resource_limit`, and the artifacts are released; so are they when the result cannot be built at all.
- **DOM.** The DOM is serialized inside the browser, in the observation's isolated world (the doctype and `documentElement.outerHTML`, the text `page.content()` gives), and held there as one string. Its exact UTF-8 size is checked against the provider's `max_temp_bytes` before anything is transferred: a larger DOM is refused `resource_limit` ("the rendered DOM is larger than the DOM limit") and nothing is transferred. Otherwise it is read out in slices of 64 Ki UTF-16 units of that one string, so the staged bytes are one snapshot that page scripts cannot change during the transfer. It is published as `text/html`, `representation: original`, with metadata `{"description": "the browser's serialization of the rendered DOM, not the server's response body"}`.
- **Screenshot.** A full-page PNG clipped to the smaller of the worker's `screenshot_max` (1280 x 16 384 device pixels) and the provider's `max_screenshot_pixels`, measured in device pixels at the profile's scale; a clip adds a `resource_limit` issue naming the clipped size. It is published as `image/png`, `representation: original`, with metadata `{"description": "a full-page screenshot of the rendered page"}`. The page size comes from the extraction.
- **Capture and publication.** When `include` asks for `dom` or `screenshot`, the core gives the provider a per-call `CaptureStaging` (a `ResourceAccess`, `src/grenslan/service/browser_capture.py`). Its first stage opens one capture of method `browser` with `cache_status: live`, the URL the session's last navigate requested and the page URL the core last recorded, and `captured_at` the time of that first stage. Each staged output streams straight into `ArtifactStore.publish`, counted against `cache.max_artifact_bytes`. After the provider answers, every requested output is either an artifact in the result or an issue naming it: the store's refusal (`resource_limit`, `provider_unavailable`), `artifact_unavailable` for a context that may not `artifact_get` (the chunks are never read), a stopped transfer, or "requested but the browser did not produce it". An output the provider published but did not list is released. A page whose address changed since the capture was opened keeps no artifact: they are released and the answer is `partial` with a retryable `retrieval_failed` naming the outputs, and the next observe keeps them. An output whose publication completes after the call was settled is released at once. An observe that fails, is canceled or interrupted, or whose browser is lost, keeps nothing it published.
- **After close.** Published artifacts belong to the caller's context and outlive the session that captured them, until their own expiry or release.

### 15.2 Element-ID rejection (maintainer decision, 2026-12-04)

A forged element ID could be answered `stale_handle` and another session's or context's `not_found`, but telling a forged ID from another session's would need a lookup across sessions, whose answer would reveal that the ID is live elsewhere, which AD-397 forbids. The maintainer confirmed on 2026-12-04 that the lookup is scoped to the session the caller names, as implemented in `BrowserSessionStore.element_handle`:

- a `browser_session_id` that is not the caller's own open session (another context's, ended or unknown) answers `not_found`, identical to an unknown session;
- within the caller's own session, any element ID or page state that is not the current one (stale, forged, or another session's) answers `stale_handle` with one identical message.

### 15.3 Limitations

- **The page still controls its own document.** The extraction runs in an isolated world, so a page cannot change how its document is read, but it controls what the document holds, and it can block its own main thread, which stalls the isolated world too, until the observation's deadline cuts it off (`timed_out`).
- **Frames and shadow roots are not entered**, open or closed (superseded for open shadow roots and rendered child frames by Revision 25, §28). The presence of frames and of open shadow roots is reported; their content is not observed.
- **Whether a page has content in closed shadow roots is never determined (maintainer decision, 2026-12-04).** Every observation of a page without frames or an open shadow root is therefore `partial` and incomplete. Closed shadow roots, and the browser's own shadow trees of form controls, are invisible to page scripts in every world. The whole-document `DOM.getDocument(depth=-1, pierce=true)` read, which would show them, returns their whole content in one message parsed in the service, so a page within any node and character bound outside its closed roots could still send, for example, two million comments or a 300 Mi-character attribute from inside one. A trial in the browser test image, under the browser-gates confinement flags and writing no evidence, looked for a bounded way to locate closed roots instead, on a page with a closed root (holding a nested closed root), an open root, two date inputs, 2 000 comments, and a host and a sibling each carrying a 1 000 000-character attribute:
  - `DOM.performSearch` answers only after `DOM.getDocument` has enabled the DOM agent (a `depth: 0` read answered 281 bytes, the document node alone); its replies were 38 to 40 bytes, and its `resultCount` counted nodes inside closed roots (both nested levels) and left out the browser's own shadow trees when `includeUserAgentShadowDOM` was false (0 against 14 matches for `webkit-datetime-edit`). But `DOM.getSearchResults` for one result inside the nested closed root, with a reply of 19 bytes, pushed the path to it as five `DOM.setChildNodes` events carrying every child of each ancestor with its full attributes: 2 262 278 bytes for the two 1 000 000-character attributes. Every CDP event reaches the service through Playwright's CDP session.
  - `DOM.describeNode` of a host's object (depth 0, with or without `pierce`) names its closed shadow root's `backendNodeId` and `shadowRootType` without the root's content, and `DOM.resolveNode` of that `backendNodeId` into the isolated world (152 bytes) gives a `ShadowRoot` the extraction could walk. But the description carries the host's attributes in full: 1 000 370 bytes for the host, 1 000 180 for the sibling. A page script can set any attribute between the extraction's walk and the description, so no count taken beforehand bounds it.
  - `Runtime.getProperties` of a host shows no shadow root (its only internal property is `[[Prototype]]`).
  
  No command found locates closed roots with replies bounded by a constant or by the check's limits, so that read is never made and closed roots are always reported undetermined. In the recorded run (§15.6; its printed output is kept in [`RETRIEVAL-BROWSER-PROBES-2026-12-04-4.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-04-4.md)), `test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` measured, against a deadline of 30 s:
  - 100 000 `div` nodes: navigation `completed` in 0.479 s; the observation answers `partial`, undetermined, in 0.065 s, with the peak RSS of the Python service process (176 096 KiB before the first probe) unchanged; the same session then navigates to a small page `completed` and observes it `partial`, undetermined, as every page below does.
  - 1 000 000 comments: navigation in 0.395 s, observation in 0.066 s, peak RSS unchanged.
  - one attribute of 64 Mi characters: navigation in 0.093 s, observation in 0.021 s, peak RSS unchanged.
  - a closed shadow root holding 2 000 000 comments: navigation in 0.767 s, observation in 0.022 s, peak RSS unchanged.
  - a closed shadow root holding an element with one attribute of 300 Mi characters: navigation in 0.323 s, observation in 0.026 s, peak RSS unchanged.
  - 25 000 date inputs, each with a shadow tree of the browser's own: navigation in 6.493 s, observation in 0.099 s, peak RSS unchanged.
  - `div`s nested 1 000 levels deep: navigation in 0.116 s, observation in 0.029 s, peak RSS unchanged.
  - `div`s nested 2 000 levels deep: the renderer crashes as the page loads, and the navigation answers `interrupted` after 2.331 s. The core closes the session, so the following observation, and a navigation and an observation of a small page in the same session, each answer `failed` with `not_found` at once; a new session observes a small page `partial`, undetermined.
  The peak RSS is a high-water mark, so it shows growth only past the process's earlier peak; the whole-document read of the 100 000-node page alone raised it by about 113 MiB in the recorded run on `77a4621`. These are the figures of the run on `aafffdd`; in the current recorded run on `5787a52` ([`RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md)) every page but the 2 000-level one again answered `partial`, undetermined, each observation within 0.19 s, with the peak RSS grown by at most 12 KiB, and the 2 000-level page's navigation answered `interrupted` after 2.285 s.
- **The open-root search is bounded.** The extraction looks for an open shadow root among at most `OPEN_SHADOW_SEARCH_MAX_NODES` (50 000) nodes, so a page whose first open root lies past them is reported undetermined rather than unobserved (`test_an_open_shadow_root_is_reported_unobserved_within_the_search_bound`).
- **Every CDP reply an observation receives is bounded by a constant or by the request's limits (maintainer decision, 2026-12-04).** A trial in the browser test image under the browser-gates confinement flags, writing no evidence, measured each reply as received in the service process (JSON-encoded size; its table is kept in [`RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md)) on a page of four listed elements carrying, in turn, an id, a class list, a data attribute and a text of 1 000 000 characters, with `window.name` of 1 000 000 characters:

  | CDP call | Bound | Trial |
  |---|---|---|
  | `Target.getTargetInfo` (the main frame's ID; also sent by navigation's title read) | Chromium's internal URL limit, not a constant of the service: a URL of up to about 2 MiB characters, a longer one being reported as the document's earlier URL, plus at most 4 096 title characters | 236 B; 2 101 379 B for a URL just under 2 MiB and a title of 8 Mi characters; 4 328 B for a URL of 3 Mi characters; 233 B for one of 64 Mi characters; 238 B for 200 frames each named with 10 000 characters |
  | `Page.createIsolatedWorld` | constant | 25 B |
  | `Runtime.callFunctionOn`, the extraction by reference | constant | 120 B |
  | `Runtime.callFunctionOn`, the extraction's data by value | the request's limits: a text of at most `max_chars` + 1 characters (and `max_chars` at most the effective `max_output_bytes`), a title and every other string of at most 8 192 characters, at most 201 each of headings, links and elements, roles and actions from a fixed table. Worst case besides the text: 201 headings with one string, 201 links with three and 201 elements with two, 1 206 strings of 8 192 UTF-16 units, about 9.9 M units, plus the title; about 10 MB when every character is sent as one byte, and up to about six times that, about 59 MB, when every character is sent as a six-byte JSON escape | 33 113 B |
  | `Runtime.callFunctionOn`, navigation's title read by value | `TITLE_CHARS` (1 025) code points, at most 2 050 UTF-16 units | not measured separately; §15.6 |
  | `Runtime.callFunctionOn`, the wrapper list by reference, without preview | constant | 139 B |
  | `Runtime.getProperties` of the wrapper list, own properties, without previews | at most 201 entries of constant size, each described as "Object" | 1 187 B; 2 065 B with previews, which leave out the non-enumerable property. The same call on a list of the elements themselves answered 2 001 320 B, describing each element by its tag, id and class list |
  | `Runtime.releaseObjectGroup`, detach | constant | 2 B |
  | `Runtime.callFunctionOn`, the DOM held by reference, and its size | constant | 120 B and 78 B |
  | `Runtime.callFunctionOn`, each DOM slice | 64 Ki UTF-16 units (at most six bytes each as JSON escapes), and the DOM's whole UTF-8 size, checked before the first slice, at most `max_temp_bytes` | 65 608 B |
  | `page.screenshot`, over Playwright's own CDP session | a PNG of the clip, bounded by `screenshot_max` and `max_screenshot_pixels` | not measured |

  An observation enables no CDP domain, so its sessions receive no events; none arrived during the trial. Its title comes from the extraction's data and its URL from Playwright's record of the page (`page.url`), with no CDP call of the observation's own. A reply that carries `exceptionDetails` is discarded unread; the fixed functions call only built-ins on fixed selectors and arguments, so its text is the browser's message for those calls (reasoned, not measured). The trial also showed what the observation avoids: `Page.getFrameTree`, which the observation sent before, answered 1 000 458 B for a page whose `pushState` URL held 1 000 000 characters and 2 095 876 B for 200 frames each named with 10 000 characters, as many and as long as a page makes them; `Runtime.getProperties` of one wrapper, which the observation never sends, answered 1 000 424 B, describing the element; and `DOM.describeNode` of an element carries its attributes in full (1 000 180 B, above). A wrapper's object ID is resolved by the CDP session that holds it ("Could not find object with given id" in a session that holds no objects of that world), and only until the page's document is replaced ("Cannot find context with specified id"). Object IDs are numbered per session within a world, and a later observation's world can be the same, so an ID of a released session can name another object in a later session (seen in an exploratory run, §15.6); the controller resolves only the current page state's IDs, in the session that holds them. In the current recorded run (§15.6), 200 links whose id, class list and a data attribute each hold 1 Mi characters were observed in 0.048 s, with the peak RSS of the service process unchanged (`test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them`).
- **Playwright's own channel carried page data into the service before these checks (maintainer decision, 2026-12-05; resolved by AD-437, Revision 31, §34).** Until Revision 31, Playwright's client ran in the service process, and its own CDP session, not the observation's, follows the page's frames, so frame URLs and names reach the service through it as large as the page makes them: in the trial, a page whose `pushState` URL held 64 Mi characters reached the service as a `page.url` of 67 108 891 characters, although `Target.getTargetInfo` reported the earlier URL. The controller never passes on an address longer than `MAX_URL_CHARS` and never reads the whole title (§15.1), but such data is held in the service, briefly, before those checks run. The follow-up was to run the Playwright client inside the confined worker, so page data never reaches the service process; AD-437 does this, and §34 records it. In the current recorded run (§15.6; [`RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md)) a title of 10 Mi UTF-16 units was answered as 1 025 code points in 0.164 s (ASCII) and 0.220 s (surrogate pairs), with the peak RSS grown by 952 and 884 KiB; a page that pushed a 64 Mi-character address while it loaded failed its navigation `retrieval_failed` in 4.931 s, and one that pushed it after its navigation, with `page.url` then 67 108 890 characters long in the service, failed its observation before any CDP call.
- **Leaving an address of 64 Mi characters crashes the renderer.** In a throwaway trial in the browser test image under the browser-gates confinement flags, writing no evidence, a page that pushed an address of 1 Mi or 3 Mi characters with `pushState` was then navigated away from normally, but one of 64 Mi characters crashed its renderer at that next navigation: the page's `crash` event, unset before, was set by it, the page stayed open and the browser stayed connected (the trial's figures are kept in [`RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md)). The crash is detected (§15.1), so that navigation answers `interrupted` ("the browser session's browser was lost") at once and the core closes the session. Both 64 Mi-character tests of §15.4 assert the answer, the crash event set by that navigation and the browser still connected after it, and the current recorded run printed the same (§15.6).
- **A page nested about 1 800 levels deep crashes its renderer.** In exploratory runs in the browser image, made directly with `docker run` and writing no evidence, a page whose script nests 1 800 or 2 000 `div`s crashed its renderer as it loaded, before any observation ("Target crashed" on every `page.evaluate`); pages of 1 000 and 1 500 levels did not. Before the crash was detected, the navigation of such a page answered `completed` and the observation waited for its 30 s deadline (`timed_out`), leaving the session unusable until closed (recorded runs on `77a4621` and `390e2ad`, §15.6). The crash is detected as above, so the session is lost and freed instead; the page itself still cannot be observed. Selector readiness on the 2 000-level page answered `partial` with "the page's readiness could not be checked" in an exploratory run before the crash was detected, which matches the crash; it is not covered by a recorded assertion.
- **Off-screen links are reported.** `checkVisibility` does not test whether an element lies in the viewport, so a link positioned off screen is reported as visible (`test_hidden_headings_and_links_are_not_reported` printed `offscreen link reported: True` in the recorded run on `5787a52`, [`RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md)).
- **The DOM is serialized whole in the browser's memory.** The string is bounded by the worker's JavaScript heap and, for the transfer, by the DOM limit; nothing over the limit leaves the browser.
- **The DOM limit is `max_temp_bytes`**, the provider's per-request staging limit, not a separate setting. The artifact budget applies as well when the DOM is published; whichever is smaller refuses it.
- **A DOM over the whole artifact budget is refused with retry advice.** The store answers "the artifact storage limit is reached; retry later" with `retryable: true` although a retry cannot succeed when the DOM alone exceeds the whole budget. This is the existing store wording for every refusal over the budget.
- **A failed extraction forfeits the screenshot.** The screenshot's size comes from the extraction, so when the extraction fails no screenshot is taken and an `extraction_failed` issue says the page size could not be read.
- **A same-URL reload is not detected.** A page that reloads itself at the same URL between the extraction and the capture is not noticed, so its DOM and screenshot can come from the reloaded document. A change of URL is caught, and the artifacts are released (§15.1).
- **An address change drops that observation's artifacts.** After a `pushState` or a self-navigation since the last recorded page, the observation answers `partial` with `retrieval_failed` and keeps no DOM or screenshot; the next observe keeps them.
- **One cause can be reported twice.** Resolved by Revision 19 (PC-058, T-520): a provider issue names the outputs it explains, and each undelivered output is reported once (§17).
- **`option`, `menuitem` and `tab` carry no action.** They are listed with their role and name and an empty `actions` list.
- **Stale element IDs are rejected publicly only in R06.** No public input takes an element ID yet; the core's lookup rejects them (§15.2), and `browser_interact` and `browser_screenshot` will present them (R06).
- **The screenshot is full page only.** Viewport, region and element screenshots are `browser_screenshot` (R06).
- AppArmor behavior stays unverified (§5.7).

### 15.4 Tests

| Area | Tests |
|---|---|
| End to end, real Chromium (`tests/integration/browser/test_real_browser_sessions.py`, through `BrowserSessionStore` with an `ArtifactStore`, `BrowserNavigateHandler`, `BrowserObserveHandler` and `ArtifactGetHandler`, provider configured with `browser.private_ca_ref`) | `test_observe_a_real_session_end_to_end`, `test_hostile_page_text_stays_inert_and_bounded`, `test_a_new_observation_invalidates_earlier_element_ids_and_shows_a_mutation`, `test_another_context_cannot_observe_or_use_a_session_s_elements`, `test_a_retained_screenshot_outlives_the_session`, `test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page`, `test_lone_surrogates_in_a_page_are_answered_as_replacement_characters` |
| Controller, real Chromium (`tests/integration/browser/test_browser_observation.py`) | 23 tests: the parts of an observation, each element reached through its wrapper, 200 links with id, class list and attribute of 1 Mi characters each listed promptly within bounded memory, a wrapper from a replaced document, a page that pushed an address of 64 Mi characters answered promptly as a failed retrieval and its renderer's crash at the next navigation, hidden and disabled elements, password, masked and autocomplete password fields, an iframe, a closed shadow root reported undetermined, an open shadow root found first, at the open-root search's bound, one node past it and a million nodes past it, overridden built-ins, a blocked main thread, a mutation, hidden headings and links, the rendered DOM, a DOM of many slices, a DOM changed during its transfer, a password value absent from the DOM, a page without a root element, the screenshot clip at scale 1 and 2, and a DOM refused by either limit |
| Navigation, real Chromium (`tests/integration/browser/test_browser_navigation.py`) | besides the readiness, refusal and popup tests of §13.4: a title of 10 Mi UTF-16 units, as ASCII letters and as surrogate pairs, cut in the page to 1 025 code points promptly within bounded memory, and a page that pushes an address of 64 Mi characters while it loads answered as a failed retrieval, its next navigation lost through the renderer's crash event with the browser still connected |
| Unit | `tests/unit/browser/test_controller.py` (the title read in the isolated world and cut by code points, a malformed title reply as no title, the title read's CDP session detached after a cancellation or a crash during the read, addresses over the URL bound at every read site of navigation and observation, a detach while popups settle, the background releases awaited by `settle`, isolated world, object release and CDP detach on every path, deadlines, cancellation, lost browser, a crashed renderer before and during a navigation or observation, no crash record for a detached or unknown handle, a page that has left the web, frames and open shadow roots, closed shadow roots undetermined with no DOM command, element handles as the wrappers' object IDs with no DOM command and no frame-tree read, their release when the page state is replaced or the session detached, a wrapper list that skips a position, DOM slices, limits, surrogates, screenshot clip and failures), `tests/unit/browser/test_provider.py` (shutdown awaits the controller's background releases after every session ended), `tests/unit/browser/test_observation.py` (the extraction's parsing, the wrapping of listed elements, role table, the open-root search's bound and answer, and screenshot clip), `tests/unit/service/test_browser_observation_rules.py` (inert strings, lone surrogates, limits, link relations, output bound), `tests/unit/service/test_browser_sessions.py` (page states, element IDs and their lookup, conflicts, close, lost browser), `tests/unit/service/test_browser_tools.py` (shape, defaults, output limit, the text asked of the provider, lone surrogates, schema), `tests/unit/service/test_browser_capture.py` (capture, publication, refusals, release on every stopped path, a result that cannot be built, an output published after the call settled, a moved page), `tests/unit/service/test_capabilities.py` |
| HTTPS, REST and MCP (`tests/integration/ingress/test_browser_sessions_http.py`, fixture provider) | `test_browser_observe_is_listed_with_an_observing_provider`, `test_rest_observe_during_a_navigate_answers_409`, `test_mcp_observe_round_trip`, `test_rest_observe_with_dom_and_screenshot_then_artifact_get` |

`tests/retrieval-gates.toml` lists each of these gate-marked tests as a negative assertion of its gates.

### 15.5 Exploratory runs and deleted evidence

- Exploratory browser runs during the package's development wrote `docs/implementation/evidence/RETRIEVAL-GATES-2026-12-04-partial.md`, the merge report `scripts/browser-gates.sh` writes, and it was deleted after each of them, about six times before the end-to-end tests were written and twice for their exploratory runs (§15.6). After the shadow-root bound, two more exploratory runs each wrote `RETRIEVAL-GATES-2026-12-04-partial-3.md`, deleted after each, and after the crash detection one more wrote `RETRIEVAL-GATES-2026-12-04-partial-5.md`, deleted after it (§15.6). The recorded run on `4f9866d` that followed then wrote its own report under that same freed name, so the committed `RETRIEVAL-GATES-2026-12-04-partial-5.md` is that recorded run's report, not the deleted exploratory one. None of the exploratory reports was committed; the reports of §15.6's recorded runs are kept.
- The fixes of `0ee703e` were checked before they were committed with two exploratory browser runs made directly with `docker run` in the browser image, writing no evidence (§15.6); no evidence file was written or deleted for them.
- One deletion of those exploratory reports used a shell glob that also matched tracked evidence partials; they were restored from git before anything was committed, and no tracked evidence changed.
- Before `aafffdd` was committed, a throwaway trial of CDP commands (§15.3; its table is kept in [`RETRIEVAL-BROWSER-PROBES-2026-12-04-4.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-04-4.md)) ran twice, and the changed tests ran in two exploratory browser runs (§15.6), all made directly with `docker run` in the browser test image under the browser-gates confinement flags; none wrote evidence, and no evidence file was deleted for them.
- Before `5e1a2f7` was committed, a throwaway trial of CDP commands for element handles (§15.3; its tables are kept in [`RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md)) ran twice, and the changed observation tests ran in two exploratory browser runs (§15.6), all made directly with `docker run` in the browser test image under the browser-gates confinement flags; none wrote evidence, and no evidence file was deleted for them.
- Before `3d215b1` was committed, its browser tests ran in two exploratory runs, and a throwaway trial of the session after a long `pushState` address ran once (§15.3, §15.6), all made directly with `docker run` in the browser test image under the browser-gates confinement flags; none wrote evidence, and no evidence file was deleted for them.
- Before `5787a52` was committed, its changed browser test files ran once in an exploratory run made directly with `docker run` in the browser test image under the browser-gates confinement flags (§15.6); it wrote no evidence, and no evidence file was deleted for it. A first attempt to build that image failed in Docker's build frontend ("frontend grpc server closed unexpectedly") before any test ran, and the build was repeated.
- The recorded browser-gates run on `5e1a2f7` failed one test (§15.6). Its merge report, [`RETRIEVAL-GATES-2026-12-04-partial-11.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-11.md), is kept; no gate-evidence command was run on `5e1a2f7`, and nothing was deleted.
- Three bundled-SearXNG integration tests (`tests/integration/searxng/`) failed once in an exploratory host run made while docker builds were running concurrently, and passed when run alone; their failure text was not kept. In the recorded host run (§15.6) the non-browser integration tests, these three included, passed.

### 15.6 Commands, results and gates

All runs on this host (WSL2, Linux 5.15.167.4, Docker Engine 29.8.2), Python 3.15.2 with OpenSSL 3.5.9. The branch `r05-2b-browser-observe` starts from `main` at `a9b1af4`; its implementation commits are `aab822d` and `bee1d8a` (controller extraction), `5320db1` and `28e06f4` (core observation, element IDs and handler), `230e5a5`, `ee86c1b` and `875d35d` (DOM and screenshot staging), `9191373` and `cc6b461` (capture staging and publication), `390e2ad` (the shadow-root check's bounds), `4f9866d` (a crashed renderer as a lost page, and no shadow-root read for a page with frames) `0ee703e` (the node and character bounds, lone surrogates, the text asked of the provider, a page that has left the web, release of artifacts when a result cannot be built or a call settled during publication) `aafffdd` (no read of the document's nodes: open shadow roots found by the extraction, closed ones undetermined) `5e1a2f7` (element handles as wrapper objects, never described; the main frame named by its target) and `3d215b1` (the title read in an isolated world and cut in the page, page addresses over `MAX_URL_CHARS` answered as failed retrievals, a lost-handle check after popups settle, background releases awaited at shutdown) and `5787a52` (a malformed title reply as no title), the last seven with the tests that show them; `122902a` lists one more test in the gate configuration, and `dabf260` and `33a1be0` change two test fixtures (below), and `646ecc9` corrects one expectation of a test added in `5e1a2f7` (below). The end-to-end tests and the gate configuration are `77a4621`, revised in `390e2ad`, `4f9866d`, `0ee703e`, `122902a`, `aafffdd`, `5e1a2f7`, `646ecc9`, `3d215b1` and `5787a52`.

The rows are of three kinds. Rows marked *exploratory* ran with uncommitted changes. Rows marked *superseded* are recorded runs on `77a4621`, `390e2ad`, `4f9866d`, `122902a`, `aafffdd`, `5e1a2f7`, `646ecc9` or `3d215b1` with the working tree clean of tracked changes; their reports are kept, and the runs on `5787a52` supersede them for every gate and check they covered. The remaining rows, marked *current*, are the recorded runs on `5787a52` with the working tree clean of tracked changes, and the acceptance status cites only them.

| Command | Result |
|---|---|
| `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G19 --gate=R-G22 -rA tests/integration/browser/test_real_browser_sessions.py`, with the end-to-end tests uncommitted (exploratory) | 20 passed, 3 failed. `test_observe_a_real_session_end_to_end` and `test_a_retained_screenshot_outlives_the_session` failed because the test helper called `browser_observe` without a principal, which `ArtifactStore.publish` requires of every publication (the service always has one); the observation answered `partial` with "the dom could not be published" and "the screenshot could not be published". `test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` failed because its 2 000-level page was navigated with selector readiness, which answered `partial` ("the page's readiness could not be checked"). The helper was given a principal, and the probe pages are built during parsing and loaded with `load` readiness. The script exited 1 (R-G14, R-G15 and R-G25 NOT RUN under the file selection) and its report was deleted |
| The same command, after those changes (exploratory) | 23 passed, 184.8 s, including the probe before the shadow-root bound: the 100 000-node page was read in 2.095 s with the peak RSS of the Python service process up 116 484 KiB, and the 2 000-level page answered `timed_out` at 30.028 s. The script exited 1 for the same reason and its report was deleted |
| On `77a4621`, the gate configuration tests (superseded) | 85 passed, 13.5 s |
| On `77a4621`, the unit tests (superseded) | 2 542 passed, 209.7 s |
| On `77a4621`, the network unit tests (superseded) | 378 passed, 1 skipped, 355.0 s |
| On `77a4621`, the non-browser integration tests (superseded) | 213 passed, 2 skipped, 115 deselected, 178.5 s |
| On `77a4621`, `ruff check`, `ruff format --check`, `mypy` (superseded) | clean |
| On `77a4621`, the browser-gates command without `-rA` (superseded) | 396 passed, 1 skipped; R-G14, R-G15, R-G25 PASS in [`RETRIEVAL-GATES-2026-12-04-partial.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial.md); probe before the bound: 100 000 nodes read in 2.163 s with +116 040 KiB peak RSS, 2 000 levels `timed_out` |
| On `77a4621`, the gate-evidence command (superseded) | [`RETRIEVAL-GATES-2026-12-04-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-2.md): NOT RUN only through unverified entries, none failing |
| The browser-gates command of the first row with `tests/integration/browser/test_browser_observation.py` added, with the shadow-root bound uncommitted (exploratory) | 44 passed, 2 failed. The probe failed because the 2 000-level page still answered `timed_out` although the read was not made, which led to the renderer-crash finding of §15.3; `test_a_closed_shadow_root_is_found_up_to_the_check_s_bounds[at_the_depth_bound]` failed because the browser refuses to serialize a tree that deep (§15.3). The probe then took a 1 000-level page for the bounded case and only printed the 2 000-level page's outcomes, and the bound test takes whether the read was made from the controller's log. Exit 1; its report was deleted |
| The same command, after those changes (exploratory) | 47 passed, 285.2 s; exit 1 (R-G14, R-G15 and R-G25 NOT RUN under the file selection); its report was deleted |
| On `390e2ad`, the gate configuration, unit, network unit and non-browser integration tests (superseded) | 85 passed; 2 549 passed; 378 passed, 1 skipped; 213 passed, 2 skipped |
| On `390e2ad`, `ruff check`, `ruff format --check`, `mypy` (superseded) | clean |
| On `390e2ad`, the browser-gates command without `-rA` (superseded) | 405 passed, 1 skipped; R-G14, R-G15, R-G25 PASS in [`RETRIEVAL-GATES-2026-12-04-partial-3.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-3.md); probe output in [`RETRIEVAL-BROWSER-PROBES-2026-12-04.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-04.md) |
| On `390e2ad`, the gate-evidence command (superseded) | [`RETRIEVAL-GATES-2026-12-04-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-4.md): NOT RUN only through unverified entries, none failing |
| `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G19 --gate=R-G22 -rA tests/integration/browser/test_real_browser_sessions.py tests/integration/browser/test_browser_observation.py tests/integration/browser/test_browser_navigation.py`, with the crash detection uncommitted (exploratory) | 61 passed, 322.5 s; the 2 000-level page's navigation answered `interrupted` after 2.316 s. Exit 1 (R-G14, R-G15 and R-G25 NOT RUN under the file selection); its report was deleted |
| On `4f9866d`, the gate configuration, unit, network unit and non-browser integration tests (superseded) | 85 passed; 2 554 passed; 378 passed, 1 skipped; 213 passed, 2 skipped |
| On `4f9866d`, `ruff check`, `ruff format --check`, `mypy` (superseded) | clean |
| On `4f9866d`, the browser-gates command with `-rA` (superseded) | 409 passed, 1 skipped; R-G14, R-G15, R-G25 PASS in [`RETRIEVAL-GATES-2026-12-04-partial-5.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-5.md) (the recorded run's report, written under the name its deleted exploratory predecessor had used, §15.5); probe output in [`RETRIEVAL-BROWSER-PROBES-2026-12-04-2.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-04-2.md) |
| On `4f9866d`, the gate-evidence command (superseded) | [`RETRIEVAL-GATES-2026-12-04-partial-6.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-6.md): NOT RUN only through unverified entries, none failing |
| `docker run` of the browser test image with the browser-gates confinement flags and no results mount, `pytest -q -rA` on the node, character and depth bound tests and the probe, with the fixes of `0ee703e` uncommitted (exploratory) | 12 passed, 56.2 s; the comment and attribute pages answered `partial`, undetermined, in 0.083 s and 0.024 s. No evidence written |
| The same `docker run` on `test_lone_surrogates_in_a_page_are_answered_as_replacement_characters`, uncommitted (exploratory) | 1 passed, 5.4 s: the lone surrogate reaches the service through Playwright as such. No evidence written |
| On `122902a`, the gate configuration, unit, network unit and non-browser integration tests (superseded) | 85 passed; 2 571 passed (a first run had 1 failed, 2 570 passed: `test_observe_mints_a_new_page_state_and_new_element_ids` checked that the fake provider's page-state token `p2` was absent from the answer, and a random `el_` element ID can contain those two characters, about once in a hundred runs; `dabf260` and `33a1be0` give the fake provider's two page states the tokens `provider.page.2` and `provider.page.1`, whose dots no URL-safe random ID contains); 378 passed, 1 skipped; 213 passed, 2 skipped |
| On `122902a`, `ruff check`, `ruff format --check`, `mypy` (superseded) | clean |
| On `122902a`, the browser-gates command with `-rA` (superseded) | 430 passed, 1 skipped; R-G14, R-G15, R-G25 PASS in [`RETRIEVAL-GATES-2026-12-04-partial-7.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-7.md); probe output in [`RETRIEVAL-BROWSER-PROBES-2026-12-04-3.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-04-3.md) |
| On `122902a`, the gate-evidence command (superseded) | [`RETRIEVAL-GATES-2026-12-04-partial-8.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-8.md): NOT RUN only through unverified entries, none failing |
| `docker run` of the browser test image with the browser-gates confinement flags and no results mount, `pytest -q -rA --run-slow` on `test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page`, with the changes of `aafffdd` uncommitted (exploratory) | 1 passed, 30.9 s; every probe page but the 2 000-level one answered `partial`, undetermined, within 0.103 s with the peak RSS unchanged. No evidence written |
| The same `docker run` on `tests/integration/browser/test_browser_observation.py` and `tests/integration/browser/test_real_browser_sessions.py` without that probe, uncommitted (exploratory) | 46 passed, 202.8 s. No evidence written |
| On `aafffdd`, the gate configuration, unit, network unit and non-browser integration tests (superseded) | 85 passed; 2 561 passed; 378 passed, 1 skipped; 213 passed, 2 skipped |
| On `aafffdd`, `ruff check`, `ruff format --check`, `mypy` (superseded) | clean |
| On `aafffdd`, the browser-gates command with `-rA` (superseded) | 420 passed, 1 skipped; R-G14, R-G15, R-G25 PASS in [`RETRIEVAL-GATES-2026-12-04-partial-9.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-9.md); probe output in [`RETRIEVAL-BROWSER-PROBES-2026-12-04-4.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-04-4.md) |
| On `aafffdd`, the gate-evidence command (superseded) | [`RETRIEVAL-GATES-2026-12-04-partial-10.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-10.md): NOT RUN only through unverified entries, none failing; R-G06 118 tests |
| `docker run` of the browser test image with the browser-gates confinement flags and no results mount, `pytest -q -rA` on `tests/integration/browser/test_browser_observation.py`, with the element-handle change uncommitted (exploratory) | 23 passed, 2 failed, 116.8 s. `test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them` observed the 200 links in 0.037 s with the peak RSS unchanged, but expected the replaced page state's wrapper IDs to fail in the later session, where they resolved (§15.3); the test then calls them through the session that held them, after its release. `test_a_page_that_blocks_its_main_thread_is_cut_off_by_the_deadline` answered after 6.007 s against its bound of 6 s, because the cleanup released the two object groups in two steps of up to 1 s each; they are released in one step, and the release of the extraction's own objects is bounded by the deadline. No evidence written |
| The same `docker run` on `test_a_page_that_blocks_its_main_thread_is_cut_off_by_the_deadline` alone, before those changes (exploratory) | 1 failed, 40.4 s, the same 6.007 s. No evidence written |
| On `5e1a2f7`, `ruff check`, `ruff format --check`, `mypy`, and the gate configuration, unit and network unit tests (superseded) | clean; 85 passed; 2 569 passed; 378 passed, 1 skipped |
| On `5e1a2f7`, the browser-gates command with `-rA` (superseded) | 1 failed, 428 passed, 1 skipped in 966.3 s: `test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them` listed the 200 links in 0.044 s with the peak RSS unchanged, but a call through a released session's wrapper raised `TargetClosedError`, a subclass of the `Error` the test named; `646ecc9` names `TargetClosedError`. R-G14, R-G15, R-G25 PASS in [`RETRIEVAL-GATES-2026-12-04-partial-11.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-11.md); exit 1. No gate-evidence command was run on it |
| On `646ecc9`, the gate configuration, unit, network unit and non-browser integration tests (superseded) | 85 passed; 2 569 passed; 378 passed, 1 skipped; 213 passed, 2 skipped |
| On `646ecc9`, `ruff check`, `ruff format --check`, `mypy` (superseded) | clean |
| On `646ecc9`, the browser-gates command with `-rA` (superseded) | 429 passed, 1 skipped; R-G14, R-G15, R-G25 PASS in [`RETRIEVAL-GATES-2026-12-05-partial.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial.md); probe output in [`RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md) |
| On `646ecc9`, the gate-evidence command (superseded) | [`RETRIEVAL-GATES-2026-12-05-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial-2.md): NOT RUN only through unverified entries, none failing; R-G06 127 tests |
| `.venv/bin/pytest tests/unit --ignore=tests/unit/network -q`, with the title, address, lost-handle and shutdown changes uncommitted (exploratory) | 2 588 passed, 226.5 s |
| `docker run` of the browser test image with the browser-gates confinement flags and no results mount, `pytest -q -rA --run-slow` on `tests/integration/browser/test_browser_navigation.py` and `tests/integration/browser/test_browser_observation.py`, uncommitted (exploratory) | 41 passed, 2 failed, 234.6 s. Both 64 Mi-character address tests answered the failed retrieval as expected (navigation in 5.901 s, observation before any CDP call), but each then expected the session's next navigation to complete, and it answered `interrupted`: leaving that address crashes the renderer (§15.3), which a throwaway trial in the same image confirmed (1 Mi and 3 Mi characters did not crash it). Both tests then expect the lost browser. The titles of 10 Mi units were cut to 1 025 code points in 0.159 s and 0.313 s with the peak RSS unchanged. No evidence written |
| The same `docker run` on the two revised tests, uncommitted (exploratory) | 2 passed, 49.1 s. No evidence written |
| On `3d215b1`, the gate configuration, unit, network unit and non-browser integration tests (superseded) | 85 passed; 2 588 passed; 378 passed, 1 skipped; 213 passed, 2 skipped |
| On `3d215b1`, `ruff check`, `ruff format --check`, `mypy` (superseded) | clean |
| On `3d215b1`, the browser-gates command with `-rA` (superseded) | 444 passed, 1 skipped; R-G14, R-G15, R-G25 PASS in [`RETRIEVAL-GATES-2026-12-05-partial-3.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial-3.md); probe output in [`RETRIEVAL-BROWSER-PROBES-2026-12-05.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-05.md) |
| On `3d215b1`, the gate-evidence command (superseded) | [`RETRIEVAL-GATES-2026-12-05-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial-4.md): NOT RUN only through unverified entries, none failing; R-G06 142 tests |
| `docker run` of the browser test image with the browser-gates confinement flags and no results mount, `pytest -q -rA --run-slow` on `tests/integration/browser/test_browser_navigation.py` and `tests/integration/browser/test_browser_observation.py`, with the changes of `5787a52` uncommitted (exploratory) | 43 passed, 247.0 s; both 64 Mi-character tests printed the crash event unset before the next navigation, set after it, and the browser connected after it. No evidence written |
| `.venv/bin/pytest tests/unit/test_gate_coverage.py tests/unit/test_gate_markers.py tests/unit/test_gate_evidence.py -q` (current) | 85 passed, 24.1 s |
| `.venv/bin/pytest tests/unit --ignore=tests/unit/network -q` (current) | 2 594 passed, 224.0 s |
| `.venv/bin/pytest tests/unit/network -q` (current) | 378 passed, 1 skipped (slow), 355.2 s |
| `.venv/bin/pytest tests/integration -q -m "not browser"` (current) | 213 passed, 2 skipped (slow), 126 deselected, 202.2 s |
| `.venv/bin/ruff check`, `.venv/bin/ruff format --check`, `.venv/bin/mypy` (current) | all checks passed; 277 files formatted; no issues in 268 source files |
| `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G18 --gate=R-G19 --gate=R-G22 -rA` (current; printed measurements kept in [`RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md`](evidence/RETRIEVAL-BROWSER-PROBES-2026-12-05-2.md)) | Browser test image `sha256:a72cb04582bee1ed584b8ab96cc289ac52338af5d244d45c36c87725f6ca5c82`, gate image `sha256:e57e9a9364315e9054936f5b060eaba5bb10d86c5b6b11d334d04f4182b2a6f6`, seccomp profile `sha256:92879e126996f1fcae3f2d3c8246ac44125c76abc70187c34758194a599487c0`. In the container: 446 passed, 1 skipped, 2 396 deselected in 1 039.6 s, started 2026-12-05T04:44:17Z; the no-browser-sandbox run: 1 passed in 2.0 s. Its merge for R-G14, R-G15 and R-G25 wrote [`RETRIEVAL-GATES-2026-12-05-partial-5.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial-5.md): all three PASS (72, 70 and 23 tests). Exit 0 |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G06 --gate R-G07 --gate R-G11 --gate R-G18 --gate R-G19 --gate R-G22 --gate R-G24 --import-results evidence/browser/results.json --import-environment evidence/browser/environment.json --import-results evidence/browser/results-no-browser-sandbox.json --import-environment evidence/browser/environment-no-browser-sandbox.json` (current) | [`RETRIEVAL-GATES-2026-12-05-partial-6.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial-6.md), git tree clean at `5787a52`. Every gate NOT RUN only through its unverified entries, with no failing test: R-G06 144 / 0 / 0, R-G07 13 / 0 / 0, R-G11 19 / 0 / 0, R-G18 2 / 0 / 0, R-G19 83 / 0 / 0, R-G22 37 / 0 / 0, R-G24 11 / 0 / 0. R-G06 has two tests more than on `3d215b1`: the title read's CDP session detached after a cancellation and after a crash during the read. Exit 0 |

No gate regresses against [`RETRIEVAL-GATES-2026-12-03.md`](evidence/RETRIEVAL-GATES-2026-12-03.md), [`RETRIEVAL-GATES-2026-12-03-partial-8.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial-8.md), [`RETRIEVAL-GATES-2026-12-03-partial-10.md`](evidence/RETRIEVAL-GATES-2026-12-03-partial-10.md) [`RETRIEVAL-GATES-2026-12-04-partial-6.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-6.md), [`RETRIEVAL-GATES-2026-12-04-partial-8.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-8.md) [`RETRIEVAL-GATES-2026-12-04-partial-10.md`](evidence/RETRIEVAL-GATES-2026-12-04-partial-10.md) [`RETRIEVAL-GATES-2026-12-05-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial-2.md) or [`RETRIEVAL-GATES-2026-12-05-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial-4.md): R-G14, R-G15 and R-G25 PASS again; R-G06 (36 tests before this package, 110 on `4f9866d`, 128 on `122902a`, 118 on `aafffdd`, 127 on `646ecc9`, 142 on `3d215b1` with the tests of the title read and the address bound, 144 on `5787a52` for the reason above), R-G07 (4), R-G11 (17), R-G18 (1), R-G19 (79), R-G22 (25 with 3 not run, then 28, 34 on `4f9866d`) and R-G24 (8) stay NOT RUN only through unverified entries, with no test failing or not run. R-G24 is included because `test_browser_observe_is_listed_with_an_observing_provider` is one of its negatives.

Each NOT RUN gate is NOT RUN only through its unverified entries:

- **R-G06:** T-394, for the variants of `browser_screenshot` and the rejection of a stale element handle at a public input (`browser_interact`), R06; T-420, for artifacts of `browser_screenshot` and downloads (R06/R07); T-424, for temporary files of downloads (R06/R07).
- **R-G07:** T-394, T-420 and T-421: element IDs are issued by `browser_observe` and rejected by the core's lookup when stale, forged, of another session or of another context; their rejection where a public input takes them is `browser_interact` and `browser_screenshot` (R06).
- **R-G11:** T-420, for downloads and artifacts of `browser_screenshot` (R06/R07); T-424, for downloads and temporary files (R06/R07); T-432, proved under R-G15.
- **R-G18:** T-399, for captures of retrieved pages (`web_open`, R08) and of `browser_screenshot` (R06); T-437–438, for the freshness modes of `web_open` (R08).
- **R-G19:** T-417, for the originals of `browser_screenshot` and direct retrieval (R06) and of `web_open` (R08); T-439–440, for downloads (R06) and retrieved pages (R08); T-497–498, for bytes of `web_open` (R08) and `browser_screenshot` (R06).
- **R-G22:** T-424, for downloads (R06/R07); T-436, for restart and container replacement (R09/R10); T-439–440, for staging of downloads (R06); T-445, for interactions (R06/R07) and asynchronous browser work (R08/R09).
- **R-G24:** T-385, for `web_open` (R08) and the SDK and CLI (PRP-006-INTEGRATION), and its other entries unchanged; the new negative shows `browser_observe` listed in capability discovery when an observing provider is configured.

## 16. Deprecated IPv6 address ranges (maintainer decision, 2026-12-04)

The R05.2b review asked whether `https://[::127.0.0.1]/` passes the shared address rule and whether the egress proxy admits it. It did, and so did more. `address_permitted` (`src/grenslan/network/addresses.py`) relied on Python's `is_global`, which accepts three IPv6 ranges that are never public:

- the deprecated IPv4-compatible range `::/96` (RFC 4291 2.5.5.1), such as `::127.0.0.1`, `::169.254.169.254` and `::8.8.8.8`;
- the IPv4-translated range `::ffff:0:0:0/96` (RFC 2765), used only inside SIIT translators, such as `::ffff:0:7f00:1`;
- the deprecated site-local range `fec0::/10` (RFC 3879).

Before the fix, the egress proxy opened a tunnel to a listed public name that resolved to any of them (the four new cases of `test_tunnels_outside_the_scope_are_refused_without_connecting` failed). On the validation host a connection to `::127.0.0.1` fails with `ENETUNREACH`, because no IPv4-compatible tunnel route exists; a host with one (`sit0`) or with a translator could carry such an address to an internal one.

The maintainer chose to refuse all three ranges as non-public. The policy is shared, so the change covers direct HTTP, the egress proxy, the browser's proxy and the classification of DNS servers:

- The three ranges are never public, whatever address they carry.
- IPv4-compatible and IPv4-translated forms are also judged by the IPv4 address they carry, like the IPv4-mapped, NAT64, 6to4 and Teredo forms, so `::169.254.169.254` and `::ffff:0:a9fe:a9fe` are never reachable even for a destination that allows private addresses. `::` and `::1` keep their own meanings.

Tests (`tests/unit/network/test_outbound.py`, `tests/unit/network/test_egress_proxy.py`): the address classes, the embedded-address check for private destinations, names resolving to the new forms denied without connecting, and egress tunnels to them refused without connecting.

| Command (on `ipv6-deprecated-ranges`) | Result |
|---|---|
| `.venv/bin/ruff check`, `.venv/bin/ruff format --check`, `.venv/bin/mypy` | all checks passed; 277 files formatted; no issues in 268 source files |
| `.venv/bin/pytest tests/unit/network -q` | 394 passed, 1 skipped (slow), 357.4 s |
| `.venv/bin/pytest tests/unit --ignore=tests/unit/network -q` | 2 594 passed, 225.0 s |
| `.venv/bin/pytest tests/integration -q -m "not browser"` | 213 passed, 2 skipped (slow), 126 deselected, 189.4 s |

The browser gates were not re-run: the browser reaches the network only through the egress proxy, whose new cases run in the network suite above.

## 17. Per-output issue attribution (Revision 19)

Requirements implemented: PC-058 as amended by Revision 19 (Provider Contract revision 08), and T-520. The maintainer approved the amendment on 2026-12-04, in response to the R05.2b limitation "One cause can be reported twice" (§15.3).

### 17.1 Behavior

- **Attribution.** A provider `Issue` carries `outputs`, the requested outputs it explains. A name occurs at most once, and the default is none. Only an observe has a vocabulary, the outputs its `ObservationRequest.include` requested.
- **Validation.** The core treats a provider result as invalid (`internal_error`, "the provider returned an invalid result") when any of its issues names something outside that vocabulary or not requested by the call. This holds for any outcome of a browser session create, navigate or observe, a search and a direct retrieval (`pc.names_outputs_outside`), which have no vocabulary except observe's. A failed observe whose issue names a requested output is answered as before; the attribution goes unused because there is no observation.
- **At most one core issue per undelivered output.** For each requested output that is not delivered, `BrowserSessionStore._observe_answer` and `CaptureStaging` choose the explanation in this order, adding at most one issue of their own:
  1. the core's own refusal of the output (a store refusal recorded at staging, or the release for a page found at another address);
  2. otherwise, the provider issues that name it;
  3. otherwise, the core's own issue: for an output whose transfer from the browser stopped, that it stopped; else that the output was not produced or returned.

  A stopped transfer is the browser's failure, not a refusal by the core, so the provider's reason for it, such as a DOM that grew past the staging limit while it was read, is what the caller sees.

  A provider issue whose named outputs the core all refused is not reported. One that also names an output the core did not refuse is kept. Two provider issues naming the same output are both kept, and no fallback is added. A provider issue naming a delivered output, such as a clipped screenshot, is kept.
- **Completeness.** Whether the page counts as completely observed no longer depends on the core having added an issue of its own: `CaptureStaging.unkept_outputs` records every undelivered output, whatever issue explains it.
- **Omitted.** The answer is `omitted` when the observation was cut, when the core refused an output for a limit or a failed transfer, or when a provider issue still reported has a code that leaves content out (`resource_limit`, `unsupported_capability`, `extraction_failed`). A provider issue the core's own refusal replaced does not count: on a moved page, a clipped screenshot's `resource_limit` issue is dropped with the screenshot, and the answer is not `omitted`.
- **Reference controller.** It names the DOM for a DOM that could not be serialized, had no root or exceeded the staging limit, and the screenshot for one that could not be sized, taken or was clipped. For a page that could not be extracted, it names the requested content parts and the screenshot, which is sized from the extraction. Frames, undetermined shadow roots, popups, timeouts and lost browsers name nothing.
- **Public shape.** The public issue is unchanged: `outputs` is not serialized, and the core assigns `provider`.

### 17.2 Tests

- **Contract** (`tests/unit/providers/test_contract_invariants.py`, `test_contract_conformance.py`): the field's type and uniqueness, its default, the observation vocabulary, and the declaration matching `docs/contracts/PROVIDER_INTERFACES.py`.
- **Core** (`tests/unit/service/test_browser_sessions.py`, `test_browser_capture.py`, all gate R-G06):
  - attribution to an unrequested or unknown output, and attribution outside observe, are invalid results;
  - attribution on an observe that reached no page passes through;
  - a provider issue replaces the core's fallback for the DOM and for missing parts;
  - an unattributed issue leaves the fallback;
  - two provider issues for one output add no fallback;
  - the core's refusal replaces the provider's issue for the same output;
  - a provider issue still explaining an unrefused output is kept;
  - on a moved page, provider issues for released outputs are dropped, and no fallback is added for an explained output;
  - a clipped screenshot keeps its provider issue.
  - a dropped provider issue does not mark the answer `omitted`.
- **Stopped transfers** (`test_browser_capture.py`): the provider's reason replaces the core's neutral issue, and the neutral issue stays when the provider gives none.
- **Other operations**: an issue naming an output makes a created session (`test_browser_sessions.py`), a search (`tests/unit/search/test_web_search.py`) and a direct retrieval (`tests/unit/retrieval/test_invoke.py`) invalid.
- **Controller** (`tests/unit/browser/test_controller.py`): the attribution of each issue site, and only the requested parts for an unextracted page.
- **Real Chromium** (`tests/integration/browser/test_browser_observation.py::test_a_dom_refused_for_its_size_is_reported_by_whichever_limit_refused_it`, R-G06): a DOM refused by the staging limit is reported once, by the controller's `resource_limit` issue, where it was reported twice on `5787a52`. A DOM refused by the artifact budget is still reported once, by the core.

### 17.3 Limitations

- Only `browser_observe` defines an output vocabulary. The issues of a browser session close and of provider lifecycle results (initialize, health, shutdown) are not reported to a caller, so attribution there is not checked.
- The rule is wired through `_observe_answer` and shown there with the fake provider. The real-browser test drives the real controller into `CaptureStaging.reconcile` with the provider's attribution, as `_observe_answer` does, but not through the session store.

### 17.4 Commands, results and gates

The run of `scripts/browser-gates.sh --gate=R-G06 -rA` on `cc85468` regenerated a report while one record edit was uncommitted (`git_tree_clean: no`). That report was deleted before it was committed. It was regenerated from the same imported results on the clean tree, as the report below.

| Command (on `cc85468`) | Result |
|---|---|
| `.venv/bin/ruff check`, `.venv/bin/ruff format --check`, `.venv/bin/mypy` | all checks passed; 277 files formatted; no issues in 268 source files |
| `.venv/bin/pytest tests/unit --ignore=tests/unit/network -q` | 2 612 passed, 220.1 s |
| `.venv/bin/pytest tests/unit/network -q` | 394 passed, 1 skipped (slow), 356.1 s |
| `.venv/bin/pytest tests/integration -q -m "not browser"` | 213 passed, 2 skipped (slow), 126 deselected, 177.3 s |
| `scripts/browser-gates.sh --gate=R-G06 -rA` | the browser test image under the worker confinement flags: 319 passed, 1 skipped, 949.5 s; the no-browser-sandbox variant: 1 passed |
| `scripts/gate-evidence.sh --milestone retrieval --gate R-G06 --gate R-G14 --gate R-G15 --gate R-G25 --import-results evidence/browser/results.json --import-environment evidence/browser/environment.json --import-results evidence/browser/results-no-browser-sandbox.json --import-environment evidence/browser/environment-no-browser-sandbox.json` | [`RETRIEVAL-GATES-2026-12-05-partial-7.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial-7.md), git tree clean at `cc85468`. R-G06 157 / 0 / 0: it is NOT RUN only through its unverified entries (T-394, T-420 and T-424, for R06/R07), with no failing test. It has 13 tests more than on `5787a52`, the core tests of §17.2. R-G14, R-G15 and R-G25 PASS. Exit 0 |

T-520 becomes partial. Every assertion is shown with the fake provider, and the provider-refusal case also with real Chromium. The core-refusal and missing-part cases are not shown with real Chromium through the session store.

The final review's fixes (stopped transfers explained by the provider; the empty vocabulary checked for session creation, search and direct retrieval) changed service code only, after the gate run above:

| Command (after the fixes) | Result |
|---|---|
| `.venv/bin/ruff check`, `.venv/bin/ruff format --check`, `.venv/bin/mypy` | all checks passed; 277 files formatted; no issues in 268 source files |
| `.venv/bin/pytest tests/unit --ignore=tests/unit/network -q` | 2 617 passed, 219.5 s |
| `.venv/bin/pytest tests/unit/network -q` | 394 passed, 1 skipped (slow), 355.1 s |
| `.venv/bin/pytest tests/integration -q -m "not browser"` | 213 passed, 2 skipped (slow), 126 deselected, 183.4 s |

The browser gates were not re-run after these fixes. The real-browser case refuses the DOM before any transfer, so it does not reach the changed stopped-transfer path.

## 18. Client reference: integration guide and example clients

This package gives consumers a guide and two runnable example clients that make each `grenslan://` artifact reach the agent that asked for it, then get verified, saved into the consumer's own storage and released. QOR is the first consumer. It adds no server behavior and changes no contract or decision. It applies AD-397 and TC-048 (owner-scoped objects and delegated identity), AD-430 and TC-036/TC-037 (URI-first artifact delivery) and AD-435 (explicit release) from the client side.

### 18.1 Maintainer decisions (2026-12-05)

- The samples are written for a multi-user, multi-agent application. A single-user or single-agent system is the same pattern with constant `Grenslan-User-Id`, `Grenslan-Agent-Id` and `Grenslan-Instance-Id` values on every call.
- The calling agent fetches, saves into the application's storage, then releases. Sharing between agents is the application's job.
- There are two samples: one for an agent runtime that handles tool calls itself, and one for a model calling the tools directly through a host's MCP connection.
- The README states the client requirement: Python 3.15 and/or OpenSSL 3.5, because of the TLS 1.3 hybrid key exchange (Revision 17).
- The code samples stay after the SDK and CLI are built.
- The samples are standalone, with no shared helper module.

### 18.2 What was built

- **`docs/guides/CLIENT-INTEGRATION.md`** covers:
  - connecting and the TLS requirement;
  - identity, including the silent fallback to the credential's identity when a delegated call leaves out a header, and what an instance is;
  - one owner per artifact;
  - fetch, verify, save, release;
  - lifetimes and the three delivery-grace cases;
  - the two integration styles;
  - reading `partial` observations and issues;
  - the errors a client handles.
- **`examples/clients/runtime_handler.py`** (`ArtifactHandler`) makes MCP tool calls with one agent's identity. For each artifact in a result it does four things:
  1. gets the download URL with `artifact_get`;
  2. streams it into its own temporary file, checking `Content-Length`, `Repr-Digest` and the descriptor's SHA-256 (`download_verified`);
  3. only then calls the application's `save` hook;
  4. releases the artifact.

  The model is given the envelope without `artifacts`, plus `saved` and `not_saved` lists. A failed lookup, download or save is not released, and it is reported as retryable while `artifact_get` still answers `available`; the other artifacts of the result are still collected. A release that fails after the save still reports the saved copy, with `released: false`.
- **`examples/clients/model_direct.py`** (`Host`, `scripted_run`, `SYSTEM_PROMPT_GUIDANCE`):
  - The model reads text artifacts inline and releases them.
  - The host reads binary artifacts, text that does not fit inline and text returned as base64 (not UTF-8) with MCP `resources/read`. An MCP read has the same limit as an inline answer (`limits.max_output_bytes`), so an artifact refused as over the read limit is downloaded over HTTPS instead, checked against its size. The host then checks the SHA-256 and saves it.
  - An artifact the host cannot save is left in Grenslan and the run goes on.
  - Binary bytes never enter a model-visible value.
- **`examples/clients/README.md`**, the README's "Client requirements" note, and the test deployment `tests/support/client_fixtures.py`. That deployment has one delegating credential, a 60-second delivery grace, and the in-memory fixture browser that stages a real DOM and screenshot as artifacts.

### 18.3 Tests

- **Unit** (`tests/unit/examples/test_runtime_download.py`, against `httpx2.MockTransport`):
  - a matching download is kept;
  - each of these is refused and leaves no file: a digest mismatch, a short body, a missing or non-SHA-256 or malformed `Repr-Digest`, a descriptor mismatch, HTTP 404, and a body cut off mid-stream;
  - `Repr-Digest` parsing among several members;
  - identity headers always name all three.
- **Integration, runtime** (`tests/integration/clients/test_runtime_handler.py`, real local HTTPS):
  - each observed artifact is saved, verified and released (the store's live index is empty afterwards), and the model text has no `grenslan://`;
  - another agent of the same user, and a new instance of the same agent, get `not_found`;
  - a failed save is retryable, and the retry releases;
  - an expired artifact is not retryable;
  - a result without artifacts passes through;
  - a release that raises still reports both saved copies, and a lookup that raises is reported as not saved while the run goes on.
- **Integration, model-direct** (`tests/integration/clients/test_model_direct.py`):
  - the DOM is read inline and the PNG is saved by the host;
  - both are released, and no `inline_base64` or PNG base64 appears in any envelope the model received (each model step records the whole envelope);
  - an artifact refused as over the MCP read limit is saved over HTTPS (the refusal is produced by a `Host` subclass, because the fixture's artifacts are smaller than any read limit at which an observation still fits; the download is real);
  - a text artifact answered inline as base64 goes to the host;
  - a host save that fails leaves that artifact available and the run goes on;
  - an inline answer over a per-call `max_output_bytes` of 16 falls back to the host;
  - another agent's `resources/read` answers "resource not found";
  - the system-prompt guidance names release, inline and binary.

### 18.4 Limitations

- A credential revoked during a download made by the sample is not tested end to end. The client side is tested as a body cut off mid-stream. The server's abort is tested by `test_revocation_during_a_get_aborts_the_transfer` (R-G19).
- The samples use only browser observations, the only artifact producer so far. They are not run against a real Chromium; the fixture browser stages the artifacts through the same public interfaces.
- The samples do not cover search, `web_open` or downloads, so T-450 (QOR-like, Mnemosyne-like and Zygos-like clients) is unchanged in `ACCEPTANCE-STATUS.md`.
- The MCP read limit is shown only through a substituted refusal, as explained in §18.3.
- A non-UTF-8 text artifact under the inline limit reaches the model as base64 before the sample hands it to the host. It is text, not a binary artifact, but a model sees its encoded form.

### 18.5 Commands and results

| Command | Result |
|---|---|
| `uv run pytest -q tests/integration/clients tests/unit/examples` | 21 passed |
| `./scripts/check.sh` (on `2b7b2b0` with the guide and README edits uncommitted) | ruff: all checks passed, 284 files formatted; mypy: no issues in 274 source files; pytest: 3 245 passed, 129 skipped (browser runtime not installed, slow), 772.5 s. Exit 0 |

A whole-branch review then found four problems, which were fixed. The model-direct host could not save an artifact over the MCP read limit, which is the same limit as inline. Its test of what the model sees recorded only part of each answer. A text artifact answered as base64 stopped the run. And a failed release or lookup in the runtime handler lost the saved references. The fixes have their own tests, listed in §18.3.

| Command (after the review fixes) | Result |
|---|---|
| `uv run pytest -q tests/integration/clients tests/unit/examples` | 26 passed |
| `./scripts/check.sh` | ruff: all checks passed, 284 files formatted; mypy: no issues in 274 source files; pytest: 3 250 passed, 129 skipped (browser runtime not installed, slow), 801.9 s. Exit 0 |

No gate is claimed. The browser gates were not run; no server code changed.

## 19. Typed browser interactions, user logins and the write guard (R06.2)

This package adds `browser_interact`, the REST login route and the session-wide write guard. It applies TC-021 and TC-059, PC-034 and gate R-G08 (T-395, T-431, and the interaction part of T-394), as amended for the maintainer's decisions of 2026-12-05 in commit `afa6718`.

### 19.1 Maintainer decisions (2026-12-05)

- Logins are each user's own. The consumer supplies a login outside the model, through an authenticated REST call that is not a tool. Grenslan holds it in memory, bound to one browser session, its owner and one HTTPS origin, until the session ends.
- Allowed in v0.1:
  - read-only actions (scroll, expand, a site's own search, paging);
  - actions whose effect the write guard bounds (cookie banners, GET filter forms, "load more", download buttons);
  - logging in with a supplied login, which needs the separate `browser_authenticate` permission.
- Purchases, messages and comments are never allowed, and no permission grants them.
- Enforcement has two layers. The core judges the element, from facts the browser observed, before acting. A write guard on every browser context refuses every data-changing request outside the running action's allowance.
- **Writes made through a plain GET request are an accepted, documented risk.** Some sites buy, unsubscribe or delete through a plain link, which the guard cannot tell from reading. The README and the client guide (section 9) state this.

### 19.2 What was built

- **The write guard** (`src/grenslan/browser/write_guard.py`, installed in `PlaywrightController.attach` on every context, transient ones included):
  - GET, HEAD and OPTIONS pass.
  - A form submission's allowance admits one request with the form's method and action URL.
  - A login's allowance admits one request with the login form's method and action URL, on the login's origin.
  - Everything else is aborted.
  - WebSockets are closed, and service workers are blocked. Shared workers, whose requests do not pass the context's routes, are closed before their script runs (a browser-level CDP session auto-attaches to them paused) and reported as a `SHAREDWORKER` refusal. Dedicated workers' requests pass the guard.
  - Refusals are kept as method and origin only, at most 64 with a count of the rest. They are reported as one `access_restricted` issue in the next `browser_interact` or `browser_observe` answer.
  - Intercepting every request turns off Chromium's HTTP cache in that context. The R-G05 cache test asserts that every fetch reaches the server.
- **Classification** (`src/grenslan/service/interaction_policy.py`): every action is judged from the observed element's facts (tag, type, autocomplete, form method and action, payment, comment and password markers). A denied action never reaches the browser.
- **The controller's actions** (`PlaywrightController.interact`) are trusted CDP input events on the observed element: scroll, click, fill, select, press and `fill_login`.
  - Each action re-reads the element's facts first; a changed element is stale.
  - `fill_login` types only when the main frame and the element's frame are on the login's origin, and only when the element still holds focus immediately before the text is sent.
  - While a typed login is on the page, no screenshot or DOM is captured and no input or textarea value is read.
  - The length of typed text is checked in UTF-16 units, as the page counts it.
  - Element facts are cut to their limits by the page script, and a select's options are not recorded; the controller checks a chosen value against them.
  - A login form is a form on GET or POST with exactly one password field, none for a new password, and a username field. Each form element gets a random key in the extraction's isolated world, which the page cannot read; it lasts for one page state.
  - An action that leads to a page that cannot be loaded fails with `network_error` and keeps the session.
  - A submit control's form facts describe the submission it makes: its own `formaction` and `formmethod` override the form's, and any other element of the form follows the form's first submit control (as Enter in a field does). A login button whose `formaction` leads off the login's origin is therefore denied.
  - An action's allowance ends when its page commits, so the page that loads gets none of it.
- **The login route**, `POST /api/v1/browser/sessions/{browser_session_id}/logins` (REST only, never MCP). It accepts at most four logins per session. The body is decoded with the same strict decoder as tool calls (no duplicate keys, bounded nesting, finite numbers), and is never logged or quoted.
- **`browser_interact`** (`BrowserInteractHandler`, `BrowserSessionStore.interact`). It checks, in order:
  1. the session is the caller's own (`not_found`);
  2. the page state is current (`stale_handle`);
  3. the element ID is current (`stale_handle`);
  4. no other action is running (`conflict`).

  It then classifies the action, checks a link's destination against the session's network scope (`access_restricted`), resolves the login for `fill_login`, and lets a login form submit once after `fill_login` typed into that same form element on the current page state. An observation or a new page state forgets what was typed. An action that navigates gives a new page state, and the old element IDs become stale. One that fails without a page keeps them.
- **The client samples:**
  - `ArtifactHandler.add_login` and `Host.add_login` supply a login over the REST route.
  - `LoginRefused` names the HTTP status and issue codes only.
  - `SYSTEM_PROMPT_GUIDANCE` tells the model never to ask for or type a password.

### 19.3 Tests

- **Unit:**
  - `test_write_guard.py`, `test_interaction_policy.py`, `test_logins.py` and `test_browser_session_interact.py`;
  - the guard and interaction parts of `tests/unit/browser/test_controller.py` and `test_provider.py`;
  - the login parts of `test_browser_sessions.py`.
- **Integration, without a browser:**
  - `tests/integration/service/test_login_route.py`;
  - the REST and MCP round trips of `browser_interact`, validated against its output schema, and the rejection of script and selector actions (`tests/integration/ingress/test_browser_sessions_http.py`);
  - the samples' login tests (`tests/integration/clients/`).
- **Browser, in the confined test image:**
  - `tests/integration/browser/test_write_guard_browser.py`: page POST, PUT, PATCH and DELETE, beacons, delayed POSTs, script-posted forms, service-worker registration, POSTs from a dedicated and a shared worker, and WebSockets never reach the server, while a GET works;
  - `test_browser_interact.py`: scroll, expand, GET search, cookie banner, "load more" by GET and by POST, the purchase sentinel, comment and payment forms, login on its origin and nowhere else, a form changed after observation, no password in any answer, no screenshot with a typed login, and tool-like page text; a page that copies a typed login gives no value and no DOM; a typed login lets only its own form submit; a registration form is no login form; a control named `action` does not hide the form's action; the form keys are invisible to the page; typing stops when the page moves focus; a link that cannot be loaded fails and keeps the session;
  - `test_interact_tool.py`: a login typed and submitted through the handler, and a script POST reported.

R-G08 lists seven negative assertions in `tests/retrieval-gates.toml`.

### 19.4 Rendered retrieval

The specification asks for the R04 validation (§8) to be re-run with the guard in place. Rendered retrieval's own transient sessions (`web_open`) are not built yet; that is R08. The guard is installed on every context in `attach`, transient ones included, and `test_a_transient_session_refuses_a_post_too` shows a transient session refusing a POST. The §8 browser-provider tests ran with the guard in place in the full browser runs during development (`-m browser` in the test image, through a wrapper with the same confinement as `scripts/browser-gates.sh`). All passed, counting reruns of the timing failures named in 19.5. The R-G14 and R-G15 parts of them ran again in the gate runs below. Adding the refusal summary to a retrieval answer belongs to R08.

### 19.5 Commands and results

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` (on `cc74c43`) | ruff: all checks passed, 297 files formatted; mypy: no issues in 287 source files; pytest: 3 494 passed, 156 skipped (browser tests, which run in the image), 815.3 s. Exit 0 |
| `scripts/browser-gates.sh` (on `cc74c43`) | Container: 368 passed, 1 skipped (the no-browser-sandbox test, run separately: 1 passed). R-G14, R-G15 and R-G25 PASS. R-G08 FAIL with 206 / 0 / 0, because the manifest listed no negative assertion for it. Fixed in `f9e4c20`, which lists seven and adds the script-action test; this report was not kept |
| `scripts/browser-gates.sh` (on `f9e4c20`, tree clean) | Container: 371 passed, 1 skipped; no-browser-sandbox run: 1 passed. [`RETRIEVAL-GATES-2026-12-05-partial-8.md`](evidence/RETRIEVAL-GATES-2026-12-05-partial-8.md): **R-G08 PASS (209 / 0 / 0)**, every negative assertion PASS; R-G14 PASS (72 / 0 / 0), R-G15 PASS (70 / 0 / 0), R-G25 PASS (23 / 0 / 0). Exit 0 |
| `scripts/check.sh --run-slow` (on `f9e4c20` with this section, the guide, README and ACCEPTANCE-STATUS edits uncommitted) | ruff: all checks passed, 297 files formatted; mypy: no issues in 287 source files; pytest: 3 496 passed, 1 failed, 156 skipped, 823.9 s. Exit 1. The failure was `tests/integration/searxng/test_searxng_provider_bundled.py::test_the_configured_provider_starts_searches_and_reports_unreachable_engines`: bundled SearXNG was not ready when the provider started. No SearXNG code changed on this branch, and the file passed when run again on its own (`uv run pytest -q --run-slow tests/integration/searxng/test_searxng_provider_bundled.py`: 1 passed) |

During development, the browser runs saw two timing failures that passed on rerun:
- `test_a_page_whose_address_grew_to_sixty_four_mebi_characters_is_not_observed` (no renderer crash after the 64 Mi `pushState`, once);
- the 64 Mi navigation test, under concurrent host load.

Neither touches changed code. Both may fail a later gate run.

Commits `06f5409`, `281cbf1`, `9da6985`, `dd7a1d1` and `ce68b70` then narrowed login forms, withheld the DOM and field values while a typed login is on the page, bounded element facts in the page, checked a link's destination before clicking, answered an unloadable destination as a failed load, re-checked focus before typing and closed shared workers. Each fix has a test that failed first. In a full browser run of `tests/integration/browser` on `dd7a1d1` (wrapper without the `evidence/` mount), the 64 Mi address test failed once more as above, and the two tests that write to `evidence/browser` failed for the missing mount; both ran under `scripts/browser-gates.sh` below.

| Command | Result |
|---|---|
| `scripts/browser-gates.sh` (on `ce68b70`, tree clean) | Container: 393 passed, 1 skipped; no-browser-sandbox run: 1 passed. [`RETRIEVAL-GATES-2026-12-06-partial.md`](evidence/RETRIEVAL-GATES-2026-12-06-partial.md): **R-G08 PASS (231 / 0 / 0)**, R-G14 PASS (72 / 0 / 0), R-G15 PASS (70 / 0 / 0), R-G25 PASS (23 / 0 / 0). Exit 0 |
| `scripts/check.sh --run-slow` (on `ce68b70`) | ruff: all checks passed, 297 files formatted; mypy: no issues in 287 source files; pytest: 3 523 passed, 165 skipped (browser tests, which run in the image), 827.0 s. Exit 0 |
| `scripts/browser-gates.sh` (on `d941da6`, tree clean: the submitter, allowance-at-commit, login body and limitation changes) | Container: 400 passed, 1 skipped; no-browser-sandbox run: 1 passed. [`RETRIEVAL-GATES-2026-12-06-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-06-partial-2.md): **R-G08 PASS (238 / 0 / 0)**, R-G14 PASS (72 / 0 / 0), R-G15 PASS (70 / 0 / 0), R-G25 PASS (23 / 0 / 0). Exit 0 |
| `scripts/check.sh --run-slow` (on `d941da6`) | ruff: all checks passed, 297 files formatted; mypy: no issues in 287 source files; pytest: 3 527 passed, 168 skipped (browser tests, which run in the image), 803.8 s. Exit 0 |

### 19.6 Limitations

- Writes made through a plain GET are not stopped (19.1).
- Elements inside frames or shadow roots cannot be acted on, so a login form in a frame cannot be filled.
- A login form needs one password field and a username field in a `<form>` on GET or POST; JS-driven sign-in buttons and form-less logins are not supported. An observation between typing a login and submitting it means typing it again.
- Shared workers do not run in a browser session.
- A sign-in button that is not a submit button, a login without a form, multi-factor prompts and CAPTCHAs are not supported; the provider's `browser.interact` limitations and the client guide say so.
- Logins are held in memory only and are lost when the service restarts.
- A refused request is reported by method and origin only, so the caller does not learn which path was refused.
- Actions are never retried. A failed action keeps the page state, and the caller decides.
- Browser downloads (R06.3), screenshots (R06.1) and rendered retrieval's refusal summary (R08) are not part of this package.

## 20. Browser screenshots (R06.1)

This package adds `browser_screenshot`. It applies TC-022 and PC-035 and gate R-G09 (T-394, T-413, T-417 and T-488).

### 20.1 What was built

- **Geometry** (`src/grenslan/browser/observation.py`): the page's scroll size, viewport and scroll offset are read in the extraction's isolated world. A region is mapped to CSS pixels of the page from its coordinate space:
  - `points` are CSS pixels;
  - `pixels` are image pixels, divided by the profile's device scale, and captured exactly at those fractional CSS-pixel edges wherever they lie inside the cut, so the image has the region's size in pixels;
  - `normalized` are fractions of the page's width and height.

  The geometry is read from the scrolling element, so a page in quirks mode reports its viewport rather than its root element's height. An element's box is read in page coordinates, and rectangle edges are bounded before rounding, so a huge or infinite region lies outside the page or is cut to it. The part of a box on the page is kept. The clip is then bounded by the worker's `screenshot_max` per side and `max_screenshot_pixels` in all, in device pixels.
- **The controller** (`PlaywrightController.screenshot`):
  - It refuses as follows:
    - an older page state or a changed element: `stale_handle`;
    - a typed login on the page: `unsupported_capability`;
    - a region of an earlier artifact: `unsupported_capability`;
    - a region or element wholly outside the page: `invalid_request`.
  - An element no longer in the document is `stale_handle`, a box without an area `invalid_request`, and a box that could not be read `extraction_failed`.
  - It takes the clip with CDP `Page.captureScreenshot` at the profile's device scale. The page is never scrolled. A clip inside the viewport is captured as it is; only a clip reaching beyond it is captured with `captureBeyondViewport`, while a mutation observer counts changes to the document. A change, or an observer that could not be installed or read, moves the session to a new page state.
  - A cut answers `partial` with a `resource_limit` issue naming what was kept.
  - It is raced with cancellation and a crashed browser, as other actions are.
- **Staging** (`src/grenslan/service/browser_capture.py`): a screenshot that is not a PNG is refused, and its chunks are closed when it is canceled while its header is read. Each screenshot's description names its target, session, page state and pixel size, since artifact metadata is closed. The description of `browser_observe`'s screenshot also ends with its pixel size.
- **The store** (`BrowserSessionStore.screenshot`): each screenshot is the original of a capture of its own. The page state and its element IDs stay current, unless the provider reports a new page state at the same address: the page changed while it was captured, so the screenshot is kept, the session moves to a new page state and the answer is `partial` with a `stale_handle` issue naming the old one. A page the provider reports at another address keeps nothing. A screenshot runs as the session's one action (`conflict` otherwise), and a canceled one releases what it published.
- **The tool** (`BrowserScreenshotHandler`): `reference` (default) and `download` answer the reference only. `inline` adds one base64 `Content` item when the whole answer fits the output limit, and otherwise answers `partial` with the reference only. An inline answer is not a delivery, so it does not shorten the artifact's life. A region or `element_id` given with another target is `invalid_request`. The capabilities note states the coordinate spaces, the limits and the delivery.

### 20.2 Capture behavior

- **Resize events.** Content beyond the viewport cannot be captured without either scrolling the page or enlarging the viewport. Playwright's full-page screenshot and CDP `captureBeyondViewport` both enlarge it, and the page sees resize events (four in the lab). The page is never scrolled, and a capture inside the viewport fires no resize. The provider's `browser.screenshot` limitations and the client guide state that a capture beyond the viewport can be noticed. Pages with viewport-relative layouts or resize handlers may render differently in a capture, as they already do for `browser_observe`'s full-page screenshot. A page that changes its document during such a capture moves to a new page state, so an element ID observed before it is `stale_handle`; a page that changes on its own (a clock, an animation that edits the DOM) does so on every capture beyond the viewport.
- **Clip scale.** The clip is captured at the profile's device scale, so `pixels` regions and the limits are in image pixels.

### 20.3 Tests

- **Unit:**
  - the geometry, PNG and description parts of `test_observation.py` and `test_browser_capture.py`;
  - the screenshot parts of `tests/unit/browser/test_controller.py` and `test_provider.py`;
  - `tests/unit/service/test_browser_session_screenshot.py` (store) and `test_browser_screenshot_tool.py` (tool, every answer validated against the output schema);
  - the advertisement test in `test_capabilities.py`.
- **Browser, in the confined test image:**
  - `tests/integration/browser/test_browser_screenshot.py`:
    - viewport size;
    - full page clipped to the limits;
    - a region in each coordinate space;
    - a region outside the page;
    - an element's box;
    - an element partly off the page, at the left and at the right edge;
    - a `pixels` region at its exact size;
    - a page that changes when the viewport is enlarged moves to a new page state, and its old element IDs are stale; a page that does not keeps its page state and elements;
    - no scrolling, and no resizing for captures inside the viewport of a scrolled page, which show the page where it is;
    - a viewport capture of a page without a doctype;
    - stale page state and element;
    - no screenshot with a typed login.
  - `test_screenshot_tool.py`: exact bytes and digest through `artifact_get` for every target, no image bytes for a text-only client, the same PNG inline, the page state kept for a following action, and no screenshot kept for a page moved by `pushState` since it was observed.

R-G09 lists six negative assertions in `tests/retrieval-gates.toml`.

### 20.4 Commands and results

| Command | Result |
|---|---|
| `uv run pytest tests/unit -q -p no:randomly` (on `4312e52`) | 3 322 passed, 1 skipped, 584.2 s |
| `scripts/browser-gates.sh` (on `9303dbf`, tree clean) | Container: 442 passed, 1 skipped; no-browser-sandbox run: 1 passed. [`RETRIEVAL-GATES-2026-12-06-partial-3.md`](evidence/RETRIEVAL-GATES-2026-12-06-partial-3.md): **R-G09 PASS (42 / 0 / 0)**, R-G08 PASS (238 / 0 / 0), R-G14 PASS (72 / 0 / 0), R-G15 PASS (70 / 0 / 0), R-G25 PASS (23 / 0 / 0). Exit 0 |
| `scripts/check.sh --run-slow` (on `9303dbf` with this section's docs uncommitted) | ruff: all checks passed, 302 files formatted; mypy: 2 errors, both type annotations in the new browser test files. Fixed in `80dce17`, which changes no test's behavior, so the gate run on `9303dbf` stands |
| `scripts/check.sh --run-slow` (on `80dce17` with this section's docs uncommitted) | ruff: all checks passed, 302 files formatted; mypy: no issues in 292 source files; pytest: 3 579 passed, 1 failed, 181 skipped (browser tests, which run in the image), 842.8 s. Exit 1. The failure was `tests/unit/test_acceptance_status.py::test_statuses_and_summary_agree`: the summary line still counted T-488 as unverified. Corrected with this section; the file then passed (`uv run pytest tests/unit/test_acceptance_status.py -q`: 3 passed) |

A whole-branch review then found three problems, each fixed with a test that failed first:
- a huge or infinite region failed with `internal_error`;
- on a page without a doctype, the viewport was read as the root element's height;
- captures inside the viewport resized it.

The no-scroll test now runs on a scrolled page and compares what was captured.

| Command | Result |
|---|---|
| `scripts/browser-gates.sh` (on `7c39ad0`, tree clean) | Container: 444 passed, 1 skipped; no-browser-sandbox run: 1 passed. [`RETRIEVAL-GATES-2026-12-06-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-06-partial-4.md): **R-G09 PASS (44 / 0 / 0)**, R-G08 PASS (238 / 0 / 0), R-G14 PASS (72 / 0 / 0), R-G15 PASS (70 / 0 / 0), R-G25 PASS (23 / 0 / 0). Exit 0. It supersedes `RETRIEVAL-GATES-2026-12-06-partial-3.md` |
| `scripts/check.sh --run-slow` (on `7c39ad0`) | ruff: 1 error, a docstring line over 120 characters. Fixed in `770271c`, which changes only that docstring |
| `scripts/check.sh --run-slow` (on `770271c`) | ruff: all checks passed, 302 files formatted; mypy: no issues in 292 source files; pytest: 3 587 passed, 183 skipped (browser tests, which run in the image), 792.2 s. Exit 0 |

After the merge, a beyond-viewport capture was made to detect page changes (20.1, 20.2), `pixels` regions were made exact, an element box that cannot be used now says why, and a screenshot canceled during its PNG check closes its chunks. Each has a test that failed first; the right-edge cut and the page moved by `pushState` gained browser tests.

| Command | Result |
|---|---|
| `scripts/browser-gates.sh` (on `a698c0e`, tree clean) | Container: 450 passed, 1 skipped; no-browser-sandbox run: 1 passed. [`RETRIEVAL-GATES-2026-12-06-partial-5.md`](evidence/RETRIEVAL-GATES-2026-12-06-partial-5.md): **R-G09 PASS (50 / 0 / 0)**, R-G08 PASS (238 / 0 / 0), R-G14 PASS (72 / 0 / 0), R-G15 PASS (70 / 0 / 0), R-G25 PASS (23 / 0 / 0). Exit 0. It supersedes `RETRIEVAL-GATES-2026-12-06-partial-4.md` |
| `scripts/check.sh --run-slow` (on `ae2092f`) | ruff: all checks passed, 302 files formatted; mypy: no issues in 292 source files; pytest: 3 600 passed, 188 skipped (browser tests, which run in the image), 805.8 s. Exit 0 |

### 20.5 Limitations

- Screenshots are PNG only. No image processing, scaling or format conversion is offered, so T-488 is met only as far as references and bounded inline PNGs go.
- A capture beyond the viewport enlarges it, which a page can notice (20.2). A page that changes its document meanwhile moves to a new page state, so a page that changes on its own does so on every such capture.
- Frames and shadow roots are captured as rendered, but their elements cannot be targeted.
- A region of an earlier screenshot artifact is not supported.

## 21. Browser downloads (R06.3)

This package lets `browser_interact` and `browser_navigate` keep the files a page downloads as artifacts. It applies TC-060 and PC-034/PC-035 (browser downloads enter the same staged, bounded, hashed and published pipeline as direct retrieval) and gate R-G10 (T-411 to T-413, T-426, T-427, T-439 and T-440). The authority is AD-376, AD-391, AD-392, AD-394, AD-397, AD-399, AD-400, AD-402, AD-412 and AD-430.

### 21.1 Maintainer decisions (2026-12-06)

- A call's `downloads` is an array of `{artifact, capture}` pairs (TC-060), because no other public path exposes a capture's URLs.
- The action that starts a download owns it. A download that arrives after the action answered is discarded and reported by origin in the next answer.
- `blob:` and `data:` downloads are accepted. They are attributed to the page's main-frame URL, and the capture's retrieval condition is `generated_by_page`.
- Downloads started in a popup are captured.
- Decision C of §7 is amended: `downloads/` is a directory in the worker's directory, owner-only (0700), mounted `noexec,nosuid,nodev`, not an in-memory tmpfs of the worker. It is on whatever storage backs the service's temporary directory (`SERVICE-CONFIGURATION.md` 7c-1).
- A first navigation that only downloads answers without `page`.
- Tool Contract revision 09, approved by the maintainer on 2026-12-07, adopts TC-059 and TC-060. Wire contract 1.0 is unchanged: both amendments are additive.

### 21.2 What was built

- Configuration (`SERVICE-CONFIGURATION.md` 7c-1): `browser.max_downloads_per_action` (default 8), `browser.max_action_bytes` (default 268435456), and `limits.max_download_bytes`. The effective download limit is the lower of the request's `execution.max_download_bytes` and the operator's value, and it caps each file and the call's downloads together. An artifact store smaller than that limit is refused at configuration time.
- Capture in the browser package (`src/grenslan/browser/downloads.py`): each download is streamed in bounded chunks and staged. It is published only when complete and within every limit. Over-limit, interrupted, late, canceled and surplus downloads publish nothing and leave no file.
- Publication (`src/grenslan/service/`): each download is an `original` of a capture of its own, under the call's download budget, with the same attribution as an HTTP(S) retrieval. The shared helpers for file names and media types are in `src/grenslan/providers/downloads.py`.
- Nothing in the browser path opens or executes a downloaded file, and no answer, log line or artifact metadata carries a local path.

### 21.3 Private Playwright API

The download's bytes are read through the private `_impl` artifact's `create_read_stream`. The Playwright 1.65.2 Python port has no public equivalent. `tests/unit/browser/test_playwright_private_stream.py` guards that API, so a Playwright upgrade that removes or changes it fails a test and does not break downloads silently. Playwright is pinned as `playwright==1.65.2` in the `browser` extra.

### 21.4 Known exposure and limits

- **Service-process exposure.** A download's bytes reach the service process over Playwright's connection, in bounded chunks. This is a known exposure and is tracked by Archon task 491706d4.
- A follow-up for structured page-state provenance (TC-022) is Archon task 8d2c8a48.
- Requests of `<a download>` links are not reported to Playwright by Chromium. Such a download records its own URL as both requested and final URL, with media type `application/octet-stream`.
- `blob:` and `data:` downloads the page generates are bounded by the worker's in-memory `tmp/` (Chromium's blob storage; half of `local_data_bytes`, 128 MiB by default), not by the disk.
- `<a href="data:..." download>` links are refused by the core's link scope check before the browser is called. Script-made `data:` exports work.
- A popup that stays blank is reported as closed after its download was captured when the opener downloaded in the same action window.
- A popup an interact action opens is reported in that action's answer, which is partial.
- After a navigation that turned into a download, the page state is kept, but element IDs must be observed again (`stale_handle`).
- A page-generated (`blob:` or `data:`) download is attributed by comparing its page with the session's page URL as recorded before the action (`src/grenslan/service/browser_downloads.py`). A blob export after a click that navigates or changes the URL with `pushState`, and a blob download from a popup, therefore do not match and are refused with `retrieval_failed`.
- `noexec` on `downloads/` is defense in depth. It holds against Chromium's normal download path and sandboxed renderers. A compromised unsandboxed browser process keeps the namespace owner's capabilities and could remount it (not new).
- The AppArmor rule added for the `noexec` remount is parsed (`tests/unit/packaging/test_apparmor_profile.py`) but not enforced on the reference WSL2 host, which has no AppArmor (maintainer decision 2026-11-29).
- Synchronous calls bound a download by `timeout_ms` under the operator's `limits.timeout_ms`. Asynchronous browser calls are not part of R06.3 (R09).

### 21.5 Tests

- **Unit:** `tests/unit/browser/test_action_downloads.py`, `test_controller.py`, `test_engine.py`, `test_provider.py`, `test_worker_settings.py`, `test_playwright_private_stream.py`; `tests/unit/providers/test_downloads.py`; `tests/unit/service/test_browser_downloads.py`, `test_browser_session_downloads.py`, `test_artifacts.py`; `tests/unit/config/test_browser_download_config.py`; `tests/unit/contracts/test_browser_download_schemas.py`; `tests/unit/network/test_browser_proxy_allowance.py`; `tests/unit/workers/test_confine_mounts.py`, `test_private_root.py`.
- **Browser, in the confined test image:** `tests/integration/browser/test_real_browser_downloads.py`, with its fixtures in `tests/support/browser_fixtures.py` and `tests/support/outbound_fixtures.py`. Besides the nine negative assertions of R-G10 in `tests/retrieval-gates.toml` (a redirect to a refused address, a file over the limit, the shared budget, a download past the deadline, a dropped download, a canceled call, more downloads than allowed, a late download, a script download never executed), it covers another context's read of a download (R-G11).
- **Measured:** in the large-download test, the peak memory growth of a 512 MiB download is within 32 MiB of that of a 128 MiB one, and both are at most 128 MiB. Three downloads of 300 MiB in one session were kept.

### 21.6 Commands and results

All on `d73cf11`, tree clean, 2026-12-06 to 2026-12-07.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` | Exit 0. ruff: all checks passed, 316 files already formatted; mypy: no issues in 306 source files; pytest: 3 720 passed, 209 skipped (browser tests, which run in the image), 855.26 s |
| `scripts/browser-gates.sh` (no `-k`) | Exit 0. Container (`grenslan:browser-test`, `sha256:82f052edc82f8e43c633049b3101fc13cd7af255215847b5232f40e64336bf29`): 494 passed, 1 skipped (the fail-closed test the second run executes), 2954 deselected, 959.46 s; no-browser-sandbox run: 1 passed. The script then ran `scripts/gate-evidence.sh --milestone retrieval --gate R-G08 --gate R-G09 --gate R-G10 --gate R-G14 --gate R-G15 --gate R-G25 --require-demonstrated` with the results and environment records of both runs imported |
| Gate report | [`RETRIEVAL-GATES-2026-12-07-partial.md`](evidence/RETRIEVAL-GATES-2026-12-07-partial.md), `git_commit` `d73cf11`, tree clean: **R-G10 PASS (33 / 0 / 0)**, R-G08 PASS (238 / 0 / 0), R-G09 PASS (50 / 0 / 0), R-G14 PASS (75 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |

No test failed and no check was rerun.

The code of `b64a6dc` to `b5b7766` (filename cleaning of format, separator, surrogate and private-use characters; the answer of a navigation whose download the browser did not keep; waiting for the release of downloads on detach and settle) was checked on 2026-12-07 on the tree of `b5b7766`: `scripts/check.sh -q -x` exit 0 (ruff clean, mypy no issues in 306 source files, 3 733 passed, 212 skipped); `scripts/browser-gates.sh -k real_browser_downloads` in `grenslan:browser-test` 21 passed, 3 444 deselected, 165.16 s, and the no-browser-sandbox run 1 passed. Its merge step reported R-G10 PASS and the other gates NOT RUN, because `-k` deselected their tests, so the script exits 1. That run's partial report was not kept; the gate report above stays the recorded evidence.

### 21.7 Limitations

- The criteria stay partial (ACCEPTANCE-STATUS): browser downloads are one producer of originals; the public retrieval tools of R08 and the processing of downloaded formats (PRP-003, PRP-004) remain.
- The exposure and limits of 21.4 stand, in particular the AppArmor rule, which was not enforced on any host used.

## 22. Browser capture provenance

Requirements implemented: TC-022 (a screenshot is recorded with its browser session, page state, timestamp and source URL) and TC-061 (Tool Contract revision 10), for every browser capture. Archon task 8d2c8a48.

### 22.1 Maintainer decisions (2026-12-07)

- The provenance is read by the calling agent and by a consuming application's own logs. Grenslan logs nothing for it; it puts the provenance, structured, on its public answers.
- It lives on the `Capture` (`Capture.browser`), and `artifact_get` returns the capture with the artifact, so it is present wherever a browser artifact is handed out, including a later read.
- `page_state_id` is the page state the bytes came from. A screenshot or DOM capture records the page state the answer reports; when the page changed during the call, that is the new page state. A download records the page state its action ran on; a download made by a first navigation, before the session had a page, records the session only.

### 22.2 What was built

- Wire (TC-061): `CaptureBrowser` (`browser_session_id` required, `page_state_id` optional, both 1–512 characters, closed), `Capture.browser`, and `artifact_get_result.capture`. 33 public tools; 129 shared definitions. Additive to wire contract 1.0.
- `CaptureFacts` carries `browser_session_id`, `page_state_id` and the `cache_status` recorded when the capture was made. A `CaptureRecord` is shared by every artifact published from it and records its page state once; a second, different page state is refused.
- Screenshot and DOM staging record the page state when the core builds the answer, after it has recorded the provider's page; the artifacts' IDs are not disclosed before then. Download staging records both IDs when it starts.
- `artifact_get` attaches the capture to every answer that carries `artifact`: reference, download, inline, omitted, and an inline answer about an artifact released during the read. The capture's `media_type` is the artifact's. Another owner's, an unknown or a forged artifact is `not_found`, with no capture.
- A screenshot's `metadata.description` names the page state the screenshot was requested for ("requested for page state …"); it is fixed when the bytes are staged, before the core knows whether the page changed. The capture's `browser.page_state_id` names the page state the bytes show. No provider contract change.
- A `CaptureRecord`'s owner and IDs cannot be reassigned; its facts are completed only by recording the page state once.

### 22.3 Tests

- Wire: `tests/unit/contracts/test_capture_provenance_schemas.py`.
- Store and `artifact_get`: `tests/unit/service/test_artifacts.py` (`test_a_browser_capture_reports_its_session_and_page_state`, `test_a_capture_records_its_page_state_once`, `test_a_capture_without_a_session_takes_no_page_state`, `test_capture_of_returns_the_owners_capture_only`), `tests/unit/service/test_artifact_tools.py` (the capture on each `artifact_get` answer, none for another owner).
- Producers: `tests/unit/service/test_browser_session_screenshot.py` (`test_a_screenshots_capture_names_its_session_and_page_state`, `test_a_screenshot_of_a_page_that_changed_names_the_new_page_state`), `tests/unit/service/test_browser_capture.py` (`test_an_observations_dom_and_screenshot_share_one_capture`), `tests/unit/service/test_browser_session_downloads.py` (`test_a_download_names_the_page_its_action_ran_on`, a click that also navigates; `test_a_first_navigation_download_names_only_the_session`).
- Real browser, in the image: `test_an_observations_dom_and_screenshot_name_the_page_state_they_show` (R-G06 and R-G09, `tests/integration/browser/test_real_browser_sessions.py`), `test_a_screenshots_capture_names_the_page_it_shows` (R-G09, `tests/integration/browser/test_screenshot_tool.py`) and `test_a_downloads_capture_names_the_page_its_action_ran_on` (R-G10, `tests/integration/browser/test_real_browser_downloads.py`), each also reading the capture back through `artifact_get`.

### 22.4 Commands and results

- `scripts/browser-gates.sh` on `1d1214e` (frozen capture record, the screenshot description's wording, the real observation test), clean tree: exit 0; container run 506 passed, 1 skipped; no-browser-sandbox run 1 passed. Evidence `RETRIEVAL-GATES-2026-12-07-partial-3.md`: R-G09 PASS 55/0/0, R-G10 PASS 40/0/0, R-G08 238/0/0, R-G14 75/0/0, R-G15 78/0/0, R-G25 23/0/0 PASS. Image `sha256:dcf70671196fbd29e970029ec3f2801793429d43459ca48cda3168066036d635`.
- `scripts/check.sh --run-slow` on `1d1214e`: exit 0, 3765 passed, 212 skipped.
- `scripts/check.sh -q -x` on the producer change: exit 0, 3758 passed, 212 skipped.
- `scripts/browser-gates.sh` on `c8c0ca3`, clean tree: exit 0; container run 504 passed, 1 skipped; no-browser-sandbox run 1 passed. Evidence `RETRIEVAL-GATES-2026-12-07-partial-2.md`: R-G09 PASS 53/0/0, R-G10 PASS 40/0/0; R-G08 238/0/0, R-G14 75/0/0, R-G15 78/0/0 and R-G25 23/0/0 PASS. Image `sha256:ae2a9a4a160908fa9354d43f24dc7ffc3b6351d9073d14f9e2566cba437efa82`.
- `scripts/check.sh --run-slow` on `c8c0ca3`: exit 0, 3761 passed, 211 skipped. The store, `artifact_get` and observation tests of 22.3 carry no gate marker; this run is their evidence.

### 22.5 Limitations

- `citation_get` and MCP `resources/read` carry no capture; a consumer reads it through `artifact_get` or from the answer that handed out the artifact.
- A browser session's ID names a session that may have ended; it identifies the session and grants nothing (TC-048).

## 23. `web_open`: routing, browser rendering and challenges

Requirements implemented: TC-016, TC-062 and TC-063 (Tool Contract revision 11), AD-436 and the `retrieval` operator settings of Provider Contract revision 10 (PC-021, PC-028). Gates R-G03 and R-G04; acceptance criteria T-521 and T-522, and portions of T-386, T-392, T-397, T-411, T-444, T-453 and T-493.

### 23.1 Behavior

- `web_open` takes one `url` or a batch of `urls`, at most `retrieval.max_batch_urls`, and runs at most `retrieval.batch_concurrency` items at once. Items are answered in request order with their own outcome; the call is `completed`, `partial` or `failed` as TC-062 states, and each item's issues are repeated as call issues with its `item_index`.
- One deadline and one download allowance span the call. An item started once the allowance is used up fails `resource_limit`; an item whose body is larger than what remains fails as over the download limit (`retrieval_failed`); an item not started before the deadline is `timed_out`. Nothing published by an item is kept when the whole result cannot fit `execution.max_output_bytes`.
- `route: http` acquires the original over direct HTTP(S) and publishes it with an `http` capture (`cache_status: live`). `route: browser`, and `render: true` on `auto`, render the page in a transient session of the browser provider, publish its DOM (and a screenshot for `representation: image`, the rendered text inline for `representation: text`) with a `browser` capture naming the closed transient session, and need `browser_render`; without it the item fails `unauthorized` before anything is fetched.
- `route: auto` uses direct HTTP first and renders only under the published rule: a complete, issue-free 2xx HTML page with a script and little visible text escalates (`auto_escalated:script_shell`), `representation: image` goes to the browser (`auto_escalated:image_representation`), and a marked challenge escalates under TC-063 (`auto_escalated:challenge`). When a condition is missing (the permission, a browser provider or `retrieval.auto_render`), the HTTP result is returned with an `unsupported_capability` issue naming it. No other HTTP result with an issue escalates.
- Challenges are detected on both routes by the versioned marker list of `src/grenslan/retrieval/challenges.py`, which reads response headers and the structure (element IDs and classes, script and frame sources) of the inspected HTML, never its prose. A challenge page is never returned as content. Under `refuse` (the default), or when the caller lacks `browser_challenge`, or the request does not ask for `challenges: pass`, a challenge fails the item `access_restricted`, naming the layer that refused it, and the item carries a capture recording `challenge_encountered` and `challenge_not_cleared` with no artifact and no content. Under `allow_passive`, with the permission and the request's `pass`, a render waits up to `retrieval.challenge_wait_ms`, within the call's deadline, for the check to clear itself without interacting with the page, and returns the page shown once no marker remains (`challenge_cleared`).
- `freshness: cache_only` and `revalidate` fail `unsupported_capability` without any request or browser session, since there is no retrieval cache yet; `default` and `fresh_independent` acquire live.
- `capabilities_get` reports `browser.render`, `browser.challenge` and `web_open.auto_render` for the calling credential, and `limits.max_batch_items`. SERVICE-CONFIGURATION.md §7c-2 documents the settings and permissions.

### 23.2 Tests

- **Unit:** `tests/unit/service/test_web_open_handler.py`, `test_web_open_http.py`, `test_web_open_route.py`, `test_browser_render.py`; `tests/unit/retrieval/test_challenges.py`, `tests/unit/retrieval/test_html_signals.py`; `tests/unit/config/test_retrieval_settings.py`.
- **End to end, in the confined browser image:** `tests/integration/browser/test_web_open_gates.py` (R-G03, R-G04) starts the service from configuration files inside the lab of `test_browser_provider` and calls it only through HTTPS REST and MCP with `IndependentClient`, as three credentials: one with `web_open` only, one also holding `browser_render`, one also holding `browser_challenge`. Every envelope is validated against the tool's published output schema. The fixtures are in `tests/support/web_open_fixtures.py`: a static page, a script-only page whose element is made by script, a page with a widget script and no challenge, a self-clearing and a never-clearing 200 challenge, a 403 challenge marked only by its `cf-mitigated` header that loads the protected page once it clears, plain 401, 403, 429 and 503 responses, a TLS identity failure (`mismatch.test`, not named by the certificate), an unreachable port, an empty page, a slow source and two large bodies. Absence of escalation is shown by the fixture server's request counts and by recording each browser session the provider is asked to create; the denied destination is the lab's sentinel, which must stay untouched. `tests/integration/browser/test_real_browser_render.py` covers the store's render with the real browser (R-G03, R-G04, R-G14).
- The direct HTTP provider has no private-CA setting, so the end-to-end tests register it with an outbound TLS context that trusts only the lab's CA; it is otherwise the built-in provider.

### 23.3 Commands and results

2026-12-08, host WSL2 (Linux 6.18.58.1, Python 3.15.2).

| Command | Result |
|---|---|
| `scripts/browser-gates.sh` on `ef43599`, tree clean | Exit 0. Container (`grenslan:browser-test`, `sha256:35109a89b23689085bee74ca699d63f2bf2890edb8b1bf294c2e296c18358fa1`): 525 passed, 1 skipped (the fail-closed test the second run executes), 3 213 deselected, 1 049.71 s; no-browser-sandbox run: 1 passed. The script then ran `scripts/gate-evidence.sh --milestone retrieval --gate R-G03 --gate R-G04 --gate R-G08 --gate R-G09 --gate R-G10 --gate R-G14 --gate R-G15 --gate R-G25 --require-demonstrated` with both runs' results and environment records imported |
| Gate report | [`RETRIEVAL-GATES-2026-12-08-partial-3.md`](evidence/RETRIEVAL-GATES-2026-12-08-partial-3.md), `git_commit` `ef43599`, tree clean: **R-G03 PASS (12 / 0 / 0)**, **R-G04 PASS (8 / 0 / 0)**, R-G08 PASS (238 / 0 / 0), R-G09 PASS (55 / 0 / 0), R-G10 PASS (40 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| `scripts/check.sh --run-slow -q` on `ef43599`, tree clean | Exit 0. ruff: all checks passed, 332 files already formatted; mypy: no issues in 322 source files; pytest: 3 999 passed, 231 skipped (browser tests, which run in the image), 802.97 s |

Earlier runs on 2026-12-08:

- `scripts/browser-gates.sh` on `ee0756a`, tree clean: exit 0, container 525 passed, 1 skipped, 3 207 deselected, 1 032.83 s (image `sha256:d91b8b3d1e1236665f81a9e2ba799de2a0c8e417f282c205d10ca26a6b729491`); no-browser-sandbox run 1 passed. Report [`RETRIEVAL-GATES-2026-12-08-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-08-partial-2.md): every gate PASS with the counts above. On that commit the R-G03 gate asserted only that a plain 503 stayed on direct HTTP; `ef43599` pins its outcome.
- `scripts/check.sh --run-slow -q` on `ee0756a`, tree clean: exit 0, 3 993 passed, 231 skipped, 800.82 s.
- `scripts/browser-gates.sh` on `00b5392`, tree clean: exit 1, container 524 passed, 1 failed, 1 skipped (image `sha256:fffecb35e7d07d46c3920a43c4a26fba7292c202ef74ce780dc96d67604856ad`). Report [`RETRIEVAL-GATES-2026-12-08-partial.md`](evidence/RETRIEVAL-GATES-2026-12-08-partial.md): R-G03 FAIL (11 / 1 / 0), the other gates as above. The failure was `test_a_cleared_403_challenge_reports_only_the_page_it_returns`: a 403 challenge that cleared still carried the challenge page's "HTTP 403" `access_restricted` issue. On `ee0756a` and later, a cleared challenge does not report the status issue of the challenge page (§23.4); the test is the same on both commits.
- `scripts/check.sh --run-slow -q` on `bdf5eb4`: exit 0, 3 980 passed, 231 skipped, 804.21 s.
- A first `scripts/browser-gates.sh` run on `bdf5eb4` listed a test of gate R-G14 as a negative assertion of R-G03, which its report counted as missing. The manifest was corrected in `00b5392`, and that report was not kept.

### 23.4 Known limitations

The questions R08.1 left open in this section were answered by the maintainer on 2026-12-08 and applied by Revision 21 (TC-062, TC-063, PC-067); §24 records that work and its gate runs. The bullets below on HTTP error statuses and retries, refused-body inspection, `render: false`, the wait a deadline ends, undetermined shadow roots and the status of a page after a challenge clears describe the behavior since then, and those questions are closed. The check of the challenge markers against live vendor pages was the separate package R08.1c (§26).

- **Unmetered subresource traffic.** A render charges the call's download allowance for the bytes it captures (DOM and screenshot) only. The page's own subresource traffic inside the browser is not counted against the allowance; it is bounded by the browser worker's egress allowance for the navigation, `browser.max_action_bytes` plus the effective `max_download_bytes`.
- **Challenge markers can miss.** The marker list recognizes known challenge structures only, so a challenge it does not recognize is a false negative and is handled as an ordinary page. Its accuracy against live vendor pages was then checked by R08.1c (§26) for DataDome and PerimeterX, which added a PerimeterX header marker; Cloudflare's interstitial, Akamai and Imperva remain unverified against live pages.
- **Block pages can look like challenges.** A block page that carries a challenge service's headers (for example `cf-mitigated: challenge`) but presents no challenge can be taken for one. Under `refuse` it is still `access_restricted`; under `allow_passive` it may be rendered and waited on, and it still fails `access_restricted` when markers remain. Explicit denials are never circumvented.
- **`allow_checkbox` does not click.** It is accepted by configuration and behaves as `allow_passive`: nothing on a challenge is clicked.
- **Refused bodies are inspected by prefix only.** The direct route keeps no body for a 401, 403, 407 or 429 response. `web_open` asks the provider for the first `retrieval.auto_render_inspect_bytes` of it, held in memory, checks that prefix and the headers for challenge markers and then drops it; a marker further into the body is not seen. The prefix is never staged, published, logged or returned (`test_inspection_prefix_never_reaches_an_artifact_or_the_wire`).
- **HTTP error statuses on the direct route.** Both routes map a final status to an issue by the one table of TC-062 (`grenslan.retrieval.status`). On the direct route a 401, 403, 407 or 429 fails the item with its issue and keeps no body, even when a provider answered it as completed. Every other status of 400 or more is kept: the error page is published as the `original` and the item is `partial` with `retrieval_failed` "the page answered HTTP {N}", retryable for 408, 425, 500, 502, 503 and 504 (a 429 is `rate_limited`, above) and carrying `retry_after_ms` when the response gave a Retry-After. A response still answering a retried status after the last retry is published the same way, and its capture records `retried:<n>`. The status itself is carried only by that issue: the `http` capture has no status field. A response with a challenge marker keeps the issue its status maps to and publishes nothing, except a marked 2xx, 403 or 503, which escalates under `challenges: pass` or fails with the `access_restricted` challenge refusal alone (TC-063); a marked 503 escalates with its `retrieval_failed` issue as its one issue. The R-G03 and R-G04 gates check a plain 503, a 503 that clears on retry, a 404 on both routes and 429s with a short and a long Retry-After (§24); no 407 response is exercised end to end.
- **`render: false`.** With `route: browser` it is `invalid_request` ("render: false contradicts route: browser"), found by request validation before any permission is considered and before anything is fetched. With `route: auto` it turns off every automatic escalation: an image is not rendered, a script-only page and a challenge do not escalate, and the item's issue names `render: false` (TC-062).
- **A wait that reaches the deadline.** A challenge wait that the call's deadline ends before `retrieval.challenge_wait_ms` has elapsed fails the item with `timeout`, retryable, "the call's deadline ended the wait for the access challenge to clear", also when the deadline ends a re-observation of the page during that wait; a wait that runs the full `retrieval.challenge_wait_ms` fails `access_restricted`. Both captures record `challenge_encountered` and `challenge_not_cleared` (TC-063). A page whose last DOM check found no marker but which the deadline stopped from being observed in full and checked again was never confirmed clear, and is answered the same way. The deadline-cut wait is shown with real Chromium by the R-G03 gate test `tests/integration/browser/test_web_open_gates.py::test_a_challenge_wait_the_deadline_ends_is_a_timeout` (§24.2), and by unit tests of the render (`tests/unit/service/test_browser_render.py`).
- **Undetermined closed shadow roots are a condition.** The reference Chromium cannot locate closed shadow roots with bounded CDP replies, so it cannot tell whether a page has content in them. A `web_open` render records this as the capture condition `shadow_roots_undetermined`, not as an issue, so a render with no other omission is `completed`; such content, if present, may be missing from the captured text and DOM although it is shown on screen and in a screenshot. `browser_observe` still reports it as an `unsupported_capability` issue, and content in frames or open shadow roots that was not observed remains an issue on both.
- **The status of a page loaded after a challenge clears is not reported.** When the browser sees a challenge marker on the page it navigated to and the challenge then clears, the issue that the navigation's final HTTP status maps to (`access_restricted` for a 403, `retrieval_failed` for a 503, and so on) is dropped: that status was served with the challenge page, and a challenge page is never the item's content (TC-063). Every other navigation issue, and every issue of the captured page, is kept. The status of a page that the challenge's script loads afterwards is not known and is not reported, so a protected page that itself answers with an error status after clearance is returned without that status's issue. When the challenge was seen only in the HTTP response and the browser's page shows no marker, the status issue is kept: the page the browser captured is the one that answered with that status. A challenge that does not clear is answered by its `access_restricted` challenge issue alone. The browser provider reports the navigation's final status only as `BrowserPage.http_status` (PC-067), and the core builds the status issue from it, so the core drops that issue by identity: a provider issue worded like a status issue is kept (`test_unrelated_issue_with_status_like_words_is_kept`).
- **Two issues for an image left on HTTP.** With `retrieval.auto_render` off, an `auto` item with `representation: image` whose page is also script-only reports both why the image was not rendered and that the page appears to need rendering; both name the operator setting.

## 24. `web_open`: HTTP statuses, retries and challenge timing (Revision 21)

Requirements implemented: TC-019 (the status issues of `browser_navigate`), TC-062 and TC-063 as amended by Revision 21 (Tool Contract revision 12), PC-067 (Provider Contract revision 11), and the retries of TC-062 and PC-067 as amended by Revision 22 (Tool Contract revision 13, Provider Contract revision 12). Gates R-G03 and R-G04, with R-G06 for `browser_navigate`; acceptance criteria T-397, T-521 and T-522 (portions).

### 24.1 Behavior

- **One status table on both routes and in `browser_navigate`** (`grenslan.retrieval.status`). A final 401 is `unauthorized`, a 403 or 407 `access_restricted`, a 429 `rate_limited` with `retry_after_ms` when the Retry-After is known, and any other status of 400 or more `retrieval_failed` "the page answered HTTP {N}", retryable for 408, 425, 500, 502, 503 and 504. On the direct route a 401, 403, 407 or 429 fails the item and keeps no body; any other error page is published as the original and the item is `partial`. On the browser route every status issue keeps the rendered page and the item is `partial`.
- **Retries** (TC-062 Retries and PC-067, as amended by Revision 22). The direct HTTP provider repeats a request whose final status is 408, 425, 429, 500, 502, 503 or 504, or whose connection failed before any response, within the instance's `limits.max_retries` and the call's deadline. A `web_open` render reloads a page that answered one of those statuses in the same transient session, within the browser instance's `limits.max_retries`. A retry leaves a reserve after its pause for the attempt it starts, the longer of 250 ms and the duration of the previous attempt (on the HTTP route, a connection-failure retry included) or of the previous navigation (on a render); the room is the remaining deadline less that reserve, and with no room there is no retry. The pause is a full-jitter backoff drawn from [0, min(4 s, 250 ms · 2^k, room)), or the Retry-After plus 0 to 10%, clipped to the room; a Retry-After that is not shorter than the room is returned as `retry_after_ms` and not waited for. When the retries end, the last attempt's result is answered: with no retry left or no room, the current response or page, with `retried:<n>` when earlier retries were made; a last HTTP attempt that failed before any response, or that the deadline cut, answers its failure. A response or rendered page with a challenge marker is never retried. The capture of an answer that came after retries records `retried:<n>`. `browser_navigate` never retries. SERVICE-CONFIGURATION.md §7c-2 documents the bound.
- **Challenge detection in the core matches the provider's.** Both look for header markers in every response, and for body markers in the first `retrieval.auto_render_inspect_bytes` of a body only when its reported media type is `text/html` or `application/xhtml+xml`, is `unknown/unknown` or `application/unknown` (which a browser sniffs), or is absent or unrecognized, through one helper (`grenslan.retrieval.challenges.body_may_hold_markers`). Markers are element structure (TC-063 Detection), and a body of any other type, such as plain text, Markdown or a script, has none: markup in it is quoted text, so a page that discusses a challenge is published as content, not refused as a challenge, and a transient status on it is retried. The provider judges the Content-Type as it reports it, so a value it does not report (longer than 1 024 characters or carrying a control character) counts as absent on both sides. The direct provider reports as `cf_mitigated` the first value of a repeated `cf-mitigated` header that carries a marker, else its first value, so the core sees a marker that any value carries. Tests: `test_challenges.py::test_only_a_markup_or_untyped_body_is_read_for_markers`; `test_web_open_http.py::test_origin_text_page_quoting_challenge_markup_is_published_without_a_challenge`, `test_origin_text_503_quoting_challenge_markup_is_retried_and_not_a_challenge`, `test_origin_503_marked_in_a_markup_or_untyped_body_is_a_challenge_and_not_retried` and `test_origin_503_with_a_repeated_cf_mitigated_header_is_a_challenge_and_not_retried`.
- **The core checks the inspection prefix.** A `RetrievalResult.inspection_prefix` on a status other than 401, 403, 407 or 429, on a result whose request did not set `inspect_refused_bytes`, or longer than the size requested, is ignored and logged without its contents (PC-067; `test_invoke.py::test_an_inspection_prefix_outside_the_contract_is_dropped`).
- **Refused bodies are inspected.** For a 401, 403, 407 or 429 the direct provider reads the first `retrieval.auto_render_inspect_bytes` of the body into memory for challenge detection only; the prefix is charged to the download allowance and never staged, published, logged or returned. A 403 marked only in its body escalates under an honored `challenges: pass` like one marked by its header; a marked 401, 407 or 429 keeps its status issue and records `challenge_encountered` and `challenge_not_cleared`.
- **Challenge timing.** A challenge wait that the call's deadline ends before `retrieval.challenge_wait_ms` elapsed fails `timeout`, retryable; a wait that runs the full time fails `access_restricted`.
- **Shadow roots.** A render records `shadow_roots_undetermined` as a capture condition, so a clean render is `completed`. The browser provider reports the case as `Observation.shadow_roots_undetermined` and adds no issue; `browser_observe` still reports it as an issue.
- **`render: false` with `route: browser`** is `invalid_request`, "render: false contradicts route: browser", found by request validation before any permission check or fetch.
- **A reload whose navigation fails answers that failure** (TC-062 Answer, Revision 22). When a render reloads a page for a retried status and the reload's navigation fails, or its page cannot be observed, the item answers that failure; the page observed before the reload is not used. When the deadline has passed by the end of the pause before a reload, no reload starts and the page already observed is the answer.
- **`browser_navigate` status issues.** A 401 page is `unauthorized`, a 429 page `rate_limited` with `retry_after_ms`, and a `retrieval_failed` status issue of 408, 425 or 5xx carries `retryable: true`. The status issue is built by the core from `BrowserPage.http_status`, so it follows the provider's own issues (readiness, popup and download issues).
- **Change record of the wire (2026-12-08, Revision 21, `browser_navigate`).** A 401 page changed from `access_restricted` to `unauthorized`; a 429 page changed from `access_restricted` to `rate_limited` with `retry_after_ms`; a `retrieval_failed` status issue of 408, 425 or 5xx gained `retryable: true`; and the status issue moved from before the provider's own issues to after them.

### 24.2 Tests

- **End to end, in the confined browser image,** over HTTPS REST and MCP (`tests/integration/browser/test_web_open_gates.py`), with new fixtures in `tests/support/web_open_fixtures.py`: `/flaky-503` (a 503 on the first request of each full path, then the static article), `/always-502`, `/rate-limited-short` (429, Retry-After 1; the existing `/rate-limited` keeps Retry-After 7), `/rate-limited-long` (429, Retry-After 3600), `/body-challenge-403` (a 403 marked only by a PerimeterX `px-captcha` element in its body, which loads `/cleared` once its check passes) and `/missing` (404 with a page).
  - R-G03: `test_a_body_marked_403_challenge_escalates_under_allow_passive`, `test_a_challenge_wait_the_deadline_ends_is_a_timeout`; the refusal test pins the plain 503 as `partial` with `retried:2` after three requests, and the 429 (Retry-After 7) as retried twice (three requests).
  - R-G04: `test_a_flaky_503_is_retried_on_http_and_records_it`, `test_a_flaky_503_is_retried_on_the_browser_route`, `test_a_missing_page_is_published_partial_on_both_routes_alike`, `test_a_long_retry_after_is_returned_not_waited` (Retry-After 3600 returned as `retry_after_ms` at once; Retry-After 1 waited and retried, then answered `rate_limited` with its exact message and retryable, with no capture, so its retries show in the request count), `test_a_rate_limited_render_keeps_the_page_and_its_retry_after` (a real-browser 429 with Retry-After, `rate_limited` with `retry_after_ms`, reloaded when the Retry-After fits), `test_route_browser_with_render_false_is_invalid`, `test_a_batch_of_always_failing_items_ends_within_the_deadline` (three always-502 items under `max_retries` 50 and one 3 s deadline: the batch is `partial` and ends in under 6 s, each item is `partial` with exactly "the page answered HTTP 502", its 502 page as an html artifact and `retried:<n>` with 1 ≤ n < 50, every issue is retryable, and the server saw exactly the items' retries plus three requests).
- **R-G06, real Chromium through the session store:** `tests/integration/browser/test_real_browser_sessions.py::test_navigate_maps_a_page_s_final_status_to_its_issue` (401, 403, 404, 429 with Retry-After and 503: each `partial` with its one status issue, requested once). The provider-level tests `test_browser_navigation.py::test_a_restricted_status_is_reported_as_a_fact` and `test_an_error_status_is_reported_as_a_fact` check that the provider reports `http_status` and adds no issue (renamed on 2026-12-08 from `test_a_restricted_status_is_access_restricted` and `test_an_error_status_is_retrieval_failed`).
- **Unit:** `tests/unit/retrieval/test_status.py`, `test_http_provider.py`, `tests/unit/service/test_browser_render.py`, `test_browser_sessions.py`, `test_web_open_handler.py`, `test_web_open_http.py`, `test_web_open_route.py`, `tests/unit/providers/test_contract_conformance.py`. The retry reserve is shown by `test_status.py::test_a_reserve_keeps_room_for_the_attempt_after_the_pause`, `test_a_retry_after_needs_the_reserve_after_it` and `test_a_negative_reserve_counts_as_none`; by `test_http_provider.py::test_a_retry_keeps_room_for_an_attempt_as_long_as_the_last` (a controlled clock) and `test_a_source_that_always_fails_is_answered_before_the_deadline_with_its_last_page`; and by `test_browser_render.py::test_render_reloads_only_with_room_for_a_navigation_as_long_as_the_last`.
- **A cut TLS handshake closes its connection.** `PolicyBackend.connect_tcp` (`src/grenslan/network/backend.py`) returns its stream wrapped so that a TLS handshake ended by any exception, cancellation included, closes the socket under a shielded scope before the exception propagates; the underlying stream closed it only on an ordinary exception, so a handshake the deadline canceled left the connection open. The stream is also closed when reading its peer address fails. `tests/unit/network/test_outbound.py::test_a_connection_whose_tls_handshake_times_out_is_closed_at_once` connects to a listener that never answers the ClientHello with a 0.2 s timeout and checks that the listener sees the connection closed within 1 s. The leak showed in the always-failing batch, where a retry the deadline cut before or during its TLS handshake left the fixture server waiting on that handshake and held its shutdown until the lab's 300 s limit. The fixture server's 10 s bound on each TLS handshake on its accepting thread (`tests/support/outbound_fixtures.py`) is kept as a defense.

### 24.3 Commands and results

2026-12-09 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2). Code and tests at `71e8d9f`, tree clean for every run.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow -q` on `71e8d9f`, tree clean | Exit 0. ruff: all checks passed, 334 files already formatted; mypy: no issues in 324 source files; pytest: 4 168 passed, 241 skipped (browser tests, which run in the image), 841.35 s |
| `scripts/browser-gates.sh` on `71e8d9f`, tree clean | Exit 0. Container (`grenslan:browser-test`, `sha256:1e64a4951a9ad6d41826531b3f2580195a5340d0f6349f84f8892813c359e053`): 534 passed, 1 skipped (the fail-closed test the second run executes), 3 383 deselected, 1 112.27 s; no-browser-sandbox run: 1 passed, 1.22 s. The script then ran `scripts/gate-evidence.sh --milestone retrieval --gate R-G03 --gate R-G04 --gate R-G08 --gate R-G09 --gate R-G10 --gate R-G14 --gate R-G15 --gate R-G25 --require-demonstrated` with both runs' results and environment records imported |
| Gate report | [`RETRIEVAL-GATES-2026-12-09-partial-3.md`](evidence/RETRIEVAL-GATES-2026-12-09-partial-3.md), `git_commit` `71e8d9f`, tree clean: **R-G03 PASS (14 / 0 / 0)**, **R-G04 PASS (15 / 0 / 0)**, R-G08 PASS (238 / 0 / 0), R-G09 PASS (55 / 0 / 0), R-G10 PASS (40 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |

A run on `2a42942`, before the declared unknown types were read for body markers and before the provider judged a body on its reported Content-Type, gave the same gate counts in [`RETRIEVAL-GATES-2026-12-09-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-09-partial-2.md) (image `sha256:42908c6f05c6c6bbd8e5e34df10c55e69b4dfc5a761c1f580480a2b94ac18284`; `check.sh --run-slow`: 4 164 passed, 241 skipped). An earlier run on `3c2d2d7`, before body challenge detection was limited to HTML, XHTML and untyped bodies, gave the same gate counts in [`RETRIEVAL-GATES-2026-12-09-partial.md`](evidence/RETRIEVAL-GATES-2026-12-09-partial.md) (image `sha256:849768bbd26174f119ade64df4a262d55d7ec5552055c53278d435f17d70fd72`; `check.sh --run-slow`: 4 149 passed, 241 skipped). An earlier run on `704ff8a`, before the core's challenge detection was aligned with the provider's and the inspection prefix was checked, gave the same gate counts in [`RETRIEVAL-GATES-2026-12-08-partial-5.md`](evidence/RETRIEVAL-GATES-2026-12-08-partial-5.md) (image `sha256:85486e29a269d38245490345e344af0b9e1b9c39d6f55af00f6ee97d88a7f72e`; `check.sh --run-slow`: 4 141 passed, 241 skipped).

An earlier run on `c013f27`, before the retry reserve and the TLS handshake fix, gave the same gate counts in [`RETRIEVAL-GATES-2026-12-08-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-08-partial-4.md) (image `sha256:7a4bf435268955cc364ad66ec38f15da2e42575cdee070395f161a729c849aa8`; `check.sh`: 4 134 passed, 241 skipped), with the always-failing batch test accepting either `partial` or `timed_out` per item. On `c013f27` the R-G06 and R-G07 tests of `test_browser_observation.py`, `test_browser_navigation.py` and `test_real_browser_sessions.py` (`pytest --gate=R-G06 --gate=R-G07 --run-slow`) were also run in the same image under the same confinement flags: 57 passed, 3 failed, 9 deselected, 425.57 s. That is not a gate report: R-G06 and R-G07 stay NOT RUN through their unverified entries. The three failures are described below.

The first real run of the gate tests, on `7b4b0bb` in the same image, found expectations that had been derived without a browser runtime and were wrong; each was checked against TC-062, TC-063 and PC-067:

- `test_a_batch_of_always_failing_items_ends_within_the_deadline` could not start the service: an instance's `max_retries` of 50 exceeds the global limit of 2, which the configuration refuses. The test raises the global limit.
- The same test then ended within its 3 s deadline, as required, but every item was `timed_out` ("the provider did not answer in time"), not `partial` with its last 502 page: the backoff was drawn below the whole remaining deadline, so retries continued until the deadline cut an attempt in flight and the provider was canceled with no answer. The providers keep the reserve described in §24.1 (`9d0a9f1`, stated in TC-062 and PC-067 by Revision 22), and the test asserts `partial` with the 502 page for every item.
- `test_browser_observation.py::test_a_wrapper_from_a_destroyed_world_reaches_no_element` and `test_a_screenshot_of_a_scaled_profile_stays_within_both_limits_in_device_pixels` still expected the provider's undetermined-shadow-root issue; under PC-067 the provider reports it as `shadow_roots_undetermined` only, so they expect `completed` with the flag, and `resource_limit` alone with the flag.

Every other derived expectation held on the first run: the refusal test's plain 503 (`partial`, `retried:2`, three requests) and 429 (Retry-After 7, three requests), the shadow-root conditions of the R-G03 and R-G04 tests and of `test_real_browser_render.py`, and the provider-level status tests of `test_browser_navigation.py`.

Three R-G06 tests fail, on `c013f27` and also on `61befbb` (the branch's base, its own tests in an image built from it, run the same way): `test_browser_navigation.py::test_a_page_that_moves_to_an_address_of_sixty_four_mebi_characters_fails_its_navigation`, `test_browser_observation.py::test_a_page_whose_address_grew_to_sixty_four_mebi_characters_is_not_observed` and `test_real_browser_sessions.py::test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page`. Each expects Chromium's renderer to crash (a 64 Mi-character address, a 2 000-level shadow tree) so that the next navigation answers `interrupted`; on this host the renderer does not crash, reports no crash event, and the next navigation runs to its 30 s deadline and answers `timed_out`. They are unrelated to this work and are left failing for the maintainer: the crash they rely on is Chromium behavior this host no longer shows.

### 24.4 Limitations

- **The reserve is an estimate.** A retry is skipped when the remaining deadline after its pause is shorter than the longer of 250 ms and the previous attempt's duration; an attempt that takes longer than the one before it can still be cut by the deadline, and its item is then answered `timed_out`.
- **A failed reload answers its failure** (§24.1; TC-062 Answer, Revision 22): the page observed before the reload, an error page that might have been answered, is not used. Likewise on the HTTP route, a last attempt that failed before any response, or that the deadline cut, answers that failure, not the response of an earlier attempt.
- *(Superseded by §25.)* **Retry-After is honored per item and per call.** Batch items and concurrent calls to the same origin wait and retry independently; no shared rate limiter exists for retrieval providers, so one item's or one call's Retry-After does not delay another's requests to that origin (T-398 stays open for retrieval).
- *(Superseded by §25.)* **A browser reload sees only the page's DOM.** A render reloads a page for a retried status unless the browser found a marker in its DOM; the challenge headers of the document response, such as `cf-mitigated: challenge`, are not reported by the browser provider, so a challenge response marked only by its headers can be reloaded up to `max_retries` times, where the HTTP route would not retry it. Nothing is clicked or solved. Reporting those headers needs a `BrowserPage` field, a Provider Contract change.
- **Retries of a refused 429 are not visible on the wire.** A 429 answered after retries is a refusal with no capture, so it carries no `retried:<n>`; its retries show only in the source's request count.
- No 407 response and no deadline-cut reload are exercised end to end; both are covered by unit tests.
- T-521 and T-522 stay `partial`: no retrieval criterion is marked verified before the whole retrieval milestone run, and the live check of challenge markers is R08.1c.

## 25. `web_open`: challenge headers and origin holds (Revision 23)

Requirements implemented: TC-062 Origin holds and the `origin_hold_waited` condition, and TC-063 Detection and Passing (Tool Contract revision 14); PC-067 `BrowserPage.signal_headers` and Origin holds (Provider Contract revision 13); the operator settings `retrieval.max_origin_hold_ms` and `retrieval.max_origin_holds`. Gates R-G03 and R-G04; acceptance criteria T-398, T-521, and portions of T-397 and T-522.

### 25.1 Behavior

- **Challenge signal headers of a render.** The Playwright controller reads the headers of the page's own document response (`headers_array()`): the latest main-frame document response received until the page was ready whose URL is the page's, or failing that the latest from the page's origin, never one from another origin. It reads them bounded and alongside the title read, and reports the challenge signal headers the detector reads in `BrowserPage.signal_headers` (lower-case names, at most one value per name, the marked value of a repeated header). A render is a challenge from its first observation when those headers carry a marker, and is then never reloaded for its status.
- **A challenge found only in the headers** (a header marker over a DOM with no marker) cannot be seen to clear, since the headers change only when the page navigates: the render answers at once as a challenge that did not clear, `access_restricted` "the page presented an access challenge that did not clear within the wait", or refused under `refuse`, with the challenge record and nothing published. A header-marked page whose DOM also shows a marker waits as any challenge, and clearing is judged on the DOM.
- **Origin holds** (`grenslan.retrieval.holds.OriginHolds`, built once per service process and given to `web_open`). A final 429 or 503 with a usable Retry-After and no challenge marker holds its origin (scheme, host without regard to case, port) for the Retry-After, at most `retrieval.max_origin_hold_ms` (default 600 000); at most `retrieval.max_origin_holds` (default 4 096) holds are kept, the one ending soonest evicted from a full table; either at 0 turns holds off. On the HTTP route the direct provider holds a response it is about to retry and the core holds the response the item answers, after its own challenge detection; on the browser route the core holds a clean 429 or 503 with Retry-After, keyed on the page's URL. Holds are shared by the items of a call, by calls, by applications and by both routes.
- **Obeying a hold.** Before each HTTP attempt, before a render's session is created and before each reload, the origin is checked: with room for the wait and the retry reserve (the longer of 250 ms and the previous attempt or navigation, 250 ms before a first attempt) the item waits and its capture records `origin_hold_waited`; without room it fails `rate_limited`, retryable, "the origin asked for a pause before further requests", with `retry_after_ms` the remaining hold rounded up, and no request is sent. The browser session tools neither create nor obey holds.

### 25.2 Tests

- **End to end, in the confined browser image** (`tests/integration/browser/test_web_open_gates.py`), with the new fixtures `/challenge-header-plain` (a 503 with `cf-mitigated: challenge` and a plain page with no structural marker) and `/rate-limited-mid` (a 429 with Retry-After 4) in `tests/support/web_open_fixtures.py`; the fixture server records when it read each request (`SeenRequest.received`).
  - R-G03: `test_a_render_whose_document_carries_a_challenge_header_is_not_reloaded_or_published`: on `route: browser` under `allow_passive` (`challenge_wait_ms` 30 000), for a caller holding `browser_challenge` who asks for `pass`, the item fails at once (under 15 s) with exactly the not-cleared issue, the challenge record, no artifact, nothing published, one session and exactly one document request.
  - R-G04: `test_a_second_application_waits_for_an_origin_hold`: application `app-plain` opens `/rate-limited-mid` (429, Retry-After 4) over HTTP with a 3 s deadline, which leaves no room for a retry; application `app-renderer` then opens `/static` with a 20 s deadline: it is `completed` with `origin_hold_waited`, and the fixture read its request at least 4.0 s (and under 10 s) after the 429's request. `app-plain` opens `/rate-limited-mid` again, and `app-renderer` opens `/cleared` with a 400 ms deadline: it fails `rate_limited` with the hold message, retryable, `retry_after_ms` between 1 and 4 000, and the fixture never sees a request for `/cleared`. The four-second hold leaves each later call seconds to reach its hold check.
  - `test_a_long_retry_after_is_returned_not_waited` and `test_a_rate_limited_render_keeps_the_page_and_its_retry_after` answer the one-second Retry-After first and start the one-hour item 1.5 s later, after that hold has ended; their assertions are unchanged. In the opposite order the one-hour answer holds the origin, and the later item is answered by the hold with no request: run against this revision in the image, both tests failed that way (`'the origin asked for a pause before further requests' != 'the source is limiting the rate of requests'`, and a render `failed` instead of `partial`).
- **Unit:** `tests/unit/retrieval/test_holds.py` (admission, waits, refusal rounding, the reserve boundary, extension, the cap, the bounded table, the zero settings, origin keys); `tests/unit/retrieval/test_http_provider.py` (`test_a_held_origin_without_room_is_answered_rate_limited_without_a_request`, `test_a_waited_hold_records_origin_hold_waited`, `test_a_final_429_with_retry_after_is_left_to_the_core_to_hold`, `test_a_challenge_marked_429_creates_no_hold`, `test_a_call_canceled_while_waiting_for_a_hold_returns_at_once_without_a_request` and others); `tests/unit/service/test_web_open_http.py` (`test_a_final_503_with_retry_after_creates_a_hold`, `test_a_header_marked_429_with_retry_after_creates_no_hold`, `test_batch_items_share_a_hold`, `test_a_second_call_to_a_held_origin_waits_and_records_it`, `test_an_escalated_render_obeys_the_hold_an_http_429_created` and others); `tests/unit/service/test_browser_render.py` (`test_render_with_a_challenge_header_only_is_refused_not_cleared`, `test_render_with_a_challenge_header_is_never_reloaded`, `test_render_with_a_challenge_header_under_refuse_is_refused`, `test_render_waits_for_a_hold_and_records_it`, `test_render_reload_to_an_origin_held_meanwhile_is_rate_limited`, `test_cancel_during_a_hold_wait_starts_no_session`, `test_browser_session_tools_take_no_origin_gate` and others); `tests/unit/browser/test_controller.py` (`test_navigate_reports_the_challenge_signal_headers`, `test_a_script_navigation_to_another_origin_reports_no_status_of_the_first`, `test_a_script_navigation_reports_the_new_document_response`, `test_a_response_still_arriving_for_another_address_does_not_replace_the_page_own`, `test_signal_headers_are_read_after_a_readiness_timeout_alongside_the_title`, `test_a_slow_header_read_reports_no_signal_headers`); `tests/unit/retrieval/test_challenges.py`, `tests/unit/config/test_retrieval_settings.py`, `tests/unit/providers/test_contract_conformance.py`.

### 25.3 Commands and results

2026-12-09 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2). The final runs are on `36f4df4`, after the page's own document response replaced the response `goto` answered with; the first two rows below are that final run, and the three after them the superseded run on `977c5fb` and `ba1d977`.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow -q` on `6ad725b` (product and tests identical to `36f4df4`, which adds only §25.4 text), tree clean | Exit 0. ruff: all checks passed, 336 files already formatted; mypy: no issues in 326 source files; pytest: 4 267 passed, 243 skipped (browser tests, which run in the image), 866.63 s |
| `scripts/browser-gates.sh` on `36f4df4`, tree clean | Exit 0. Container (`grenslan:browser-test`, `sha256:471599a6a64b792cc093e8df73ca879e856cccb5094b1183e50c0cf9b9b3c182`): 536 passed, 1 skipped, 3 482 deselected, 1 110.04 s; no-browser-sandbox run: 1 passed, 1.21 s. Gate report [`RETRIEVAL-GATES-2026-12-09-partial-5.md`](evidence/RETRIEVAL-GATES-2026-12-09-partial-5.md), `git_commit` `36f4df4`: **R-G03 PASS (15 / 0 / 0)**, **R-G04 PASS (16 / 0 / 0)**, R-G08 PASS (238 / 0 / 0), R-G09 PASS (55 / 0 / 0), R-G10 PASS (40 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| `scripts/check.sh --run-slow -q` on `977c5fb` with the gate tests of `ba1d977` (uncommitted, identical to that commit) | Exit 0. ruff: all checks passed, 336 files already formatted; mypy: no issues in 326 source files; pytest: 4 261 passed, 243 skipped (browser tests, which run in the image), 904.03 s |
| `scripts/browser-gates.sh` on `ba1d977`, tree clean | Exit 0. Container (`grenslan:browser-test`, `sha256:1bbe3be980f390481f33c6ad77bf22e262838b8414310cd0f02552bd6cc6b1c0`): 536 passed, 1 skipped (the fail-closed test the second run executes), 3 476 deselected, 1 169.84 s; no-browser-sandbox run: 1 passed, 1.14 s. The script then ran `scripts/gate-evidence.sh --milestone retrieval --gate R-G03 --gate R-G04 --gate R-G08 --gate R-G09 --gate R-G10 --gate R-G14 --gate R-G15 --gate R-G25 --require-demonstrated` with both runs' results and environment records imported |
| Gate report (superseded) | [`RETRIEVAL-GATES-2026-12-09-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-09-partial-4.md), `git_commit` `ba1d977`, tree clean: **R-G03 PASS (15 / 0 / 0)**, **R-G04 PASS (16 / 0 / 0)**, R-G08 PASS (238 / 0 / 0), R-G09 PASS (55 / 0 / 0), R-G10 PASS (40 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |

### 25.4 Limitations

- **Holds are process-local.** They live in the memory of one service process, are not shared between processes or replicas and are lost on restart.
- **Sharing across applications discloses a little.** From a wait or a `rate_limited` answer, an application can learn that some request to the origin recently drew a Retry-After, and roughly when the hold ends; not the path, application, user or content of that request.
- **A header-only challenge is answered without a wait.** A page marked only by its document response's challenge headers is answered as not cleared at once, even under `allow_passive` with every layer allowing it, since nothing it shows can be seen to clear.
- **Redirect hops are not checked mid-chain.** A redirect into a held origin is followed; the hold applies from the next attempt.
- **A truncated final 503 body is held on its headers alone.** The core can check only what was read, so a 503 with Retry-After whose body was cut short is held when its headers carry no marker.
- **A challenge page that moves on after readiness is answered as not cleared.** A header-marked page whose script loads the checked page before the page is ready is judged on the new page's response and DOM; one whose script does so only later is answered at once as a challenge that did not clear, since the render reads the headers once. Only the unit tests pin this (`test_a_script_navigation_reports_the_new_document_response`); in a real browser the first page can finish loading before its script's navigation commits, so an end-to-end test of it would depend on timing.
- **A response not yet shown can stand for the page.** The page's own document response is chosen from the responses received by the time the page is ready. A response for the page's address that has arrived but whose document has not replaced the page yet, such as a reload still loading, is taken as the page's own, so a page marked only by its headers could then be captured as content. The window is the moment between the response's arrival and its commit at the end of the readiness wait.
- **One application can pause an origin for every other.** A single 429 or 503 with a long Retry-After on any path, drawn by accident or on purpose, holds the whole origin for every application for up to `retrieval.max_origin_hold_ms`; deployments whose applications do not trust each other should lower it.
- **Waiters resume together.** Items waiting for one hold all proceed when it ends, without the spread applied to retries, so an origin that asked for a pause may receive them as a burst.
- **A full table forgets holds.** Holds are keyed by scheme, host and port, so one host, or a domain with wildcard DNS, can fill `retrieval.max_origin_holds` and evict the holds of other origins, which are then requested again before their Retry-After ends. The table stays bounded.
- **An escalated render records only its own wait.** An `auto` item whose HTTP attempt waited for a hold and then escalated to a render records `origin_hold_waited` only when the render waited too, as it records only the render's retries.
- No 407 response and no deadline-cut reload are exercised end to end (§24.4). T-397, T-398, T-521 and T-522 stay `partial` until the whole retrieval milestone run.

## 26. Real vendor challenge pages and the live marker check (R08.1c)

Requirements exercised: TC-063 Detection (Tool Contract revision 14) and the published marker list it refers to; PC-067 `BrowserPage.signal_headers` (Provider Contract revision 13), whose header names are those of `CHALLENGE_SIGNAL_HEADERS`. Gate R-G03; acceptance criterion T-521. No contract text changed. The route `web_open` names `http` is called the direct HTTP(S) route below: it sends ordinary HTTPS requests without a browser.

### 26.1 Captures

The maintainer approved the target list on 2026-12-09 before any request: www.leboncoin.fr (DataDome), www.zillow.com (PerimeterX), nowsecure.nl (Cloudflare), Google's reCAPTCHA demo, hCaptcha's demo, Cloudflare's Turnstile demo and the Cloudflare blog. All captures were taken from this host's residential address.

- **2026-12-09, direct HTTP(S) route.** One request per target through `DirectHttpProvider` (public-web retrieval scope, `max_retries` 0, refused-body inspection 256 KiB), Grenslan's own user agent. Response headers other than those the provider reports were not kept.
- **2026-12-09, browser.** www.zillow.com was rendered twice with the pinned headless shell (revision 1255, default profile, user agent `HeadlessChrome/159.0.8154.6`) by a throwaway Playwright script in `grenslan:browser-test`. The first render's output could not be written, so the page was requested a second time. Both ran with `--no-sandbox` in a plain read-only container, not under the confinement this section's script uses.
- **2026-12-10, the live check (26.3).** One pass of `scripts/challenge_markers_live.py --route both`: one direct request per target and one render of www.zillow.com by Grenslan's confined browser worker with Chromium's sandbox.

| Target | Route | Result | Markers found |
|---|---|---|---|
| www.leboncoin.fr | direct | 403, DataDome interstitial | `datadome.captcha` (its `ct.captcha-delivery.com/c.js` script) |
| www.zillow.com | direct | 200, the ordinary home page (not challenged) | none |
| www.zillow.com | browser, document as served | 403, PerimeterX block page, `x-px-blocked: 1` | version 1: none; version 2: `perimeterx.header` |
| www.zillow.com | browser, DOM after scripts | the same page once its script ran | `perimeterx.captcha` (version 2: with `perimeterx.header`) |
| nowsecure.nl | direct | 200, ordinary page; it no longer serves a challenge | none |
| reCAPTCHA, hCaptcha and Turnstile demos, Cloudflare blog | direct | 200, pages with vendor widgets and scripts | none |

**The gap.** PerimeterX builds `#px-captcha` with script: the document it serves has no structural marker. Under marker version 1, a PerimeterX block arriving over the direct route, or read from a render's document response, was an unmarked 403 answered `access_restricted` without the challenge record.

### 26.2 Changes

- **Marker version 2** (`grenslan.retrieval.challenges`): `x-px-blocked` with the value `1` (trimmed) is the marker `perimeterx.header`, and `x-px-blocked` joins `CHALLENGE_SIGNAL_HEADERS` beside `cf-mitigated`. The browser route already reports those headers in `BrowserPage.signal_headers`; the direct provider now reports every header in `CHALLENGE_SIGNAL_HEADERS` (with `server`) in its metadata, and `web_open` reads each of them, so a PerimeterX block on either route carries the challenge record. A PerimeterX page is a press-and-hold check, which is never performed: under `allow_passive` a render waits `retrieval.challenge_wait_ms` and answers it as not cleared.
- **Real-page fixtures** (`tests/unit/retrieval/challenge_pages/`): six captures stripped by `scripts/challenge_fixtures.py` to what the detector reads (element ids and classes, script and frame sources without query or fragment, and the signal headers), each with a sidecar recording the capture and the markers it must give. Stripping keeps only the first 1 MiB (the default `retrieval.auto_render_inspect_bytes`), and a page is refused when its stripped form still looks like it holds an identifier (a long token-like run, a UUID, a word of 12 or more letters and digits that holds a digit, query characters, or `cid`, `cookie`, `hsh`, `_pxuuid`, in a kept value or a tag name) or gives other markers than the raw page. The Cloudflare blog page, the zillow home page and nowsecure.nl were refused that way, so they are not fixtures. The fixtures: DataDome (direct), PerimeterX as served and as rendered, and the reCAPTCHA, hCaptcha and Turnstile demos as pages that must give no marker. `tests/unit/retrieval/test_challenge_pages.py` checks them; its `test_ordinary_pages_are_never_challenges` is an R-G03 negative assertion.
- **The live check** (`scripts/challenge_markers_live.py`, targets in `scripts/challenge-targets.toml`). A maintainer tool, not run by CI or `scripts/check.sh`; adding a target needs the maintainer's approval.
  - Each target is requested at most once per route, without retries. The direct route uses `DirectHttpProvider` in process. Targets marked `browser = true` are rendered by `scripts/challenge_render.py` in `grenslan:browser-test` under the browser gates' confinement (`--read-only`, `--cap-drop ALL`, `no-new-privileges`, user 10001, `docker/seccomp.json`) with the network allowed. The container also joins the caller's group, so the folder it writes into is open to the owner and that group only (mode 0770). The renderer is stopped, and its container killed by name, after 60 s plus 45 s and the settle time for each target. The renderer is Grenslan's own `BrowserWorker`: Chromium with its sandbox, which the worker confirms from `/proc` before loading anything, and the worker's egress proxy under a public-web scope, which refuses private, loopback and link-local destinations. If the sandbox cannot be confirmed, no page is loaded and the browser rows are `blocked`.
  - Rows per target and route (`http`, `browser-document`, `browser-dom`) with a verdict: `match` (every expected marker found; other markers beside them are allowed), `missed` (an expected marker absent from a response that is not a 2xx, or from a 2xx that shows some other marker), `not challenged` (no marker at all on a 2xx), `unexpected` (a marker on an ordinary page), `failed` (the request failed) or `blocked` (the browser route could not run: no Docker or image, a Docker daemon that cannot be reached, the renderer exited with an error or ran past its time limit, or the sandbox could not be confirmed). Each run renders into a fresh directory, so results from an earlier run are never read as this run's. The exit status is 0 only for `match` and `not challenged`. Page bodies are never printed. The renderer records each line of a repeated signal header, and the value read from them is the one Grenslan's browser route reads (`signal_header_values`).
  - The target list is refused unless each challenge target names expected markers for exactly the routes it runs (`http`, and both browser routes when `browser = true`) and no ordinary target names any.
  - `--user-agent` (browser route only) takes a preset (`engine-default`, `chrome-linux`, `chrome-windows`, `chrome-macos`, `edge-windows`, `firefox-linux`, `firefox-windows`, `safari-macos`) or a literal string. Chrome and Edge presets carry the pinned engine's own version; the Firefox and Safari versions are approximate. A non-Chromium user agent on the Chromium engine is an inconsistency some vendors detect.
  - `--capture DIR`, refused inside the repository, writes the raw pages and the fixtures `scripts/challenge_fixtures.py` accepts, for review before anything is committed.

  ```
  uv run python scripts/challenge_markers_live.py [--target NAME ...] [--route http|browser|both] \
      [--user-agent PRESET|STRING] [--capture DIR]
  ```

### 26.3 Commands and results

2026-12-09 and 2026-12-10 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2), residential address.

| Command | Result |
|---|---|
| `uv run python scripts/challenge_markers_live.py --route both --capture <scratch directory>` on `3f4310a`, 2026-12-10T05:48:35Z, image `sha256:471599a6a64b792cc093e8df73ca879e856cccb5094b1183e50c0cf9b9b3c182` | Exit 0: 8 match, 1 not challenged. www.leboncoin.fr direct 403 `datadome.captcha`; www.zillow.com direct 200 not challenged; www.zillow.com in the confined, sandboxed browser 403 with `perimeterx.header` from the document as served and `perimeterx.captcha` with `perimeterx.header` from the DOM; the five ordinary targets 200 with no marker. The stripped bodies of the six fixtures the run produced were byte-identical to the committed ones (their sidecars differ only in the capture date and `headers_captured`); the zillow direct page, nowsecure.nl and the Cloudflare blog were refused by the leak check |
| `scripts/browser-gates.sh` on `26a07df`, tree clean | Exit 0. Container (`grenslan:browser-test`, `sha256:159e247ba43f1e8ae1c0fbf082cdf566a411bfd196c30933420075c85ec41846`): 543 passed, 1 skipped, 3 517 deselected, 1 204.04 s; no-browser-sandbox run: 1 passed, 1.60 s. Gate report [`RETRIEVAL-GATES-2026-12-10-partial.md`](evidence/RETRIEVAL-GATES-2026-12-10-partial.md), `git_commit` `26a07df`: **R-G03 PASS (22 / 0 / 0)**, R-G04 PASS (16 / 0 / 0), R-G08 PASS (238 / 0 / 0), R-G09 PASS (55 / 0 / 0), R-G10 PASS (40 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| `scripts/check.sh --run-slow -q` on `624a8ea`, tree clean (the live check's own fixes and tests over `26a07df`; product code unchanged) | Exit 0. ruff: all checks passed, 342 files already formatted; mypy: no issues in 332 source files; pytest: 4 320 passed, 243 skipped (browser tests, which run in the image), 916.91 s |
| `scripts/check.sh --run-slow -q` with the live check's time limit, repeated-header, target-list, folder-mode, Docker-message, help and tag-name fixes over `c0c50ee` (product code unchanged) | Exit 0. ruff: all checks passed, 342 files already formatted; mypy: no issues in 332 source files; pytest: 4 334 passed, 243 skipped, 894.73 s. The renderer was also run for real against `https://127.0.0.1/`: sandbox confirmed, the loopback address refused by the egress proxy, results written into the 0770 folder; and with its time limit forced to 4 s it was reported `blocked` and its container was gone |

Unit tests: `tests/unit/retrieval/test_challenges.py` (the header marker, its value forms, the signal header list, version 2), `tests/unit/retrieval/test_http_provider.py` (the header reported, a repeated header's marked value, a marked 503 not retried and a marked 429 holding nothing, for both signal headers), `tests/unit/service/test_web_open_http.py` (`test_px_marked_403_detected_from_headers`, `test_a_px_header_of_zero_is_not_a_challenge`), `tests/unit/service/test_web_open_handler.py` and `tests/unit/service/test_browser_render.py` (escalation of a header-marked 403 and the header-only render answered at once, for both headers), `tests/unit/test_challenge_fixtures.py`, `tests/unit/test_challenge_markers_live.py` and `tests/unit/retrieval/test_challenge_pages.py`.

### 26.4 Limitations

- **Cloudflare's interstitial, Akamai and Imperva are not checked against live pages.** No approved target served them: nowsecure.nl no longer challenges, and no candidate was known for the other two.
- **Only a residential address was used.** Datacenter addresses, which some vendors refuse outright (a Cloudflare IP block answers `cf-mitigated: block`, which is not a challenge), were not tried.
- **The browser half is Grenslan's confined worker, not the whole browser provider.** The renderer drives the worker's browser directly; `BrowserSessionStore`, the controller and their readiness rules are not involved, so the document response and DOM it reports are close to, but not exactly, what a render reports.
- **The 12-09 PerimeterX fixtures were captured with `--no-sandbox` in a plain container.** The 12-10 run in the sandboxed, confined worker produced identical stripped pages.
- **Vendor pages change.** A fixture records one day's page; a vendor can change its structure at any time, which only a new live run shows.
- **`not challenged` can hide a miss.** A challenge served with a 2xx and no recognized marker reads as not challenged.
- **The direct-route captures of 12-09 kept no response headers.** Their sidecars say so (`headers_captured: false`); a live run with `--capture` records the signal headers.
- **The Firefox and Safari user agent presets carry approximate versions**, and a non-Chromium user agent on the Chromium engine is an inconsistency some vendors detect.
- T-521 stays `partial` until the whole retrieval milestone run.

## 27. Background writes (Revision 24)

Requirements exercised: TC-059 Background writes and TC-062 recorded conditions (Tool Contract revision 15); PC-034 `BrowserPage.background_writes_refused` and the interaction effect rule (Provider Contract revision 14); the provider configuration key `browser.background_write_hosts`. Gates R-G03, R-G04 and R-G08; acceptance criterion T-522.

### 27.1 Behavior

- The write guard still refuses every request that is not GET, HEAD or OPTIONS. A refusal that is not a navigation, a WebSocket or a shared worker is a background write when it is a beacon (`ping` resource type), when its host is not the same site as the top-level page's host (equal hosts, or DNS names sharing their last two labels; no public suffix list), or when its host is in `browser.background_write_hosts`. During a `submit` or `authenticate` action only a beacon is a background write, since any other refused write might be the action's own effect. Two hosts are also the same site when one is a single-label name and the other ends with a dot followed by it. A request whose page or host cannot be read is never a background write; one whose type cannot be read is judged by its host alone.
- Background writes are counted on the page an observe, interact or screenshot answer reports, and recorded on that answer's capture, its downloads' captures and a render's capture as `background_writes_refused:<n>`. A render sums its observations, reloads included. They are not issues: a page whose only refusals were background writes is not `partial`, and an interaction whose page changed is `observed`. The provider logs each answer's background origins at INFO, at most 16, without paths.
- `browser.background_write_hosts` takes exact lower-case DNS hosts of at least two labels, at most 1 000, without duplicates; IP addresses are refused by `check-config`. It is read when the provider starts. [`docs/guides/BACKGROUND-WRITE-HOSTS.md`](../guides/BACKGROUND-WRITE-HOSTS.md) is the runbook for an agent maintaining a deployment.

### 27.2 Tests

Unit: `tests/unit/browser/test_write_guard.py` (the same-site table, beacons, cross-site and same-site requests, listed hosts, navigations, unreadable URLs, WebSocket and shared worker, the origin cap), `tests/unit/browser/test_controller.py` (unreadable request facts, the facts passed to the guard, the count on an observed page, the interaction effect with only background refusals, `BrowserPage` validation), `tests/unit/config/test_provider_config.py` and `tests/unit/config/test_browser_download_config.py` (the key's validation and wiring), `tests/unit/service/test_browser_render.py`, `test_browser_capture.py`, `test_browser_session_screenshot.py` and `test_browser_session_downloads.py` (the condition on each capture). `tests/unit/browser/test_controller.py::test_a_frame_s_request_is_judged_against_the_top_level_page_not_the_frame` pins that a frame of another site posting to the top-level page's own site is reported. `tests/unit/browser/test_write_guard.py` also pins single-label hosts and the submit and login rule, and `test_controller.py::test_background_origins_are_logged_at_info_without_paths` the log line. `tests/integration/browser/test_browser_interact.py` checks a signup form whose script posts to another site (`partial`, `uncertain`, the origin named, although the page says thanks) and a cookie button whose consent post stays a background write. Integration, in the browser image: `tests/integration/browser/test_write_guard_browser.py` (a beacon, a cross-site POST, a POST to the page's own site, a listed host, a srcdoc frame judged against the top-level page, counts carried across answers once each). The lab serves one host, so a frame of another site is exercised by the unit test only.

### 27.3 Commands and results

2026-12-10 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2), residential address.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow -q` on `8a3b9ce`, tree clean | Exit 0. ruff: all checks passed, 342 files already formatted; mypy: no issues in 332 source files; pytest: 4 388 passed, 248 skipped (browser tests, which run in the image), 905.75 s |
| `scripts/browser-gates.sh` on `8a3b9ce`, tree clean | Exit 0. Container: 575 passed, 1 skipped, 3 569 deselected, 1 198.33 s; no-browser-sandbox run: 1 passed, 1.50 s. Gate report [`RETRIEVAL-GATES-2026-12-10-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-10-partial-2.md), `git_commit` `8a3b9ce`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), **R-G08 PASS (268 / 0 / 0)**, R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| Live `web_open` with `route: browser` over REST against the local browser image built from `8a3b9ce` (`sha256:dad2a51aac05be7c288bff0c4601de680487c45b2ea69dcbdad2385f4ae7df9d`), one request per site | en.wikipedia.org/wiki/Graphene `completed`, `background_writes_refused:1`; react.dev `completed`, `background_writes_refused:2`; github.com `partial`, `background_writes_refused:2`, its only issue that content in frames or shadow roots was not observed; www.bbc.com/news `partial`, `background_writes_refused:1`, with that issue and `access_restricted` naming three POSTs to `https://a1.api.bbc.com`; www.zillow.com `failed`, a PerimeterX challenge (`challenge_encountered`, `challenge_not_cleared`), `background_writes_refused:1` |
| The runbook followed for `a1.api.bbc.com`: added to `background_write_hosts`, `grenslan check-config` (configuration is valid), container restarted, www.bbc.com/news rendered again | `partial`, `background_writes_refused:4`; the `access_restricted` issue is gone, and the frames or shadow roots issue remains |
| After the final review's fixes (writes during a submit or login reported, origins logged at INFO, single-label sites): `scripts/check.sh --run-slow -q` on `4b31af4`, tree clean | Exit 0. ruff: all checks passed, 342 files already formatted; mypy: no issues in 332 source files; pytest: 4 398 passed, 250 skipped, 895.56 s |
| `scripts/browser-gates.sh` on `4b31af4`, tree clean | Exit 0. Container: 585 passed, 1 skipped, 3 571 deselected, 1 219.49 s; no-browser-sandbox run: 1 passed, 1.40 s. Gate report [`RETRIEVAL-GATES-2026-12-10-partial-3.md`](evidence/RETRIEVAL-GATES-2026-12-10-partial-3.md), `git_commit` `4b31af4`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), **R-G08 PASS (278 / 0 / 0)**, R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| www.bbc.com/news rendered on the local browser image built from `4b31af4` (`sha256:e64211c83686266f4c58c7320e64788eeead265c848b5b95ccab5654855fd99b`), `a1.api.bbc.com` listed | `partial`, `background_writes_refused:4`, its only issue the frames or shadow roots one; the service log at INFO: `the browser refused 4 background write(s) to https://cdn.privacy-mgmt.com, https://a1.api.bbc.com` |

### 27.4 Limitations

- **Content loaded by a write to another site is not reported.** A search or GraphQL request to another site that loads part of a page's content is a background write, so that content can be missing from an answer that is not `partial` (TC-059).
- **Same site is approximate.** Without a public suffix list, two different sites under a shared suffix such as `co.uk` or `github.io` share their last two labels and count as one site, so writes between them stay issues.
- **GitHub and BBC stay `partial`** for content in frames or shadow roots that was not observed, which is not a write refusal. Revision 25 reads that content (§28), and both are `completed`.
- T-522 stays `partial` until the whole retrieval milestone run.

## 28. Frames and open shadow roots (Revision 25)

Requirements exercised: TC-020 browser observations and TC-062 browser renders (Tool Contract revision 16); PC-067 (Provider Contract revision 15); the `FrameContent` definition, `frames` in `browser_observe_result` and `Retrieval`, and the artifact metadata `frame_url` and `frame_inline` in TOOL_SCHEMAS.json. Gates R-G03, R-G04, R-G06 (observation, in part) and R-G08; acceptance criteria T-394 and T-522.

### 28.1 Behavior

- **Open shadow roots** are read as part of the page: text, headings and links in composed order, slotted content where it is shown, and the DOM serialized with each open root as a declarative `<template shadowrootmode="open">`. Each pass over the composed tree visits at most twice `OPEN_SHADOW_SEARCH_MAX_NODES` nodes; a page whose open shadow content lies beyond that is reported with `unsupported_capability` ("content in open shadow roots beyond the read limit was not observed"). Closed shadow roots remain undetermined, recorded as before.
- **Rendered child frames** are found from the execution contexts the browser reports for the page's process and placed in the frame tree from inside each frame. A frame is read when it is rendered and overlaps the page's scroll area by at least 2 × 2 pixels; at most 16 frames, to a depth of 3, in document order. Each is read in its own isolated world and returned in `frames` with its URL; an inline frame (srcdoc, `about:`, `data:`, `blob:`) carries the URL of the document that holds it and `inline: true`. Frames share `max_chars` and the item limits with the page, the page first; a frame's links are judged against the top-level page.
- A frame whose document did not load (an error page) is counted, not reported: the capture records `frames_not_loaded:<n>`, summed over a render's observations and reloads, and the provider logs the frames' origins at INFO. A frame that could not be read (one inside a shadow root, beyond the limits, out of the page's process, or unplaced) makes the answer `partial` with `unsupported_capability` naming its origin, at most 16 origins.
- With `dom` requested and the page's DOM published, each read frame's DOM is published as its own artifact of the same capture, at most 16, right after the page's, with the metadata `frame_url` and `frame_inline`; a render charges them to the download allowance with the page's. `web_open` returns an item's `frames` only when text was asked for, and drops them, last first, before shortening the page's text when a result is over its output limit.

### 28.2 Tests

Unit: `tests/unit/browser/test_controller.py` (frame plan, placement and limits, unaccounted frames, open shadow content and its read limit), `tests/unit/browser/test_observation.py` (the frame placement parser), `tests/unit/browser/test_provider.py` and `tests/unit/service/test_capabilities.py` (the stated limitations), `tests/unit/service/test_browser_observation_rules.py` (shared limits, frame links and addresses, the cut order), `test_browser_capture.py`, `test_browser_tools.py`, `test_artifacts.py`, `test_browser_render.py` (frame DOMs published, charged and ordered; `frames_not_loaded` over reloads; frame text sharing `text_chars`; unread frames `partial`) and `test_web_open_handler.py` (the item's `frames`, frames dropped before page text). Integration, in the browser image: the lab gains a second host, `frames.test` (`tests/integration/browser/test_browser_provider.py`), and `tests/integration/browser/test_browser_observation.py` checks hidden frames, a cross-site frame, a srcdoc frame, a refused frame counted, more than 16 frames, frames deeper than 3, a frame navigating while read, frames following `include`, a frame's DOM staged, a frame inside a shadow root named, an iframe's text read with no element listed, and open shadow roots read and serialized.

### 28.3 Commands and results

2026-12-10 and 2026-12-11 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2), residential address.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow -q` on `9e8b46f`, tree clean | Exit 1. ruff: all checks passed; mypy: no issues in 332 source files; pytest: 4 457 passed, 1 failed, 267 skipped, 915.57 s. The failure, `tests/unit/browser/test_controller.py::test_signal_headers_are_read_after_a_readiness_timeout_alongside_the_title`, gives a header read 0.2 s between a 1.8 s readiness wait and a 2.0 s deadline; it passed alone and in three runs of its file (222 passed each), and no change of this revision touches navigation, readiness or header reading. It is recorded as a timing failure under load, not fixed |
| `scripts/browser-gates.sh` on `9e8b46f`, tree clean | Exit 0. Container: 585 passed, 1 skipped, 3 648 deselected, 1 155.82 s; no-browser-sandbox run: 1 passed, 1.19 s. Gate report [`RETRIEVAL-GATES-2026-12-11-partial.md`](evidence/RETRIEVAL-GATES-2026-12-11-partial.md), `git_commit` `9e8b46f`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| `pytest --run-slow -q tests/integration/browser/test_browser_observation.py tests/integration/browser/test_write_guard_browser.py` in `grenslan:browser-test` under the browser-gates confinement flags, source of `106b8d7` | 60 passed, 1 failed, 302.21 s. The failure, `test_a_page_whose_address_grew_to_sixty_four_mebi_characters_is_not_observed` (the next navigation `timed_out` after a 64 Mi-character `pushState` address), fails the same way on `main` |
| Live `web_open` with `route: browser` and `representation: text` over REST against the local browser image built from `106b8d7` (`sha256:c93d6bc9a6c85a3c9ac7439bac9398cd95c21a9c6935b5818db2f1ab98e44fd6`), `a1.api.bbc.com` listed, one request per site | github.com `completed`, `background_writes_refused:3`, `shadow_roots_undetermined`; www.bbc.com/news `completed`, `background_writes_refused:4`, `shadow_roots_undetermined`, two artifacts (the page's DOM and the DOM of the `https://cdn.privacy-mgmt.com/us_pm/index.html?…` consent frame, `frame_inline: false`) and one `frames` entry from that frame with its 478-character consent text; en.wikipedia.org/wiki/Graphene `completed`, `background_writes_refused:1`, `shadow_roots_undetermined`; react.dev `completed`, `background_writes_refused:2`, `shadow_roots_undetermined`. No issue on any of them |
| github.com/python/cpython rendered the same way | `completed`; the published DOM holds 18 `relative-time` elements, each with its open shadow root serialized (for example `2 hours ago`), and the commit messages of the file list, but the text has neither |
| That DOM loaded from a file, scripts off, in `grenslan:browser-test` with `--network none`, and `EXTRACTION_SCRIPT` run on it | 41 `relative-time` elements, each with an open shadow root; `open_shadow_root` true, `shadow_unread` false; the text holds `2 hours ago`, `5 months ago`, `last year` and the commit messages, and not the unslotted light-tree dates. The walk reads this structure; the render's text missed it because GitHub fills those rows after the `load` event the render waits for, between the text read and the DOM serialization |
| After the final review's fixes (text in `display: contents` elements and slot fallback content read; a frame DOM over a render's download allowance left out and reported; frames read before a reserve that leaves the observation time to answer; frames claiming one place named): `scripts/check.sh --run-slow -q` on `08c2c76`, tree clean | Exit 0. ruff: all checks passed; mypy: no issues in 332 source files; pytest: 4 460 passed, 268 skipped, 908.07 s |
| `pytest --run-slow -q tests/integration/browser/test_browser_observation.py` in `grenslan:browser-test`, source of `08c2c76` | 43 passed, 1 failed (the 64 Mi-character address, as on `main`), 231.25 s; includes `test_display_contents_and_slot_fallback_text_are_read_beside_open_shadow_roots` |
| `scripts/browser-gates.sh` on `08c2c76`, tree clean | Exit 0. Container: 585 passed, 1 skipped, 3 651 deselected, 1 173.08 s; no-browser-sandbox run: 1 passed, 1.47 s. Gate report [`RETRIEVAL-GATES-2026-12-11-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-11-partial-2.md), `git_commit` `08c2c76`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| The four live renders repeated on the local browser image built from `08c2c76` (`sha256:4e9dca82c54bb146e77b1b230a321cb5263ee84a806cde6f3bce5dd58121c50e`) | github.com, www.bbc.com/news, Wikipedia and react.dev `completed`, no issue; BBC's consent frame again in `frames` (478 characters) with its DOM published under `frame_url` |

### 28.4 Limitations

- **A render reads the page at `load`.** Content a page adds afterwards, such as GitHub's commit rows, can be missing from the text while present in the DOM serialized a moment later in the same observation. This predates Revision 25.
- **Frames out of the page's process are not read.** The pinned browser keeps every frame of these pages in the page's process; a frame it moves out is named as unread.
- **A frame inside a shadow root cannot be placed** in the frame tree, so it is always named as unread.
- **Hidden frames are not read**, and are neither counted nor reported.
- **A frame DOM over a render's download allowance is not published**; the render reports it with `resource_limit` and keeps the page and the other frames.
- **Frames are read before a reserve**, the lesser of 1 s and a quarter of the time left; a frame not read by then is named as unread.
- T-394 and T-522 stay `partial` until the whole retrieval milestone run; R-G06 was not run as a gate here, only its observation suite.

## 29. `web_open`: the retrieval cache and freshness modes (Revision 26)

Requirements exercised: TC-062 Freshness (Tool Contract revision 17), PC-067 caching directives (Provider Contract revision 16), `Capture.revalidated_at` in TOOL_SCHEMAS.json, `RetrievalSettings.reuse_ms` and `cache_max_entries` in PROVIDER_CONFIG_SCHEMA.json, and the `web_open.cache` capability. Gate R-G18; acceptance criteria T-399, T-412, T-437–438 and T-446.

### 29.1 Behavior

- **Scope.** The cache is an in-memory index over the artifacts an owner already holds. It copies no bytes. An entry is visible only to the exact owner of its artifacts (application, user, agent and instance), and it ends when any of its artifacts is released, expires or is revoked. Its key is the URL with the request's route, render choice, representation, challenge choice, text allowance, render permission, challenge permission and the providers in use. It holds at most `cache_max_entries` entries (default 1000) across all owners; when full it drops the oldest entry of the owner holding the most, so one owner filling the table pushes out its own entries first; `0` turns it off, and `capabilities_get` then lists `web_open.cache` as `disabled`.
- **What is kept.** An item is kept when it is `completed` or `partial`, references artifacts, records no challenge, and has no retryable or `timeout` issue. A `resource_limit` issue is allowed only for rendered text cut at the requested length. Items trimmed to fit the call's output limit are never kept, and nothing is kept from a call whose result could not be built.
- **`default`** reuses an entry younger than `reuse_ms` (default 600000, ten minutes) unless its response carried `Cache-Control: no-store`, and answers it with `cache_status: hit`. `max-age` and the other directives are not consulted.
- **`cache_only`** answers any retained entry, or `not_found` ("no retained copy of this page is available") without any request or render. It is answered before the deadline and allowance checks.
- **`revalidate`** sends `If-None-Match` and `If-Modified-Since` from the entry's validators. A 304 answers the entry as `revalidated` with the same capture and `revalidated_at` set, and stages nothing. Any other answer is live and replaces the entry, as `default` would keep it; a 404 or 410 ends the entry first. With no validator, or for an entry from a render, the item is acquired live with `revalidation_unconditional`.
- **`fresh_independent`** never reads an entry, and its answer replaces one.
- **Shared acquisition.** Identical `default` requests in flight share one acquisition. A request waiting in the same call gets the answer as soon as the leading item answers; one in another call gets it after the leading call has kept it. Each answer records `coalesced`. A waiting request never receives a failure, a `no-store` answer or an answer that was not kept; it acquires on its own. Its own cancellation or deadline ends only its wait.

### 29.2 Tests

Unit tests:
- `tests/unit/service/test_retrieval_cache.py` covers the index, its limits and the artifact end listener.
- `tests/unit/service/test_web_open_cache.py` covers the four modes, the key, what is kept, ownership, revalidation, and release and expiry.
- `tests/unit/service/test_web_open_coalescing.py` covers shared acquisition: within a call and across calls, leader cancellation and failure, follower cancellation and deadline, `no-store`, owner isolation, the unfit call, and `reuse_ms: 0`.
- `tests/unit/retrieval/test_cache_control.py`, `tests/unit/retrieval/test_http_provider.py` and `tests/unit/browser/test_controller.py` cover the `cache_control` metadata and `BrowserPage.no_store`.
- `tests/unit/service/test_capabilities.py` covers `web_open.cache`, and `tests/unit/config/test_retrieval_settings.py` covers the settings.

Integration tests: `tests/integration/browser/test_web_open_gates.py::test_cache_only_without_a_retained_copy_fetches_nothing_on_either_route`.

The three cache modules are R-G18 evidence, and `scripts/browser-gates.sh` runs and reports R-G18 with the other browser gates.

### 29.3 Commands and results

2026-12-11 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2), residential address.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow -q -p no:randomly` on `94721a4`, tree clean | Exit 0. ruff: all checks passed; mypy: no issues in 338 source files; pytest: 4 547 passed, 268 skipped, 926.18 s |
| `scripts/browser-gates.sh` on `94721a4` | Exit 1: R-G03 and R-G04 failed. Four integration tests repeated a URL in a batch or across calls and expected every item to be live. With the cache on by default, those items were hits or coalesced. The tests whose subject is live acquisition (download allowance, a shared deadline with retries, two captures over REST and MCP) now ask for `fresh_independent`. The unfit batch now expects one request, and the REST and MCP test also checks a third, retained open. R-G18 was missing from the report's gate list, and was added. The report was discarded |
| `pytest --run-slow -q tests/integration/browser/test_web_open_gates.py` in `grenslan:browser-test` under the browser-gates confinement flags, source of `0b2570c` | 27 passed, 169.86 s |
| Live `web_open` over REST against the local browser image built from `0b2570c` (`sha256:77150c22e47b005b7f08e728d9d3d26bbb09b56ef5427a4789b7ce783e712dc9`), for https://www.rfc-editor.org/rfc/rfc9111.txt and https://en.wikipedia.org/wiki/HTTP_caching | `capabilities_get` lists `web_open.cache`. For each page: `cache_only` before any open failed `not_found` in 0.01 s. The first `default` open over HTTP was `live` (0.35 s and 0.38 s); the second was `hit` with the same capture ID in 0.01 s, and `cache_only` was the same. `revalidate` answered `revalidated` with the same capture and `revalidated_at` set: both sites answered 304 to the conditional request. `fresh_independent` was `live` with a new capture ID. Over the browser route the first open was `live` (2.06 s and 2.55 s), the second `hit` (0.18 s and 0.01 s), and `revalidate` rendered again `live` with `revalidation_unconditional`. A batch of the same URL twice with `representation: text` made one acquisition: the second item answered `hit` with `coalesced` and the first item's capture ID |
| Fixes after the final review, each with a test that failed first: two calls whose items wait on each other no longer hold each other to their deadlines; a call that fails releases only what it acquired live, never a retained answer it reused; an answer whose artifact was released while the item waited is acquired again; and `revalidate` follows the route of the retained answer and keeps `revalidation_unconditional` through an escalation. `scripts/check.sh --run-slow -q -p no:randomly` on `c4b1b34`, tree clean | Exit 0. ruff: all checks passed; mypy: no issues in 338 source files; pytest: 4 552 passed, 268 skipped, 900.55 s |
| `scripts/browser-gates.sh` on `c4b1b34` | Container: 650 passed, 1 skipped. R-G03 FAIL only because its manifest still named the integration test that `test_cache_only_without_a_retained_copy_fetches_nothing_on_either_route` replaced, which therefore did not run. The manifest was corrected and the report discarded |
| `scripts/browser-gates.sh` on `d45e531`, tree clean | Exit 0. Container: 650 passed, 1 skipped, 3 678 deselected, 1 176.96 s; no-browser-sandbox run: 1 passed, 1.27 s. Gate report [`RETRIEVAL-GATES-2026-12-11-partial-3.md`](evidence/RETRIEVAL-GATES-2026-12-11-partial-3.md), `git_commit` `d45e531`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G18 PASS (67 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| The live check repeated on the local browser image built from `d45e531` (`sha256:9ff28e7fdb79416763dc31871c327561ba61d8c92f5eb25dcd6d44cda46d047c`), with two more calls run at the same time: one for RFC 9110 then RFC 9112, the other in the opposite order | Every row was as before, with 304 answers from both sites. The two crossed calls both completed in 0.37 s. One answered its second item `hit` with `coalesced` from the other call's acquisition; the other acquired both of its items itself rather than waiting on a call that was waiting for it |
| Follow-ups to the review's minor findings, each behavior change with a test that failed first. A revalidated entry is dropped after the entries kept before it. A gone page's live answer replaces its entry. The 200 answer to a revalidation keeps the route choice's issue. A render's own text cut is told apart from other limits structurally, not by its message. With the maintainer's approval of the TC-062 wording, a full table drops the oldest entry of the context holding the most entries. A revalidation waiting out its origin's hold is now tested. `scripts/check.sh --run-slow -q -p no:randomly` on `70797ab`, tree clean | Exit 0. ruff: all checks passed; mypy: no issues in 338 source files; pytest: 4 558 passed, 268 skipped, 916.53 s |
| `scripts/browser-gates.sh` on `70797ab`, tree clean | Exit 0. Container: 655 passed, 1 skipped, 3 679 deselected, 1 186.48 s; no-browser-sandbox run: 1 passed, 1.41 s. Gate report [`RETRIEVAL-GATES-2026-12-11-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-11-partial-4.md), `git_commit` `70797ab`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G18 PASS (72 / 0 / 0), R-G25 PASS (23 / 0 / 0) |

### 29.4 Limitations

- **The cache is per owner.** Identical requests from different users, agents or instances acquire separately; sharing public pages across owners is not implemented.
- **The cache does not survive a restart**, and an entry ends with its artifacts: at the latest after `cache.artifact_lifetime_ms`, or sooner once delivery shortens their lifetime.
- **`max-age` is not consulted.** `default` reuses within `reuse_ms` whatever the page says, except `no-store`.
- **A render cannot be revalidated conditionally.** `revalidate` on an entry from the browser route renders the page again.
- **A call never waits on a call that waits for it.** When two calls would each wait for the other's acquisition, the later item acquires on its own, so the page may be fetched twice.
- **Waiting costs time.** A request waiting for an identical acquisition that ends in a failure acquires on its own with only the time left of its deadline, so it may make fewer retries than an independent request.
- T-399, T-412, T-437–438 and T-446 stay `partial` until the whole retrieval milestone run.

## 30. `web_open`: sharing the retrieval cache across contexts (Revision 27)

Requirements exercised: TC-062 Freshness, Sharing (Tool Contract revision 18), PC-067 `private_response` (Provider Contract revision 17), `BrowserPage.private_response` in PROVIDER_INTERFACES.py, and `RetrievalSettings.cache_sharing` in PROVIDER_CONFIG_SCHEMA.json. Gate R-G18; acceptance criteria T-399, T-437–438 and T-446.

### 30.1 Behavior

- **Scope.** `retrieval.cache_sharing` decides which callers a kept answer can answer: `owner` (the default, as in §29), `application` (every caller of the same application) or `all_applications`. The scope is part of the entry's key, so an `application` entry is never found by another application. The rest of the key (route, render choice, representation, challenge choice, text allowance, render and challenge permission, providers) is unchanged, so callers with different authorization never share.
- **What is shared.** Only an answer whose response carried neither `no-store` nor `private`, whose `Cache-Control` the provider could read, and which carried no `Set-Cookie` unless its `Cache-Control` held `public`. Any other answer is kept for its own caller only. The direct HTTP provider reports `private_response` for every response, and a browser page is private unless the controller read its document response and found it not. The core shares an HTTP answer only on an explicit `private_response: false`, so a provider that does not report the fact never has its answers shared.
- **An answer from another context's entry** has the same capture (`capture_id`, `captured_at`, a render's `browser` block) and the caller's own `source_id` and artifacts. The bytes are kept once. Each artifact is the caller's own record: only that caller can read or release it, and it counts its full size against its application's `cache.max_artifact_bytes_per_application`. When that share is full, the item fails `resource_limit` and nothing is fetched. A release by one holder leaves the others' records working. The entry ends when the last live record ends, and corrupt bytes end every record.
- **Shared acquisition and revalidation.** Identical `default` requests in flight from contexts in scope share one acquisition. A waiting request never receives an answer that may not be shared with it. `revalidate` may revalidate another context's entry: a 304 answers `revalidated` with the same capture, and a 404 or 410 ends the entry for every context. A 304 renews only the entry it checked, never one kept for the same request while it was in flight. A 304 that carries `no-store` or is private to its visitor stops the entry from being shared from then on, and with `no-store` from being reused by `default`, as a 304's headers update the stored response's (RFC 9111, section 4.3.4); a 304 never makes an entry shareable.

### 30.2 Tests

Unit tests:
- `tests/unit/retrieval/test_cache_control.py`, `tests/unit/retrieval/test_http_provider.py` and `tests/unit/browser/test_controller.py` cover the private-response fact on both routes.
- `tests/unit/providers/test_contract_conformance.py` covers the `BrowserPage.private_response` default.
- `tests/unit/service/test_artifacts.py` covers bytes kept once, `attach`, release, budgets, corruption and revocation.
- `tests/unit/service/test_retrieval_cache.py` covers sharing scopes and fairness by maker.
- `tests/unit/service/test_web_open_cache.py` and `test_web_open_coalescing.py` cover sharing across users, applications, permissions and private answers, as well as release, corruption, the share limit, revalidation, coalescing and logs.
- `tests/unit/config/test_retrieval_settings.py` covers the setting.

### 30.3 Commands and results

2026-12-11 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2), residential address.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow -q` on `1f55700`, tree clean | Exit 0. pytest: 4 626 passed, 268 skipped, 896.94 s |
| `scripts/browser-gates.sh` on `1f55700` | Exit 1: R-G18 FAIL only because `test_artifacts.py::test_attach_creates_an_own_record_of_the_same_observation`, listed as a negative assertion, lacked its gate marker and did not run. The marker was added and the report discarded |
| Live `web_open` over REST against the local browser image built from `a6e4548` (`sha256:66b82bca46e69428749630a9df26f02ba251b7f1b9741f74e6c6a5ab7de85a18`), `cache_sharing: application`, users A and B of one application and C of another | The mechanism matched §30.1 on pages that carry no cookie: https://docs.python.org/3/library/http.html, https://arxiv.org/abs/2401.00001 and https://developer.mozilla.org/en-US/docs/Web/HTTP/Caching. Pages behind Cloudflare, such as https://www.rfc-editor.org/rfc/rfc9111.txt, were never shared: they carry `Cache-Control: public` but also Cloudflare's bot-management cookie on every response. Of ten common sites surveyed, four could be shared. With the maintainer's approval, a response that sets a cookie is now shared when it is marked `public`. A review of the whole branch found nothing critical or important. With the maintainer's approval, the provider-facing `private_response` now fails closed |
| `scripts/check.sh --run-slow -q` on `97a223a`, tree clean | Exit 0. ruff: all checks passed; mypy: no issues in 338 source files; pytest: 4 640 passed, 268 skipped, 914.73 s |
| `scripts/browser-gates.sh` on `97a223a`, tree clean | Exit 0. Container: 685 passed, 1 skipped, 3 731 deselected, 1 157.10 s; no-browser-sandbox run: 1 passed, 1.24 s. Gate report [`RETRIEVAL-GATES-2026-12-12-partial.md`](evidence/RETRIEVAL-GATES-2026-12-12-partial.md), `git_commit` `97a223a`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G18 PASS (102 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| The live check repeated on the image built from `97a223a` (`sha256:e8adcde8a22dc25e92970bb1499e6b136ff54998e57401c297c4dc92b92690de`) | Over HTTP, for RFC 9111 at rfc-editor.org and the Python documentation page: B's first `default` after A's answered `hit` with A's capture ID and B's own artifact in 0.01 s, and `cache_only` was the same. C, in the other application, acquired `live`. Neither user could read the other's artifact (`not_found`), nor could C. B's `revalidate` answered `revalidated` with the shared capture. After A released its artifact, B's still read; A's next open answered `hit` with a new artifact over the same capture. After B also released its own, B's next open did the same. On arXiv, B's `revalidate` of A's entry answered `revalidated` on the site's 304. On MDN over the browser route, B's render answered `hit` with A's capture; C's rendered `live`. https://en.wikipedia.org/wiki/HTTP_caching (`Cache-Control: private`) and https://www.rfc-editor.org/rfc/rfc9110.html (a cookie and no `Cache-Control`) were never shared, while A's own second open was a `hit`. Two simultaneous `default` opens of one page by A and B made one acquisition: B answered `hit` with `coalesced` and A's capture ID |
| `scripts/check.sh --run-slow -q` on `ddf95fd`, tree clean, after the follow-up that renews only the checked entry, honors a 304's `no-store` and privacy, refuses only the reader when an artifact cannot be opened for lack of descriptors or memory, and tests shutdown with shared records | Exit 0. ruff: all checks passed; mypy: no issues in 338 source files; pytest: 4 652 passed, 268 skipped, 878.55 s |
| `scripts/browser-gates.sh` on `ddf95fd`, tree clean | Exit 0. Container: 692 passed, 1 skipped, 3 736 deselected, 1 139.36 s; no-browser-sandbox run: 1 passed, 1.27 s. Gate report [`RETRIEVAL-GATES-2026-12-12-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-12-partial-2.md), `git_commit` `ddf95fd`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G18 PASS (109 / 0 / 0), R-G25 PASS (23 / 0 / 0) |

### 30.4 Limitations

- **Only pages a site marks as fit for sharing are shared.** Pages marked `private`, and pages that set a cookie without `public`, are acquired separately by each context; many sites send one or the other.
- **A shared answer discloses that someone in scope opened the same URL with the same request, and when** (its `captured_at`), never who. The operator opts in to this.
- **`all_applications` pools across organizations**, under the operator's authorization (AD-408).
- T-399, T-437–438 and T-446 stay `partial` until the whole retrieval milestone run.

## 31. `web_traverse`: bounded traversal of next-page and content links (Revision 28)

Requirements exercised: TC-018 (Tool Contract revision 19), TC-062 and TC-063 as they apply to each page, and `RetrievalSettings` `robots`, `max_traverse_pages`, `max_traverse_depth`, `traverse_read_bytes`, `traverse_text_chars`, `max_traverse_documents` and `max_traverse_links_per_page` in PROVIDER_CONFIG_SCHEMA.json. Gate R-G16; acceptance criteria T-396 and T-444.

### 31.1 Behavior

- **Each page is a `web_open` item.** Pages are acquired one at a time through a page session that shares `web_open`'s route choice, challenge policy (`challenges`, as TC-063), retries, origin holds, retrieval cache, network enforcement and one call budget (deadline, download allowance, output limit). A traversal never acquires a page `web_open` would refuse.
- **Reading is bounded.** The reader follows HTML's implied end tags (`p`, `li`, `dt`/`dd`, `tr`, `td`/`th`, `option`), so an archive of unclosed list items keeps its links; it counts region facts as elements open and close, so deeply nested markup reads about as fast as flat markup; it keeps at most `retrieval.max_traverse_links_per_page` links; and it runs off the event loop.
- **Links come from markup, never from running it.** The page's own document is read with a static HTML parser: the `original` of a direct page, or the rendered DOM a render published, never a frame's DOM. A cache hit is read the same way from the artifacts it kept. Reading is not a delivery; the artifact's life is unchanged.
- **What is followed.** Links are labeled `next` (`rel=next`, a pagination control, a next-page text), `document` (a file extension such as `.pdf`), `sponsored` (`rel` holding `sponsored`), `clutter` (navigation, header, footer, aside, menus, share and login links, outside the content region) and `content`. Only `next` and `content` links within the start host, a `www.` start redirect and `include_domains` (with their subdomains) are followed. Documents are listed, never requested. Sponsored and clutter links are counted.
- **Order and depth.** Pages are visited by depth, then by discovery. A `next` link keeps its page's depth, so a paginated chain is one level; `max_depth: 0` visits only the start page. Each URL is visited once, under a normalized key: lower-case scheme and host, no default port, no fragment and no trailing slash; the query is kept. A page's own `next` link is taken before its other links, so a pager whose target the body also links to still continues the chain. Link URLs are percent-encoded as a browser sends them (spaces, non-ASCII, a `%` that starts no escape, and square brackets outside an IP-literal host), keeping reserved characters and existing escapes; a URL that still is not an RFC 3986 URI is counted `unsupported_scheme`, so no link can make a result invalid.
- **Listed links fit the output limit.** When the result does not fit `max_output_bytes`, `unvisited` and then `documents` lose entries from the end, counted as `unvisited_omitted` and `documents_omitted`, before any page's text is cut.
- **Text.** With `representation: text` (the default), the pages share `retrieval.traverse_text_chars`, divided evenly: a short page keeps all of its text and the rest goes to the longer ones. A direct page's text is its content region (`static_markup_text`); a rendered page's is the renderer's. A cut page keeps its beginning, an `offset` locator and a `resource_limit` issue. The output limit shrinks text before it fails a call.
- **robots.txt.** Under the operator setting `robots: respect`, each discovered link is checked against its origin's robots.txt (RFC 9309, user agent `grenslan`), fetched once per origin through the same session; the start page is the caller's own choice and is not checked. Rules are matched by plain string search, in time linear in the path, whatever wildcards a site writes. The default is `ignore`.
- **Status.** The caller's own bounds (`max_pages`, `max_depth`, hosts outside scope) leave the call `completed` with `coverage.complete: false` and the links listed in `unvisited` (at most 200, the rest counted). A failed page, a deadline, an exhausted allowance or robots.txt make it `partial`, decided from every unvisited link, not only the 200 listed; a page that fails for a transient (retryable) limit, such as every browser session being in use, does not end the traversal; a start page that cannot be acquired makes it `failed`; cancellation returns `cancelled` with what was acquired.

### 31.2 Tests

Unit tests:
- `tests/unit/retrieval/test_page_reader.py` covers labels, content regions, `base`, canonical, malformed and deeply nested markup, link bounds and the fixture pages in `traversal_pages/`.
- `tests/unit/service/test_traversal_scope.py` and `tests/unit/retrieval/test_robots.py` cover normalization, the host boundary and RFC 9309 matching.
- `tests/unit/service/test_web_open_pages.py` covers page sessions: identity with a `web_open` item, page bytes without shortening an artifact's life, frames, plain fetches and the cache separation of traversal text pages.
- `tests/unit/service/test_web_traverse.py` (R-G16) covers order, depth, labels, documents, duplicates, redirects, scope, limits, status, deadline, cancellation, robots, the shared budget, the private-address denial through the real direct provider, and the text budget.

Browser tests, `tests/integration/browser/test_web_traverse_gates.py` (R-G16): a script-built page rendered and its links followed, the same page staying direct without `browser_render`, a second traversal answered from the cache with the same pages and order, a challenge refused under `refuse` and passed under `allow_passive`, and frame links never followed.

### 31.3 Commands and results

2026-12-12 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2), residential address.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow -q` on `1e40a1f`, tree clean | Exit 0. ruff: all checks passed; mypy: no issues in 348 source files; pytest: 4 732 passed, 273 skipped, 910.32 s |
| `scripts/browser-gates.sh` on `1e40a1f` (two documentation files changed, not mounted) | Exit 0. Container: 727 passed, 1 skipped, 3 786 deselected, 1 181.00 s; no-browser-sandbox run: 1 passed, 1.29 s. The report step's gate list lacked R-G16 although the container run selected it; it was added and the report was rebuilt from the same run's container results. Gate report [`RETRIEVAL-GATES-2026-12-12-partial-3.md`](evidence/RETRIEVAL-GATES-2026-12-12-partial-3.md), `git_commit` `1e40a1f`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G16 PASS (35 / 0 / 0), R-G18 PASS (109 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| Live `web_traverse` over REST against the local browser image built from `1e40a1f` | Two defects found. On https://vllm-sr.ai/docs/installation/ the Docusaurus pager's target is also linked in the body, so it was queued as a content link and the next chain was never followed. On https://www.survivorlibrary.com/index.php/main-category-index/ two links carry spaces in their `href`, so the result failed its output schema and the call answered `internal_error`. Both were fixed test-first (`5b49497`, `5b1a408`) |
| The live check repeated on the image built from `5b1a408` (`sha256:21010b400bed6ebf8c9867321f464b23b146a1f5a2b974668504342c778ff6d8`) | vllm-sr.ai installation page, `max_depth: 1`, `max_pages: 5`: `completed`; the next page (`agent-harness`) visited at depth 0 via `next`, then three content pages; the 100 000-character text budget shared evenly (the four shorter pages whole, the longest cut with `resource_limit`); 761 clutter links counted, none fetched. Survivor Library main category index, `max_depth: 1`, `max_pages: 5`: `completed`; 200 PDFs and archives listed with 57 more counted, none requested. The semantic-router GitHub repository with `include_domains: ["vllm-sr.ai"]`: `completed`; https://vllm-sr.ai and its blog visited from the README, links to other hosts listed `outside_scope`. No service errors were logged |
| A review of the whole branch found two critical and five important defects: link URLs with square brackets or a bare `%` failed the output schema; a robots.txt wildcard rule could backtrack for minutes; shortfalls were hidden once `unvisited` was full; reading deep markup was slow and held every link; unclosed list items exhausted the depth bound; listed links could make a result unfit; and any `resource_limit` page failure ended the traversal. Each was fixed test-first (`71746a9`) | — |
| `scripts/check.sh --run-slow -q` on `71746a9`, tree clean | Exit 0. ruff: all checks passed; mypy: no issues in 348 source files; pytest: 4 747 passed, 273 skipped, 906.76 s |
| `scripts/browser-gates.sh` on `71746a9`, tree clean | Exit 0. Container: 732 passed, 1 skipped, 3 796 deselected, 1 208.49 s; no-browser-sandbox run: 1 passed, 1.21 s. Gate report [`RETRIEVAL-GATES-2026-12-12-partial-4.md`](evidence/RETRIEVAL-GATES-2026-12-12-partial-4.md), `git_commit` `71746a9`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G16 PASS (40 / 0 / 0), R-G18 PASS (109 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| The live check repeated on the image built from `f9fc2e8` (`sha256:88be5b4de8ad8cd0df06286c7b2d58cfd29e09285a0a5e9ecc994164d3c15cfe`) | vllm-sr.ai, Survivor Library and the semantic-router repository answered as on `5b1a408`: `completed`, the vllm-sr.ai next page visited via `next`, 200 Survivor Library documents listed with 57 counted and none requested, and `coverage.complete` false with the `max_pages` description on all three. No service errors were logged |
| With the maintainer's approval, https://www.pelicanparts.com/944/944tech_articles.htm on the same image, `challenges: pass`, the operator's `retrieval.challenges: allow_passive` and the caller holding `browser_challenge`, `max_depth: 1`, `max_pages: 5` | `failed` with `access_restricted`: the direct answer was a challenge, the item escalated to the browser (`auto_escalated:challenge`) and the Cloudflare check did not clear (`challenge_encountered`, `challenge_not_cleared`), with `challenge_wait_ms` at its 10 000 default and again at 30 000. No links were read. The result reported `coverage.complete` true for a starting page that was never read; it now reports false with its own description, tested first |
| `scripts/check.sh --run-slow -q` on `8ecf12f`, tree clean | Exit 0. ruff: all checks passed; mypy: no issues in 348 source files; pytest: 4 748 passed, 273 skipped, 926.08 s |

### 31.4 Limitations

- **Labels are heuristics.** A site that marks pagination or navigation in an unusual way can have a next link read as content, or a content link read as clutter. Clutter is never followed, so a misread costs coverage, never a fetch the caller did not want.
- **Links built only by script need `browser_render`.** Without it such a page stays on direct HTTP with an issue, and its links are not found.
- **A challenge that does not clear by itself ends the page.** Under `allow_passive` the browser only waits; a check that wants more, as on pelicanparts.com, leaves the page `access_restricted`. CAPTCHA puzzles are never solved.
- **Pages are acquired one at a time.** A large traversal is bounded by its deadline; asynchronous traversal is R09.
- T-396 and T-444 stay `partial` until the whole retrieval milestone run.

## 32. `web_search` with `retrieve`: search, then read the top results (Revision 29)

Requirements exercised: TC-013 (Tool Contract revision 20), with TC-062 and TC-063 as they apply to each page read. Gate R-G17; acceptance criteria T-411, T-463 (the search-and-retrieve portion), T-485 and T-486.

### 32.1 Behavior

- **Each page read is a `web_open` item.** The results are read through the same page session as `web_traverse` (§31): `web_open`'s route choice, challenge policy, retries, origin holds, retrieval cache and network enforcement, under the search call's one budget. Each item carries `discovery_source_id`, the result it was read from. The search snippet stays on the result and is never page content.
- **Results are tried in their returned order.** A result with no URL, a scheme other than `http` or `https`, a URL already tried (fragment dropped, scheme and host lower-cased) or a literal address the direct provider's network scope forbids is never requested; it is counted in `retrieval_skipped`. A host name that resolves to a forbidden address is an attempt: the direct provider refuses it before connecting and the item fails.
- **Readable.** A page counts as read when its item is `completed` or `partial` with no issue other than `resource_limit` or `unsupported_capability`, and either its text, static or rendered, reaches `auto_render_max_text_chars` (or has any text when the page holds no script), or a non-HTML original was returned. A render that shows only a placeholder or a banner is not read. An unreadable result stays in `retrieved` with its issues and the next result is tried.
- **Bounds.** At most `min(2 × max_sources, retrieval.max_batch_urls)` attempts; `max_sources` above `max_batch_urls` is reduced with an issue. Each attempt may take the remaining time divided by the pages still needed, so one slow page cannot spend the whole call; a cut attempt is `timed_out`. Downloads count against the call's allowance.
- **Output.** A page's text is cut to at most 16 000 characters; cut text carries an `offset` locator for the part kept and `retrieval.omitted`, never a `whole` locator. Pages share the output limit's text evenly. When the result still does not fit, results with no retrieved item are dropped from the end, then failed items, then read ones, releasing what each acquired, before the call's general output bound applies.
- **Status.** Fewer readable pages than `max_sources` make the call `partial` with one issue saying how many were read and why the walk stopped. A page read and then dropped to fit the output also makes it `partial`, with the dropping issue and no shortfall issue. A caller without `web_open` gets the discovery results, `partial`, and an `access_restricted` issue. `web_search.retrieve` in `capabilities_get` is `enabled`, `disabled` (the caller lacks `web_open`) or `unavailable` (no direct HTTP retrieval is configured).

### 32.2 Tests

Unit tests, `tests/unit/service/test_search_retrieval.py` (R-G17): order, fall-through, the attempt ceiling, skips and their counts, the duplicate key, a redirect onto an earlier page, a host resolving to a private address, the text threshold with and without scripts, a PDF original, a challenge, `cache_only`, a hung page, the download allowance, cancellation, determinism, and through the dispatcher: status and its one shortfall issue, a caller without `web_open`, `max_sources` reduced, output sharing and dropping order, artifacts released for dropped items, continuation pages, and an asynchronous operation. `tests/unit/service/test_capabilities.py` covers the capability entry.

Browser tests, `tests/integration/browser/test_search_retrieve_gates.py` (R-G17): the same pages read over REST and MCP, a script-built result rendered with `browser_render` and passed over without it, and a refused challenge falling through to the next result.

### 32.3 Commands and results

2026-12-12 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2), residential address.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow -q` on `087b268`, tree clean | Exit 0. ruff: all checks passed; mypy: no issues in 353 source files; pytest: 4 781 passed, 276 skipped, 930.19 s |
| `scripts/browser-gates.sh` on `087b268`, tree clean | Exit 0. Container: 763 passed, 1 skipped, 3 802 deselected, 1 224.76 s; no-browser-sandbox run: 1 passed, 1.22 s. Gate report [`RETRIEVAL-GATES-2026-12-12-partial-5.md`](evidence/RETRIEVAL-GATES-2026-12-12-partial-5.md), `git_commit` `087b268`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G16 PASS (41 / 0 / 0), R-G17 PASS (30 / 0 / 0), R-G18 PASS (109 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| A build whose readable rule ignored the text threshold, run against the browser tests | `test_script_shell_result_is_rendered_with_browser_render` failed; the other two passed |
| A review of the whole branch found four defects: dropping read pages to fit the output reported a false shortfall ("the results ran out"); cut text was labeled with a `whole` locator; a render counted as read with any text, against TC-013's threshold; and `web_search` was wired for retrieval only when direct HTTP was serving at startup, while `capabilities_get` reported it for any declared provider. Each was fixed test-first | — |
| `scripts/check.sh --run-slow -q` on `8dd4276`, tree clean | Exit 1: 4 786 passed, 276 skipped, 926.37 s; ruff and mypy clean. The one failure, `test_statuses_and_summary_agree`, was the acceptance summary's count after T-463 moved to `partial`; it was corrected in `de06947` and the test passes |
| `scripts/browser-gates.sh` on `de06947`, tree clean | Exit 0. Container: 768 passed, 1 skipped, 3 803 deselected, 1 225.21 s; no-browser-sandbox run: 1 passed, 1.33 s. Gate report [`RETRIEVAL-GATES-2026-12-12-partial-6.md`](evidence/RETRIEVAL-GATES-2026-12-12-partial-6.md), `git_commit` `de06947`: R-G03 PASS (22 / 0 / 0), R-G04 PASS (16 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G16 PASS (41 / 0 / 0), R-G17 PASS (35 / 0 / 0), R-G18 PASS (109 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| Live `web_search` over REST against the local browser image built from `e40cbbe` (`sha256:8a1a318726d9228b117f997b03fcab3dc14d57836250758f44d769ca8b93b606`), bundled SearXNG | `capabilities_get` reported `web_search.retrieve` `enabled`. "porsche 944 head bolt torque sequence", `max_sources: 3`, 3.3 s: three pages read over direct HTTP; two challenged forum and Q&A results failed `access_restricted` and the next results were read. "RFC 9309 robots exclusion protocol pdf", `max_sources: 5`, 13.2 s: the RFC's PDF returned as its original with the limitation stated; three long pages cut to an even 16 000-character share with `resource_limit`; one result `timed_out` and one challenged; the walk stopped at five readable pages. Both calls were `partial` only because the Brave engine refused the query for too many requests. No service errors were logged |

### 32.4 Limitations

- **A page that answers with no text and no issue is passed over silently.** Live, a Scribd result was `completed` on direct HTTP with no text and no issue: it was not counted as read and the next result was tried, but its item does not say why. Whether such a page is rendered is `web_open`'s auto-render decision.
- **Challenges follow the deployment's policy.** Under the default `refuse` a challenged result is an attempt that fails; CAPTCHA puzzles are never solved.
- **Pages are read one at a time.** A search that needs many attempts is bounded by its deadline.
- T-411, T-463 and T-485 stay `partial` until the whole retrieval milestone run.

## 33. Cleanup after the R08 packages: artifact access, search and traversal bounds, frames (Revision 30)

Requirements exercised: Revision 30 (Tool Contract revision 21, Documentation Checkpoint 029): TC-013, TC-018, TC-020, TC-061 and TC-062 as amended, and PC-067. Gates R-G04, R-G06, R-G16 and R-G17; acceptance rows are unchanged.

### 33.1 Behavior

- **Artifact access is required for retrieval.** `web_open`, `web_traverse` and search retrieval return content as artifacts, so a caller without `artifact_get` is refused: `web_open` with `access_restricted` before any fetch or cache read, `web_traverse` `failed` with one issue, and `web_search` with `retrieve` `partial` with the discovery results only. `capabilities_get` reports `web_search.retrieve` `disabled` for that caller.
- **Search and retrieve.** The walk stops with `budget` when a page's download charge is refused. A canceled search still fits its output limit. A read page whose text is under the threshold carries an `extraction_failed` issue saying so.
- **Traversal.** Text is shared in characters first, then the output room in UTF-8 bytes. Response streams are closed on every path. Link hosts are IDNA-encoded. `include_domains` entries must be host names (`invalid_request` naming `/include_domains/<i>` otherwise), and entries and link hosts are compared in IDNA form. What a walk holds is released when it ends in an error.
- **Frames.** The core caps a page's frames at 16, whatever the provider lists. Shown `object` and `embed` elements are named as not observed, with unread frames, when the page's text, headings, links or DOM is requested; a screenshot shows them and is not made partial. The DOM walk is iterative and bounded, and names any cut.
- **Spelling.** The repository uses US English. The wire value `cancelled`, external API names and vendored third-party text keep their spelling.

### 33.2 Tests

Unit: `tests/unit/service/test_web_open*.py`, `test_web_traverse*.py`, `test_search_retrieval.py`, `test_capabilities.py` (artifact access, R-G04, R-G16, R-G17); `tests/unit/service/test_traversal_scope.py` (IDNA entries); `tests/unit/service/test_browser_observation_rules.py` (frame cap). Browser: `tests/integration/browser/test_browser_observation.py` (`object` and `embed` named for text, not for a screenshot; a 20 000-level hidden subtree beside an open shadow root). Two R-G06 tests, `test_browser_navigation.py::test_a_page_that_moves_to_an_address_of_sixty_four_mebi_characters_fails_its_navigation` and `test_real_browser_sessions.py::test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page`, pinned a renderer crash; they now accept a crash or a hang, each with its own answer, and keep every Grenslan assertion.

### 33.3 Commands and results

2026-12-13 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2).

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow -q` on `d1e31a0`, tree clean | Exit 0: 4 805 passed, 278 skipped, 940 s |
| A review of the whole branch (`d66785e..d1e31a0`) | No critical findings. Two important ones, fixed test-first in `87c0db6`: an `include_domains` entry in a non-Latin script matched no link, and `object`/`embed` made a screenshot-only observation partial. The new browser test failed on the image built before the fix. Four minor findings are deferred |
| `scripts/check.sh -q` on the US English change (`463786f`) | Exit 0: 4 802 passed, 281 skipped, 931 s |
| `scripts/check.sh --run-slow -q` on `87c0db6`, run alongside the browser gates | Exit 1: 4 804 passed, 279 skipped, 938 s; ruff and mypy clean. Two bundled-SearXNG tests failed because SearXNG did not become healthy within 9 s while the browser image was building; both pass when run alone (2 passed, 13 s) |
| `scripts/browser-gates.sh` on `87c0db6`, tree clean | Exit 0. Container: 781 passed, 1 skipped, 1 185 s; no-browser-sandbox run: 1 passed. Gate report [`RETRIEVAL-GATES-2026-12-13-partial.md`](evidence/RETRIEVAL-GATES-2026-12-13-partial.md): R-G03 PASS (22 / 0 / 0), R-G04 PASS (19 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (78 / 0 / 0), R-G16 PASS (45 / 0 / 0), R-G17 PASS (41 / 0 / 0), R-G18 PASS (109 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| `pytest --run-slow --gate=R-G06` in `grenslan:browser-test` (built from `87c0db6`) under the gate confinement flags, with the two R-G06 tests updated | Exit 0: 163 passed, 7.4 min. Before the update both failed: the next navigation after the 64 Mi address and the 2 000-level page timed out at the deadline instead of crashing |

### 33.4 Findings and limitations

- **This Chromium stops answering past about 1 000 rendered nesting levels.** Observing such a page times out at its deadline, with or without shadow roots. The deep-walk test therefore uses a hidden subtree, which the browser never lays out.
- **A 64 Mi-character `pushState` address now hangs the renderer instead of crashing it.** Grenslan still refuses the address within a third of the deadline; the next navigation of that session times out at its deadline, and the browser stays connected.
- **Host names use Python's IDNA 2003 codec,** not the UTS #46 rules browsers use: `straße.de` becomes `strasse.de`. Network policy still applies.
- Deferred minor findings: see Archon "R08 cleanup review: deferred minors".

## 34. The browser automation client in the worker (Revision 31)

Requirements exercised: AD-437 (Revision 31, Documentation Checkpoint 030), which refines AD-399 and AD-403, with AD-400 enforcement unchanged in the service; T-523. Gates R-G06 and R-G15. This closes the limitation of §15.3, "Playwright's own channel carried page data into the service".

### 34.1 Behavior

- **Where the client runs.** Each browser worker runs a controller host (`python -m grenslan.browser.host`) inside its confinement. The host starts Playwright's browser server on a loopback port of its own, connects Playwright's client to it, opens a self-test page and listens on the port that `control.sock` relays to. The Playwright controller runs in the host. The service holds no Playwright object.
- **What stays in the service.** The egress proxy and its byte allowance (AD-400), the downloads directory and a backstop on its size, the renderer-sandbox check through the worker's `/proc`, and stopping the worker. Start-up ends only when the host's `hello` names this protocol's version; otherwise the worker fails closed.
- **The protocol** (`grenslan.browser.protocol`). Each frame is a 4-byte big-endian length and a JSON object of at most `MAX_FRAME_BYTES` (1 MiB), written as ASCII JSON, so a lone surrogate from a page is escaped rather than unencodable. A reply may span frames up to `MAX_REPLY_BYTES` (32 MiB). Staged output (screenshots, DOMs, downloads) crosses as base64 chunks of at most `CHUNK_BYTES` (765 KiB) and is staged through the call's own resources in the service. Dataclasses carry their class under the key `@type`.
- **What the service checks** (`grenslan.browser.remote.RemoteController`). Every reply is decoded strictly against the controller's declared result types and checked against the controller's bounds: addresses of at most `MAX_URL_CHARS`, navigation titles of at most `TITLE_CHARS`, observation titles of at most `STRING_CHARS`, at most `MAX_FRAMES` frames and `COLLECT_LIMIT` items per list. Each call waits for its reply until its deadline plus `REPLY_RESERVE_S` (5 s), or, without a context, the close bound plus that reserve. More than `MAX_FRAMES_PER_CALL` (4 096) frames other than chunks during one call is a violation. While a call may download, the downloads directory may hold at most the action's download limits plus 64 MiB. A frame the host may not send, a malformed, oversized or out-of-bound one, a missed reply bound, an exceeded backstop or the connection's end loses the worker: the engine stops it, `on_lost` fires once, and every call on it answers `interrupted` ("the browser session's browser was lost"). There is no fallback that runs the client in the service.

### 34.2 Tests

Unit: `tests/unit/browser/test_protocol.py` (frames, replies, the codec, a full observation round trip, lone surrogates, bounds), `test_host.py` (dispatch, staging, cancellation, deadlines, malformed service messages), `test_remote.py` (results, staging, refusals, egress queries, cancellation, hostile replies: an oversized header, an out-of-bound title, a reply to another call or a second reply, an unknown frame or query, a chunk of no stage, a malformed payload, a missed bound, a header then silence, a flood of frames, EOF, a cancel mid-stage, the downloads backstop), `test_engine.py` (`lose`), `test_worker_startup.py` (a missing or wrong `hello`).

Browser: most browser tests run through the confined host. Tests that need a `Browser` or the controller's page state use `HostedWorker` (`tests/support/browser_fixtures.py`), whose browser stays confined but whose controller host runs in the test process over a socket pair; their calls still cross the protocol. New: `tests/integration/browser/test_worker_boundary.py::test_a_page_pushing_huge_values_does_not_grow_the_service` (R-G06) and `::test_a_hostile_host_is_stopped_and_the_call_interrupted` (R-G15, with a confined stand-in host that answers a navigation with an oversized frame, or a 10 000-character title). The two 64 Mi-character R-G06 tests now run through the confined host and tell a crash from a hang by the next navigation's answer, since the service no longer sees the page's `crash` event.

### 34.3 Commands and results

2026-12-13 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2).

| Command | Result |
|---|---|
| The browser integration suite in `grenslan:browser-test` under the gate confinement flags, with the branch's source overlaid on the image's package, before the fixes below | 18 failed, 263 passed, 1 skipped. Causes: the codec's class key collided with `Locator.type`, so observations with locators were malformed and their workers lost; a reply carrying a lone surrogate could not be encoded and was never sent; an observation title over `TITLE_CHARS` was taken as out of bound; two harness faults. Fixed in `a1ebcc1`, with unit tests for each |
| The 18 tests again, then `test_worker_boundary.py` | All pass but two that write evidence, which the overlay run could not; both pass in the gate run below. The R-G06 boundary test printed: navigation `completed` with the title cut to 1 025 characters, observation `completed`, the 64 Mi-character address `failed`; largest frame received 9 055 bytes; peak RSS of the service process grew by 444 KiB |
| `scripts/browser-gates.sh` on `a1ebcc1`, tree clean, images rebuilt | Exit 0. Container: 788 passed, 1 skipped, 1 202 s; no-browser-sandbox run: 1 passed. Gate report [`RETRIEVAL-GATES-2026-12-13-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-13-partial-2.md): R-G03 PASS (22 / 0 / 0), R-G04 PASS (19 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (85 / 0 / 0), R-G16 PASS (45 / 0 / 0), R-G17 PASS (41 / 0 / 0), R-G18 PASS (109 / 0 / 0), R-G25 PASS (23 / 0 / 0) |
| `pytest --run-slow --gate=R-G06 --gate=R-G23 tests/integration/browser` in the rebuilt image under the gate confinement flags | Exit 0: 65 passed, 6.8 min |
| `scripts/check.sh --run-slow` on `a1ebcc1` | Exit 1: 4 870 passed, 282 skipped, 879 s; one registration test still read the controller's attributes in the service. Updated in `61c8367` to check the settings each host is sent; the file then passes (14 passed), and ruff and mypy are clean |
| A review of the whole branch (`c30f563..be0aa99`) | Two critical findings: the service's writes to a host had no bound, so a host that stopped reading hung its call; and the host set the egress allowance itself. Six important: some malformed frames (a non-integer id, deeply nested JSON) ended the reader without losing the worker; a violation found while staging lost it only at its bound; a `raise` reply naming no known exception was not a violation; stages outlived their call; most strings and lists of a result were unchecked. All fixed with unit tests (`tests/unit/browser/test_remote.py`): every write is bounded (a request by its call's bound, a cancel or a query's reply by `SEND_BOUND_S`, 5 s) and a lost connection is aborted; the service accepts one egress renewal per call, of exactly the action's page bytes plus its download limit; any error reading a frame loses the worker; a call's stages end with it, and a reply before its stage's end is a violation; every string and list of a result is checked. Minor findings are deferred (Archon "Controller-in-worker review: deferred minors") |
| The browser integration suite in `grenslan:browser-test`, source overlaid, with the fixes | 279 passed, 1 skipped, 2 failed: the two evidence-writing tests, which the overlay run cannot write; with the evidence folder mounted both pass (2 passed) |

### 34.4 Findings and limitations

- **Tests on `HostedWorker` do not exercise the confined host process itself.** Every other browser test and gate does, including the two new boundary tests.
- **The service no longer observes the renderer's `crash` event or the browser's connection directly.** A crashed page still answers `interrupted` through the controller in the host; a browser that disconnects ends the host, and the service sees the connection end.
- **The downloads backstop has a 64 MiB margin** past the action's download limits, because the host's own watch polls every 0.1 s and a fast download can pass a limit by what it writes between two polls. It guards against a host that stops enforcing the limit, not against that overshoot.
- **A reply is decoded whole, up to `MAX_REPLY_BYTES`,** so a hostile host can make one call's decoding transiently cost far more memory than the reply's bytes; it is deferred with the other minor findings.
- **The host process runs under the worker's data-segment limit** with the browser server; its own memory is bounded by that limit, not by a separate one.

## 35. Bounded execution: admission classes, shared retries, restart cleanup (R09)

Requirements exercised: AD-405, AD-410, AD-411, AD-412; T-436, T-442, T-443, T-444, T-445. Gates R-G20, R-G21 and R-G22, which `scripts/browser-gates.sh` now runs with the other browser gates.

### 35.1 Behavior

- **Heavy and light admission** (`grenslan.service.admission`). A call is light only when it searches, reads what the service holds or frees capacity (`web_search` without `retrieve`, `image_search`, `browser_session_close`, `artifact_get`, `artifact_release`, `capabilities_get`, the `operation_*` tools); every other tool, including one added later, is heavy. Heavy calls may hold at most `max_concurrent - reserved_light` of the global slots, so the rest stay free for searches and other light calls. Both admission paths, a synchronous call's slot and a queued asynchronous operation, mark the call. The optional `execution.reserved_light` defaults to a quarter of `max_concurrent`, at least 1 and at most `max_concurrent - 1`; a value that leaves heavy work no slot is a configuration error (`/execution/reserved_light`).
- **One retry budget per call** (AD-412). A call's `InvocationBudget` carries `max_retries` retries, which every request of the call shares: each item of a `web_open` batch, each child of a `web_search` with `retrieve`, and each reload of a render. A retry is taken from the budget only when an attempt has decided to retry, so an item still in flight does not hold a retry another item needs.
- **Cleanup after a service that died.** Each temporary directory (request staging, browser workers, the bundled SearXNG's state, the outbound CA bundle) is `<prefix>-<8–16 hex digits>`, with an owner record `<name>.owner` beside it naming the owning process: its pid, its PID namespace and the boot it ran in. The record is written before its directory. The first directory a process makes of a kind under a root removes that kind's directories whose owner is gone: a dead process in this namespace and boot, or any process of an earlier boot. A directory from another PID namespace in this boot is left alone, because its pid cannot be checked from here; this covers a root shared between containers. A removal that fails is logged and keeps its record, so a later sweep finishes it. The confinement launcher asks the kernel for a signal when its parent dies; once its parent has changed, it kills its process group, so a service that is killed no longer leaves a bundled SearXNG running. The kernel sends the same signal when only the thread that started the launcher exits; the launcher then keeps running.
- **Revocation** is unchanged: a revoked context's operations end, and their results are refused to everyone.

### 35.2 Tests

R-G20: `tests/unit/service/test_admission.py` (heavy work leaves the reserved slots to light work; a queued heavy operation waits for a heavy slot; the reserve's validation; which calls are heavy), `tests/unit/config/test_execution_config.py`, `tests/unit/retrieval/test_http_provider.py` (retries come from the shared budget; an attempt in flight does not hold the call's retry), `tests/unit/service/test_browser_render.py` (a render does not reload once its call's retries are spent), `tests/unit/service/test_async_retrieval.py` (web_open admitted as heavy work, synchronous and asynchronous; a batch shares one retry budget).

R-G21: `tests/unit/service/test_async_retrieval.py` (an asynchronous traversal completes; a canceled one keeps what it read; another caller is refused) and the `web_open` handler tests of a batch canceled or disconnected midway and of revocation.

R-G22: `tests/unit/test_temp_directories.py` (dead and live owners, other namespaces and earlier boots, a failed removal, a taken name), `tests/unit/workers/test_confine.py::test_a_launcher_whose_parent_dies_stops_its_whole_group`, a shutdown that ends an asynchronous `web_open` interrupted with what it had, the temporary-limit tests, and, now that downloads and interactions have landed, the download tests that discard partial downloads and keep one context's download from another, and an interrupted action reported as uncertain without replay.

### 35.3 Commands and results

2026-12-14 (UTC), host WSL2 (Linux 6.18.58.1, Python 3.15.2).

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` on `c1db9aa` | Exit 0: 4 907 passed, 287 skipped; five bundled-SearXNG tests skipped for a missing local SearXNG checkout pass with it (5 passed) |
| A review of the whole branch | No critical findings. Five important: a retry was reserved before it was needed and not returned on an exception; the cleanup sweep could remove a live directory of another PID namespace sharing the root; a failed removal was silent and dropped its record; the admission and retry wiring had no test; the committed gate report described the main branch. All fixed in `6bd560b` with tests that fail without the fix. Minor findings are deferred (Archon "R09 review: deferred minors") |
| `scripts/check.sh --run-slow` on `79f404a` | Exit 0: 4 918 passed, 282 skipped, 898 s |
| `scripts/browser-gates.sh` on `79f404a` | Exit 1: 852 passed, 1 failed. Two faults, both in tests and the new directory code: a test used the test process's parent as a live owner, which in the container is no process; and tests removed a worker's directory but not its record, so the worker's next start made a directory under another name and failed. Fixed in `9512c0a`: a directory named by its caller is refused, not renamed, when taken |
| `scripts/browser-gates.sh` on `9512c0a` | Exit 1: 854 passed, 1 skipped; every gate PASS but R-G22, NOT RUN for its open criteria T-424, T-439–440 and T-445, whose reasons predated downloads and interactions. The covering tests were marked R-G22 |
| `scripts/browser-gates.sh` on `bf87b5c`, tree clean, images rebuilt | Exit 1 only because R-G22 keeps T-436 open: container 854 passed, 1 skipped, 1 255 s; no-browser-sandbox run 1 passed. Gate report [`RETRIEVAL-GATES-2026-12-14-partial-2.md`](evidence/RETRIEVAL-GATES-2026-12-14-partial-2.md): R-G03 PASS (22 / 0 / 0), R-G04 PASS (19 / 0 / 0), R-G08 PASS (278 / 0 / 0), R-G09 PASS (56 / 0 / 0), R-G10 PASS (41 / 0 / 0), R-G14 PASS (76 / 0 / 0), R-G15 PASS (85 / 0 / 0), R-G16 PASS (45 / 0 / 0), R-G17 PASS (41 / 0 / 0), R-G18 PASS (109 / 0 / 0), R-G20 PASS (8 / 0 / 0), R-G21 PASS (14 / 0 / 0), R-G22 NOT RUN (52 / 0 / 0; every test passed, T-436 unverified), R-G25 PASS (23 / 0 / 0) |
| The deferred review findings, fixed in `fd0a5dc`: the first sweep runs in a worker thread; an unused retry goes back to the call; the launcher ignores a parent-death signal sent when only the thread that started it exits; tools not listed light are heavy | `scripts/check.sh --run-slow`: exit 0, 4 925 passed, 282 skipped. `scripts/browser-gates.sh`: the host run of the shutdown test failed when the shutdown came before its first item finished; the test now runs its batch one item at a time (`458b568`; 40 of 40 passed under load) |
| `scripts/browser-gates.sh` on `458b568`, tree clean, images rebuilt | Container 855 passed, 1 skipped; no-browser-sandbox run 1 passed. Gate report [`RETRIEVAL-GATES-2026-12-14-partial-3.md`](evidence/RETRIEVAL-GATES-2026-12-14-partial-3.md): every gate PASS but R-G22, NOT RUN (53 / 0 / 0) only for T-436 |

### 35.4 Findings and limitations

- **R-G20's "lightweight search progresses" is shown at admission level** and by the wiring tests of both admission paths, not by an end-to-end load test with real renders.
- **Two choices differ from the design.** The reserve is `execution.reserved_light`, beside `max_concurrent`, not a per-application admission limit. Cleanup uses owner records beside each directory rather than file locks or a pid in the directory's name: the pid made the bundled SearXNG's socket path longer than `AF_UNIX` allows.
- **T-436 stays partial**: configuration surviving container replacement is R10.

## 36. Integration, regression and handoff (R10)

Requirements exercised: every retrieval gate R-G01 to R-G25 (PRP-002 §7); T-436 by container replacement; T-385, T-386, T-450, T-481, T-482, T-484 and T-494–500 by independent consumers (R-G24). T-483, the SDK and CLI, belongs to PRP-006, as does T-385's SDK and CLI clause; ACCEPTANCE-STATUS.md records both. The handoff is [`RETRIEVAL-HANDOFF.md`](RETRIEVAL-HANDOFF.md).

### 36.1 Gate holds

Earlier gate runs left R-G06, R-G07, R-G11, R-G19, R-G22 and R-G24 NOT RUN through `[[R-Gnn.unverified]]` entries in `tests/retrieval-gates.toml`, written before the downloads, interactions, screenshots and `web_open` that later packages built. Each entry was checked against what is built now:

| Gate | Criteria | Outcome |
|---|---|---|
| R-G06 | T-394, T-420, T-424 | Closed. The existing stale-handle, screenshot, download and request-staging tests now carry the gate; a new test shows another application cannot read a screenshot artifact |
| R-G07 | T-394, T-420, T-421 | Closed. New tests: another session's element ID is stale to `browser_interact` and to `browser_screenshot` |
| R-G11 | T-420, T-424, T-432 | Closed. The request-staging tests (owner-only, removed on exit, unknown handles refused) carry the gate; new test: a confined worker cannot see another worker's downloads, a request's staged original or the artifact store |
| R-G19 | T-417, T-439–440, T-497–498 | Closed by the screenshot, download, `web_open` publication and delivery tests |
| R-G22 | T-436 | Closed by `docker/container-replacement-test.sh` (36.2) |
| R-G24 | T-385 (portion) and the rest | Closed by `tests/integration/browser/test_independent_retrieval.py` (36.3). T-483 and T-385's SDK and CLI clause belong to PRP-006 and are recorded in ACCEPTANCE-STATUS.md, not as holds, since a hold names only this milestone's scope |
| R-G23 | T-454, T-462 | Kept: the alternative-browser evaluation (R01.4) is deferred |
| R-G23 | T-460 | Kept: the browser redistribution review (G11) is open |

The R-G24 assertion that `browser_navigate` is never listed was out of date: it is listed when the configured browser provider declares navigation.

The first full run also found two stale pieces of evidence wiring, both fixed in `400e406`: three R-G06 negative tests had been renamed by the frames work (Revision 25), which the gate's holds had hidden, and the smoke test's socket check counted the owner records that restart cleanup (§35.1) writes beside SearXNG's runtime directory.

### 36.2 Container replacement

`docker/container-replacement-test.sh IMAGE` starts a container from the image with a throwaway CA, certificate and credential mounted read-only, a read-only root and the hardening of `docker/README.md`. It authenticates and records `capabilities_get`, writes a marker into the container's writable `/tmp`, then removes the container and starts a new one from the same image and mounts. The new container has a new ID and the same image, accepts the same credential, reports the same capabilities, refuses an unknown token with 401, and has no marker. A variant whose replacement configuration is invalid fails the script (4 checks fail), so the checks do not pass on a container that never started.

### 36.3 Independent consumers

`tests/integration/browser/test_independent_retrieval.py`, run in the browser image with the independent client (`tests/support/independent_client.py`, which imports only the standard library, httpx2 and the MCP SDK): an MCP and a REST consumer retrieve the same fixture page through `web_open` and receive the same evidence; the original is fetched with identical bytes over MCP `resources/read` and HTTPS, and another application gets not found on every path; a batch over `retrieval.max_batch_urls` is refused with nothing fetched; only implemented, configured and permitted tools are listed; a legacy-transport request and a client that does not trust the service's CA are refused with no request reaching the source; and ordinary research (search, then `web_open`) works with no browser provider.

### 36.4 Commands and results

2026-12-14 (UTC), host WSL2 (Linux 6.18.58.1, x86-64), Docker Engine 29.8.2, Python 3.15.2.

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` | Exit 0: 4 927 passed, 290 skipped |
| `docker/container-replacement-test.sh grenslan:dev` | All checks passed; the invalid-configuration variant exits 1 |
| `scripts/browser-gates.sh` on `a437890` | Exit 1: R-G01 FAIL (the smoke test's socket check) and R-G06 FAIL (three renamed tests), every other gate PASS but R-G23. Fixed in `400e406` |
| `scripts/browser-gates.sh` on `400e406`, tree clean, images rebuilt | Exit 1 only for R-G23: container 1 153 passed, 1 skipped, 1 881 s; no-browser-sandbox run 1 passed. Gate report [`RETRIEVAL-GATES-2026-12-14.md`](evidence/RETRIEVAL-GATES-2026-12-14.md): every gate PASS but R-G23, NOT RUN for T-454, T-460 and T-462; "Milestone gate demonstrated: no". R-G01's foundation run [`FOUNDATION-GATES-2026-12-14.md`](evidence/FOUNDATION-GATES-2026-12-14.md): all 20 gates PASS, demonstrated |
| After the run, for the staging scope of T-424 and T-432: the request-staging unit tests marked R-G06 and R-G11, and the isolation probe extended with a staged original | `uv run --locked pytest tests/unit/retrieval/test_staging.py`: 14 passed; the extended probe in the browser image: 1 passed. The gate report predates this change; it records R-G06 and R-G11 without these tests |

### 36.5 Findings and limitations

- **The milestone gate is not demonstrated**, for R-G23 alone: R01.4 (Archon 39f0021d) and G11 are open by the maintainer's decision of 2026-12-13.
- **The release image contains no browser** while G11 is open. Browser rendering and the browser session tools work only in the local browser image, which may not be published.
- **Licensing:** the runtime packages of `uv export --no-dev` match DEPENDENCIES.md apart from two that install only on Emscripten and Windows; the release image build checks the committed notices. The browser image's records already mark it not for redistribution.
- **Validated on one host:** WSL2, x86-64. arm64, rootless Docker and AppArmor hosts are untested.
- Earlier limitations stand: render readiness, the engine's own user agent only, process-local origin holds, R-G20 at admission level (§35.4), live challenge markers for some vendors only (§26).

## 37. Alternative browsers: evaluation (R01.4)

Requirements exercised: AD-375 (approved alternative browsers, identity profiles), PRP-002 §4 (Alternatives) and §10 (Clearcote's open build and Brave Origin, browser identity), toward T-454 and T-462. This section records the evaluation only. No browser is selectable by an operator yet, and no gate or acceptance-status row changes here.

| Item | Value |
|---|---|
| Branch | `r01-4`, from `main` at `3cce420` |
| Host | As §1.1: WSL2 x86-64, Docker Engine 29.8.2 |
| Image | `grenslan:browser-alt` (`sha256:5566cac2a0f5…`), the browser test image built with `INSTALL_CLEARCOTE=1` and `INSTALL_BRAVE_ORIGIN=1` (`docker/README.md`, "Local browser image"); never published |
| Reference | Playwright 1.65.2 with Chrome Headless Shell 159.0.8154.6, as §5.2 |
| Clearcote | Open build v0.1.0-pre.25, Chromium 151.0.7922.108, Linux x64. Archive `clearcote-151.0.7922.108-linux-x64.tar.xz`, SHA-256 `6c06f957…4c541cd`; executable `chrome`, SHA-256 `6261bae4…c546cc`. Both are listed in the release's `SHA256SUMS.txt`, whose GPG signature verified against the project's pinned key `CA96 F185 F96A 693A EDB3 AC1F CB00 D851 B7A8 6B0F`. v0.1.0-pre.26 republishes the same x64 bytes |
| Brave Origin | `brave-origin` 1.101.63 (Chromium 159.0.8154.59) from Brave's apt repository. Keyring SHA-256 `c85e85aa…394788`; package SHA-256 `c4bafb42…f9f648` from the signed index; executable `/opt/brave.com/brave-origin/brave`, SHA-256 `bff6bde2…187f1c` |
| Worker | The shipped confined worker (§7.5, §34) with the shipped `docker/seccomp.json`. Only the executable changes, through the worker's internal `executable` setting (`3cce420..9a52f06`); Clearcote's personas use its internal `extra_arguments`, which accepts only Clearcote's persona switches in the `--name=value` form (`--fingerprint`, `--fingerprint-<property>`, `--timezone`, `--accept-lang`) and refuses every other argument, including `--fingerprint-tls-profile`, which may change the key exchanges the browser offers |
| Commands | `scripts/alternative-browsers.sh` (all tests marked `alternative`, then the fail-closed test under the `no-browser-sandbox` profile). Observations are written to `evidence/browser/alternatives/results.jsonl` |
| Result | 32 passed (23 in `test_alternative_browsers.py`, 9 in `test_clearcote_personas.py`), 3 skipped (fail-closed tests outside their variant), 2 expected failures; variant run 3 passed |

### 37.1 Results

Each check runs against the reference shell as a control and against each alternative, in the labs of `test_browser_egress.py` (fixture servers in a private network namespace and a forbidden sentinel that must never be contacted).

| Check (`test_alternative_browsers.py`) | Reference | Clearcote | Brave Origin |
|---|---|---|---|
| Starts with every renderer sandboxed: more seccomp filters and a deeper PID namespace than the browser process, no `--no-sandbox` | pass (2 renderers) | pass (5) | pass (4) |
| Fails closed under the profile without the sandbox's rules, leaving no browser and no directory | pass ("No usable sandbox!") | pass (aborts at the SUID sandbox helper) | pass (aborts at the SUID sandbox helper) |
| First run starts within a 20 s start-up deadline and stops clean | pass (1.2 s) | pass (1.5 s) | pass (1.5 s) |
| Playwright drives a page: navigate, run script, screenshot at the viewport size, type and click, download with the exact bytes | pass | pass | pass |
| Every channel to a forbidden host (iframe, image, stylesheet, script, prefetch, `fetch`, XHR, `wss://`) refused by the proxy before any lookup; sentinel untouched | pass | pass | pass |
| Startup and 60 s idle with no page: every request the browser makes on its own | none | none | none |
| Install directory mounted read-only in the private root | pass | pass | pass |
| The browser's own identity passes the profile checks (`user_agent_problem`, `identity_problem`) unchanged | pass | pass | **fail** |
| A profile user agent `Chrome/<major>.0.0.0` passes both checks in a context using it | **fail** | pass | pass |

A separate test replaces the browser with a stub that never becomes ready, as a browser waiting at a first-run prompt would: the worker fails at its start-up deadline and leaves no process or directory (`test_a_browser_that_never_becomes_ready_fails_at_the_startup_deadline`).

Findings:
- **Playwright compatibility.** Playwright 1.65.2, built for Chromium 159, drives Clearcote's Chromium 151 through every check here. This shows these operations, not the whole protocol: other browser tools were not run against Clearcote.
- **No background traffic.** Neither alternative made a single request of its own during start-up and 60 s of idling. Brave Origin's package also installs a daily cron job for its repository; nothing in the container runs cron.
- **Brave Origin's identity.** Headless, Brave reports `HeadlessChrome/159.0.0.0` in its user agent but `Brave`, not `HeadlessChrome`, among its `userAgentData` brands, so a page sees a contradiction and the provider's probe would reject its engine-only profile. A profile that sets the user agent to `Chrome/159.0.0.0` is consistent: the brands then carry `Brave` and `Chromium` 159 and no headless brand. The reference shell is the reverse: only its own `HeadlessChrome` user agent is consistent, since its brands always carry `HeadlessChrome`.
- **Clearcote's identity.** With no persona, Clearcote reports `Chrome/151.0.0.0` (not `HeadlessChrome`) and the brands `Chromium` and `Not=A?Brand`, and passes both checks.
- **Terms.** Brave Origin started headless with no acceptance step, so the free-on-Linux terms need no switch or preference in the worker.
- **Fail-closed path.** Without the user-namespace rules, both alternatives fall back to Chromium's SUID sandbox helper (`chrome-sandbox`), find it unusable (Brave's is setuid root, but `no-new-privileges` stops it; Clearcote's is not setuid) and abort rather than run unsandboxed.

### 37.2 Clearcote personas

`test_clearcote_personas.py` launches Clearcote with persona switches as extra launch arguments: `--fingerprint=<seed>`, `--fingerprint-platform`, `--timezone` and `--accept-lang`. The open build's executable contains these and about 30 more (`--fingerprint-brand`, `--fingerprint-hardware-concurrency`, `--fingerprint-screen-width`, `--fingerprint-gpu-vendor`, `--fingerprint-tls-profile` and others), so the persona layer is not limited to the paid build. For each persona a page and a dedicated worker it starts each read the user agent, `navigator.platform`, `userAgentData` (brands, mobile, and the high-entropy platform, platform version, architecture, bitness and full version list), languages, `hardwareConcurrency`, `deviceMemory`, the time zone and its offset; the page also reads the screen and device pixel ratio.

| Persona | User agent platform | `navigator.platform` | `userAgentData.platform` (version, architecture) | Other | Consistent |
|---|---|---|---|---|---|
| seed 1001 | X11; Linux x86_64 | Linux x86_64 | Linux (—, x86) | 20 cores, 32 GB, 1680×1050 | yes |
| seed 2002 | X11; Linux x86_64 | Linux x86_64 | Linux (—, x86) | 4 cores, 4 GB, 1920×1080 | yes |
| seed 1001, Windows | Windows NT 10.0; Win64; x64 | Win32 | Windows (15.0.0, x86) | as seed 1001 | yes |
| seed 1001, macOS | Macintosh; Intel Mac OS X 10_15_7 | MacIntel | macOS (15.4.1, arm) | as seed 1001 | yes |
| seed 1001, Windows, `America/New_York`, `de-DE` | Windows NT 10.0; Win64; x64 | Win32 | Windows (15.0.0, x86) | time zone and offset (300) and languages `["de-DE"]` follow the switches | yes |

- Page and worker agreed on every value for every persona, and every surface named the claimed platform. The macOS persona reports an Intel user agent with an `arm` architecture, which is what Chrome on Apple silicon reports.
- The same seed gave identical values in two pages of one launch and in a second launch. Seeds 1001 and 2002 differed in cores, memory, screen and full version list, so the seed selects a persona.
- **Versions.** Every persona keeps the engine's major version (151) in the user agent and brands, but the full version list may name another patch of it: seed 1001 reports `151.0.7922.77` while the engine is `151.0.7922.108`. A persona identity check therefore cannot require the engine's exact version.
- Under the Windows persona the renderers stayed sandboxed and a forbidden `fetch` was refused (`Failed to fetch`).
- Not covered: canvas, WebGL, WebGPU, font and text-metric coherence. Clearcote's own coherence gate (`docs/STEALTH-COHERENCE.md` in its repository) checks those; this evaluation did not repeat it. The persona switches appear in the browser's command line, which any process in the service's container may read; a seed is an identity choice, not a secret.

### 37.3 Licenses

| Browser | License | Redistribution |
|---|---|---|
| Clearcote open build | Clearcote's code BSD-3-Clause (its repository `LICENSE` and `CREDITS.md`: Chromium and ungoogled-chromium BSD-3-Clause, fingerprint-chromium BSD-3-Clause) | Permitted by the license, but the Linux archive contains no license or third-party notice file, so redistributing it would need the notices supplied separately. An input to G11; nothing is distributed now |
| Brave Origin | Brave's code MPL-2.0 (`/opt/brave.com/brave-origin/LICENSE`), with Chromium's notices in the browser; Origin is free on Linux under Brave's terms | Not distributed: PRP-002 §10 makes Brave Origin operator-installed, never bundled |

### 37.4 Verdict

- **Clearcote's open build passes** every check here, with and without personas; driven through the provider's controller its pages cannot be acted on (§38). Its personas are internally consistent on every surface probed, stable per seed and leave the sandbox and egress unchanged.
- **Brave Origin passes** every check except its own headless identity. It is usable only with a profile whose user agent is `Chrome/<major>.0.0.0`, which the existing checks already accept.
- When this evaluation was made, personas could not be configured through a browser profile (Provider Contract PC-028 profiles had no persona field), and the identity checks rejected any identity other than Linux x86-64 at the engine's version. The maintainer approved persona profiles on 2026-12-14 as Revision 32 (Provider Contract revision 19, T-524); §38 records them through the provider.

## 38. Alternative browsers through the registered provider (R01.4)

Revision 32 (Provider Contract revision 19, approved 2026-12-14) lets an operator select an installed Chromium-family executable for the `browser` implementation and declare that it applies personas. The settings are in SERVICE-CONFIGURATION §7c-1a.

| Part | Behavior |
|---|---|
| `adapter_settings` | `executable_path` (absolute) and `executable_sha256` (64 lower-case hex), required together; `personas` (default false, needs `executable_path`). Any other key is refused at load. |
| Pin | `grenslan.browser.executable.PinnedExecutable`: the path is resolved (a link pins its target), must be an executable regular file, and is hashed when the provider is created; a mismatch is a registration error at `/adapter_settings/executable_sha256` naming neither hash. Before each worker launch the file's device, inode, size, modification and change times are compared with the hashed file's, and the file is hashed again only when they changed; a changed file refuses the launch with `provider_unavailable` and makes the provider's health `unavailable`. The identity and the hash are read through one open file, and a file that failed is not hashed again until it changes. The check precedes the browser's start by its path, so a file replaced in between is not excluded; only the executable is pinned, not the rest of its installation. |
| Personas | A profile's `persona` (seed 1–2147483647, platform `windows`, `macos` or `linux`) becomes the engine switches `--fingerprint`, `--fingerprint-platform`, and, from the profile's `timezone` and `locale`, `--timezone` and `--accept-lang`; the browser context then sets no locale or time zone. Each session launches its own worker with its profile's switches. A persona profile that sets `user_agent`, `screen` or `device_scale_factor`, or is allowed on a provider without `personas: true`, is refused at load. |
| Probe | Profiles are checked in the default profile's worker when they launch like it, and each other persona in a worker of its own, stopped once checked. A persona profile passes when the user agent and client hints name its platform at the engine's major version without a headless brand, the first language and the time zone are the profile's, and a dedicated worker the identity page starts reports the same values as the page. |

Tests through the built-in registry, in the lab of `test_browser_provider` (`tests/integration/browser/test_registered_alternatives.py`, gate R-G23):

| Test | Clearcote 151 | Brave Origin 1.101.63 | Reference |
|---|---|---|---|
| `test_a_registered_alternative_starts_sandboxed`: probe ready; the session's browser process runs the configured executable; renderers sandboxed | pass | pass | (R-G23 reference test) |
| `test_a_registered_alternative_cannot_reach_a_forbidden_destination` | pass | pass | (R-G23 reference test) |
| `test_a_registered_alternative_drives_a_page`: navigate, observe, click, screenshot (1280×800 PNG), a download kept with its bytes | **not run: see below** | pass | pass |
| `test_a_registered_clearcote_persona_presents_its_persona`: a Windows persona (seed 1001, `America/New_York`, `de-DE`) beside a plain profile; probe ready; the persona session's requests carry a Windows user agent and `de-DE`, the plain one's a Linux user agent and `en-US` | pass | — | — |
| `test_a_registered_alternative_with_a_wrong_pin_is_not_created` | pass | pass | — |

Brave Origin's profiles set `Chrome/<major>.0.0.0` as their user agent, the major read from a worker started for its executable (§37.1).

**Finding: Clearcote's pages cannot be acted on through the controller.** In `browser_interact`'s path, a trusted click (`Input.dispatchMouseEvent` on the controller's CDP session, after the observation and the action's change probe are installed) left Clearcote's page renderer unresponsive in 14 of 15 diagnostic runs, with and without download staging: the event's acknowledgement never came, and the page then answered no `evaluate`, screenshot or title until the session was lost at the reply deadline. The page answered script immediately before the click. The same mouse events sent on a fresh CDP session, Playwright's own mouse and `page.click` in a plain worker never hung (13 of 13 runs), with and without the controller's request routing, WebSocket routing or shared-worker auto-attach; a larger data budget made no difference. The reference shell and Brave Origin never hung. The cause, in Clearcote or in its interaction with the controller's observation and probe, is not found. Until it is, Clearcote is usable for navigation, observation, screenshots and rendering, with personas, but not for `browser_interact`; it is left out of the drive test, and T-454 rests on Brave Origin. Revision 33 (Provider Contract revision 20, PC-026) lets the operator declare this with `adapter_settings.interact: false`: the instance then does not declare `browser.interact`, and the service refuses `browser_interact` on its sessions as `unsupported_capability` without calling the provider (`test_a_session_whose_browser_does_not_declare_interaction_refuses_it`, `test_an_executable_declared_unable_to_interact_does_not_declare_interaction`). The R-G23 tests configure Clearcote that way and check that it declares no interaction.

Commands: `scripts/alternative-browsers.sh -k registered` (9 passed with Clearcote left out of the drive test). `scripts/browser-gates.sh` on 2026-12-14 (`evidence/RETRIEVAL-GATES-2026-12-14-2.md`, `evidence/FOUNDATION-GATES-2026-12-14-2.md`): the container run 1,200 passed and 1 skipped, the fail-closed variant passed; R-G01 to R-G25 except R-G23 PASS, and R-G23's 14 tests pass with the gate NOT RUN on T-460 (G11) alone; F-G01 to F-G20 PASS.


## 39. Browser redistribution: Debian's headless shell in the release image (G11)

The redistribution review (gaps G10 and G11, §5.2 and §5.8) is settled by bundling Debian's `chromium-headless-shell` in the release image recipe instead of Chrome for Testing. Maintainer decisions on 2026-12-14:
- **Debian's build, not Chrome for Testing.** Google describes Chrome for Testing as "created purely for browser automation and testing purposes" and to be used only with trustworthy content, without auto-update, and publishes no license or redistribution terms for its binaries beyond the bundled license file. Debian's package is built from Chromium's source under Debian's free-software guidelines, security-supported, and comes with its source and copyright files.
- **Codecs.** Debian's Chromium plays H.264 and AAC (as Chrome for Testing does). The codec patent exposure is accepted.
- **Recipe, not image.** Grenslan distributes the recipe (`docker/Dockerfile`), not a built image. Whoever builds and publishes an image conveys the Debian packages and carries their source obligation, which `packaging/debian/` lets them meet. The browser test image stays local.

No decision, contract or acceptance criterion changes: PC-026 and the browser manifest already name the executable by path and hash.

| Part | Behavior |
|---|---|
| Browser | Debian trixie-security `chromium-headless-shell` 156.0.8078.149-1~deb13u1; the worker launches `/usr/lib/chromium/chromium-headless-shell` by path (the `/usr/bin` file is a shell wrapper). Its resources are beside it in `/usr/lib/chromium/`, inside the `/usr` the worker binds read-only |
| Manifest | `src/grenslan/browser/browser.manifest.json` pins that path and SHA-256 `0439941c32889526ea77360a5c9bce63ab008bf13244aed5fb0c775d373b7ef4`; the registry refuses the provider on a mismatch, and `WorkerSettings` launches it when no alternative executable is configured (`test_browser_manifest.py`, `test_without_a_configured_executable_the_manifest_s_is_launched`) |
| Packages | 104 Debian packages added to the base image (Chromium's runtime libraries, `libatomic1` for Playwright's Node.js and `libnss3-tools` for the worker's trust store), each at its exact version in `packaging/debian/packages.lock`; none of the base image's packages change |
| Build checks | `check-packages.sh` fails the build when the installed set differs from the lock or a package lacks `/usr/share/doc/<package>/copyright`; the executable's SHA-256 is checked against the manifest; `notices.py check` covers Playwright, its bundled Node.js and greenlet |
| Source | `packaging/debian/sources.lock` pins the 75 source packages' `.dsc` files and every file they list (250 files) at snapshot.debian.org; `fetch-sources.sh` downloaded and verified all of them on 2026-12-14 (1.2 GB) |
| Not used | Chrome for Testing, Playwright's FFmpeg build and `playwright install`; Playwright's browsers directory is empty and read-only, and `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1` is set |

Tests (gate R-G23 unless noted): `tests/unit/packaging/test_debian_locks.py` (the lock pins the shell, every locked package's source is locked, the Dockerfile installs the locked version; refusals for a changed version, a missing copyright file and a source file failing its hash), `tests/unit/browser/test_browser_manifest.py`, and in F-G19 `test_an_elf_executable_makes_a_wheel_compiled` and `test_license_files_inside_a_wheel_s_package_are_copied`.

**Chromium 156 compared with Chrome for Testing 159.** A spike (2026-12-14) ran the browser gates with Debian's executable in place of Chrome for Testing: 1,190 passed and 2 failed. One failure was the spike image's code predating Revision 33. The other was the shadow-root test's 2,000-level page, which Chromium 156 loads in 0.12 s and observes `partial` with the shadow-root check undetermined, as it does the shallower pages; Chrome for Testing 159 crashed or hung on it. `test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` accepts the three outcomes, each bounded by the deadline. No other behavior differed, and the Playwright 1.65.2 pin is unchanged.

**Fixes found by the gate runs.** The first full run, on `f73741e`, failed one R-G15 test: without the sandbox rules Debian's shell refuses to start as required, but it logs "No usable sandbox!" at ERROR level where Chrome for Testing logs it as FATAL, and `launch_server.js` reported only FATAL lines. It now reports the browser's FATAL lines, then its ERROR lines, at most four (`test_a_launch_failure_reports_the_browsers_error_lines_after_its_fatal_ones`). A test image built with only Clearcote lacked four libraries Clearcote's build links and Debian's shell does not pull in; `docker/Dockerfile.browser-test` installs them with Clearcote, whose alternative tests then passed alone (21 passed, 1 skipped, the variant-only test). `fetch-sources.sh` now removes a stale file before fetching it again, verifies a download before moving it into place and removes an earlier `SHA256SUMS` at the start (`test_fetch_sources_leaves_nothing_unverified_when_a_refetch_fails`); `check-packages.sh` also names a base package the install removed (`test_check_packages_names_a_base_package_the_install_removed`). Two later runs were not kept: one met DNS timeouts reaching Docker Hub and Wikipedia, and one ran while the host was loaded by unrelated work, where bundled SearXNG missed its 9-second health deadline in F-G06 and the container smoke test in F-G01; both pass alone.

**Gate run.** `scripts/browser-gates.sh` on 2026-12-15 (UTC), at `1115318` with a clean tree: the browser gates in `grenslan:browser-test` (`sha256:c33edca9c128b193edd55a6dd88a2539932806b81f03f8049b81d47dfe4c195c`) with no network and the shipped seccomp profile, 1,205 passed and 1 skipped (the variant-only test); the no-browser-sandbox run, 1 passed. [`RETRIEVAL-GATES-2026-12-15.md`](evidence/RETRIEVAL-GATES-2026-12-15.md): all 25 retrieval gates PASS, R-G23 with 30 tests and no unverified entry, R-G22 with its container replacement check; **Milestone gate demonstrated: yes.** R-G01's foundation rerun, [`FOUNDATION-GATES-2026-12-15.md`](evidence/FOUNDATION-GATES-2026-12-15.md): all 20 foundation gates PASS, including the container smoke test, certificate replacement and offline installation. `scripts/check.sh -q -p no:randomly` on the same tree: 5,054 passed, 321 skipped.

**Updating.** Debian replaces a security archive's packages when it publishes an update, so a rebuild fails once the pinned version or any locked dependency is superseded. Updating means changing the version in `docker/Dockerfile` and the hash in the manifest, regenerating both locks with `packaging/debian/lock.py`, and rerunning the browser gates.

## 40. Acceptance recheck against the demonstrated milestone

`RETRIEVAL-GATES-2026-12-15.md` (§39) is the first run that demonstrates the retrieval milestone, so every `ACCEPTANCE-STATUS.md` row was rechecked against it on 2026-12-15. Before it, 52 rows named the undemonstrated milestone as a remaining condition, and T-462 and T-524 waited on it as well. The rule applied, recorded in `ACCEPTANCE-STATUS.md`: a criterion PRP-000 §5 assigns to PRP-001 or PRP-002 is marked verified when the passing gates show its full scope; one assigned to a later milestone stays partial until that milestone shows its full scope. T-523 and T-524, added after the table, are gated only by PRP-002's gates.

| Outcome | Criteria |
|---|---|
| Verified (14) | T-392, T-393, T-394, T-395, T-396, T-424, T-427, T-443, T-444, T-462, T-484, T-485, T-523, T-524 |
| Partial, full evidence owned by a later milestone (19) | PRP-003: T-411. PRP-005: T-399, T-412, T-413, T-417, T-421, T-437, T-439, T-440, T-487, T-508 to T-513. PRP-006: T-420, T-436, T-445 |
| Partial for gaps of their own (21) | T-386, T-397, T-398, T-423, T-425, T-426, T-438, T-446, T-450, T-472, T-481, T-482, T-494, T-495, T-497, T-498, T-499, T-500, T-514, T-521, T-522: the milestone clause is removed and each row's own remaining work stands |

Three verified rows needed their evidence brought up to date. T-393 cites the Brave Origin session that keeps its configured profile while the egress proxy refuses a private address (R-G23); its note that alternative engines were deferred predated R01.4. T-427 cites `test_a_service_worker_cannot_register_even_past_the_page_s_own_register` (R-G08) for service workers, which its note said no test showed. T-394's shadow-root and frame suite, once run outside the gates, runs under R-G06. T-454 stays partial while Clearcote's pages cannot be acted on.

Counts: 30 verified, 86 partial, 25 unverified, of 141 (from 16, 100 and 25).

