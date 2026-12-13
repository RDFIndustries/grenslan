# Integrating a client with Grenslan

This guide is for developers of applications that use Grenslan: agent runtimes,
chat hosts and other consumers. It explains how to connect, how to identify the
user and agent a call is made for, and how to make sure every file Grenslan
produces reaches the agent that asked for it.

Two runnable example clients go with it, in [`examples/clients/`](../../examples/clients/):

- `runtime_handler.py`, for an agent runtime that makes tool calls for its agents;
- `model_direct.py`, for a host that lets a model call Grenslan's tools itself.

Neither imports anything from Grenslan. Both are run against a real Grenslan by
the integration tests in `tests/integration/clients/`.

## 1. Connecting

Grenslan serves MCP at `https://<host>:<port>/mcp` (Streamable HTTP, protocol
revision `2026-07-28`; there is no legacy HTTP+SSE transport) and REST at
`https://<host>:<port>/api/v1/tools/<tool>`. Every request carries
`Authorization: Bearer <credential>`.

**TLS.** Grenslan accepts only TLS 1.3 with a hybrid post-quantum key exchange
(X25519MLKEM768 preferred), on every network, including localhost. A client
therefore needs **Python 3.15, or any TLS stack built on OpenSSL 3.5 or later**.
Older clients fail the handshake; there is no fallback. Verify the server's
certificate against the CA that issued it, as both samples do:

```python
context = ssl.create_default_context(cafile="ca.pem")
context.minimum_version = ssl.TLSVersion.TLSv1_3
```

Never turn certificate validation off to get a connection working.

## 2. Identity

Grenslan scopes everything a call creates (browser sessions, artifacts,
operations) to one owner: the application, user, agent and instance the call
was made for.

- The **application** comes from the credential.
- The **user**, **agent** and **instance** come from three headers:
  `Grenslan-User-Id`, `Grenslan-Agent-Id` and `Grenslan-Instance-Id`.
  Values match `^[A-Za-z0-9][A-Za-z0-9._:@+-]{0,127}$`.

The credential must allow the headers. The operator sets `delegation: true` on it
in the service configuration:

```yaml
credentials:
  qor:
    application_id: qor
    token_sha256: 3f1e...c9a0
    permissions: [capabilities_get, browser_session_create, browser_session_close,
                  browser_navigate, browser_observe, artifact_get, artifact_release]
    delegation: true
```

A credential without delegation that sends any of the headers is refused
(HTTP 403). Its calls all get the identity configured on the credential.

**Send all three headers on every call.** If a delegated call leaves one out,
Grenslan fills it from the credential's configured identity (or leaves it
empty). That call then has a different owner, and the artifacts and sessions of
the agent it was meant for answer `not_found` to it. Build the headers once per
agent and attach them to the HTTP client, as both samples do.

**One pattern for every deployment.** A multi-agent application sends each
agent's own values. A single-user, single-agent system sends the same constant
values on every call. The client code is the same.

**What an instance is.** One running copy of an agent: a process, a
conversation, a job run. Choose it so that the copy that makes a call is the
copy that fetches what the call produced. A restarted agent with a new instance
ID is a new owner and cannot fetch its predecessor's artifacts.

**A model never sets identity.** The runtime or host sets the headers on the
connection. No tool argument can carry identity, and a model should not be
asked for one.

## 3. Ownership of artifacts

Results too large for a model's context, such as a page's DOM or a screenshot,
come back as artifacts. Each artifact has a URI, `grenslan://artifacts/<id>`,
and a descriptor with its media type, size and SHA-256.

An artifact belongs to exactly one owner. Every other caller gets the same
`not_found` answer it would get for a URI that never existed. That includes
another agent of the same user in the same application, and a new instance of
the same agent. A URI is not a credential: passing it to another agent does not
let that agent fetch it.

`web_open`, `web_traverse` and `web_search` retrieval deliver what they read as
artifacts, so they need a credential that may use `artifact_get`. A caller
without it is refused before anything is fetched: `web_open` fails each item
with `access_restricted`, `web_traverse` fails with one `access_restricted`
issue, and `web_search` returns its discovery results with an issue saying the
pages were not read. `capabilities` reports `web_search.retrieve` as
`disabled` for such a caller.

## 4. Fetch, save, release

Grenslan never pushes files to a consumer. It holds each artifact briefly and
privately until its owner fetches it. The agent that made the call therefore:

