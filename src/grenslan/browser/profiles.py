"""Browser profiles: conversion from configuration, selection and identity rules.

Pure logic with no browser dependency, so it imports without Playwright installed.
"""

from __future__ import annotations

import random
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from grenslan.providers.contract import BrowserPersona, BrowserProfile

# A Chromium user agent for Linux x86_64. Its version is either the reduced ``<major>.0.0.0`` or the
# engine's full version, which the headless shell reports in its own user agent.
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
    )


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
    headless_brand = any(name == "HeadlessChrome" for name, _ in observed.brands)
    if headless_brand != (match.group(1) == "HeadlessChrome"):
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
