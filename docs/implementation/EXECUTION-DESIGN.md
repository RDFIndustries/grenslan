# Bounded execution and operation management

**Status:** Implemented for PRP-001 F07, for review (FOUNDATION-VALIDATION.md §6.6). The approach (a shared execution layer at the dispatcher) and the credential rules in E6, including access-token expiry, were chosen by the maintainer on 2026-11-28, as was leaving admission fairness per application (E1, "Fairness"). Items marked "Builder's call" remain proposed for review. Implementation finding: the pinned MCP Python SDK (2.3.0) does not cancel a tool call when its client disconnects, so Grenslan watches for the disconnect itself on both ingress paths (E5).
**Scope:** How Grenslan admits, bounds, cancels and tracks tool work. That covers synchronous calls, explicitly asynchronous `web_search` and `image_search`, and `operation_status`, `operation_results` and `operation_cancel`.
**Authority:** AD-405, AD-410–414; TC-004, TC-005, TC-007, TC-044–046, TC-049, TC-050, TC-053; PC-057. Gates F-G05 (operations portion), F-G11 and F-G18. Acceptance criteria T-398, T-420–422 (operations), T-436 (temporary-resource portion), T-441, T-443–445.

## 1. Intent

Every tool call must run within limits the operator sets, and must never pretend to have succeeded. Long searches may run asynchronously. The caller who started an operation, and nobody else, can inspect it, read its results and cancel it. A restart, shutdown, disconnect, revocation or exhausted budget each ends with an explicit outcome, never a silent detach or a false success.

Goals:

- Admission control and concurrency limits that one application cannot monopolize, while lightweight calls stay available.
- Async mode for tools whose registry entry declares `async_supported`, which in this milestone means `web_search` and `image_search`.
- A bounded, expiring, in-memory operation store with opaque, owner-scoped identifiers.
- One shared budget per invocation. Concurrent or nested provider work draws from it, and it cannot be multiplied.
- Cooperative cancellation that keeps authorized partial results, with a hard bound behind it.
- Canceling a synchronous call when its client disconnects.
- Graceful shutdown that stops admission and reports interrupted work.

Non-goals:

- Durable operations, job replay after restart, or an external queue, broker or scheduler (AD-410, AD-411, AD-414).
- Request coalescing (AD-413 makes it optional).
- Per-application request-rate quotas beyond concurrency. Providers' own rate limits remain enforced per provider instance across all consumers (F06).
- Progressive results while an operation runs. Search produces its result at the end, so a running operation reports `results_available: false`.

Anti-goals, which would make this a failure even if it worked:

- A status call whose own outcome is confused with the operation's state.
- An operation ID that grants access, or a different answer for a guessed ID than for an expired one.
- A shutdown, restart or revocation reported as `completed`.
- A configured byte or time budget that concurrency can exceed.

## 2. Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| **Shared execution layer at the dispatcher.** Admission, budget, operations and cancellation are applied in `ToolDispatcher` for every tool. | One place to enforce and test, and identical for MCP and REST. It needs a cancellation and budget object passed to handlers. | **Chosen** by the maintainer, 2026-11-28 |
| Async built into each handler | Duplicates lifecycle code in every tool that is or becomes async-capable, and leaves gaps between them. | Rejected |
| External queue and workers (for example Redis with arq) | A durable queue and an extra service, which AD-410 and AGENTS.md §4 rule out. | Rejected |

## 3. Decisions

### E1. Admission control

An `Admission` component in the service layer bounds *work* invocations. These are calls to tools that reach providers or browsers: the search tools, `web_open`, `web_traverse` and the browser tools, sync or async, and artifact transfers. Lightweight tools (`capabilities_get`, `operation_status`, `operation_results`, `operation_cancel`) are not queued behind work. They are bounded only by the existing request size and argument limits, so resource-intensive work cannot starve them (AD-410).

