from __future__ import annotations

import random

import pytest

from grenslan.browser.profiles import (
    ObservedIdentity,
    ProfileNotAllowed,
    identity_problem,
    persona_arguments,
    profile_from_config,
    select_profile,
    user_agent_problem,
)
from grenslan.browser.worker import WorkerSettings
from grenslan.providers.contract import BrowserPersona, BrowserProfile

CHROME_141 = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
GOOD_BRANDS = (("Chromium", "141"), ("Not.A/Brand", "99"))
PROFILES = {name: BrowserProfile(name, "chromium", (800, 600)) for name in ("a", "b", "c")}


def test_user_agent_matching_engine_major_is_accepted() -> None:
    assert user_agent_problem(CHROME_141, "141.0.7390.37") is None
    assert user_agent_problem(CHROME_141.replace("Chrome/", "HeadlessChrome/"), "141.0.7390.37") is None


def test_user_agent_naming_the_engine_s_full_version_is_accepted() -> None:
    """The headless shell's own user agent carries its full version rather than the reduced ``.0.0.0``."""
    full = CHROME_141.replace("Chrome/141.0.0.0", "HeadlessChrome/141.0.7390.37")
    assert user_agent_problem(full, "141.0.7390.37") is None
    assert identity_problem(full, ObservedIdentity(full, (("HeadlessChrome", "141"),), "Linux", False)) is None


def test_user_agent_naming_another_full_version_of_the_same_major_is_rejected() -> None:
    other = CHROME_141.replace("Chrome/141.0.0.0", "Chrome/141.0.7390.38")
    assert user_agent_problem(other, "141.0.7390.37") is not None


@pytest.mark.parametrize(
    "agent",
    [
        CHROME_141.replace("141", "140"),
        CHROME_141.replace("X11; Linux x86_64", "Windows NT 10.0; Win64; x64"),
        "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
        CHROME_141 + " Edg/141.0.0.0",
    ],
)
def test_user_agent_inconsistent_with_engine_is_rejected(agent: str) -> None:
    assert user_agent_problem(agent, "141.0.7390.37") is not None


def test_identity_with_headless_brand_under_chrome_user_agent_is_inconsistent() -> None:
    observed = ObservedIdentity(CHROME_141, (("HeadlessChrome", "141"), ("Chromium", "141")), "Linux", False)
    assert identity_problem(CHROME_141, observed) is not None


def test_identity_matching_user_agent_and_brands_is_consistent() -> None:
    assert identity_problem(CHROME_141, ObservedIdentity(CHROME_141, GOOD_BRANDS, "Linux", False)) is None


def test_headless_user_agent_requires_the_headless_brand() -> None:
    headless = CHROME_141.replace("Chrome/", "HeadlessChrome/")
    assert identity_problem(headless, ObservedIdentity(headless, GOOD_BRANDS, "Linux", False)) is not None
    with_brand = ObservedIdentity(headless, (("HeadlessChrome", "141"),), "Linux", False)
    assert identity_problem(headless, with_brand) is None


@pytest.mark.parametrize(
    "observed",
    [
        ObservedIdentity(CHROME_141, GOOD_BRANDS, "Windows", False),
        ObservedIdentity(CHROME_141, GOOD_BRANDS, "Linux", True),
        ObservedIdentity(CHROME_141.replace("141", "140"), GOOD_BRANDS, "Linux", False),
        ObservedIdentity(CHROME_141, (("Chromium", "140"),), "Linux", False),
    ],
)
def test_identity_mismatches_are_reported(observed: ObservedIdentity) -> None:
    assert identity_problem(CHROME_141, observed) is not None


def test_unparseable_expected_user_agent_is_a_problem() -> None:
    observed = ObservedIdentity("Firefox", GOOD_BRANDS, "Linux", False)
    assert identity_problem("Firefox", observed) is not None


def test_randomized_selection_picks_only_allowed_profiles() -> None:
    rng = random.Random(7)  # noqa: S311 - deterministic test double
    picks = {
        select_profile(
            allowed=["a", "b"], default="a", selection="randomized", profiles=PROFILES, requested=None, rng=rng
        ).profile_id
        for _ in range(50)
    }
    assert picks == {"a", "b"}