1. **fetches** the artifact with its own identity;
2. **verifies** the bytes against the descriptor's SHA-256 (and, over HTTPS, the
   `Content-Length` and `Repr-Digest` headers);
3. **saves** them into the application's own storage;
4. **releases** the artifact with `artifact_release`, so Grenslan frees its
   space at once.

Release only after the save succeeded. Sharing the saved copy with other agents
is then the application's business; Grenslan's part is over.

The three ways to fetch:

| Way | Use |
|---|---|
| `GET /api/v1/artifacts/<id>` | Any size, streamed, with `Repr-Digest`. Get the URL from `artifact_get` with `delivery: "download"`, and fetch it with the same credential and identity headers. The URL alone grants nothing. |
| MCP `resources/read` on the URI | For hosts that work through MCP. Limited to the deployment's `limits.max_output_bytes`, the same limit as an inline answer; a larger artifact is refused with a message to download it over HTTPS. A host that reads artifacts this way therefore also needs the HTTPS download for large ones. |
| `artifact_get` with `delivery: "inline"` | Small text a model needs to read. Text, JSON and XML media types whose bytes are valid UTF-8 come back as `text`; anything else, including text in another encoding, comes back as `inline_base64` and counts at its encoded size. An artifact that does not fit is answered `partial` with `omitted: true`. Do not use it for binary artifacts a model would receive. |

## 5. Lifetimes and retries

An artifact is deleted `cache.artifact_lifetime_ms` after it was published.

A complete delivery (an HTTPS download that sent every byte, an MCP read or an
inline answer) can shorten that, depending on
`cache.artifact_retain_after_delivery_ms`:

| Setting | After a complete delivery |
|---|---|
| absent | Nothing changes; the artifact lives its full lifetime. |
| positive | The remaining life is cut to this many milliseconds, if that is shorter. A save that failed after the download can be retried within it. |
| `0` | The artifact expires as soon as the delivery ends. A save that fails after the last byte arrived cannot be retried. |

For consumers that save into their own storage, a positive grace (for example a
minute) is recommended, so a failed save can be retried. Operators set it in the
provider configuration (`docs/implementation/SERVICE-CONFIGURATION.md` §7c).

An interrupted or refused transfer is not a delivery and does not shorten the
life. After expiry, the URI answers `artifact_expired` for a while; once Grenslan
forgets the record, it answers `not_found`. Nothing survives a service restart.

Before retrying, ask `artifact_get` (default `delivery: "reference"`): an answer
with `availability: "available"` means the artifact can still be fetched. The
runtime sample reports this as `retryable`.

## 6. Two integration styles

**An agent runtime handles the calls** (the usual case for multi-agent
applications). The runtime sees every tool result before its model does, so it
can collect artifacts itself and give the model only references to the saved
copies. See `runtime_handler.py`:

- `ArtifactHandler(base_url, token, ca_file, identity, save, work_dir)`: one per
  agent instance; an async context manager.
- `call_tool(tool, arguments)`: calls the tool, then collects every artifact in
  the result. It returns a `ModelResult` whose `envelope` has no `artifacts`,
  and whose `saved` and `not_saved` lists describe what happened.
  `for_model()` is the text to put in the model's context.
- `add_login(session_id, origin, username, password)`: supplies the user's
  login over REST and returns its login ID (see section 9).
- `collect(artifact)`: one artifact. It downloads into `work_dir`, verifies,
  calls your `save(path, descriptor)` hook, then releases. A failed lookup,
  download or save is returned as `NotSaved` and the artifact is kept; the
  other artifacts of the result are still collected. A release that fails after
  the save leaves the copy saved, with `released: false`, and the artifact lives
  until it expires.

