# Artifacts validation

Validation record for the artifacts milestone (PRP-005): the checks run for each work package, their commands, environment and outcomes. Authority: PRP-005 §4, §5 and §7. Gate outcomes are recorded here as they are obtained; a criterion is marked in `ACCEPTANCE-STATUS.md` only from executed evidence, and none of PRP-005's criteria is marked verified before the milestone gate run.

## 1. Cache and independent observations (A02, gate A-G03)

Criteria: T-399, T-412, T-437, T-438, T-446. Scope: PRP-005 A02. Sharing across applications: AD-408. Contract: TC-062 (Freshness, Sharing).

### 1.1 What was added

- **Reuse of derived results.** `document_render`, `document_media`, `image_transform` and `image_ocr` keep the artifacts they made for an owner and answer an identical later request with them instead of deriving again (`service/derived_reuse.py`). The key is the owner (application, user, agent and instance), the original, the producer, the provider instance and the request's processing inputs. An entry ends with any of its artifacts: a released, expired or revoked artifact is never reused. Nothing is reused across owners, including under `retrieval.cache_sharing`. Identical concurrent requests of one owner make one result. A waiter waits no longer than its own deadline and then answers a retryable `timeout`. The index is in memory, bounded to 4096 entries, and lost on restart.
- **Recognized frames.** `image_ocr` keeps each frame it recognized completely as a `structured` artifact (`application/json`, `service/ocr_frames.py`). A later window answers stored frames from those artifacts and recognizes only the rest, numbering the blocks in one reading order. An answer made only of stored frames gives the time the earliest of them was recognized and their coverage description. A stored frame that fails its closed validation answers `integrity_error`. When the store refuses a frame, the text is still answered and nothing is kept.
- **Bounded waits.** A request waiting for an identical one, on the per-(owner, original) lock of parsed text, pages and sheets or on a reuse key, waits no longer than its own deadline, and then derives only in the time the wait left.
- **Serving record.** Reuse follows the serving instance's current processing record. A page made under an earlier record keeps delivering its bytes and record but is not answered for the current one.

### 1.2 Results

Branch `prp005-a02`, Python 3.15.2. Commits `52b4038` to `ffaba2d`. The browser rows ran at `ee5338b`; the later commits change no browser-lab code or fixture.

| Check | Command | Environment | Outcome |
|---|---|---|---|
| Repository check (lint, types, suite) | `scripts/check.sh -q` | host, WSL2, no browser runtime | 6449 passed, 412 skipped (browser runtime not installed: 162 lines; slow: 36 lines; absent alternative browsers and seccomp variants: the rest), exit 0, 18 min 32 s, at `ffaba2d` |
| Slow tests | `uv run --locked --extra layout pytest --run-slow -m slow -q` | host | 88 passed, 2 skipped (browser runtime not installed), exit 0 |
| End-to-end cache scenarios | `pytest -p no:cacheprovider --gate=A-G03 --run-slow -q tests/integration/browser/test_cache_gates.py` in `grenslan:browser-test`, run with the container flags of `scripts/browser-gates.sh` | browser test image, `--network none`, read-only, seccomp `docker/seccomp.json` | 6 passed (each of three scenarios over REST and MCP), 33 s |
| Browser regression | the same container, `--gate=R-G03` … `--gate=R-G25 --gate=A-G03 --run-slow` over the whole suite | browser test image | 1293 passed, 1 skipped (runs only under the no-browser-sandbox seccomp profile), exit 0, 33 min 13 s |

`scripts/browser-gates.sh` selects only the retrieval gates and then merges a host run of the retrieval milestone, so it does not select A-G03. The container runs above use its flags directly. Adding the artifacts gates to it belongs to the milestone gate tooling.

### 1.3 End-to-end scenarios

`tests/integration/browser/test_cache_gates.py` drives the service over REST and over MCP against the outbound fixture server:

- A repeat of a page is a `hit` with the same `capture_id`. A `revalidate` after the origin answers 304 to the sent `If-None-Match` is `revalidated`. `cache_only` answers with no request to the origin, or `not_found` for a page never kept. Two `fresh_independent` opens are two live captures with distinct artifacts, each delivering the page's bytes. A changed page leaves the earlier artifact delivering the earlier bytes.
- Under `cache_sharing: application`, a public page acquired by one user is a `hit` for another user of the same application, who gets their own artifact ID. A `Cache-Control: private` or `no-store` page is acquired live for them. A caller of another application gets `not_found` from `cache_only`.
- Two concurrent identical calls make one request to the origin, and the second is a `hit` with the `coalesced` condition and the same capture. Over REST, a waiter whose client disconnects leaves the leader's acquisition complete and live.

### 1.4 Limitations

- Processing-setting variation is shown with one content provider instance per format, since the harness registers one. The instance is part of every key (`ReuseKey.provider_id`), and a result is kept only when the instance that served it is the one the key names (tested by making a derivation report another instance). An instance's processing record is fixed while the service runs, since provider configuration is not reloaded, so the instance stands for its record in the key.
- The render size-bound variants (`max_width`, `max_height`) are shown to derive again, but not to differ in output, because the stand-in PDF worker ignores size bounds.
- T-437's public-indexing clause has no path to test: Grenslan publishes no index.
- Reuse and the retrieval cache are in memory and lost on restart.