def test_default_selection_and_explicit_request() -> None:
    kwargs = {"allowed": ["a", "b"], "default": "a", "selection": "randomized", "profiles": PROFILES}
    assert select_profile(**kwargs, requested="b").profile_id == "b"  # type: ignore[arg-type]
    assert select_profile(**{**kwargs, "selection": "default"}, requested=None).profile_id == "a"  # type: ignore[arg-type]


def test_requested_profile_outside_allowed_is_refused() -> None:
    with pytest.raises(ProfileNotAllowed):
        select_profile(allowed=["a"], default="a", selection="default", profiles=PROFILES, requested="c")


def test_profile_from_full_config_entry() -> None:
    profile = profile_from_config(
        "full",
        {
            "engine": "chromium",
            "viewport": {"width": 1280, "height": 800},
            "screen": {"width": 1920, "height": 1080},
            "user_agent": CHROME_141,
            "locale": "en-US",
            "timezone": "Europe/Paris",
            "device_scale_factor": 2.0,
        },
    )
    assert profile == BrowserProfile(
        "full", "chromium", (1280, 800), (1920, 1080), CHROME_141, "en-US", "Europe/Paris", 2.0
    )


def test_profile_from_minimal_config_entry() -> None:
    profile = profile_from_config("min", {"engine": "chromium", "viewport": {"width": 800, "height": 600}})
    assert profile == BrowserProfile("min", "chromium", (800, 600))


WINDOWS_PERSONA = BrowserProfile(
    "win",
    "chromium",
    (1280, 800),
    locale="de-DE",
    timezone="America/New_York",
    persona=BrowserPersona(1001, "windows"),
)


def test_a_persona_profile_becomes_engine_switches() -> None:
    switches = persona_arguments(WINDOWS_PERSONA)
    assert switches == (
        "--fingerprint=1001",
        "--fingerprint-platform=windows",
        "--timezone=America/New_York",
        "--accept-lang=de-DE",
    )
    # The worker accepts every switch a persona produces.
    assert WorkerSettings(trust_anchors=(), extra_arguments=switches).extra_arguments == switches


def test_a_persona_without_language_or_time_zone_names_only_seed_and_platform() -> None:
    profile = BrowserProfile("plain", "chromium", (800, 600), persona=BrowserPersona(7))
    assert persona_arguments(profile) == ("--fingerprint=7", "--fingerprint-platform=linux")


def test_a_profile_without_a_persona_has_no_switches() -> None:
    assert persona_arguments(BrowserProfile("x", "chromium", (800, 600), locale="de-DE", timezone="UTC")) == ()


def test_profile_from_config_reads_the_persona() -> None:
    profile = profile_from_config("p", {"engine": "chromium", "viewport": {"width": 800, "height": 600},
                                        "persona": {"seed": 42}})  # fmt: skip
    assert profile.persona == BrowserPersona(42, "linux")
    windows = profile_from_config(
        "w", {"engine": "chromium", "viewport": {"width": 800, "height": 600},
              "persona": {"seed": 42, "platform": "windows"}}
    )  # fmt: skip
    assert windows.persona == BrowserPersona(42, "windows")
    assert profile_from_config("n", {"engine": "chromium", "viewport": {"width": 8, "height": 6}}).persona is None


@pytest.mark.parametrize("seed", [0, -1, 2_147_483_648])
def test_a_persona_seed_out_of_range_is_refused(seed: int) -> None:
    with pytest.raises(ValueError, match="seed"):
        BrowserPersona(seed)


def test_an_unknown_persona_platform_is_refused() -> None:
    with pytest.raises(ValueError, match="platform"):
        BrowserPersona(1, "android")  # type: ignore[arg-type]


@pytest.mark.parametrize("field", [{"user_agent": CHROME_141}, {"screen": (1920, 1080)}, {"device_scale_factor": 2.0}])
def test_a_persona_profile_may_not_set_what_the_persona_decides(field: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="persona"):
        BrowserProfile("p", "chromium", (800, 600), persona=BrowserPersona(1), **field)  # type: ignore[arg-type]
