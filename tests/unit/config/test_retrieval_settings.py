"""Operator settings for web acquisition (TC-062, TC-063)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import ConfigValidationError, validate_provider_config
from grenslan.config.retrieval_settings import RetrievalSettings, retrieval_settings
from grenslan.providers.builtin import builtin_registry

pytestmark = pytest.mark.gate("I-G02")

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"


def configured(**retrieval: Any) -> Any:
    data = copy.deepcopy(read_config_data(SAMPLE))
    data.pop("retrieval", None)
    if retrieval:
        data["retrieval"] = retrieval
    return validate_provider_config(data, builtin_registry().specs())


def test_defaults_when_section_absent() -> None:
    assert retrieval_settings(configured()) == RetrievalSettings(
        max_batch_urls=10,
        batch_concurrency=2,
        auto_render=True,
        auto_render_max_text_chars=200,
        auto_render_inspect_bytes=1048576,
        challenges="refuse",
        challenge_wait_ms=10000,
        max_origin_hold_ms=600000,
        max_origin_holds=4096,
        reuse_ms=600000,
        cache_max_entries=1000,
    )


def test_configured_values_replace_defaults_and_absent_keys_keep_them() -> None:
    settings = retrieval_settings(configured(max_batch_urls=3, challenges="allow_passive", auto_render=False))
    assert settings.max_batch_urls == 3
    assert settings.challenges == "allow_passive"
    assert settings.auto_render is False
    assert settings.batch_concurrency == 2


def test_rejects_unknown_challenge_policy() -> None:
    with pytest.raises(ConfigValidationError) as caught:
        configured(challenges="solve")
    assert any(p.location == "/retrieval/challenges" for p in caught.value.problems)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("max_batch_urls", 0),
        ("batch_concurrency", 0),
        ("auto_render_max_text_chars", -1),
        ("auto_render_inspect_bytes", 1023),
        ("challenge_wait_ms", -1),
        ("max_origin_hold_ms", -1),
        ("max_origin_holds", -1),
        ("reuse_ms", -1),
        ("cache_max_entries", -1),
    ],
)
def test_rejects_values_below_the_minimum(key: str, value: int) -> None:
    with pytest.raises(ConfigValidationError) as caught:
        configured(**{key: value})
    assert any(p.location == f"/retrieval/{key}" for p in caught.value.problems)


def test_accepts_the_minimum_values() -> None:
    settings = retrieval_settings(
        configured(
            max_batch_urls=1,
            batch_concurrency=1,
            auto_render_max_text_chars=0,
            auto_render_inspect_bytes=1024,
            challenge_wait_ms=0,
            max_origin_hold_ms=0,
            max_origin_holds=0,
        )
    )
    assert settings.auto_render_inspect_bytes == 1024
    assert settings.max_origin_hold_ms == 0
    assert settings.max_origin_holds == 0


def test_rejects_an_unknown_key() -> None:
    with pytest.raises(ConfigValidationError):
        configured(solve_captchas=True)


def test_the_retrieval_cache_can_be_turned_off() -> None:
    settings = retrieval_settings(configured(reuse_ms=0, cache_max_entries=0))
    assert (settings.reuse_ms, settings.cache_max_entries) == (0, 0)


def test_cache_sharing_defaults_to_owner() -> None:
    assert retrieval_settings(configured()).cache_sharing == "owner"


@pytest.mark.parametrize("mode", ["owner", "application", "all_applications"])
def test_cache_sharing_accepts_its_modes(mode: str) -> None:
    assert retrieval_settings(configured(cache_sharing=mode)).cache_sharing == mode


def test_rejects_unknown_cache_sharing() -> None:
    with pytest.raises(ConfigValidationError) as caught:
        configured(cache_sharing="everyone")
    assert any(p.location == "/retrieval/cache_sharing" for p in caught.value.problems)


def test_traversal_settings_default_when_absent() -> None:
    settings = retrieval_settings(configured())
    assert (
        settings.robots,
        settings.max_traverse_pages,
        settings.max_traverse_depth,
        settings.traverse_read_bytes,
        settings.traverse_text_chars,
        settings.max_traverse_documents,
        settings.max_traverse_links_per_page,
    ) == ("ignore", 50, 5, 2097152, 100000, 200, 2000)


def test_traversal_settings_reject_zero_and_unknown_robots() -> None:
    with pytest.raises(ConfigValidationError) as caught:
        configured(max_traverse_pages=0)
    assert any(p.location == "/retrieval/max_traverse_pages" for p in caught.value.problems)
    with pytest.raises(ConfigValidationError) as caught:
        configured(robots="obey")
    assert any(p.location == "/retrieval/robots" for p in caught.value.problems)


def test_robots_respect_is_accepted() -> None:
    assert retrieval_settings(configured(robots="respect")).robots == "respect"
