# Example Grenslan clients

Two standalone clients that show how a consuming application gets each
`grenslan://` artifact to the agent that asked for it, saves it and releases
it. Neither imports anything from Grenslan. The full explanation is in
[`docs/guides/CLIENT-INTEGRATION.md`](../../docs/guides/CLIENT-INTEGRATION.md).

| File | For |
|---|---|
| `runtime_handler.py` | An agent runtime that makes tool calls for its agents and sees each result before the model does. It fetches every artifact over HTTPS, verifies it, saves it through your hook, releases it, and gives the model your references. |
| `model_direct.py` | A model that calls Grenslan's tools itself through a host's MCP connection. The model reads small text inline; the host reads binary artifacts with MCP `resources/read` (or downloads them over HTTPS when they are over the MCP read limit) and saves them. |

## Requirements

- Python 3.15, or another Python whose `ssl` module is built on OpenSSL 3.5 or later. The samples are tested
  on Python 3.15 only. Grenslan accepts only
  TLS 1.3 with a hybrid post-quantum key exchange (X25519MLKEM768 preferred).
- `pip install mcp==2.3.0 httpx2==2.16.2`
- A Grenslan credential with `delegation: true` and the tools the sample
  calls, and the CA certificate that issued the deployment's certificate.

## Settings

Each sample's `main()` reads:

| Variable | Meaning |
|---|---|
| `GRENSLAN_URL` | The deployment's base URL, for example `https://grenslan:8443` |
| `GRENSLAN_TOKEN` | The application credential |
| `GRENSLAN_CA_FILE` | Path to the CA certificate that issued the deployment's certificate |

Run one with `python runtime_handler.py https://example.com/` (or
`model_direct.py`). Saved files go to `./saved/`.
