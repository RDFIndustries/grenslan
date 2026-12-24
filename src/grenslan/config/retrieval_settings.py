"""Operator settings for web acquisition and traversal (TC-018, TC-062, TC-063).

The provider configuration schema validates the ``retrieval`` section: its
minimums, the closed set of keys and the challenge policy values. An absent
section or key takes the default stated here, which matches the schema.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from grenslan.config.provider_config import ProviderConfig

ChallengePolicy = Literal["refuse", "allow_passive", "allow_checkbox"]
CacheSharing = Literal["owner", "application", "all_applications"]
RobotsPolicy = Literal["ignore", "respect"]


@dataclass(frozen=True, slots=True)
class RetrievalSettings:
    max_batch_urls: int = 10
    batch_concurrency: int = 2
    auto_render: bool = True
    auto_render_max_text_chars: int = 200
    auto_render_inspect_bytes: int = 1048576
    challenges: ChallengePolicy = "refuse"
    challenge_wait_ms: int = 10000
    max_origin_hold_ms: int = 600000
    max_origin_holds: int = 4096
    reuse_ms: int = 600000
    cache_max_entries: int = 1000
    cache_sharing: CacheSharing = "owner"
    robots: RobotsPolicy = "ignore"
    max_traverse_pages: int = 50
    max_traverse_depth: int = 5
    traverse_read_bytes: int = 2097152
    traverse_text_chars: int = 100000
    max_traverse_documents: int = 200
    max_traverse_links_per_page: int = 2000


def retrieval_settings(config: ProviderConfig) -> RetrievalSettings:
    """The ``retrieval`` section with defaults for whatever it leaves out.

    ``config`` must already have passed schema validation; the values are not checked again.
    """
    return RetrievalSettings(**dict(config.data.get("retrieval", {})))
