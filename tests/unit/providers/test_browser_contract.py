"""Browser contract records reject non-positive geometry, scale and lifetime."""

from __future__ import annotations

import pytest

from grenslan.providers.contract import BrowserProfile, BrowserSessionRequest

PROFILE = BrowserProfile(profile_id="p", engine="chromium", viewport=(800, 600))


def test_browser_profile_rejects_nonpositive_viewport_screen_and_scale() -> None:
    for bad in (
        {"viewport": (0, 600)},
        {"viewport": (800, 0)},
        {"screen": (800, 0)},
        {"screen": (0, 600)},
        {"device_scale_factor": 0.0},
        {"device_scale_factor": -1.0},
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
