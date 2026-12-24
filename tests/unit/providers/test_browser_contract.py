"""Browser contract records reject non-positive geometry, scale and lifetime."""

from __future__ import annotations

import pytest

from grenslan.providers.contract import BrowserPage, BrowserProfile, BrowserSessionRequest, FrameContent, Observation

PROFILE = BrowserProfile(profile_id="p", engine="chromium", viewport=(800, 600))


def test_browser_profile_rejects_nonpositive_viewport_screen_and_scale() -> None:
    for bad in (
        {"viewport": (0, 600)},
        {"viewport": (800, 0)},
        {"screen": (800, 0)},
        {"screen": (0, 600)},
        {"device_scale_factor": 0.0},
        {"device_scale_factor": -1.0},
        {"hardware_concurrency": 0},
    ):
        with pytest.raises(ValueError, match="must be"):
            BrowserProfile(profile_id="p", engine="chromium", **{"viewport": (800, 600), **bad})  # type: ignore[arg-type]


def test_browser_profile_accepts_valid_geometry() -> None:
    profile = BrowserProfile(
        profile_id="p", engine="chromium", viewport=(1, 1), screen=(1920, 1080), device_scale_factor=0.5
    )
    assert profile.screen == (1920, 1080)


def test_session_request_requires_positive_lifetime() -> None:
    for lifetime in (0, -5):
        with pytest.raises(ValueError, match="must be"):
            BrowserSessionRequest(profile=PROFILE, lifetime_ms=lifetime, transient=False)
    assert BrowserSessionRequest(profile=PROFILE, lifetime_ms=1, transient=True).lifetime_ms == 1


@pytest.mark.parametrize(
    ("url", "inline"),
    [(None, False), (b"https://a.example/", False), ("https://a.example/", 1), ("https://a.example/", "yes")],
)
def test_frame_content_rejects_bad_fields(url: object, inline: object) -> None:
    with pytest.raises(ValueError, match=r"^frame (url|inline) must be"):
        FrameContent(url, inline)  # type: ignore[arg-type]


@pytest.mark.parametrize("count", [-1, True, False])
def test_observation_rejects_a_not_loaded_count_that_is_not_a_nonnegative_count(count: object) -> None:
    page = BrowserPage("s", "p1", "https://a.example/", "2026-12-10T00:00:00Z", True)
    with pytest.raises(ValueError, match=r"^frames_not_loaded must be a nonnegative count$"):
        Observation(page, frames_not_loaded=count)  # type: ignore[arg-type]


def test_frame_content_and_a_not_loaded_count_are_accepted() -> None:
    page = BrowserPage("s", "p1", "https://a.example/", "2026-12-10T00:00:00Z", True)
    frame = FrameContent("https://a.example/consent", False, "We use cookies")
    assert Observation(page, frames=(frame,), frames_not_loaded=2).frames_not_loaded == 2
