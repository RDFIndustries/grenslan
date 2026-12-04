# Browser observation probe output

Captured standard output of two passing tests in the recorded browser gate run of RETRIEVAL-VALIDATION §15.6, copied verbatim from that run's log; pytest prints it because the run was made with `-rA`. The run's gate evidence is [`RETRIEVAL-GATES-2026-12-04-partial-7.md`](RETRIEVAL-GATES-2026-12-04-partial-7.md). It supersedes [`RETRIEVAL-BROWSER-PROBES-2026-12-04-2.md`](RETRIEVAL-BROWSER-PROBES-2026-12-04-2.md), the output of the run on `4f9866d`, and adds two pages beyond the shadow-root check's node and character bounds: one of 1 000 000 comments and one with a single attribute of 64 Mi characters.

| Fact | Value |
|---|---|
| command | `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G18 --gate=R-G19 --gate=R-G22 -rA` |
| git_commit | 122902a2e404177c9f173b2af3c4c4c027504a06 (tree clean) |
| run image | sha256:2308c7111a3282813fb600aaf579669bc9c9557ab781c39acd87948c72a78d1b |
| run date | 2026-12-04T19:50:47Z |
| tests | `tests/integration/browser/test_browser_observation.py::test_hidden_headings_and_links_are_not_reported`, `tests/integration/browser/test_real_browser_sessions.py::test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` |

`peak_rss_kib_*` is the peak resident set size of the Python process running the service (`getrusage(RUSAGE_SELF).ru_maxrss`, KiB); the Playwright driver's and the browser's own memory is not counted. Being a high-water mark, it shows growth only past the process's earlier peak. `navigate_seconds` and `seconds` are the navigation's and the observe's durations; the deadline is 30 s.

```text
_______________ test_hidden_headings_and_links_are_not_reported ________________
----------------------------- Captured stdout call -----------------------------
offscreen link reported: True
_______ test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page ________
----------------------------- Captured stdout call -----------------------------
shadow-root check probe, default deadline 30.0 s:
  100000 nodes: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.532, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.078, "peak_rss_kib_before": 177444, "peak_rss_kib_change": 16, "same_session_then": ["completed", "completed"], "same_session_then_codes": [[], []]}
  1000000 comments: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.418, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.076, "peak_rss_kib_before": 177460, "peak_rss_kib_change": 0, "same_session_then": ["completed", "completed"], "same_session_then_codes": [[], []]}
  64 Mi-character attribute: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.102, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.027, "peak_rss_kib_before": 177464, "peak_rss_kib_change": 0, "same_session_then": ["completed", "completed"], "same_session_then_codes": [[], []]}
  1000 levels: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.083, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.029, "peak_rss_kib_before": 177464, "peak_rss_kib_change": 0, "same_session_then": ["completed", "completed"], "same_session_then_codes": [[], []]}
  2000 levels: {"navigate": "interrupted", "navigate_codes": ["interrupted"], "navigate_seconds": 2.204, "observe": "failed", "codes": ["not_found"], "messages": ["no browser session with this ID is available to this context"], "shadow_check": "no observation", "seconds": 0.0, "peak_rss_kib_before": 177704, "peak_rss_kib_change": 0, "same_session_then": ["failed", "failed"], "same_session_then_codes": [["not_found"], ["not_found"]]}
```
