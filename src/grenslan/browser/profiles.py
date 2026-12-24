"""Browser profiles: conversion from configuration, selection and identity rules.

Pure logic with no browser dependency, so it imports without Playwright installed.
"""

from __future__ import annotations

import random
import re
import secrets
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal

from grenslan.providers.contract import BrowserPersona, BrowserProfile

# A Chromium user agent for Linux x86_64. Its version is either the reduced ``<major>.0.0.0`` or the
# engine's full version, which some headless builds report in their own user agent.
USER_AGENT_PATTERN = re.compile(
    r"^Mozilla/5\.0 \(X11; Linux x86_64\) AppleWebKit/537\.36 \(KHTML, like Gecko\) "
    r"(HeadlessChrome|Chrome)/((\d+)\.\d+\.\d+\.\d+) Safari/537\.36$"
)

# A well-formed BCP 47 language tag: language, optional script, optional region, variants.
LOCALE_PATTERN = re.compile(
    r"^[A-Za-z]{2,3}(-[A-Za-z]{4})?(-([A-Za-z]{2}|[0-9]{3}))?(-([A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3}))*$"
)


class ProfileNotAllowed(Exception):
    """A requested browser profile is not in the provider's allowed list."""


def _size(value: Mapping[str, Any]) -> tuple[int, int]:
    return (int(value["width"]), int(value["height"]))


def profile_from_config(profile_id: str, data: Mapping[str, Any]) -> BrowserProfile:
    """Build a profile from its validated configuration entry."""
    screen = data.get("screen")
    persona = data.get("persona")
    return BrowserProfile(
        profile_id=profile_id,
        engine=data["engine"],
        viewport=_size(data["viewport"]),
        screen=None if screen is None else _size(screen),
        user_agent=data.get("user_agent"),
        locale=data.get("locale"),
        timezone=data.get("timezone"),
        device_scale_factor=data.get("device_scale_factor"),
        persona=None if persona is None else BrowserPersona(int(persona["seed"]), persona.get("platform", "linux")),
        identity=data.get("identity", "desktop"),
        hardware_concurrency=data.get("hardware_concurrency"),
    )


# With this Blink feature off, ``navigator.webdriver`` is false, as in a browser nobody automates.
DESKTOP_IDENTITY_SWITCH = "--disable-blink-features=AutomationControlled"
DESKTOP_USER_AGENT_SWITCH = "--user-agent="
HEADLESS_BRAND = "HeadlessChrome"
DESKTOP_BRAND = "Google Chrome"


def is_desktop(profile: BrowserProfile) -> bool:
    """Whether the profile presents the engine as a desktop Chrome: no persona, and not left as the engine is."""
    return profile.persona is None and profile.identity == "desktop"


def desktop_user_agent(engine_version: str) -> str:
    """The user agent a desktop Chrome of the engine's major version sends on Linux x86_64."""
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{_major(engine_version)}.0.0.0 Safari/537.36"
    )


# What a desktop profile presents where it sets nothing itself: a common desktop screen, and a processor count
# that says nothing about the host.
DESKTOP_SCREEN = (1920, 1080)
DESKTOP_PROCESSORS = 8


def presented_screen(profile: BrowserProfile) -> tuple[int, int] | None:
    """The screen a profile's pages report, or None for the engine's own (the size of the viewport).

    A desktop profile without a screen of its own reports ``DESKTOP_SCREEN``, since a desktop window is rarely
    as large as its screen; a viewport that does not fit in it keeps the engine's own.
    """
    if profile.screen is not None or not is_desktop(profile):
        return profile.screen
    fits = profile.viewport[0] <= DESKTOP_SCREEN[0] and profile.viewport[1] <= DESKTOP_SCREEN[1]
    return DESKTOP_SCREEN if fits else None


def presented_processors(profile: BrowserProfile) -> int | None:
    """How many processors a profile's browser is limited to, and so reports, or None for all the host allows.

    The browser reports the processors it may run on. A desktop profile is limited to ``DESKTOP_PROCESSORS``
    unless it names a number; a host with fewer reports what it has. A persona decides for itself.
    """
    if profile.persona is not None:
        return None
    if profile.hardware_concurrency is not None:
        return profile.hardware_concurrency
    return DESKTOP_PROCESSORS if is_desktop(profile) else None


