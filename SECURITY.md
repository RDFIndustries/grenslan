# Security policy

Grenslan retrieves and parses content written by strangers on behalf of AI agents, so reports about its isolation, authorization and network boundaries are especially welcome.

## Supported versions

| Version | Supported |
|---|---|
| 0.1.1 (tag `v0.1.1` and the `main` branch) | Yes |
| 0.1.0 (tag `v0.1`) | No, use 0.1.1 |

Fixes are made on `main`.

## Reporting a vulnerability

Please do not open a public issue for a vulnerability.

Report it privately through GitHub: on the repository page open **Security**, then **Report a vulnerability**. This creates a private advisory that only the maintainers can read.

Include what you can of the following:

- the commit or tag you tested, and how the image was built and run (the `docker run` options, the deployment profile);
- the configuration involved, with tokens, keys and host names removed;
- the steps to reproduce it, and what you observed against what you expected;
- what an attacker gains: for example another user's artifacts, a connection to a destination the network policy refuses, a credential, or code running outside a worker's confinement.

Do not include real credentials, private keys or other people's data in a report. Do not test against a deployment you do not operate.

## What is in scope

- Authentication and authorization: reaching an operation, artifact, session or operation result that belongs to another application, user, agent or instance.
- Network policy: reaching a private, loopback, link-local or otherwise refused destination, by redirect, DNS change, browser script or any other route.
- Worker confinement: a browser or parser worker reading credentials, another request's data or the host.
- Retrieved content acting as an instruction to Grenslan itself, or changing its configuration.
- Transport: a consumer-facing endpoint answering without TLS 1.3 and a hybrid key exchange, or a certificate check that can be skipped.
- Disclosure of secrets in answers, logs or diagnostics.

## What is not a vulnerability here

- A search engine or site refusing Grenslan, or telling its browser from a desktop browser by graphics or font fingerprints. The limits are in `RELEASE-NOTES.md`.
- A site that changes data through a plain GET request. That is an accepted, documented risk.
- Content that is false or misleading. Grenslan reports where content came from; it does not judge whether it is true.
- A vulnerability in a bundled third-party component with no Grenslan-specific impact. Report it to that component's project; tell us as well if Grenslan's pin needs to move.
- Behavior on a platform the release notes list as not validated, such as a host that enforces AppArmor, unless it fails open.

## What to expect

Grenslan is maintained by a small team. A report is read and acknowledged as soon as the maintainers can, and you are told whether it is accepted and what is planned. Fixes are published on `main` with a note in the release notes, and the reporter is credited unless they ask not to be.
