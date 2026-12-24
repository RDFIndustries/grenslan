"""The desktop identity of a browser profile: what is derived from the engine and what the probe accepts (PC-028)."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from grenslan.browser.profiles import (
    DESKTOP_IDENTITY_SWITCH,
    ObservedIdentity,
    desktop_identity_problem,
    desktop_override,
    desktop_user_agent,
    identity_arguments,
    is_desktop,
    launch_key,
    presented_processors,
    presented_screen,
    profile_from_config,
)
from grenslan.browser.worker import WorkerSettings
from grenslan.providers.contract import BrowserPersona, BrowserProfile

pytestmark = pytest.mark.gate("R-G05")

VERSION = "156.0.8078.159"
CHROME = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
PROFILE = BrowserProfile("p", "chromium", (1280, 720), locale="en-US", timezone="America/New_York")
NATIVE: dict[str, Any] = {
    "brands": [
        {"brand": "Not:A-Brand", "version": "8"},
        {"brand": "Chromium", "version": "156"},
        {"brand": "HeadlessChrome", "version": "156"},
    ],
    "fullVersionList": [
        {"brand": "Not:A-Brand", "version": "8.0.0.0"},
        {"brand": "Chromium", "version": VERSION},
        {"brand": "HeadlessChrome", "version": VERSION},
    ],
    "platform": "Linux",
    "platformVersion": "6.8.0",
    "architecture": "x86",
    "bitness": "64",
    "model": "",
    "mobile": False,
    "wow64": False,
}
SENT_BRANDS = '"Not:A-Brand";v="8", "Chromium";v="156", "Google Chrome";v="156"'
OBSERVED = ObservedIdentity(
    CHROME,
    (("Not:A-Brand", "8"), ("Chromium", "156"), ("Google Chrome", "156")),
    "Linux",
    False,
    navigator_platform="Linux x86_64",
    languages=("en-US",),
    time_zone="America/New_York",
    worker_agrees=True,
    webdriver=False,
    sent_user_agent=CHROME,
    sent_brands=SENT_BRANDS,
    processors=8,
)


def test_a_profile_is_a_desktop_one_unless_it_says_engine_or_has_a_persona() -> None:
    assert is_desktop(PROFILE)
    assert not is_desktop(dataclasses.replace(PROFILE, identity="engine"))
    assert not is_desktop(dataclasses.replace(PROFILE, persona=BrowserPersona(1, "linux")))


def test_profile_from_config_reads_the_identity() -> None:
    entry = {"engine": "chromium", "viewport": {"width": 800, "height": 600}}
    assert profile_from_config("p", entry).identity == "desktop"
    assert profile_from_config("p", {**entry, "identity": "engine"}).identity == "engine"


def test_profile_from_config_reads_the_hardware_concurrency() -> None:
    entry = {"engine": "chromium", "viewport": {"width": 800, "height": 600}}
    assert profile_from_config("p", entry).hardware_concurrency is None
    assert profile_from_config("p", {**entry, "hardware_concurrency": 4}).hardware_concurrency == 4


def test_a_desktop_profile_reports_a_desktop_screen_unless_it_sets_one_or_its_window_is_larger() -> None:
    assert presented_screen(PROFILE) == (1920, 1080)
    assert presented_screen(dataclasses.replace(PROFILE, screen=(1366, 768))) == (1366, 768)
    assert presented_screen(dataclasses.replace(PROFILE, viewport=(1920, 1200))) is None
    assert presented_screen(dataclasses.replace(PROFILE, identity="engine")) is None
    assert presented_screen(BrowserProfile("p", "chromium", (800, 600), persona=BrowserPersona(1, "linux"))) is None


def test_a_desktop_profile_is_limited_to_eight_processors_unless_it_names_a_number() -> None:
    assert presented_processors(PROFILE) == 8
    assert presented_processors(dataclasses.replace(PROFILE, hardware_concurrency=4)) == 4
    assert presented_processors(dataclasses.replace(PROFILE, identity="engine")) is None
    assert presented_processors(dataclasses.replace(PROFILE, identity="engine", hardware_concurrency=2)) == 2
    assert presented_processors(BrowserProfile("p", "chromium", (800, 600), persona=BrowserPersona(1, "linux"))) is None


def test_profiles_share_a_worker_only_when_switches_and_processors_agree() -> None:
    assert launch_key(PROFILE) == launch_key(dataclasses.replace(PROFILE, locale="de-DE"))
    assert launch_key(PROFILE) != launch_key(dataclasses.replace(PROFILE, hardware_concurrency=4))
    assert launch_key(PROFILE) != launch_key(dataclasses.replace(PROFILE, identity="engine"))


def test_the_probe_refuses_a_browser_that_reports_more_processors_than_the_profile_allows() -> None:
    assert desktop_identity_problem(PROFILE, dataclasses.replace(OBSERVED, processors=4), VERSION) is None
    for processors in (16, None):
        problem = desktop_identity_problem(PROFILE, dataclasses.replace(OBSERVED, processors=processors), VERSION)
        assert problem is not None
        assert "hardwareConcurrency" in problem


def test_only_a_desktop_profile_launches_without_the_automation_flag() -> None:
    assert identity_arguments(PROFILE) == (DESKTOP_IDENTITY_SWITCH,)
    assert identity_arguments(dataclasses.replace(PROFILE, identity="engine")) == ()
    persona = dataclasses.replace(PROFILE, persona=BrowserPersona(7, "windows"))
    assert DESKTOP_IDENTITY_SWITCH not in identity_arguments(persona)


def test_a_worker_accepts_the_desktop_switch_whole_and_nothing_like_it() -> None:
    WorkerSettings(trust_anchors=(), extra_arguments=(DESKTOP_IDENTITY_SWITCH,))
    for argument in ("--disable-blink-features=AutomationControlled,SiteIsolation", "--disable-blink-features=Other"):
        with pytest.raises(ValueError, match="identity switches"):
            WorkerSettings(trust_anchors=(), extra_arguments=(argument,))


def test_a_desktop_profile_launches_with_the_desktop_user_agent_once_the_version_is_known() -> None:
    assert identity_arguments(PROFILE, VERSION) == (DESKTOP_IDENTITY_SWITCH, "--user-agent=" + CHROME)
    assert identity_arguments(dataclasses.replace(PROFILE, identity="engine"), VERSION) == ()
    persona = dataclasses.replace(PROFILE, persona=BrowserPersona(7, "windows"))
    assert not any(argument.startswith("--user-agent=") for argument in identity_arguments(persona, VERSION))


def test_a_worker_accepts_only_a_desktop_chrome_user_agent_at_launch() -> None:
    WorkerSettings(trust_anchors=(), extra_arguments=("--user-agent=" + CHROME,))
    for user_agent in (CHROME.replace("Chrome/", "HeadlessChrome/"), "curl/8", CHROME + " --no-sandbox", ""):
        with pytest.raises(ValueError, match="desktop Chrome user agent"):
            WorkerSettings(trust_anchors=(), extra_arguments=("--user-agent=" + user_agent,))


def test_the_desktop_user_agent_is_chrome_of_the_engine_s_major_version() -> None:
    assert desktop_user_agent(VERSION) == CHROME


def test_the_override_keeps_what_the_engine_reports_except_the_product_name() -> None:
    override = desktop_override(PROFILE, VERSION, NATIVE)
    metadata = override["userAgentMetadata"]
    assert override["userAgent"] == CHROME
    assert override["platform"] == "Linux x86_64"
    assert override["acceptLanguage"] == "en-US"
    assert [entry["brand"] for entry in metadata["brands"]] == ["Not:A-Brand", "Chromium", "Google Chrome"]
    assert [entry["version"] for entry in metadata["brands"]] == ["8", "156", "156"]
    assert metadata["fullVersionList"][2] == {"brand": "Google Chrome", "version": VERSION}
    for key in ("platform", "platformVersion", "architecture", "bitness", "model", "mobile", "wow64"):
        assert metadata[key] == NATIVE[key]
    assert "HeadlessChrome" not in str(override)


def test_an_engine_that_names_no_headless_product_keeps_its_own_brands() -> None:
    own = [{"brand": "Chromium", "version": "156"}, {"brand": "Brave", "version": "156"}]
    override = desktop_override(PROFILE, VERSION, {**NATIVE, "brands": own, "fullVersionList": own})
    assert override["userAgentMetadata"]["brands"] == own
    assert override["userAgent"] == CHROME


def test_the_override_sets_no_language_the_profile_does_not() -> None:
    assert "acceptLanguage" not in desktop_override(dataclasses.replace(PROFILE, locale=None), VERSION, NATIVE)


@pytest.mark.parametrize(
    "change",
    [
        {"platform": "Windows"},
        {"mobile": True},
        {"brands": []},
        {"fullVersionList": None},
        {"brands": [{"version": "156"}]},
    ],
)
def test_an_engine_report_that_is_not_a_headless_linux_desktop_gives_no_override(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="engine"):
        desktop_override(PROFILE, VERSION, {**NATIVE, **change})


def test_a_consistent_desktop_identity_passes() -> None:
    assert desktop_identity_problem(PROFILE, OBSERVED, VERSION) is None
    assert desktop_identity_problem(dataclasses.replace(PROFILE, user_agent=CHROME), OBSERVED, VERSION) is None


@pytest.mark.parametrize(
    "change",
    [
        {"user_agent": CHROME.replace("Chrome/", "HeadlessChrome/")},
        {"user_agent": CHROME.replace("156.0.0.0", "155.0.0.0")},
        {"brands": (("Chromium", "156"), ("HeadlessChrome", "156"))},
        {"brands": (("Not:A-Brand", "8"),)},
        {"brands": (("Chromium", "155"), ("Google Chrome", "156"))},
        {"platform": "Windows"},
        {"navigator_platform": "Win32"},
        {"mobile": True},
        {"webdriver": True},
        {"webdriver": None},
        {"languages": ("en-GB",)},
        {"languages": ()},
        {"time_zone": "UTC"},
        {"worker_agrees": False},
        {"worker_agrees": None},
        {"sent_user_agent": CHROME.replace("Chrome/", "HeadlessChrome/")},
        {"sent_user_agent": None},
        {"sent_brands": None},
        {"sent_brands": SENT_BRANDS.replace("Google Chrome", "HeadlessChrome")},
    ],
)
def test_a_desktop_identity_that_differs_anywhere_fails(change: dict[str, Any]) -> None:
    assert desktop_identity_problem(PROFILE, dataclasses.replace(OBSERVED, **change), VERSION) is not None


def test_a_desktop_profile_may_not_name_another_user_agent() -> None:
    headless = dataclasses.replace(PROFILE, user_agent=CHROME.replace("Chrome/156.0.0.0", f"HeadlessChrome/{VERSION}"))
    problem = desktop_identity_problem(headless, OBSERVED, VERSION)
    assert problem is not None
    assert "user_agent" in problem
