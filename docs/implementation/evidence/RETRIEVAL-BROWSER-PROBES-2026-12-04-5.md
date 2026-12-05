# Browser observation probe output

Captured standard output of three passing tests in the recorded browser gate run of RETRIEVAL-VALIDATION §15.6, copied verbatim from that run's log; pytest prints it because the run was made with `-rA`. The run's gate evidence is [`RETRIEVAL-GATES-2026-12-05-partial.md`](RETRIEVAL-GATES-2026-12-05-partial.md). It supersedes [`RETRIEVAL-BROWSER-PROBES-2026-12-04-4.md`](RETRIEVAL-BROWSER-PROBES-2026-12-04-4.md), the output of the run on `aafffdd`. Listed elements are kept as wrapper objects and never described, and a page of 200 links whose id, class list and a data attribute each hold 1 Mi characters is added.

| Fact | Value |
|---|---|
| command | `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G18 --gate=R-G19 --gate=R-G22 -rA` |
| git_commit | 646ecc94871416befe444daea665cc59d7c93c27 (tree clean) |
| run image | sha256:abdb50416fb72df571fe55282db99259572bfe9118cc8900d24e101054c2f2a8 |
| run date | 2026-12-04T23:46:56Z |
| tests | `tests/integration/browser/test_browser_observation.py::test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them`, `tests/integration/browser/test_browser_observation.py::test_hidden_headings_and_links_are_not_reported`, `tests/integration/browser/test_real_browser_sessions.py::test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` |

`peak_rss_kib_*` and "peak RSS" are the peak resident set size of the Python process running the service (`getrusage(RUSAGE_SELF).ru_maxrss`, KiB); the Playwright driver's and the browser's own memory is not counted. Being a high-water mark, it shows growth only past the process's earlier peak. `navigate_seconds` and `seconds` are the navigation's and the observe's durations; the deadline is 30 s.

```text
_ test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them _
----------------------------- Captured stdout call -----------------------------
200 links with 1 Mi-character id, class and attribute: observe partial in 0.045 s, peak RSS 174972 KiB before, change 0 KiB
_______________ test_hidden_headings_and_links_are_not_reported ________________
----------------------------- Captured stdout call -----------------------------
offscreen link reported: True
_______ test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page ________
----------------------------- Captured stdout call -----------------------------
shadow-root check probe, default deadline 30.0 s:
  100000 nodes: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.527, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.07, "peak_rss_kib_before": 176808, "peak_rss_kib_change": 12, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  1000000 comments: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.5, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.088, "peak_rss_kib_before": 176852, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  64 Mi-character attribute: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.109, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.031, "peak_rss_kib_before": 177204, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  closed root of 2000000 comments: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.858, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.031, "peak_rss_kib_before": 177236, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  closed root of a 300 Mi-character attribute: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.242, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.034, "peak_rss_kib_before": 177256, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  25000 date inputs: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 5.808, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.111, "peak_rss_kib_before": 177292, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  1000 levels: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.097, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.032, "peak_rss_kib_before": 177292, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  2000 levels: {"navigate": "interrupted", "navigate_codes": ["interrupted"], "navigate_seconds": 2.656, "observe": "failed", "codes": ["not_found"], "messages": ["no browser session with this ID is available to this context"], "shadow_check": "no observation", "seconds": 0.0, "peak_rss_kib_before": 177292, "peak_rss_kib_change": 0, "same_session_then": ["failed", "failed"], "same_session_then_codes": [["not_found"], ["not_found"]]}
```

## Trial: element handles as wrapper objects, and the size of every CDP reply

Before the change, a throwaway trial (not committed) opened a session through the confined worker in the browser test image, under the browser-gates `docker run` confinement flags and writing no evidence, and sent CDP commands from a CDP session of the service. Its page lists four elements: a link with an id of 1 000 000 characters, a button with a class list of 1 000 000 characters, a link with a data attribute of 1 000 000 characters and a button whose text holds 1 000 000 characters; the page also sets `window.name` to 1 000 000 characters. Sizes are of the JSON-encoded reply as received in the Python process. No CDP event arrived on the trial's session during any call.

