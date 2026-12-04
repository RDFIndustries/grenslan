# Browser observation probe output

Captured standard output of two passing tests in the recorded browser gate run of RETRIEVAL-VALIDATION §15.6, copied verbatim from that run's log; pytest prints it because the run was made with `-rA`. The run's gate evidence is [`RETRIEVAL-GATES-2026-12-04-partial-3.md`](RETRIEVAL-GATES-2026-12-04-partial-3.md).

| Fact | Value |
|---|---|
| command | `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G18 --gate=R-G19 --gate=R-G22 -rA` |
| git_commit | 390e2ad541e4c8b7ff064db5294015840c489eb2 (tree clean) |
| run image | sha256:14d2de33dae9016fba71e2c2075b2f24faa28590949940bd265ff00e8e06ff17 |
| run date | 2026-12-04T17:01:28Z |
| tests | `tests/integration/browser/test_browser_observation.py::test_hidden_headings_and_links_are_not_reported`, `tests/integration/browser/test_real_browser_sessions.py::test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` |

`peak_rss_kib_*` is the peak resident set size of the Python process running the service (`getrusage(RUSAGE_SELF).ru_maxrss`, KiB); the Playwright driver's and the browser's own memory is not counted. `seconds` is the observe's duration; the deadline is 30 s.

```text
==================================== PASSES ====================================
_______________ test_hidden_headings_and_links_are_not_reported ________________
----------------------------- Captured stdout call -----------------------------
offscreen link reported: True
_______ test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page ________
----------------------------- Captured stdout call -----------------------------
shadow-root check probe, default deadline 30.0 s:
  100000 nodes: {"navigate": "completed", "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.052, "peak_rss_kib_before": 176512, "peak_rss_kib_change": 12, "same_session_then": ["completed", "completed"]}
  1000 levels: {"navigate": "completed", "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.03, "peak_rss_kib_before": 176524, "peak_rss_kib_change": 0, "same_session_then": ["completed", "completed"]}
  2000 levels: {"navigate": "completed", "observe": "timed_out", "codes": ["timeout"], "messages": ["the provider did not answer in time"], "shadow_check": "no observation", "seconds": 30.018, "peak_rss_kib_before": 176524, "peak_rss_kib_change": 0, "same_session_then": ["failed", "timed_out"]}
```
