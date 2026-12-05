# Browser observation probe output

Captured standard output of seven passing tests in the recorded browser gate run of RETRIEVAL-VALIDATION §15.6, copied verbatim from that run's log; pytest prints it because the run was made with `-rA`. The run's gate evidence is [`RETRIEVAL-GATES-2026-12-05-partial-3.md`](RETRIEVAL-GATES-2026-12-05-partial-3.md). It supersedes [`RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md`](RETRIEVAL-BROWSER-PROBES-2026-12-04-5.md), the output of the run on `646ecc9`, whose trial tables of CDP reply sizes stay there. Navigation reads the title in an isolated world, cut in the page, and page addresses over `MAX_URL_CHARS` are failed retrievals; a title of 10 Mi UTF-16 units and a `pushState` address of 64 Mi characters are added.

| Fact | Value |
|---|---|
| command | `scripts/browser-gates.sh --gate=R-G06 --gate=R-G07 --gate=R-G11 --gate=R-G18 --gate=R-G19 --gate=R-G22 -rA` |
| git_commit | 3d215b1365602d13a4494d74b9cc1172bc0aa8c2 (tree clean) |
| run image | sha256:33faa9d9c1b5400ec35364b4a3e8357ac5ba40a0e73bddc4d4a1aed189e9d801 |
| run date | 2026-12-05T02:58:07Z |
| tests | `tests/integration/browser/test_browser_navigation.py::test_a_title_of_ten_mebi_characters_is_cut_in_the_page` (two cases), `tests/integration/browser/test_browser_navigation.py::test_a_page_that_moves_to_an_address_of_sixty_four_mebi_characters_fails_its_navigation`, `tests/integration/browser/test_browser_observation.py::test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them`, `tests/integration/browser/test_browser_observation.py::test_a_page_whose_address_grew_to_sixty_four_mebi_characters_is_not_observed`, `tests/integration/browser/test_browser_observation.py::test_hidden_headings_and_links_are_not_reported`, `tests/integration/browser/test_real_browser_sessions.py::test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page` |

`peak_rss_kib_*` and "peak RSS" are the peak resident set size of the Python process running the service (`getrusage(RUSAGE_SELF).ru_maxrss`, KiB); the Playwright driver's and the browser's own memory is not counted. Being a high-water mark, it shows growth only past the process's earlier peak. `navigate_seconds` and `seconds` are the navigation's and the observe's durations; the deadline is 30 s. The `pushState` address reaches the service through Playwright's own channel (67 108 890 characters in `page.url`) before the controller's check refuses it; the observation's 0.000 s is that check answering before any CDP call.

```text
________ test_a_title_of_ten_mebi_characters_is_cut_in_the_page[ascii] _________
----------------------------- Captured stdout call -----------------------------
title of 10485760 UTF-16 units ('t'): navigate completed in 0.187 s, title 1025 code points, peak RSS 177428 KiB before, change 696 KiB
________ test_a_title_of_ten_mebi_characters_is_cut_in_the_page[astral] ________
----------------------------- Captured stdout call -----------------------------
title of 10485760 UTF-16 units ('\U0001f600'): navigate completed in 0.230 s, title 1025 code points, peak RSS 177384 KiB before, change 732 KiB
_ test_a_page_that_moves_to_an_address_of_sixty_four_mebi_characters_fails_its_navigation _
----------------------------- Captured stdout call -----------------------------
64 Mi-character pushState address: navigate failed in 4.555 s
_ test_elements_with_megabyte_attributes_are_listed_promptly_without_transferring_them _
----------------------------- Captured stdout call -----------------------------
200 links with 1 Mi-character id, class and attribute: observe partial in 0.042 s, peak RSS 177096 KiB before, change 0 KiB
_ test_a_page_whose_address_grew_to_sixty_four_mebi_characters_is_not_observed _
----------------------------- Captured stdout call -----------------------------
64 Mi-character pushState address (67108890 characters in page.url): observe failed in 0.000 s
_______________ test_hidden_headings_and_links_are_not_reported ________________
----------------------------- Captured stdout call -----------------------------
offscreen link reported: True
_______ test_the_shadow_root_check_on_a_very_large_and_a_very_deep_page ________
----------------------------- Captured stdout call -----------------------------
shadow-root check probe, default deadline 30.0 s:
  100000 nodes: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.473, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.069, "peak_rss_kib_before": 179312, "peak_rss_kib_change": 16, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  1000000 comments: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.429, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.082, "peak_rss_kib_before": 179328, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  64 Mi-character attribute: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.122, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.023, "peak_rss_kib_before": 179360, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  closed root of 2000000 comments: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.915, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.044, "peak_rss_kib_before": 179364, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  closed root of a 300 Mi-character attribute: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.271, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.028, "peak_rss_kib_before": 179364, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  25000 date inputs: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 3.196, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.117, "peak_rss_kib_before": 179364, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  1000 levels: {"navigate": "completed", "navigate_codes": [], "navigate_seconds": 0.075, "observe": "partial", "codes": ["unsupported_capability"], "messages": ["whether the page has content in shadow roots could not be determined"], "shadow_check": "could not be determined", "seconds": 0.024, "peak_rss_kib_before": 179368, "peak_rss_kib_change": 0, "same_session_then": ["completed", "partial"], "same_session_then_codes": [[], ["unsupported_capability"]]}
  2000 levels: {"navigate": "interrupted", "navigate_codes": ["interrupted"], "navigate_seconds": 2.0, "observe": "failed", "codes": ["not_found"], "messages": ["no browser session with this ID is available to this context"], "shadow_check": "no observation", "seconds": 0.0, "peak_rss_kib_before": 179372, "peak_rss_kib_change": 0, "same_session_then": ["failed", "failed"], "same_session_then_codes": [["not_found"], ["not_found"]]}
```
