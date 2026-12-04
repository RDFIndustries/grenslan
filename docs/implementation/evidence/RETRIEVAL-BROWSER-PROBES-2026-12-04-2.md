# Browser observation probe output

Captured standard output of two passing tests in the recorded browser gate run of RETRIEVAL-VALIDATION §15.6, copied verbatim from that run's log; pytest prints it because the run was made with `-rA`. The run's gate evidence is [`RETRIEVAL-GATES-2026-12-04-partial-5.md`](RETRIEVAL-GATES-2026-12-04-partial-5.md). It supersedes [`RETRIEVAL-BROWSER-PROBES-2026-12-04.md`](RETRIEVAL-BROWSER-PROBES-2026-12-04.md), the output of the run on `390e2ad`.

| Fact | Value |
|---|---|
| command | `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G18 --gate=R-G19 --gate=R-G22 -rA` |
| git_commit | 4f9866dfd134540ae10d25481056f8c3e80d40a7 (tree clean) |
| run image | sha256:f927bf463f2eb2862bf12d99fed96f67a09ffaf5dcc2c993d910dbdaf00dc495 |
| run date | 2026-12-04T18:11:31Z |
| tests | `tests/integration/browser/test_browser_observation.py::test_hidden_headings_and_links_are_not_reported`, `tests/integration/browser/test_real_browser_sessions.py::test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` |

`peak_rss_kib_*` is the peak resident set size of the Python process running the service (`getrusage(RUSAGE_SELF).ru_maxrss`, KiB); the Playwright driver's and the browser's own memory is not counted. `navigate_seconds` and `seconds` are the navigation's and the observe's durations; the deadline is 30 s.

```text
_______________ test_hidden_headings_and_links_are_not_reported ________________
----------------------------- Captured stdout call -----------------------------
offscreen link reported: True
_______ test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page ________
----------------------------- Captured stdout call -----------------------------
shadow-root check probe, default deadline 30.0 s:
  100000 nodes: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.454, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.053, "peak_rss_kib_before": 178444, "peak_rss_kib_change": 76, "same_session_then": ["completed", "completed"], "same_session_then_codes": [[], []]}
  1000 levels: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.069, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.023, "peak_rss_kib_before": 178520, "peak_rss_kib_change": 0, "same_session_then": ["completed", "completed"], "same_session_then_codes": [[], []]}
  2000 levels: {"navigate": "interrupted", "navigate_codes": ["interrupted"], "navigate_seconds": 2.071, "observe": "failed", "codes": ["not_found"], "messages": ["no browser session with this ID is available to this context"], "shadow_check": "no observation", "seconds": 0.0, "peak_rss_kib_before": 178520, "peak_rss_kib_change": 0, "same_session_then": ["failed", "failed"], "same_session_then_codes": [["not_found"], ["not_found"]]}
```
