# Grenslan Retrieval Technical Preflight

| Attribute | Value |
|---|---|
| Date | 2026-11-29 (UTC) |
| Scope | PRP-002 §5 R01: foundation checkpoint (gate R-G01) and the shared controlled test fixtures |
| Architecture | v0.1, Revision 12, Checkpoint 011 |
| PRP-002 | Adopted by the maintainer, 2026-11-28 (§10) |
| Preflight status | In progress. Complete: foundation checkpoint (§1; evidence of record in §1.5) and controlled fixtures (§2). Open: direct HTTP(S) acquisition, browser runtime (pin, sandbox, seccomp, AppArmor profile, egress) and alternative browser evaluation, which later sections will record |
| Runtime acceptance | Unchanged: 12 verified, 58 partial (foundation portion), 50 unverified, of 120 ([`ACCEPTANCE-STATUS.md`](ACCEPTANCE-STATUS.md)). Preflight evidence does not establish runtime T compliance (PRP-002 §7.1) |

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

PRP-002 §7 requires probing real network targets with instrumented sentinels: a rejected API call without observed traffic is not enough. These fixtures are shared by the retrieval preflight and the later work packages. All of them listen on loopback only and use test-only certificates.

### 2.1 Gate tooling

| Change | Where | Tests |
|---|---|---|
| Gate IDs for both milestones: `F-G01`–`F-G20` (PRP-001 §8) and `R-G01`–`R-G24` (PRP-002 §7). Markers with any other ID fail collection | `tests/support/gate_ids.py`, `tests/conftest.py` | `tests/unit/test_gate_markers.py` |
| Retrieval manifest. Titles and T references are copied from the PRP-002 §7 table, and R-G01 runs the full foundation gate run | `tests/retrieval-gates.toml` | `tests/unit/test_gate_evidence.py` |
| `--milestone foundation\|retrieval`, and `--require-demonstrated` (exit 1 unless every selected gate passed) | `scripts/gate_evidence.py`, `scripts/gate-evidence.sh` | `tests/unit/test_gate_evidence.py` |
| No overwrite: a report name in use gets the next free `-2`, `-3`, ... suffix, and the report is created exclusively, so a concurrent run cannot replace it. A portion that runs a nested gate run records the nested report's path | `scripts/gate_evidence.py` (`report_path`, `write_report`) | `test_report_path_never_reuses_an_existing_name`, `test_cli_writes_a_new_report_beside_an_existing_one`, `test_report_is_never_overwritten_even_if_the_name_appears_late`, `test_portion_detail_names_the_report_a_nested_run_wrote` |
| Retrieval gates: a gate with no evidence yet is NOT RUN; a gate with tests but no listed negative assertion fails; no cited evidence | `scripts/gate_evidence.py` | `test_empty_retrieval_gate_is_not_run`, `test_retrieval_gate_with_tests_but_no_negative_fails`, `test_retrieval_milestone_allows_no_cited_portion` |

The foundation report's wording is unchanged. A rendering of all twenty foundation gates was compared byte for byte before and after the change, and `test_foundation_report_keeps_its_wording` asserts the wording.

### 2.2 Network fixtures

| Fixture | Purpose | Tests | Result on this host |
|---|---|---|---|
| `network_fixtures.sentinel()` | Records every TCP connection (and optionally UDP datagram) on chosen loopback addresses, with the first 64 bytes. `assert_untouched()` probes each listener first, and fails if a listener is dead or hit an accept or receive error, so a lost contact cannot pass. Non-loopback addresses are refused | `tests/unit/support/test_network_fixtures.py` | 9 passed, including `::1`. The host has IPv6 loopback; without it the `::1` cases skip as BLOCKED. 5 consecutive runs were stable |
| `tls_fixtures.make_tls_material(...)` variants | Several DNS and IP names, plus expired, not yet valid and self-signed certificates. `make_unrelated_ca()` provides an untrusted issuer | `tests/unit/support/test_tls_variants.py` | 8 passed. The refusals carry OpenSSL verify codes 10 (expired), 9 (not yet valid), 18 (self-signed), 62 (hostname mismatch) and 20 (unknown issuer) |
| `outbound_fixtures.SequencedResolver` | Scripted DNS answers per name, one per lookup (the last repeats), with every lookup recorded. Used for DNS change and rebinding | `tests/unit/support/test_outbound_fixtures.py` | Passed |
| `outbound_fixtures.add_redirect`, `add_redirect_chain` | 301/302/303/307/308 redirects, chains, loops and `Location` values served exactly as given, including malformed ones | `tests/unit/support/test_outbound_fixtures.py` | Passed |
| `outbound_fixtures.plain_fixture_server()` | Plaintext HTTP origin for operator-authorized HTTP-only sources (AD-428) and downgrade tests | `tests/unit/support/test_outbound_fixtures.py` | Passed |

There are no scripted browser pages yet. They will be added with the browser runtime.

## 3. Open items carried into retrieval

- **Ubuntu 23.10+ AppArmor.** The maintainer decided on 2026-11-29 to ship and require an explicit `grenslan` AppArmor profile (docker-default plus `abi <abi/4.0>,` and `userns,`; `mqueue,` only if tests show it is used). No host with AppArmor is available: the reference host and the maintainer's laptop both run stock WSL2 kernels without AppArmor. The profile's AppArmor-dependent behaviour therefore remains unverified, and the release documentation must say so. Seccomp and the Chromium sandbox can be tested on the reference host.
- **Untested hosts:** arm64, rootless Docker, and Windows and macOS Docker (FOUNDATION-HANDOFF §6).
- **Retrieval gates R-G02 to R-G24** have no evidence yet and are reported NOT RUN.