**A model calls the tools directly** (a chat host, or a runtime that exposes
Grenslan's tools as they are). A model cannot save a file, so the work is
split: the model reads small text inline and releases, and the host saves
everything else. See `model_direct.py`:

- `Host(base_url, token, ca_file, identity)`: the host's MCP connection, with
  identity on every request.
- `Host.save_resource(artifact, save)`: reads the artifact with MCP
  `resources/read`, or downloads it over HTTPS when it is over the MCP read
  limit, checks its SHA-256 and passes the bytes to your hook.
- `scripted_run` sends to the host any text whose inline answer does not fit,
  or comes back as base64 because it is not UTF-8, and keeps going when one
  artifact cannot be saved; that artifact stays in Grenslan for a retry.
- `Host.add_login(session_id, origin, username, password)`: supplies the
  user's login over REST and returns its login ID (see section 9).
- `SYSTEM_PROMPT_GUIDANCE`: suggested instructions for the model.
- `scripted_run(...)`: a fixed sequence standing in for a model, to show and
  test the flow.

## 7. Reading results

Every answer is an envelope with a `status` (`completed`, `partial`, `failed`
and others) and a list of `issues`.

- **Browser observations are `partial` by design.** Grenslan cannot tell
  whether a page has closed shadow roots, so it never claims to have seen the
  whole page. Read the `issues` to see what is uncertain.
- **`omitted: true`** means part of the result was left out to stay within a
  limit. The issues say what and why.
- **Requested outputs that were not delivered** are explained by issues. For
  each one, Grenslan adds at most one issue of its own (for example
  `artifact_unavailable` when the credential cannot fetch artifacts, or
  `resource_limit` when the store is full). The browser provider's own issues
  may explain it as well.

## 8. Errors to handle

| Answer | Meaning | What to do |
|---|---|---|
| `not_found` | Unknown URI, another owner's artifact, a released one, or one forgotten after expiry. | Check the identity headers; do not retry. |
| `artifact_expired` | The artifact outlived its lifetime or grace. | Run the call again if you still need it. |
| `artifact_unavailable` | The retained bytes are gone, or a result could not be delivered as an artifact because the credential may not fetch artifacts or the deployment does not publish them. | Check the issue message and the credential's `artifact_get` permission. |
| `integrity_error` | Grenslan found that the retained bytes no longer match their recorded digest, and refuses to deliver them. | Run the call again if you still need it. |
| `resource_limit` | The artifact store is full, or the answer is over a size limit. | Release artifacts you have saved; for inline answers, download instead. |
| `provider_unavailable` | The service is stopping and accepts no new artifacts. | Retry later. |
| HTTPS download cut off | The credential was revoked, or the transfer stalled. | Treat as not saved; the artifact is kept if still available. |
| Digest or length mismatch | The bytes received are not the artifact's. | Do not save. Retry the download if the artifact is still available. |
| MCP read refused as too large | Over `limits.max_output_bytes`. | Download it over HTTPS. |

The runtime sample's handling of a cut-off download is tested against a
substituted transport, and the server's abort on revocation by Grenslan's own
artifact tests. A revocation during a download made by the sample itself is not
tested end to end.

## 9. Logging in

Some pages need the user to log in. The username and password must never pass
through a model, so the login is not an MCP tool:

1. **Your application asks the user for the login**, in its own interface.
2. **It supplies the login over REST:** `POST
   /api/v1/browser/sessions/{browser_session_id}/logins` with the JSON body
   `{"origin": "https://example.org", "username": "...", "password": "..."}`,
   sent with the same identity headers as the session's other calls. The
   answer is `201` with `{"login_id": "lg_...", "origin": "..."}`. The origin
   must be HTTPS. A session holds at most four logins, in memory only, and
   forgets them when it ends.
3. **The model is told only the login ID.** It types the username and
   password with `browser_interact` actions of type `fill_login`, naming the
   field and the login ID. Grenslan types the value itself, only on a page and
   into a login form of the login's origin, and no answer, issue or log carries
   it. A login form has one password field (not one for a new password) and a
   username or email field; a registration or password-change form is not one.
   Once the fields are typed, the model clicks that form's submit button. The
   form may be submitted once per typing; an observation or a new page state in
   between means typing the login again.

   Not supported: a sign-in button that is not a submit button (a
   `type="button"` driven by script, whose request the browser refuses), a
   login without a `<form>`, a login form inside a frame or shadow root,
   multi-factor prompts and CAPTCHAs. A submit button whose own `formaction`
   leads off the login's origin cannot be used.

The credential needs the `browser_authenticate` permission, which the operator
grants separately (`SERVICE-CONFIGURATION.md`); `browser_interact` alone does
not include it. Without it, the route answers as for an unknown session and a
login form cannot be submitted. While a typed login is on the page, no
screenshot or DOM is captured and no field's value is reported.

**Never pass a password through a model.** Do not put it in a prompt, a tool
argument or a `fill` action: `fill` refuses password fields, and anything a
model sees may be logged or repeated. In `runtime_handler.py` the runtime calls
`ArtifactHandler.add_login`; in `model_direct.py` the host calls
`Host.add_login`. Both raise `LoginRefused`, whose message names the HTTP
status and issue codes only.

**What the browser will not do.** Every request that would change data on a
server (any method other than GET, HEAD or OPTIONS) is refused unless the
action running at that moment allows it: one request, a form's own
submission or a login form's own submission to the login's origin. Service and
shared workers are not run. A refused request is reported
in the next `browser_interact` or `browser_observe` answer as an
`access_restricted` issue naming its method and origin. A site that changes
data through a plain GET request is not stopped; that is the accepted risk of
the contract (TC-059).

## 10. Screenshots

`browser_screenshot` captures the current page state of a session as a PNG,
with `page_state_id` from the last navigation, observation or action:

- **Targets:** `viewport` (the default), `full_page`, `region` and `element`
  (with an `element_id` from that page state's observation).
- **Regions:** `points` are CSS pixels of the page, `pixels` are pixels of the
  image (CSS pixels times the profile's device scale), and `normalized` are
  fractions of the page's width and height. A region of an earlier screenshot
  artifact (`reference_artifact_uri`) is not supported.
- **Bounds:** the page is never scrolled. A capture inside the viewport has no
  effect on the page; one reaching beyond it (a full page, or a region or
  element outside the viewport) enlarges the viewport for the capture, which a
  page can notice as resize events. A page that changes its document during
  such a capture moves to a new page state: the answer is `partial` with a
  `stale_handle` issue, names the new `page_state_id`, and the earlier element
  IDs must be read again with `browser_observe`. A region or element partly
  outside the page, or an image over the browser's screenshot
  limits, is cut and answered `partial` with a `resource_limit` issue naming
  what was kept; one wholly outside the page is `invalid_request`. An older
  page state or an element that changed is `stale_handle`.
- **Delivery:** `reference` (the default) and `download` answer the artifact's
  reference only, so a text-only client never receives image bytes; fetch them
  with `artifact_get` as in section 4. `inline` adds the PNG as one base64
  `Content` item when the whole answer fits the output limit, and otherwise
  answers `partial` with the reference only. An inline answer is not a
  delivery: the artifact keeps its full lifetime until you fetch or release it.

Each screenshot is the original of its own capture, so `page.capture` and the
artifact's `capture_id` match, and its description names the target, session,
page state and pixel size. While a typed login is on the page no screenshot is
taken (`unsupported_capability`).

## 11. Traversing a site

`web_traverse` follows a site's next-page and content links from one start
page, within `max_depth` and `max_pages`, and returns each page as a
`web_open` item with its `depth`, `via` and `from_item`. Documents it finds
(PDFs and other files) are listed in `documents`, not fetched: open the ones
you need with `web_open`. When `coverage.complete` is false, `unvisited`
lists the links it did not visit and why. To continue, call `web_traverse`
again from one of them, or `web_open` the pages you want; a `page_limit` or
`depth_limit` reason is your own bound, while `deadline`, `budget` and
`robots` are shortfalls.

## 12. Search, then read

`web_search` with `retrieve: {"max_sources": 3}` returns the discovery
results and, in `retrieved`, the pages it read from them, each a `web_open`
item whose `discovery_source_id` names the result it came from. Results are
tried in their returned order; one that cannot be read (an error page, a
challenge, a script-only page it cannot render) stays in `retrieved` with its
issues, and the next result is tried, up to twice `max_sources` attempts.
Results never attempted, such as repeats or forbidden addresses, are counted
in `retrieval_skipped`. The search snippet stays on the result; a page's text
is in its item's `content`. The caller needs `web_open` as well as
`web_search`, and `browser_render` for pages that need a browser. A status of
`partial` with an issue saying how many pages could be read means fewer than
`max_sources` were read; open further results with `web_open` if you need them.
The caller also needs `artifact_get` (section 3). A page that shows too little
text to read carries an `extraction_failed` issue giving how many characters
it showed and how many are needed.

## 13. Later tools

Browser observations (`dom`, `screenshot`) and `browser_screenshot` are the
artifacts available today. Later tools return artifacts the same way, among
them `web_open` originals and downloaded files. The fetch, save, release flow
and the samples apply to them unchanged.
