# Grenslan v0.1 · PRP-006 Reference distribution and conformance

**Status:** Draft for maintainer review.  
**Baseline:** Architecture Revision 19, Documentation Checkpoint 018.

## 1. Objective and scope

Deliver the v0.1 reference distribution, secure interfaces, Python SDK and CLI, operator documentation and reproducible cross-platform acceptance. Validate integration with representative independent clients, including QOR as an early consumer and at least one consumer without RDF Industries product dependencies.

## 2. Authority and prerequisites

Require all prior milestone gates and handoffs before release acceptance. Use the complete active Architecture, Decision Register, Tool and Provider Contracts, canonical schemas and acceptance ledger. Primary decisions include AD-365–369 and AD-396–433 plus subsequent active amendments. Pin runtime, TLS, MCP protocol/SDK and distribution dependencies after compatibility validation. Reconcile every active criterion added since the Master PRP was first drafted.

## 3. Implementation sequence

1. **I01 · Operator distribution.** Complete the nonprivileged Linux Docker reference image with supervised bundled SearXNG, support for an authorized external SearXNG and protected configuration. Exercise installation, updates, rollback, certificate replacement and recovery. Expose only configured consumer ingress. Document connected, restricted, internal-only and offline processing profiles and dependency provisioning.
2. **I02 · Client interfaces.** Implement SDK and CLI as authorized service clients using canonical contracts. Cover identity propagation, profiles, bounded/async operations, uploads, artifact streaming and release, outcomes and error handling. Carry forward PRP-002 client examples and demonstrate the originating context fetching, saving and releasing an artifact. Keep independent consumers decoupled from Grenslan internals.
3. **I03 · Transport and interoperability.** Exercise MCP Streamable HTTP and REST, including resource and artifact paths, over TLS 1.3 with the adopted hybrid key exchange. Verify private and public trust, invalid certificate rejection, hybrid negotiation, and no insecure fallback. Validate the pinned stable MCP revision at release and document exact client requirements.
4. **I04 · Platform evidence.** Run reference Linux x86-64 and ARM64 validation and Windows/macOS Docker compatibility checks. Exercise restart, install/offline operation, authorization, isolation, worker prerequisites and provider failures. Re-run the browser evidence on the distribution's platforms, and carry forward the alternative browser results PRP-002 records (its R01 part 4 evaluation); do not repeat that evaluation here. AppArmor-dependent checks stay unverified unless an AppArmor-capable test host is added: on 2026-11-29 the maintainer decided there is no such host, so the `grenslan` AppArmor profile ships on research, and the documentation and release notes say so.
5. **I05 · Licensing and release handoff.** Record versions and inventory, licenses, notices and applicable corresponding-source availability, including bundled SearXNG. Validate browser, binary and model redistribution independently. Publish support limits and operator/client procedures in the release materials. Obtain maintainer release authorization before any external publication.

## 4. Acceptance and exit gate

The I-G labels are milestone evidence labels, not new acceptance criteria, as in PRP-002 §7; `scripts/gate-evidence.sh` gains an `integration` milestone.

The Master PRP assigns primary evidence ownership for T-384–385, T-420, T-433, T-435–436, T-445, T-447–450, T-460, T-465–469, T-471–480, T-482–483, T-491–492, T-494–495, T-499–503 and T-517. Execute the full active suite, including the other criteria of T-504–520, which earlier milestones own. Map exact assertions and retain the prior milestone regression coverage.

| Gate | Area | Evidence |
|---|---|---|
| I-G01 | Independent clients | Equivalent authorized results across MCP, REST, SDK and CLI. Multi-user isolation across operations and artifact reads/releases. |
| I-G02 | Deployment | Clean install and deterministic processing, approved provider modes, supervised failure and recovery, no exposed internal services, usable certificate rotation. |
| I-G03 | Transport | Public and private trust, hybrid negotiation and refusal paths across consumer entry points, with outbound behavior tested separately. |
| I-G04 | Platform and licensing | Actual run matrix, explicit platform limits, inventory and notices in both repository and distributable image, reproducible installation profiles. |
| I-G05 | Full conformance | Per-criterion evidence includes source and image revision, platform, versions, fixture, exact command, outcome and outstanding defects. |

Release acceptance requires demonstrated applicable criteria. Record blocked or unexecuted checks as unverified and route requested exceptions through the adopted review process.

## 5. Review points

Confirm the supported host matrix, pinned stable MCP revision, certificate lifecycle, offline dependency delivery, and ownership of unresolved criterion portions before the release decision.