def launch_key(profile: BrowserProfile) -> tuple[tuple[str, ...], int | None]:
    """What of a profile is fixed when its browser starts: profiles with the same key can share a worker."""
    return (identity_arguments(profile), presented_processors(profile))


def identity_arguments(profile: BrowserProfile, engine_version: str | None = None) -> tuple[str, ...]:
    """The engine switches a profile's identity needs at launch: its persona's, or the desktop identity's.

    With the engine's version known, a desktop profile also starts the browser with the desktop user agent of
    that version. A user agent set at launch is the one every frame, worker and request of the browser carries,
    a cross-site frame's included, which a page-level override does not reach in every engine.
    """
    if profile.persona is not None:
        return persona_arguments(profile)
    if not is_desktop(profile):
        return ()
    if engine_version is None:
        return (DESKTOP_IDENTITY_SWITCH,)
    return (DESKTOP_IDENTITY_SWITCH, DESKTOP_USER_AGENT_SWITCH + desktop_user_agent(engine_version))


def _desktop_brands(brands: object) -> list[dict[str, str]]:
    if not isinstance(brands, Sequence) or isinstance(brands, str) or not brands:
        raise ValueError("the engine reported no client-hint brands")
    renamed = []
    for entry in brands:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("brand"), str):
            raise ValueError("the engine reported a malformed client-hint brand")
        name = DESKTOP_BRAND if entry["brand"] == HEADLESS_BRAND else entry["brand"]
        renamed.append({"brand": name, "version": str(entry.get("version", ""))})
    return renamed


def desktop_override(profile: BrowserProfile, engine_version: str, native: Mapping[str, Any]) -> dict[str, Any]:
    """The DevTools ``Emulation.setUserAgentOverride`` parameters that present the engine as a desktop Chrome.

    ``native`` is what the engine reports of itself (``navigator.userAgentData`` with its high-entropy values).
    Everything is kept as the engine reports it except the product name: a headless brand becomes Chrome's in
    the brand lists (an engine that names no headless product keeps its own brands), and the user agent is a
    desktop Chrome's of the same major version. Raises ``ValueError`` when ``native`` is not such a report.
    """
    if native.get("platform") != "Linux" or native.get("mobile") is not False:
        raise ValueError("the engine does not report a desktop Linux platform")
    override: dict[str, Any] = {
        "userAgent": desktop_user_agent(engine_version),
        "platform": "Linux x86_64",
        "userAgentMetadata": {
            "brands": _desktop_brands(native.get("brands")),
            "fullVersionList": _desktop_brands(native.get("fullVersionList")),
            "platform": "Linux",
            "platformVersion": str(native.get("platformVersion", "")),
            "architecture": str(native.get("architecture", "")),
            "model": str(native.get("model", "")),
            "mobile": False,
            "bitness": str(native.get("bitness", "")),
            "wow64": bool(native.get("wow64", False)),
        },
    }
    if profile.locale is not None:
        override["acceptLanguage"] = profile.locale
    return deepcopy(override)


def persona_arguments(profile: BrowserProfile) -> tuple[str, ...]:
    """The engine switches that apply a profile's persona, or none for a profile without one.

    A persona's language and time zone are the engine's to apply, so the profile's ``timezone`` and ``locale``
    become switches here rather than browser-context overrides.
    """
    persona = profile.persona
    if persona is None:
        return ()
    switches = [f"--fingerprint={persona.seed}", f"--fingerprint-platform={persona.platform}"]
    if profile.timezone is not None:
        switches.append(f"--timezone={profile.timezone}")
    if profile.locale is not None:
        switches.append(f"--accept-lang={profile.locale}")
    return tuple(switches)


