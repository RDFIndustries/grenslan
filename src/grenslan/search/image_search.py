"""``image_search``: image discovery across the configured search providers (TC-011, TC-014, TC-015).

It shares the ``web_search`` pipeline (:mod:`grenslan.search.web_search`):
selection, deadlines, constraint dispositions, merging, cursors, retention
and freshness. What differs:

- The category is always ``images``; only providers that declare it are
  searched.
- Results are image records (:func:`grenslan.search.normalize.image_candidate`).
  Discovery never fetches an original or a thumbnail, and metadata such as a
  licence says nothing about whether the original is still available or may
  be reused. Acquiring an image is ``image_open``.
- Domain constraints are matched against both the image's host and its
  source page's host, so an image hosted on a content network is still found
  by its publishing site; an exclusion applies if either host matches.
- ``min_width`` and ``min_height`` are applied locally to known dimensions;
  results without them are kept, and the disposition says so.
- The result has no ranking field and records have no aggregated rank, as
  the schema defines: one provider keeps its own order and several are
  merged by relevance. Each attribution still carries the provider's rank.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from grenslan.providers import contract as pc
from grenslan.search.normalize import image_candidate
from grenslan.search.ranking import Candidate
from grenslan.search.web_search import WebSearchHandler

REQUESTED_IMAGE_CONSTRAINTS = (
    "language", "region", "include_domains", "exclude_domains", "safe_search", "min_width", "min_height",
)  # fmt: skip


class ImageSearchHandler(WebSearchHandler):
    tool = "image_search"
    requested_constraints = REQUESTED_IMAGE_CONSTRAINTS
    reports_ranking = False
    domain_scope = "applied to the results the providers returned, matching the image or its source page host"

    def _category(self, parameters: Mapping[str, Any]) -> pc.Category:
        return "images"

    def _normalize(self, provider: str, discovery: pc.Discovery) -> Candidate | None:
        return image_candidate(provider, discovery, self._cleaner)