Work is light or heavy. Light work only searches, reads what the service already holds or frees capacity: `web_search` without `retrieve`, `image_search`, `browser_session_close`, `artifact_get`, `artifact_release`, `capabilities_get` and the `operation_*` tools. Every other tool is heavy, so a tool that fetches, renders, traverses or processes content, including one added later, is heavy without being listed. It may hold at most `limits.max_concurrency - reserved_light` slots, so `reserved_light` slots are always left to light work, such as searches without `retrieve` (T-442). A heavy entry waiting for a heavy slot does not hold up the light entries behind it in the queue. Browser sessions keep their own `max_sessions` bound, refused at once with `resource_limit` when full.

Limits:

- the provider configuration's global `limits.max_concurrency`: work invocations running at once, across all applications. This adopted, required setting is already published by `capabilities_get`, so admission enforces exactly the value that is advertised. No second global setting is introduced, and the adopted provider configuration schema is unchanged. (Builder's call, recorded for review.)

The remaining limits come from the new required `execution` section of the service configuration (E8):

- `max_concurrent_per_application`: the same, per application namespace.
- `max_waiting`: invocations allowed to wait for a slot, across all applications. A synchronous call waits at most `max_wait_ms`, and never past its own deadline.
- `reserved_light` (optional): running slots kept for light work. Omitted, it is a quarter of `limits.max_concurrency`, at least one, and never all of them; 0 turns the reserve off. It must be below `limits.max_concurrency`.

A call that cannot be admitted fails at once with `rate_limited`, `retryable: true` and a `retry_after_ms` estimate. REST answers 429 with a `Retry-After` header in whole seconds, rounded up. MCP returns the same envelope as an error tool result. Slots are released in a `finally` block, so a canceled or failed invocation always frees its slot. An async operation takes a slot only while it runs. Queued operations live in the operation store (E3) and are bounded there; they do not count against `max_waiting`.

