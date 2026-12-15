# Extraction validation (PRP-003)

This is the validation record for the structured extraction milestone (PRP-003). Each section records what one work package established, the commands run and their results. Gate evidence is mapped to the extraction gates E-G01 to E-G08 (PRP-003 §7).

## 1. Preflight: parsers and dependencies (E01)

**Authority:** AD-382, AD-389, AD-403; PC-052, PC-054; PRP-003 §4.

### 1.1 Selected parsers

Resolved from PyPI on 2026-12-15 for Python 3.15 and locked in `uv.lock`.

| Package | Version | License | Role |
|---|---|---|---|
| trafilatura | 2.4.0 | Apache-2.0 | Reference HTML extractor (AD-382): main content, headings, links, lists, tables, code and metadata |
| lxml | 6.1.3 | BSD-3-Clause (compiled libraries: MIT, Zlib, LGPL-2.1-or-later for GNU libiconv) | DOM parsing for Trafilatura and structural HTML; pinned to the version bundled SearXNG uses |
| courlan | 1.5.0 | Apache-2.0 | Trafilatura: URL normalization of extracted links |
| htmldate | 1.11.0 | Apache-2.0 | Trafilatura: publication date metadata |
| dateparser | 1.5.1 | BSD-3-Clause | htmldate: date parsing |
| regex | 2026.12.10 | Apache-2.0 AND CNRI-Python | dateparser: regular expressions (compiled, own code) |
| pytz, tzlocal | 2026.6, 5.4.5 | MIT | dateparser: time zones |
| charset-normalizer | 3.5.3 | MIT | Trafilatura: encoding detection (compiled, own code) |
| urllib3, certifi | 2.8.1, 2026.11.20 | MIT, MPL-2.0 | Trafilatura's fetching, which Grenslan never uses: the worker gives Trafilatura bytes and has no network |
| defusedxml | 0.7.1 | PSF | Restricted XML parsing (E02) |
| markdown-it-py, mdurl | 4.3.0, 0.1.2 | MIT | Markdown structure (E02) |

jusText is no longer a dependency of Trafilatura 2.x and is not installed. The notices check (`packaging/notices/notices.py check`) passes for the runtime environment with `regex` and `charset-normalizer` recorded as wheels with only their own compiled code; `lxml`'s compiled libraries were already recorded for SearXNG's identical wheel. `DEPENDENCIES.md` records the packages and the LGPL obligation for GNU libiconv.

### 1.2 Parser worker measurements

Recorded when the worker exists (§2).
