# Browser observation probe output

Captured standard output of two passing tests in the recorded browser gate run of RETRIEVAL-VALIDATION §15.6, copied verbatim from that run's log; pytest prints it because the run was made with `-rA`. The run's gate evidence is [`RETRIEVAL-GATES-2026-12-04-partial-9.md`](RETRIEVAL-GATES-2026-12-04-partial-9.md). It supersedes [`RETRIEVAL-BROWSER-PROBES-2026-12-04-3.md`](RETRIEVAL-BROWSER-PROBES-2026-12-04-3.md), the output of the run on `122902a`. The observation never reads the document's nodes over CDP, and adds three pages: one whose closed shadow root holds 2 000 000 comments, one whose closed shadow root holds an element with a single attribute of 300 Mi characters, and one of 25 000 date inputs, each of which the browser gives a shadow tree of its own.

| Fact | Value |
|---|---|
| command | `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G18 --gate=R-G19 --gate=R-G22 -rA` |
| git_commit | aafffdd56e2026f2e19950b1dc65e43c68012ab9 (tree clean) |
| run image | sha256:13f0c34e64b76a7b2ad0644d45bc82118cb40e0b6fc366e660958d8d304747c1 |
| run date | 2026-12-04T21:03:36Z |
| tests | `tests/integration/browser/test_browser_observation.py::test_hidden_headings_and_links_are_not_reported`, `tests/integration/browser/test_real_browser_sessions.py::test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` |

`peak_rss_kib_*` is the peak resident set size of the Python process running the service (`getrusage(RUSAGE_SELF).ru_maxrss`, KiB); the Playwright driver's and the browser's own memory is not counted. Being a high-water mark, it shows growth only past the process's earlier peak. `navigate_seconds` and `seconds` are the navigation's and the observe's durations; the deadline is 30 s.

```text
_______________ test_hidden_headings_and_links_are_not_reported ________________
----------------------------- Captured stdout call -----------------------------
offscreen link reported: True
_______ test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page ________
----------------------------- Captured stdout call -----------------------------
shadow-root check probe, default deadline 30.0 s:
  100000 nodes: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.479, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.065, "peak_rss_kib_before": 176096, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  1000000 comments: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.395, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.066, "peak_rss_kib_before": 176096, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  64 Mi-character attribute: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.093, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.021, "peak_rss_kib_before": 176096, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  closed root of 2000000 comments: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.767, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.022, "peak_rss_kib_before": 176096, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  closed root of a 300 Mi-character attribute: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.323, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.026, "peak_rss_kib_before": 176096, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  25000 date inputs: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 6.493, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.099, "peak_rss_kib_before": 176096, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  1000 levels: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.116, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.029, "peak_rss_kib_before": 176096, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  2000 levels: {"navigate": "interrupted", "navigate_codes": ["interrupted"], "navigate_seconds": 2.331, "observe": "failed", "codes": ["not_found"], "messages": ["no browser session with this ID is available to this context"], "shadow_check": "no observation", "seconds": 0.0, "peak_rss_kib_before": 176096, "peak_rss_kib_change": 0, "same_session_then": ["failed", "failed"], "same_session_then_codes": [["not_found"], ["not_found"]]}
```

## Trial: locating closed shadow roots over CDP

Before this run, a throwaway trial (not committed) opened a session through the confined worker in the browser test image, under the same `docker run` confinement flags and writing no evidence, and sent CDP commands from the service's own CDP session to a page with a closed shadow root (holding a nested closed root), an open root, two date inputs, 2 000 comments, and a host and a sibling each with a 1 000 000-character attribute. Sizes are of the JSON-encoded reply or event parameters as received in the Python process.

| Command | Reply | Events | Finding |
|---|---|---|---|
| `DOM.performSearch` before any `DOM.getDocument` | error | none | "DOM agent is not enabled" |
| `DOM.getDocument` `depth: 0` | 281 B | none | the document node alone |
| `DOM.performSearch` (`needle`, `*`, `//*`, `inclosed`, `deeper`, `input`, `webkit-datetime-edit`), `includeUserAgentShadowDOM` false and true | 38–40 B each | none | `resultCount` counts nodes inside both nested closed roots; with `includeUserAgentShadowDOM` false it leaves out the date inputs' shadow trees (`webkit-datetime-edit`: 0 against 14) |
| `DOM.getSearchResults` `fromIndex 0`, `toIndex 1` (a node in the nested closed root) | 19 B | five `DOM.setChildNodes`: 387, 354, 2 260 410, 769 and 358 B (2 262 278 B) | the path push carries every child of each ancestor with its full attributes: not bounded |
| `DOM.describeNode` of the host's object, `depth 0`, with and without `pierce` | 1 000 370 B | none | names the closed root (`backendNodeId`, `shadowRootType: closed`, `childNodeCount`) without its content, but carries the host's attributes in full: not bounded |
| `DOM.describeNode` of the sibling's object | 1 000 180 B | none | any element's description carries its attributes in full |
| `DOM.resolveNode` of the closed root's `backendNodeId` into the isolated world | 152 B | none | a `ShadowRoot` (`mode: closed`, two children) that a script in the isolated world can walk |
| `Runtime.getProperties` of the host's object (own properties) | 197 B | none | no shadow root; the only internal property is `[[Prototype]]` |

No command located closed roots with every reply and event bounded independently of the page's content, so the observation never reads the document's nodes and reports closed shadow roots undetermined.