Ordering. Waiting sync calls and queued async operations form one arrival-ordered queue. When a slot frees, it goes to the oldest entry whose application is under its own limit, so an application at its limit never blocks other applications. A sync waiter that reaches `max_wait_ms` or its deadline leaves the queue with `rate_limited` or `timed_out`. A queued operation whose deadline passes becomes `timed_out` without running. With one queue, neither kind can starve the other. (Builder's call, recorded for review.)

Fairness (known limitation, maintainer decision 2026-11-28). Limits stop at the application namespace. Within one application, every user, agent and instance shares `max_concurrent_per_application` in arrival order: there is no per-user or per-agent cap, and one agent issuing searches in a loop can hold all of its application's slots while the others wait behind it. `max_waiting` is shared by all applications, so one application's backlog can fill it and cause other applications' synchronous calls to be refused at peak load, even while those applications are under their own cap. A search takes one slot however many providers it queries. Admission keeps the service from overloading itself and its providers: excess demand shows up as waiting, then `rate_limited` with `retry_after_ms`, not as slower searches for everyone. Possible later refinements are a per-identity cap within an application, a per-application share of `max_waiting`, and round-robin between identities within an application.

Sizing for many agents in one application (for example 50 users with 2 to 4 agents each):

- Set `limits.max_concurrency` and `max_concurrent_per_application` to what the configured providers can actually serve at once. More slots than the upstream engines tolerate produces provider rate limiting, not faster answers.
- Size `max_waiting` for the expected burst, and `max_wait_ms` for how long a caller should wait before being refused. Together they decide whether a burst is absorbed as latency or returned as `rate_limited`.
- Give separately operated consumers their own application credentials where isolation between them matters, because the per-application cap is the only boundary between them.
- Clients should honor `retry_after_ms`, and use `execution.mode: async` for searches that need not hold a connection open.

### E2. Shared invocation budget

Each work invocation creates one `InvocationBudget`. It holds:

- **the deadline:** one monotonic deadline, the lower of the requested `timeout_ms` and the operator's `timeout_ms`. For async work it is fixed at acceptance, so time spent queued counts;
- **download bytes:** the lower of the requested `max_download_bytes` and the operator's limit. It is a single counter that every provider call of the invocation draws from;
- **output bytes:** the lower of the requested `max_output_bytes` and the operator's limit. The handler already applies it to the assembled result.

`ProviderExecutionContext.budget_handle` is an opaque handle. The core resolves it to this budget through a `BudgetLedger`, and the entry is removed when the invocation ends. `OutboundClient.request` takes the budget explicitly and charges each received chunk. A chunk that would exceed the remaining allowance aborts the transfer with an `OutboundError("budget", ...)`, which adapters map to `resource_limit`. Adapters pass the handle through their fetch path explicitly, not through task-local state. Per-provider `Limits` stay as they are: an instance's own `max_download_bytes` still caps any single response. Copies of `Limits` carry no capacity, as PC-057 requires.

No adapter currently retries a request, and the SearXNG pool sets `retries=0`. Any retry added later must run inside the same budget and deadline (PC-057).

### E3. Operation store

`OperationStore` is in memory and bounded:

- `max_operations` in total, and `max_operations_per_application`, counting queued, running and retained terminal operations;
- `max_retained_bytes` for stored results in total. Each stored result is already bounded by its invocation's output budget;
- `operation_lifetime_ms`, the time from acceptance until the record and its result are discarded. A terminal operation is kept until then, and `expires_at` reports the time.

When a bound would be exceeded, the async request fails with `resource_limit` (REST 429, retryable, with Retry-After when the earliest expiry is known). The store never evicts a live or unexpired operation to make room.

An operation ID is `op_` followed by 32 random URL-safe bytes from `secrets`. It encodes nothing. The owner is the full trusted context: application, user, agent and instance, as for cursors (`owner_of`). A lookup with a different owner, an unknown ID, an expired ID and an ID from before a restart all give the same result: a failed envelope with `not_found` and the message "the operation does not exist or is not available to this caller". REST maps it to 404. Every operation call also requires the caller's current context to be permitted the operation's originating tool, as well as the operation tool itself. Otherwise the answer is the same `not_found`, so a caller who has lost access to `web_search` cannot read earlier `web_search` results. (Builder's call, recorded for review.)

The record holds the owner, the tool, `created_at`, `expires_at`, the state, the issuing principal's application (for E6), the cancellation handle, and, once the operation is terminal, the stored envelope parts: status, result and issues.

### E4. Operation lifecycle and the three operation tools

States follow TC-007: `queued` → `running` → one of `completed`, `partial`, `failed`, `cancelled`, `timed_out` or `interrupted`. A terminal state never changes again. Acceptance returns a `202` / `accepted` envelope with `effective_mode: async` and an initial snapshot (`operation_id`, `state`, `tool_name`, `created_at`, `expires_at`, `results_available: false`).

- **`operation_status`** returns `{operation}`. Progress is reported only when it is actually known. For search it is `{unit: "providers", processed, total}` once providers have been selected, and it is omitted before that. The call itself is `completed`, whatever the operation's state.
- **`operation_results`** returns `{operation, operation_issues}`, plus `output: {tool_name, result}` when a result exists, which is when the operation is terminal with a result, including partial results of canceled, timed-out and interrupted work. `operation_issues` are the issues of the operation's own outcome. The envelope's `issues` are the status call's issues. If the stored result is larger than the call's `max_output_bytes`, `output` is left out, `omitted: true` is set, and a `resource_limit` issue says so. No `continuation` is issued, because search results are already bounded and paged by their own cursor.
- **`operation_cancel`** returns `{operation, disposition}`. For a queued operation, the state becomes `cancelled` at once with a `cancelled` issue. For a running operation it is `requested`: cancellation is signaled (E5), and the returned snapshot may still say `running`. For a terminal one it is `already_terminal`, unchanged. Repeating a cancel is safe. Search performs no irreversible external actions, so `irreversible_or_uncertain_actions` is omitted.

### E5. Cancellation and deadlines

Each work invocation has one `InvocationCancellation`, carrying a reason: `cancelled`, `disconnected`, `revoked`, `shutdown` or `timeout`. The first reason given is kept; later signals change nothing. It is passed to the handler on the `Invocation`. The search handler watches it alongside its provider calls. Calls that already answered keep their answers, outstanding calls get their provider `Cancellation` set, and their scopes are canceled. The handler then assembles a result from what it has.

The outcome is `cancelled` for a cancellation request or a disconnect, `interrupted` for a shutdown and `timed_out` for a timeout. A revocation, unlike these, discloses nothing to the revoked principal: sync work keeps F03's behavior, which is REST 401 or an MCP protocol error with the result discarded, and an async operation is discarded (E6). In each case, a partial result is included when any provider had answered, together with a matching issue (TC-050).

**Cooperative and enforced steps.** Every stop is two steps:

1. **Cooperative:** the handler sees the signal and returns its own outcome, with any partial result. It also stops itself at its deadline: the shared deadline (E2) ends its provider calls, which answer `timed_out`.
2. **Enforced (the hard bound):** if the handler has not returned `cancel_grace_ms` after the signal, the dispatcher cancels its task scope and records the outcome for the reason, without a result. That interrupts any await. Work running in a worker thread (hashing or reading a file) cannot be interrupted; its scope is canceled when the thread returns, before anything further is sent or counted.

**The timeout signal.** Any invocation with a deadline is signaled `timeout` at its deadline plus `cancel_grace_ms`, and the hard bound cuts it off `cancel_grace_ms` after that. Work therefore holds its slot for at most its timeout plus twice `cancel_grace_ms`. Signaling exactly at the deadline would race the handler's own provider timeouts. (Builder's call, recorded for review.)

**What ends each kind of work** (maintainer decision, 2026-12-02: every admitted synchronous call has a hard deadline, MCP artifact reads are bounded by the same deadline, and the HTTPS artifact download is exempt from a total deadline):

- **Synchronous work call** (`web_search` and `image_search` in sync mode, `browser_session_create`, `browser_session_close`, `artifact_get`, and every other admitted synchronous tool):
  - **Deadline:** fixed on arrival as the lower of the requested `timeout_ms` and the operator's `limits.timeout_ms`, so time spent waiting for a slot counts. `limits.timeout_ms` is required, so every admitted synchronous call has one.
  - **Admission:** the call waits for a slot at most `max_wait_ms`, and never past its deadline; it is then refused with `rate_limited`, or answered `timed_out` if its deadline has passed (E1).
  - **Timeout:** the dispatcher signals `timeout` at the deadline plus `cancel_grace_ms` (cooperative), and cancels the scope `cancel_grace_ms` later (enforced). The answer is `timed_out`, with the handler's partial result if it returned one.
  - **Disconnect:** the ingress signals `disconnected`; the result is discarded and the slot released.
  - **Revocation:** `run_while_authorized` cancels the call when its principal is revoked, changed or expired (enforced, E6).
  - **Drain:** the call is signaled `shutdown` and ends `interrupted` (E7), with the same hard bound.
- **Asynchronous operation:**
  - **Deadline:** fixed at acceptance from the same two timeouts, so time spent queued counts. A queued operation whose deadline passes becomes `timed_out` without running.
  - **Timeout:** while it runs, the operation store and the dispatcher each signal `timeout` at the deadline plus `cancel_grace_ms`; the first signal wins and the second changes nothing. The hard bound cuts it off `cancel_grace_ms` later.
  - **Cancellation:** `operation_cancel` stops a queued operation at once and signals a running one (E4), with the same hard bound.
  - **Not tied to the connection** that started it: a disconnect after `accepted` does not cancel it.
  - **Revocation:** the operation is canceled and discarded when no remaining authority covers it (E6).
  - **Drain:** queued operations become `interrupted` at once; running ones are signaled `shutdown` (E7).
- **HTTPS artifact download** (`GET /api/v1/artifacts/{id}`, admitted as `artifact_get` work):
  - **No total deadline.** A large file over a slow link is legitimate.
  - **Stall bound (enforced):** the transfer is aborted when the response start, or the reading and sending of any chunk, takes longer than `limits.timeout_ms`, so a stuck transfer ends without a total deadline.
  - **Admission:** the transfer waits for a slot at most `max_wait_ms`, and holds it until it ends.
  - **Disconnect, drain and revocation (enforced):** each cancels the transfer's scope at once. A disconnect or drain noticed before the success status is sent stops the transfer with nothing sent; after that the response is left incomplete. Only a transfer that sent every byte counts as a delivery.
- **MCP artifact read** (`resources/read` of an artifact URI, admitted as `artifact_get` work):
  - **Total deadline (enforced):** its size is already capped by the read limit (`limits.max_output_bytes`), so it has the synchronous deadline. Admission, verified delivery and building the contents run under one bound of `limits.timeout_ms` plus `cancel_grace_ms`. Past it, the read answers "the read timed out; retry later" and does not count as a delivery.
  - **Admission, disconnect, drain and revocation:** as for the HTTPS download.

**Not bounded.** `capabilities_get` and `operation_status`, `operation_results` and `operation_cancel` have no deadline and take no admission slot. They are in-memory reads that do no I/O, bounded only by the request size and argument limits (E1).

**Disconnect detection.** REST watches the ASGI `receive` channel for `http.disconnect` while the work runs, and signals `disconnected`. The pinned MCP SDK (`mcp==2.3.0`) does not cancel the handler when the connection closes in its stateless JSON-response mode, so the MCP gate wraps `receive` in the same way. Both paths have integration tests over real HTTPS.

### E6. Credentials, revocation and rotation (maintainer decision, 2026-11-28)

- **Sync work:** as F03 established, `run_while_authorized` cancels it when its principal is revoked, changed or expired.
- **Async operations:**
  - **Revocation:** an operation is canceled with reason `revoked`, and its record discarded so that it reads as `not_found`, when the credential that started it is revoked *and* no remaining authority covers it.
  - **Access-token expiry** is treated as rotation (maintainer decision, 2026-11-28). An access token expiring on its own does not cancel the operation while the token's issuer is still configured for the application. A refreshed token for the same owner context can read it. Removing the issuer or its signing key is revocation.
  - **Rotation:** an operation survives when the operator replaces a credential with another one for the same application, which happens on `SIGHUP`. It can then be read or canceled with the new credential if the new context matches the operation's owner and permits the operation tools.
  - **How the two are told apart:** the operation continues only if some remaining authority can still reach it. That means a current application credential of the same application that permits the originating tool and can produce the operation's owner context: either its fixed user, agent and instance equal the owner's, or it may delegate them. For an access token, the test is that the OAuth configuration still maps its issuer to that application with the tool permitted. If none qualifies, the operation is canceled. An operation nobody can reach therefore never keeps holding quota.
  - **Re-checking:** the store does not depend on a per-principal watch, which fires only once. It re-runs this check for every live operation on each credential-store replacement and each OAuth configuration replacement, so revoking the replacement credential later also cancels the operation. (Builder's call, recorded for review.)
- **Every call is authorized afresh.** Each `operation_status`, `operation_results` or `operation_cancel` call is authorized by the caller's current context, and holding the ID is never enough.

### E7. Shutdown and restart

Grenslan handles `SIGTERM` itself, before uvicorn. The runner already installs its own `SIGHUP` handler and runs `server.serve()` as a task:

1. Admission closes. New work gets `provider_unavailable`/503 for REST, with the MCP equivalent. The listener stays open, so lightweight calls keep working.
2. Every queued operation becomes `interrupted` at once, and every running invocation is signaled with reason `shutdown`.
3. The service waits up to `shutdown_grace_ms` for running work to end, then cancels whatever is left. Running work ends `interrupted`, with any partial result, so in-flight sync calls receive their `interrupted` envelope before the listener closes.
4. Grenslan then sets `server.should_exit`. uvicorn's `timeout_graceful_shutdown` is set to `cancel_grace_ms`, as a bound on closing connections that are still writing, and the lifespan shutdown stops the providers as it does today. (Builder's call, recorded for review.)

Nothing is persisted. After a restart, every earlier operation ID is unknown and reads as `not_found`, so a reference becomes unavailable rather than completed (AD-414, TC-046). No work is replayed.

Temporary data does not survive a restart either (T-436). Each request's staging directory, bundled SearXNG's runtime directory and each browser worker's directory has a record of its owning process beside it (`<name>.owner`). The first time a process makes a directory of one of these kinds under a root, it removes that kind's directories there whose owner no longer exists, so what a crashed service left is cleared when its successor next stages, starts SearXNG or starts a browser. Retained artifacts follow their own rule (the store removes dead processes' directories at startup). If the service dies without stopping bundled SearXNG, the confinement launcher is signaled by the kernel and kills its process group, so SearXNG does not outlive it.

### E8. Configuration

The new `execution` section of `SERVICE_CONFIG_SCHEMA.json` is required. Following ARCHITECTURE.md's rule of no hard-coded concurrency or retention values until measured, there are no built-in defaults:

```yaml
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

These are example values for `examples/service.yaml`, not measured recommendations. Semantic checks:

- `max_operations_per_application` ≤ `max_operations`;
- `shutdown_grace_ms` ≥ `cancel_grace_ms`, so work that ignores the shutdown signal is ended, and answers, before connections close.

Checked once both files are loaded:

- `max_concurrent_per_application` ≤ the provider configuration's `limits.max_concurrency`;
- `max_retained_bytes` ≥ `limits.max_output_bytes`, so an operation using the full output allowance can be accepted;
- `operation_lifetime_ms` ≥ `limits.timeout_ms` + 2 × `cancel_grace_ms`, the longest an operation can run, so none expires while running.

Every value is a positive integer. The values are reported through capability discovery only where the contract has a place for them; they are not added to public schemas.

### E9. Capability discovery

`capabilities_get` reports the operation tools as enabled where the context is authorized, and states that `web_search` and `image_search` support async mode. Admission saturation is a transient condition, not a capability state, so it is not reported as `unavailable`.

## 4. Validation

Fixtures are controlled and local: fixture search providers that block, answer slowly, stream bytes, honor or ignore cancellation, or return a rate limit. Required evidence, by gate:

- **F-G11:**
  - Two concurrent searches sharing one rate-limited provider respect its pause and `Retry-After`.
  - With `limits.max_concurrency` saturated and `max_waiting` full, the next call gets 429 with `Retry-After`.
  - An application at its own limit does not block another application.
  - Lightweight calls succeed while work is saturated.
  - Six providers streaming concurrently cannot together exceed one `max_download_bytes`.
  - A queued and a running search can each be canceled, and their slots are released.
- **F-G18:**
  - Sync and async searches each reach `completed`, `partial`, `failed`, `cancelled` and `timed_out`.
  - Status and result calls report the operation's state separately from their own outcome.
  - Partial results are kept on cancel and on timeout.
  - A REST client disconnect cancels the work, and the MCP equivalent is tested over real HTTPS.
  - Shutdown leaves running and queued operations `interrupted` and frees resources.
  - After a restart, an earlier ID reads `not_found`.
  - Operations expire at `expires_at`.
- **F-G05 (operations portion):**
  - Three applications, and users or agents with identical names, each see only their own operations.
  - A guessed ID, another owner's ID and an expired ID give identical answers.
  - Revoking one credential cancels only its operations, and only when no other credential of the application covers them.
  - Rotation keeps an operation readable with the new credential.

Each check is recorded in FOUNDATION-VALIDATION.md (new Section 6.6) with commands and results, together with mutation checks on the owner comparison, slot release, shared download counter and terminal-state immutability.

## 5. Left to the builder

- Internal module names and boundaries, within `service/` for admission, budget and operations, and `server/` for disconnect handling.
- The exact Retry-After estimate for a saturated queue. It must be bounded and must never be zero for a 429.
- How the image search handler, which reuses the web search handler, receives cancellation and budget. It must behave identically.
- Documentation updates: SERVICE-CONFIGURATION.md, `examples/service.yaml`, README status lines, and the docker and Kubernetes sample configuration where they embed service configuration.