| Command | Reply | Finding |
|---|---|---|
| `Page.getFrameTree` | 458 B | the main frame's `window.name` does not appear |
| `Target.getTargetInfo` | 236 B | `targetId` equals the main frame's ID |
| `Page.createIsolatedWorld` | 25 B | |
| `Runtime.callFunctionOn`, wrappers (element in a non-enumerable property) by reference, `generatePreview` false | 139 B | described as `Array(4)` |
| `Runtime.getProperties` of the wrapper list, own properties, `generatePreview` false | 1 187 B | each entry `Object`, described as "Object" (6 characters), no preview |
| the same with `generatePreview` true | 2 065 B | previews leave out the non-enumerable property |
| the same with default parameters (inherited properties included) | 14 160 B | constant |
| `Runtime.getProperties` of one wrapper (never sent by the observation) | 1 000 424 B | describes the element by its id |
| `Runtime.callFunctionOn` on each wrapper, returning `this.element.tagName` by value | 44 or 49 B | `A`, `BUTTON`, `A`, `BUTTON` |
| wrappers holding the element under a symbol key: list, `getProperties` without and with previews, default | 140 B, 1 192 B, 2 100 B, 14 201 B | as above; `getProperties` of one wrapper 1 000 537 B |
| list of the elements themselves by reference | 141 B | described as `Array(4)` |
| `Runtime.getProperties` of that list, own properties, `generatePreview` false | 2 001 320 B | entries described as `a#iii…` (1 000 002 characters) and `button.ccc…` (1 000 007 characters) |
| the same with `generatePreview` true; with default parameters | 4 002 999 B; 2 014 341 B | |
| `Runtime.callFunctionOn`, the extraction by reference | 120 B | |
| `Runtime.callFunctionOn`, the extraction's data by value (`max_chars` 16 000, limit 201) | 33 113 B | strings cut to 8 192 characters in the page |
| `Runtime.callFunctionOn`, the DOM held by reference; its size; a slice of 65 536 units | 120 B; 78 B; 65 608 B | |
| `Runtime.releaseObjectGroup` | 2 B | |
| a wrapper kept in a second session, called after the first session detached | 44 B | answers `A` |
| that wrapper's ID called from a third session, which holds no objects | error | "Could not find object with given id" |
| that wrapper called after the page loaded a new document | error | "Cannot find context with specified id" |
| `Page.getFrameTree` after `history.pushState` to a path of 1 000 000 characters (title of 1 000 000 characters) | 1 000 458 B | carries the URL |
| `Target.getTargetInfo` on the same page | 1 004 327 B | URL in full, title cut to 4 096 characters |
| `Page.getFrameTree` with 200 frames each named with 10 000 characters | 2 095 876 B | grows with the frames' number, names and URLs |
| `Target.getTargetInfo` on the same page | 238 B | |

A second trial, in the same way, set `document.title` and `history.pushState` paths of increasing length:

| `pushState` path, title | `page.url` in the service | `Target.getTargetInfo` reply | URL and title reported |
|---|---|---|---|
| 2 097 052 characters, 8 Mi characters | 2 097 079 characters | 2 101 379 B | 2 097 079 and 4 096 characters |
| 3 Mi characters, 8 Mi characters | 3 145 755 characters | 4 328 B | 28 characters (the document's URL before `pushState`) and 4 096 characters |
| 64 Mi characters, 1 character | 67 108 891 characters | 233 B | 28 and 1 characters |

`targetId` equalled the main frame's ID in every case. Every reply the observation receives is therefore bounded by a constant or by the request's limits (RETRIEVAL-VALIDATION §15.3); `page.url` is Playwright's own record and is not.
