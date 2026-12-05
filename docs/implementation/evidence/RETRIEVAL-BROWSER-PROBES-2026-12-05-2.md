# Browser observation probe output

Captured standard output of seven passing tests in the recorded browser gate run of RETRIEVAL-VALIDATION §15.6, copied verbatim from that run's log; pytest prints it because the run was made with `-rA`. The run's gate evidence is [`RETRIEVAL-GATES-2026-12-05-partial-5.md`](RETRIEVAL-GATES-2026-12-05-partial-5.md). It supersedes [`RETRIEVAL-BROWSER-PROBES-2026-12-05.md`](RETRIEVAL-BROWSER-PROBES-2026-12-05.md), the output of the run on `3d215b1`; the trial tables of CDP reply sizes stay in [`RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md`](RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md). The two tests of a 64 Mi-character `pushState` address also print whether the page's `crash` event was set before and after the session's next navigation and whether the browser was still connected after it.

| Fact | Value |
|---|---|
| command | `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G18 --gate=R-G19 --gate=R-G22 -rA` |
| git_commit | 5787a52d577bbdb0839ad3a08be32b0a1814ea29 (tree clean) |
| run image | sha256:a72cb04582bee1ed584b8ab96cc289ac52338af5d244d45c36c87725f6ca5c82 |
| run date | 2026-12-05T04:44:17Z |
| tests | `tests/integration/browser/test_browser_navigation.py::test_a_title_of_ten_mebi_characters_is_cut_in_the_page` (two cases), `tests/integration/browser/test_browser_navigation.py::test_a_page_that_moves_to_an_address_of_sixty_four_mebi_characters_fails_its_navigation`, `tests/integration/browser/test_browser_observation.py::test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them`, `tests/integration/browser/test_browser_observation.py::test_a_page_whose_address_grew_to_sixty_four_mebi_characters_is_not_observed`, `tests/integration/browser/test_browser_observation.py::test_hidden_headings_and_links_are_not_reported`, `tests/integration/browser/test_real_browser_sessions.py::test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` |

`peak_rss_kib_*` and "peak RSS" are the peak resident set size of the Python process running the service (`getrusage(RUSAGE_SELF).ru_maxrss`, KiB); the Playwright driver's and the browser's own memory is not counted. Being a high-water mark, it shows growth only past the process's earlier peak. `navigate_seconds` and `seconds` are the navigation's and the observe's durations; the deadline is 30 s. The `pushState` address reaches the service through Playwright's own channel (67 108 890 characters in `page.url`) before the controller's check refuses it; the observation's 0.000 s is that check answering before any CDP call.

```text
________ test_a_title_of_ten_mebi_characters_is_cut_in_the_page[ascii] _________
----------------------------- Captured stdout call -----------------------------
title of 10485760 UTF-16 units ('t'): navigate completed in 0.164 s, title 1025 code points, peak RSS 175540 KiB before, change 952 KiB
________ test_a_title_of_ten_mebi_characters_is_cut_in_the_page[astral] ________
----------------------------- Captured stdout call -----------------------------
title of 10485760 UTF-16 units ('\U0001f600'): navigate completed in 0.220 s, title 1025 code points, peak RSS 175544 KiB before, change 884 KiB
_ test_a_page_that_moves_to_an_address_of_sixty_four_mebi_characters_fails_its_navigation _
----------------------------- Captured stdout call -----------------------------
64 Mi-character pushState address: navigate failed in 4.931 s; next navigation interrupted, crash event before it False, after it True, browser connected after it True
_ test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them _
----------------------------- Captured stdout call -----------------------------
200 links with 1 Mi-character id, class and attribute: observe partial in 0.048 s, peak RSS 175188 KiB before, change 0 KiB
_ test_a_page_whose_address_grew_to_sixty_four_mebi_characters_is_not_observed _
----------------------------- Captured stdout call -----------------------------
64 Mi-character pushState address (67108890 characters in page.url): observe failed in 0.000 s; next navigation interrupted, crash event before it False, after it True, browser connected after it True
_______________ test_hidden_headings_and_links_are_not_reported ________________
----------------------------- Captured stdout call -----------------------------
offscreen link reported: True
_______ test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page ________
----------------------------- Captured stdout call -----------------------------
shadow-root check probe, default deadline 30.0 s:
  100000 nodes: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.463, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.061, "peak_rss_kib_before": 177116, "peak_rss_kib_change": 12, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  1000000 comments: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.43, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.077, "peak_rss_kib_before": 177132, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  64 Mi-character attribute: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.107, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.024, "peak_rss_kib_before": 177132, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  closed root of 2000000 comments: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.902, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.029, "peak_rss_kib_before": 177132, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  closed root of a 300 Mi-character attribute: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.248, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.025, "peak_rss_kib_before": 177132, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  25000 date inputs: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 3.071, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.19, "peak_rss_kib_before": 177132, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  1000 levels: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.077, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.031, "peak_rss_kib_before": 177216, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  2000 levels: {"navigate": "interrupted", "navigate_codes": ["interrupted"], "navigate_seconds": 2.285, "observe": "failed", "codes": ["not_found"], "messages": ["no browser session with this ID is available to this context"], "shadow_check": "no observation", "seconds": 0.0, "peak_rss_kib_before": 177396, "peak_rss_kib_change": 0, "same_session_then": ["failed", "failed"], "same_session_then_codes": [["not_found"], ["not_found"]]}
```

## Trial: the session after a long `pushState` address

A throwaway trial, not committed, ran once before `3d215b1` was committed, in the browser test image built from that change, under the browser-gates confinement flags and without a results mount; it wrote no evidence. In each case a new session navigated to a small page, the test drove `history.pushState` to a path of the given length through Playwright, waited 2 s, read the page's state, evaluated `location.pathname.length` in the page and then navigated the session to a small page with `PlaywrightController.navigate`.

| Path length | `page.url` length | Page closed | `crash` event before the next navigation | Browser connected before it | Next navigation | `crash` event after it |
|---|---|---|---|---|---|---|
| 1 Mi | 1 048 602 | no | no | yes | `completed` | no |
| 3 Mi | 3 145 754 | no | no | yes | `completed` | no |
| 64 Mi | 67 108 890 | no | no | yes | `interrupted`, "the browser session's browser was lost" | yes |

The page still answered `location.pathname.length` (1 048 577, 3 145 729 and 67 108 865) before the next navigation in all three cases. The committed tests above assert the 64 Mi row's crash event and connection.