def select_profile(
    *,
    allowed: Sequence[str],
    default: str,
    selection: Literal["default", "randomized"],
    profiles: Mapping[str, BrowserProfile],
    requested: str | None,
    rng: random.Random | None = None,
) -> BrowserProfile:
    """Pick the profile for a session from the allowed set, never from outside it."""
    if requested is not None:
        if requested not in allowed:
            raise ProfileNotAllowed(f"browser profile {requested!r} is not allowed")
        return profiles[requested]
    if selection == "default":
        return profiles[default]
    return profiles[(rng or secrets.SystemRandom()).choice(list(allowed))]


def _major(version: str) -> str:
    return version.split(".", 1)[0]


def user_agent_problem(user_agent: str, engine_version: str) -> str | None:
    """Explain why a user agent cannot be this engine's, or return None when it can."""
    match = USER_AGENT_PATTERN.match(user_agent)
    if match is None:
        return "the user agent is not a Chromium user agent for Linux x86_64"
    major = _major(engine_version)
    if match.group(3) != major:
        return f"the user agent claims Chrome {match.group(3)} but the engine is {major}"
    if match.group(2) not in (f"{major}.0.0.0", engine_version):
        return f"the user agent's version is neither {major}.0.0.0 nor the engine's {engine_version}"
    return None


@dataclass(frozen=True)
class ObservedIdentity:
    """What a real browsing context reports about itself."""

    user_agent: str
    brands: tuple[tuple[str, str], ...]
    platform: str
    mobile: bool
    navigator_platform: str = ""
    languages: tuple[str, ...] = ()
    time_zone: str = ""
    # Whether a dedicated worker of the page reported the same identity; None when it was not read.
    worker_agrees: bool | None = None
    # ``navigator.webdriver`` of the page; None when it was not read.
    webdriver: bool | None = None
    # The User-Agent and Sec-CH-UA header values the page's own document request carried; None when not read.
    sent_user_agent: str | None = None
    sent_brands: str | None = None
    # ``navigator.hardwareConcurrency`` of the page; None when it was not read.
    processors: int | None = None


def identity_problem(expected_user_agent: str, observed: ObservedIdentity) -> str | None:
    """Explain how the observed identity contradicts the expected user agent, or return None."""
    match = USER_AGENT_PATTERN.match(expected_user_agent)
    if match is None:
        return "the expected user agent has no establishable Chromium major version"
    if observed.user_agent != expected_user_agent:
        return "navigator.userAgent differs from the expected user agent"
    if observed.platform != "Linux":
        return f"userAgentData.platform is {observed.platform!r}, not 'Linux'"
    if observed.mobile:
        return "userAgentData.mobile is true"
    major = match.group(3)
    if not any(version.split(".", 1)[0] == major for _, version in observed.brands):
        return f"no userAgentData brand carries major version {major}"
    # A headless build may name HeadlessChrome in its user agent alone; a brand that names it under a user agent
    # that does not is the contradiction a page can see.
    headless_brand = any(name == HEADLESS_BRAND for name, _ in observed.brands)
    if headless_brand and match.group(1) != HEADLESS_BRAND:
        return "the HeadlessChrome brand disagrees with the user agent's product token"
    return None


# What each persona platform shows: the user agent's platform token, userAgentData.platform and navigator.platform.
PERSONA_PLATFORMS = {
    "windows": ("Windows NT 10.0; Win64; x64", "Windows", "Win32"),
    "macos": ("Macintosh; Intel Mac OS X 10_15_7", "macOS", "MacIntel"),
    "linux": ("X11; Linux x86_64", "Linux", "Linux x86_64"),
}

PERSONA_USER_AGENT = re.compile(
    r"^Mozilla/5\.0 \((?P<platform>[^)]+)\) AppleWebKit/537\.36 \(KHTML, like Gecko\) "
    r"Chrome/(?P<major>\d+)\.\d+\.\d+\.\d+ Safari/537\.36$"
)


def persona_identity_problem(profile: BrowserProfile, observed: ObservedIdentity, engine_version: str) -> str | None:
    """Explain how a persona profile's observed identity contradicts what the profile claims, or return None.

    The persona decides the user agent, so it is checked for the claimed platform and the engine's major version;
    the engine's patch version need not appear, since a persona may report another patch of the same major.
    """
    if profile.persona is None:
        raise ValueError("the profile has no persona")
    token, ua_data_platform, navigator_platform = PERSONA_PLATFORMS[profile.persona.platform]
    major = _major(engine_version)
    match = PERSONA_USER_AGENT.match(observed.user_agent)
    if match is None:
        return "the user agent is not a Chrome user agent"
    if match.group("platform") != token:
        return f"the user agent's platform is {match.group('platform')!r}, not {token!r}"
    if match.group("major") != major:
        return f"the user agent claims Chrome {match.group('major')} but the engine is {major}"
    if observed.platform != ua_data_platform:
        return f"userAgentData.platform is {observed.platform!r}, not {ua_data_platform!r}"
    if observed.navigator_platform != navigator_platform:
        return f"navigator.platform is {observed.navigator_platform!r}, not {navigator_platform!r}"
    if observed.mobile:
        return "userAgentData.mobile is true"
    if any(name == "HeadlessChrome" for name, _ in observed.brands):
        return "a userAgentData brand is HeadlessChrome"
    if not any(_major(version) == major for _, version in observed.brands):
        return f"no userAgentData brand carries major version {major}"
    if profile.locale is not None and (
        not observed.languages or observed.languages[0].lower() != profile.locale.lower()
    ):
        return f"the first language is not the profile's {profile.locale}"
    if profile.timezone is not None and observed.time_zone != profile.timezone:
        return f"the time zone is {observed.time_zone!r}, not the profile's {profile.timezone!r}"
    if observed.worker_agrees is not True:
        return "a dedicated worker did not report the same identity as the page"
    return None


def desktop_identity_problem(profile: BrowserProfile, observed: ObservedIdentity, engine_version: str) -> str | None:
    """Explain how a desktop profile's observed identity differs from a desktop Chrome's, or return None.

    The page, a dedicated worker of it and the request that fetched it must all present Chrome of the engine's
    major version on Linux, with no headless brand and no automation flag, in the profile's language and time zone.
    """
    expected = desktop_user_agent(engine_version)
    major = _major(engine_version)
    if profile.user_agent is not None and profile.user_agent != expected:
        return f"a desktop profile's user agent is the engine's, {expected!r}; leave user_agent unset"
    if observed.user_agent != expected:
        return "navigator.userAgent is not the desktop user agent of the engine's version"
    if observed.platform != "Linux":
        return f"userAgentData.platform is {observed.platform!r}, not 'Linux'"
    if observed.navigator_platform != "Linux x86_64":
        return f"navigator.platform is {observed.navigator_platform!r}, not 'Linux x86_64'"
    if observed.mobile:
        return "userAgentData.mobile is true"
    if any(name == HEADLESS_BRAND for name, _ in observed.brands):
        return "a userAgentData brand is HeadlessChrome"
    carried = [_major(version) for name, version in observed.brands if name in (DESKTOP_BRAND, "Chromium")]
    if not carried or any(version != major for version in carried):
        return f"the userAgentData brands do not carry major version {major}"
    if observed.webdriver is not False:
        return "navigator.webdriver is not false"
    if profile.locale is not None and (
        not observed.languages or observed.languages[0].lower() != profile.locale.lower()
    ):
        return f"the first language is not the profile's {profile.locale}"
    if profile.timezone is not None and observed.time_zone != profile.timezone:
        return f"the time zone is {observed.time_zone!r}, not the profile's {profile.timezone!r}"
    if observed.worker_agrees is not True:
        return "a dedicated worker did not report the same identity as the page"
    limit = presented_processors(profile)
    if limit is not None and (observed.processors is None or observed.processors > limit):
        return f"navigator.hardwareConcurrency is {observed.processors}, above the profile's {limit}"
    if observed.sent_user_agent != expected:
        return "the User-Agent header sent is not the desktop user agent"
    if observed.sent_brands is None or HEADLESS_BRAND in observed.sent_brands:
        return "the Sec-CH-UA header sent is missing or names HeadlessChrome"
    return None
